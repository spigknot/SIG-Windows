"""Official local build/release command for SIG Windows.

Examples:

    python scripts/release.py validate --warn-path build/sig/warn-sig.txt
    python scripts/release.py tests
    python scripts/release.py preflight --quiet
    python scripts/release.py ui-smoke --quiet
    python scripts/release.py release --version 20260806_005 --incremental

The release command never uses the repository's existing dist/sig.exe. It
builds into a unique clean work directory and only uses the configured runtime
bundle for static assets whose source is currently outside Git.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import io
import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
import warnings
import zipfile
from pathlib import Path, PurePosixPath

from hidden_desktop import maybe_reexec_in_hidden_desktop
from release_validation import (
    ValidationError,
    frozen_app_version,
    read_app_version,
    read_manifest,
    sha256_file,
    source_fingerprint,
    validate_build_info,
    validate_current,
    validate_frozen_dependencies,
    validate_manifest_shape,
    validate_manifest_signature,
    validate_package_layout,
    validate_pyinstaller_warnings,
    validate_runtime_assets,
    validate_updater_artifact,
    validate_version_consistency,
    validate_zip_layout,
    write_build_info,
)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


def load_updater_harness(root: Path):
    root_text = str(root.resolve())
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    return importlib.import_module("updater_v2.harness").run


def load_ui_smoke(root: Path):
    scripts_dir = str((root / "scripts").resolve())
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    return importlib.import_module("ui_smoke").run


def latest_generated_full_package(root: Path) -> Path:
    candidates = []
    for path in (root / "release" / "generated").glob("*/*.zip"):
        if not path.is_file() or not (path.parent / "package" / "vad_deps").is_dir():
            continue
        explicit_full_exists = any(
            sibling.name.endswith("_full.zip")
            for sibling in path.parent.glob("*.zip")
        )
        if (
            (explicit_full_exists and path.name.endswith("_full.zip"))
            or (not explicit_full_exists and path.name == f"{path.parent.name}.zip")
        ):
            candidates.append(path)
    if not candidates:
        raise ValidationError(
            "nenhum pacote full validado foi encontrado em release/generated; "
            "informe --package-zip, gere uma release ou use --skip-updater-harness no preflight"
        )
    return max(candidates, key=lambda path: path.stat().st_mtime)


def check_build_environment() -> None:
    try:
        import PyInstaller  # noqa: F401
        import _sounddevice_data  # noqa: F401
        import pypdfium2  # noqa: F401
        import sounddevice as sd
        import websocket
    except Exception as exc:
        raise ValidationError(
            f"ambiente de build inválido ({sys.executable}): {exc}. "
            "Use o Python configurado para o PyInstaller."
        ) from exc
    if not getattr(websocket, "WebSocketApp", None) or not getattr(websocket, "ABNF", None):
        raise ValidationError("websocket-client está instalado, mas sua API necessária não está disponível")
    portaudio = Path(str(getattr(sd, "_libname", "")))
    if not portaudio.is_file():
        raise ValidationError(f"PortAudio não está carregável no ambiente de build: {portaudio}")


def run_command(
    command: list[str],
    cwd: Path,
    log_path: Path,
    environment: dict[str, str] | None = None,
) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.run(
            command,
            cwd=cwd,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
            text=True,
            env=environment,
        )
    if process.returncode != 0:
        raise ValidationError(
            f"comando falhou ({process.returncode}): {' '.join(command)}\n"
            f"Consulte {log_path}"
        )


def copy_runtime_assets(runtime_root: Path, package_root: Path, updater_path: Path | None = None) -> None:
    required = ("ffmpeg.exe", "ffplay.exe", "ffprobe.exe", "vad_deps")
    for relative in required:
        source = runtime_root / relative
        if not source.exists():
            raise ValidationError(f"runtime asset ausente: {source}")
        destination = package_root / relative
        if relative == "ffprobe.exe":
            # Único caminho da sonda reconhecido pelo sync de clientes antigos.
            destination = package_root / "_internal" / "tools" / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, destination)
        else:
            shutil.copy2(source, destination)
    updater_source = updater_path or (runtime_root / "SigUpdater.exe")
    if not updater_source.is_file():
        raise ValidationError(f"SigUpdater.exe ausente: {updater_source}")
    shutil.copy2(updater_source, package_root / "SigUpdater.exe")


def zip_directory(source_root: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        raise ValidationError(f"ZIP de saída já existe: {zip_path}")
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        for path in sorted(source_root.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(source_root).as_posix())


INCREMENTAL_EXCLUDED_TOP_LEVEL = {
    "ffmpeg.exe",
    "ffplay.exe",
    "ffprobe.exe",
    "vad_worker.py",
    "vad_deps",
}


def _version_parts(version: str) -> tuple[int, ...]:
    match = re.fullmatch(r"(\d{4})(\d{2})(\d{2})_(\d{3})", version or "")
    if not match:
        return (-1,)
    return tuple(int(part) for part in match.groups())


def build_content_snapshot(package_root: Path) -> dict[str, dict]:
    """Hash de todos os arquivos que a incremental gerencia (sem runtime)."""
    snapshot: dict[str, dict] = {}
    for path in sorted(package_root.rglob("*"), key=lambda item: item.as_posix().casefold()):
        if not path.is_file():
            continue
        relative = path.relative_to(package_root).as_posix()
        if relative.split("/", 1)[0] in INCREMENTAL_EXCLUDED_TOP_LEVEL:
            continue
        # Nunca rastrear artefatos de cache local (__pycache__/*.pyc) — se um
        # .pyc sumir do package, o diff geraria remoção rejeitada pelo updater.
        if "__pycache__" in relative.split("/") or relative.endswith(".pyc"):
            continue
        snapshot[relative] = {
            "sha256": sha256_file(path),
            "size": path.stat().st_size,
        }
    return snapshot


def read_content_snapshots(root: Path) -> dict[str, dict]:
    """Lê release/content_snapshot.json: {versão: {relpath: {sha256, size}}}."""
    path = root / "release" / "content_snapshot.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(data, dict):
        return {}
    snapshots: dict[str, dict] = {}
    for version, entry in data.items():
        files = entry.get("files", {}) if isinstance(entry, dict) else {}
        if isinstance(files, dict):
            snapshots[str(version)] = files
    return snapshots


def find_iscc() -> Path | None:
    """Localiza o ISCC.exe do Inno Setup 6 (instalador)."""
    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path("C:/Program Files (x86)/Inno Setup 6/ISCC.exe"),
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def build_installer(root: Path, version: str, *, quiet: bool = False) -> Path | None:
    """Gera o instalador (Inno Setup) a partir do package validado.

    O setup.exe é um canal ADICIONAL (instalação assistida com atalhos) e só
    é publicado como asset do GitHub — o mecanismo de atualização continua
    sendo o sync por arquivo / ZIP.
    """
    iscc = find_iscc()
    if iscc is None:
        print("AVISO: Inno Setup não encontrado — instalador não gerado.")
        return None
    setup_exe = root / "release" / "generated" / version / f"setup_sig_{version}.exe"
    if setup_exe.exists():
        setup_exe.unlink()
    result = subprocess.run(
        [str(iscc), f"-DAppVersion={version}", str(root / "installer" / "sig_installer.iss")],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0 or not setup_exe.exists():
        print("ERRO: falha ao gerar o instalador:")
        print(result.stdout[-800:])
        print(result.stderr[-800:])
        return None
    if not quiet:
        print(f"PASS: instalador gerado para GitHub: {setup_exe}")
    return setup_exe


def build_installer_online(root: Path, version: str, *, quiet: bool = False) -> Path | None:
    """Gera o instalador online (PyInstaller onefile + UAC).

    O instalador online baixa o pacote full da última release do GitHub e
    instala com atalhos, sem pacote embutido.
    """
    python = sys.executable
    output = root / "release" / "generated" / version / f"online_setup_sig{version}.exe"
    if output.exists():
        output.unlink()
    work = root / "build" / "installer_online"
    result = subprocess.run(
        [
            str(python), "-m", "PyInstaller", "--onefile", "--windowed", "--uac-admin",
            "--name", f"online_setup_sig{version}",
            "--distpath", str(output.parent),
            "--workpath", str(work),
            "--specpath", str(work),
            "--clean", "--noconfirm",
            str(root / "installer" / "installer_online.py"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if result.returncode != 0 or not output.exists():
        print("ERRO: falha ao gerar o instalador online:")
        print(result.stdout[-1000:])
        print(result.stderr[-1000:])
        return None
    if not quiet:
        print(f"PASS: instalador online gerado para GitHub: {output}")
    return output


def write_snapshot_entry(root: Path, version: str, files: dict[str, dict]) -> None:
    """Adiciona/substitui a entrada da versão no snapshot versionado."""
    snapshots = read_content_snapshots(root)
    snapshots.pop(version, None)
    snapshots[version] = files
    ordered = dict(sorted(snapshots.items(), key=lambda item: _version_parts(item[0])))
    path = root / "release" / "content_snapshot.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {snapshot_version: {"files": snapshot_files} for snapshot_version, snapshot_files in ordered.items()},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def verify_build_environment() -> None:
    """Gate do ambiente de build por VERSÕES (sem depender de caminho absoluto).

    O ambiente aprovado é Python 3.11.0 + PyInstaller 6.21.0 (o hash do
    SigUpdater reprodutível depende deles). Divergência falha com diagnóstico
    acionável em vez de produzir um artefato de hash diferente.
    """
    problems = []
    python_version = f"{sys.version_info[0]}.{sys.version_info[1]}.{sys.version_info[2]}"
    if sys.version_info[:3] != (3, 11, 0):
        problems.append(
            f"Python em execução: {python_version} (aprovado: 3.11.0). "
            "Use uma instalação Python 3.11.0 — ver AGENTS.md, seção 'Build do aplicativo'."
        )
    try:
        import PyInstaller

        pyinstaller_version = PyInstaller.__version__
        if pyinstaller_version != "6.21.0":
            problems.append(
                f"PyInstaller em execução: {pyinstaller_version} (aprovado: 6.21.0)."
            )
    except ImportError:
        problems.append("PyInstaller não instalado (aprovado: 6.21.0).")
    if problems:
        raise ValidationError("Ambiente de build divergente do aprovado. " + " ".join(problems))


def build_release(args: argparse.Namespace) -> int:
    quiet = bool(getattr(args, "quiet", False))
    verify_build_environment()
    root = repo_root()
    source_version = read_app_version(root / "src/sig_app.py")
    version = args.version or source_version
    if version != source_version:
        raise ValidationError(
            f"a versão do comando ({version}) diverge de APP_VERSION ({source_version}); "
            "altere somente APP_VERSION e execute novamente"
        )
    snapshots = read_content_snapshots(root)
    current_version = max(snapshots, key=_version_parts) if snapshots else ""
    if version <= current_version and not args.allow_same:
        raise ValidationError(f"release {version} não é posterior à versão publicada {current_version}")

    check_build_environment()
    # O harness do updater roda abaixo, com o pacote NOVO (com ffprobe). O
    # preflight interno não deve rodá-lo contra o pacote da última release:
    # quando um runtime asset novo é adicionado (ex.: ffprobe), o pacote
    # antigo não o contém e o updater novo o rejeitaria (falso negativo).
    run_preflight(
        root,
        quiet=True,
        skip_updater_harness=True,
        serial=bool(getattr(args, "serial", False)),
        workers=getattr(args, "workers", None),
    )
    runtime_root = (args.runtime_root or root / "dist").resolve()
    runtime_manifest = root / "scripts/runtime_artifact.json"
    validate_runtime_assets(runtime_root, runtime_manifest)
    output_root = (args.output_root or root / "release/generated" / version).resolve()
    if output_root.exists() and any(output_root.iterdir()):
        raise ValidationError(f"diretório de saída não está vazio: {output_root}")
    output_root.mkdir(parents=True, exist_ok=True)
    build_started = time.time()
    build_id = uuid.uuid4().hex
    work_root = Path(tempfile.mkdtemp(prefix=f"sig-clean-build-{version}-"))
    try:
        updater_build_dir = work_root / "updater-dist"
        updater_environment = os.environ.copy()
        updater_environment["SOURCE_DATE_EPOCH"] = "946684800"
        updater_environment["PYTHONHASHSEED"] = "0"
        pyinstaller_dist = work_root / "pyinstaller-dist"
        pyinstaller_work = work_root / "pyinstaller-work"
        # Use a stable PyInstaller work/spec path for SigUpdater. A random
        # temporary path changes the one-file binary hash and makes the
        # release gate reject an otherwise identical updater.
        updater_cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--onefile",
            "--windowed",
            "--noupx",
            "--name",
            "SigUpdater",
            "--distpath",
            str(updater_build_dir),
            "--workpath",
            str(root / "build" / "updater_v2"),
            "--specpath",
            str(root / "build" / "updater_v2"),
            str(root / "updater_v2" / "updater.py"),
        ]
        app_cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(pyinstaller_dist),
            "--workpath",
            str(pyinstaller_work),
            "sig.spec",
        ]
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            fut_updater = pool.submit(
                run_command,
                updater_cmd,
                root,
                output_root / "pyinstaller-updater.log",
                updater_environment,
            )
            fut_app = pool.submit(
                run_command,
                app_cmd,
                root,
                output_root / "pyinstaller.log",
            )
            fut_updater.result()
            fut_app.result()
        fresh_updater = updater_build_dir / "SigUpdater.exe"
        if not fresh_updater.is_file():
            raise ValidationError("PyInstaller não produziu o SigUpdater.exe endurecido")
        fresh_pyinstaller_root = pyinstaller_dist / "sig"
        if not fresh_pyinstaller_root.is_dir():
            raise ValidationError("PyInstaller não produziu a pasta sig no dist limpo")

        package_root = output_root / "package"
        shutil.copytree(fresh_pyinstaller_root, package_root)
        shutil.copytree(root / "prompts", package_root / "prompts")
        shutil.copytree(root / "modelos", package_root / "modelos")
        copy_runtime_assets(runtime_root, package_root, fresh_updater)
        shutil.copy2(root / "src/vad_worker.py", package_root / "vad_worker.py")
        validate_runtime_assets(package_root, runtime_manifest)
        write_build_info(package_root, root, version, build_id, build_started, runtime_manifest)

        warning_path = pyinstaller_work / "sig" / "warn-sig.txt"
        validate_pyinstaller_warnings(warning_path)
        # Keep the exact warning report from this clean build beside the
        # generated package before the temporary PyInstaller work tree is
        # removed. This makes the release decision auditable and repeatable.
        shutil.copy2(warning_path, output_root / "warn-sig.txt")
        validate_package_layout(package_root, full=True)
        validate_frozen_dependencies(package_root)
        validate_updater_artifact(package_root, root / "scripts/updater_artifact.json")
        frozen_version = frozen_app_version(package_root / "sig.exe")
        if frozen_version != version:
            raise ValidationError(
                f"sig.exe recém-gerado contém {frozen_version}, esperado {version}"
            )
        validate_build_info(package_root, root, version, build_started, runtime_manifest)

        if args.incremental:
            full_zip_path = output_root / f"{version}_full.zip"

            def _zip_and_validate() -> None:
                zip_directory(package_root, full_zip_path)
                validate_zip_layout(full_zip_path, full=True)

            # Os quatro passos abaixo apenas leem package_root (ou installer_online.py)
            # e gravam artefatos distintos em output_root — seguros em paralelo.
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                fut_zip = pool.submit(_zip_and_validate)
                fut_snapshot = pool.submit(build_content_snapshot, package_root)
                fut_installer = pool.submit(build_installer, root, version, quiet=quiet)
                fut_online = pool.submit(build_installer_online, root, version, quiet=quiet)
                fut_zip.result()
                snapshot_files = fut_snapshot.result()
                fut_installer.result()
                fut_online.result()
            # A sincronização por arquivo é publicada depois pelo
            # scripts/sync_r2.py com o package gerado aqui. O ZIP incremental
            # foi aposentado: o snapshot continua como referência de conteúdo.
            write_snapshot_entry(root, version, snapshot_files)
            if not quiet:
                print(
                    "AVISO: release/content_snapshot.json foi atualizado; "
                    "commite-o junto com a publicação."
                )
                print(f"PASS: pacote full local preservado para GitHub: {full_zip_path}")
                print("PASS: sincronização incremental será publicada por sync_r2.py (arquivo por arquivo).")
        else:
            zip_path = output_root / f"{version}.zip"
            zip_directory(package_root, zip_path)
            validate_zip_layout(zip_path, full=True)
        # Exercise the exact ZIP and helper that are about to be published.
        # This runs only in the disposable harness and never touches the
        # user's installation.
        run_updater_test = load_updater_harness(root)

        try:
            harness_messages = list(run_updater_test(
                package_root / "SigUpdater.exe",
                full_zip_path if args.incremental else zip_path,
                args.updater_timeout,
            ))
        except AssertionError as exc:
            raise ValidationError(str(exc)) from None
        if not quiet:
            for message in harness_messages:
                print(f"PASS: {message}")
        if not args.incremental and not quiet:
            print(f"PASS: build limpo e pacote validado: {zip_path}")
        if quiet:
            package_kind = "full+package" if args.incremental else "full"
            print(
                f"PASS: release {version} kind={package_kind} "
                f"harness={len(harness_messages)}"
            )
        return 0
    finally:
        shutil.rmtree(work_root, ignore_errors=True)


def validate_command(args: argparse.Namespace) -> int:
    verify_build_environment()
    root = repo_root()
    messages = validate_current(
        root,
        (args.package_root or root / "dist").resolve(),
        args.manifest.resolve() if args.manifest else None,
        (args.updater_metadata or root / "scripts/updater_artifact.json").resolve(),
        args.warn_path.resolve() if args.warn_path else None,
        args.zip_path.resolve() if args.zip_path else None,
        args.require_build_info,
        (args.runtime_root or root / "dist").resolve(),
        (args.runtime_manifest or root / "scripts/runtime_artifact.json").resolve(),
    )
    if not getattr(args, "quiet", False):
        for message in messages:
            print(f"PASS: {message}")
    return 0


def _console_safe(text: str) -> str:
    """Evita que o diagnostico do gate quebre no encoding do console Windows.

    O log completo ja foi gravado em UTF-8. Em consoles cp1252, caracteres
    nao representaveis viram ``?`` apenas na saida exibida.
    """
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    return text.encode(encoding, errors="replace").decode(encoding, errors="replace")


def _bounded_tail(text: str, *, max_lines: int = 20, max_chars: int = 4000) -> str:
    lines = text.splitlines()
    tail = "\n".join(lines[-max_lines:])
    if len(tail) > max_chars:
        tail = tail[-max_chars:]
    return tail


HEAVY_TEST_MODULES = (
    "tests.test_ffmpeg_insert_integration",
    "tests.test_ffmpeg_convert_integration",
    "tests.test_ffmpeg_join_integration",
    "tests.test_ffmpeg_cut_integration",
    "tests.test_transcriptions_integration",
    "tests.test_ffmpeg_recovery_integration",
    "tests.test_modularizacao_contrato",
)

# Modulos sensiveis a temporizacao em tempo real (reproducao de video/player):
# rodam isolados logo apos o lote paralelo para nao sofrer jitter de CPU.
SERIAL_SENSITIVE_MODULES = frozenset({
    "tests.test_ffmpeg_players_layout",
    "tests.test_live_local_refinement",  # mede a estrela mapeada no desktop Tk
})

HIDDEN_DESKTOP_COMMANDS = frozenset(
    {"tests", "updater-test", "updater-v2-test", "preflight", "ui-smoke", "release"}
)


def _default_test_workers() -> int:
    return min(8, max(2, (os.cpu_count() or 4) // 2))


def _discover_test_modules(root: Path) -> list[str]:
    """Descobre módulos `test_*.py` em tests/ e updater_v2/, ordenados LPT."""
    found: dict[str, int] = {}
    for folder in ("tests", "updater_v2"):
        base = root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.glob("test_*.py")):
            if not path.is_file():
                continue
            module = f"{folder}.{path.stem}"
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            found[module] = size
    priority = {name: index for index, name in enumerate(HEAVY_TEST_MODULES)}
    return sorted(
        found,
        key=lambda mod: (
            0 if mod in priority else 1,
            priority.get(mod, 0),
            -found[mod],
            mod,
        ),
    )


def _run_test_module(root: Path, module: str, *, quiet: bool) -> tuple[str, int, float, str]:
    command = [sys.executable]
    if quiet:
        command.extend(["-W", "ignore"])
    command.extend(["-m", "unittest", module])
    started = time.monotonic()
    completed = subprocess.run(
        command,
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    elapsed = time.monotonic() - started
    combined = ((completed.stdout or "") + (completed.stderr or "")).strip()
    return module, completed.returncode, elapsed, combined


def _run_tests_serial(root: Path, *, quiet: bool, emit_summary: bool) -> int:
    suite = unittest.TestSuite()
    suite.addTests(
        unittest.defaultTestLoader.discover(
            str(root / "tests"), pattern="test_*.py", top_level_dir=str(root)
        )
    )
    suite.addTests(
        unittest.defaultTestLoader.discover(
            str(root / "updater_v2"), pattern="test_*.py", top_level_dir=str(root)
        )
    )
    stream = io.StringIO() if quiet else None
    runner = unittest.TextTestRunner(
        stream=stream,
        verbosity=0 if quiet else 2,
    )
    if quiet:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            result = runner.run(suite)
    else:
        result = runner.run(suite)
    if quiet and not result.wasSuccessful():
        output = _bounded_tail(stream.getvalue() if stream else "")
        print("FAIL: tests")
        if output:
            print(output)
    elif quiet and emit_summary:
        print("PASS: tests")
    return 0 if result.wasSuccessful() else 1


def tests_command(
    *,
    quiet: bool = False,
    emit_summary: bool = False,
    serial: bool = False,
    workers: int | None = None,
) -> int:
    root = repo_root()
    if serial:
        return _run_tests_serial(root, quiet=quiet, emit_summary=emit_summary)
    modules = _discover_test_modules(root)
    if not modules:
        if quiet and emit_summary:
            print("PASS: tests modules=0")
        return 0
    worker_count = max(1, workers if workers is not None else _default_test_workers())
    parallel_modules = [m for m in modules if m not in SERIAL_SENSITIVE_MODULES]
    serial_modules = [m for m in modules if m in SERIAL_SENSITIVE_MODULES]
    started = time.monotonic()
    failures: list[tuple[str, int, float, str]] = []
    if parallel_modules:
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            future_map = {
                pool.submit(_run_test_module, root, module, quiet=quiet): module
                for module in parallel_modules
            }
            for future in concurrent.futures.as_completed(future_map):
                module, rc, elapsed, output = future.result()
                if rc != 0:
                    failures.append((module, rc, elapsed, output))
                    if not quiet:
                        print(f"FAIL: {module} ({elapsed:.2f}s)", flush=True)
                elif not quiet:
                    print(f"PASS: {module} ({elapsed:.2f}s)", flush=True)
    for module in serial_modules:
        module, rc, elapsed, output = _run_test_module(root, module, quiet=quiet)
        if rc != 0:
            failures.append((module, rc, elapsed, output))
            if not quiet:
                print(f"FAIL: {module} ({elapsed:.2f}s)", flush=True)
        elif not quiet:
            print(f"PASS: {module} ({elapsed:.2f}s)", flush=True)
    total_elapsed = time.monotonic() - started
    if failures:
        failures.sort(key=lambda item: item[0])
        log_path = root / "build" / "tests-failures.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        sections = [
            f"=== FAIL {module} (rc={rc}, {elapsed:.2f}s) ===\n{output}"
            for module, rc, elapsed, output in failures
        ]
        full_text = "\n\n".join(sections) + "\n"
        log_path.write_text(full_text, encoding="utf-8")
        failed_names = ", ".join(module for module, _, _, _ in failures[:10])
        if len(failures) > 10:
            failed_names += f" (+{len(failures) - 10})"
        print(
            f"FAIL: tests ({len(failures)}/{len(modules)} módulos falharam: "
            f"{failed_names}; log: {log_path})"
        )
        tail = _bounded_tail(full_text)
        if tail:
            print(_console_safe(tail))
        return 1
    if quiet:
        if emit_summary:
            print(f"PASS: tests modules={len(modules)} elapsed={total_elapsed:.1f}s")
    else:
        print(f"PASS: tests ({len(modules)} módulos em {total_elapsed:.1f}s, {worker_count} workers)")
    return 0


def updater_test_command(args: argparse.Namespace) -> int:
    root = repo_root()
    run = load_updater_harness(root)
    package_zip = (
        args.package_zip.resolve()
        if args.package_zip
        else latest_generated_full_package(root).resolve()
    )
    updater = (args.updater or root / "updater_v2/bin/SigUpdater.exe").resolve()
    try:
        messages = list(run(updater, package_zip, args.timeout))
    except AssertionError as exc:
        raise ValidationError(str(exc)) from None
    if not getattr(args, "quiet", False):
        for message in messages:
            print(f"PASS: {message}")
    elif getattr(args, "emit_summary", False):
        print(f"PASS: updater-test scenarios={len(messages)}")
    return 0


def updater_v2_test_command(args: argparse.Namespace) -> int:
    root = repo_root()
    updater = (args.updater or root / "updater_v2/bin/SigUpdater.exe").resolve()
    metadata_path = root / "updater_v2/artifact.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    if sha256_file(updater) != str(metadata.get("sha256") or "").lower():
        raise ValidationError("SigUpdaterV2.exe não corresponde ao artifact.json")
    if sha256_file(root / "updater_v2/updater.py") != str(metadata.get("source_sha256") or "").lower():
        raise ValidationError("updater_v2/updater.py não corresponde ao artifact.json")
    run = load_updater_harness(root)
    package_zip = (
        args.package_zip.resolve()
        if args.package_zip
        else latest_generated_full_package(root).resolve()
    )
    try:
        messages = list(run(updater, package_zip, args.timeout))
    except AssertionError as exc:
        raise ValidationError(str(exc)) from None
    if not getattr(args, "quiet", False):
        for message in messages:
            print(f"PASS: {message}")
    elif getattr(args, "emit_summary", False):
        print(f"PASS: updater-v2-test scenarios={len(messages)}")
    return 0


def ui_smoke_command(args: argparse.Namespace) -> int:
    root = repo_root()
    run = load_ui_smoke(root)
    return run(quiet=bool(getattr(args, "quiet", False)))


def syntax_command(root: Path, *, quiet: bool = False) -> int:
    """Run the fast standard-library syntax gate before expensive checks."""
    paths = [root / "scripts", root / "src", root / "updater_v2", root / "tests"]
    command = [sys.executable, "-m", "compileall"]
    if quiet:
        command.append("-q")
    command.extend(str(path) for path in paths)
    completed = subprocess.run(
        command,
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if completed.returncode != 0:
        print("FAIL: syntax")
        output = _bounded_tail((completed.stdout or "") + (completed.stderr or ""))
        if output:
            print(output)
        return completed.returncode
    if not quiet:
        print("PASS: syntax")
    return 0


def prompt_context_command(root: Path, *, quiet: bool = False) -> int:
    """Validate the always-loaded agent context before the other release gates."""
    command = [sys.executable, str(root / "scripts" / "check_prompt_context.py")]
    if quiet:
        command.append("--quiet")
    completed = subprocess.run(
        command,
        cwd=root,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode != 0 or not quiet:
        if output:
            print(output, end="")
    return completed.returncode


def _current_validation_args(root: Path, *, quiet: bool) -> argparse.Namespace:
    return argparse.Namespace(
        package_root=None,
        manifest=None,
        updater_metadata=None,
        warn_path=root / "build" / "sig" / "warn-sig.txt",
        zip_path=None,
        require_build_info=False,
        runtime_root=None,
        runtime_manifest=None,
        quiet=quiet,
    )


def run_preflight(
    root: Path,
    *,
    quiet: bool = False,
    skip_updater_harness: bool = False,
    serial: bool = False,
    workers: int | None = None,
) -> None:
    """Run every operator-facing gate before a clean release build."""
    if syntax_command(root, quiet=quiet) != 0:
        raise ValidationError("preflight: o gate de sintaxe falhou")
    if prompt_context_command(root, quiet=quiet) != 0:
        raise ValidationError("preflight: o contrato de contexto do agente falhou")
    if tests_command(quiet=quiet, serial=serial, workers=workers) != 0:
        raise ValidationError("preflight: a suíte de testes falhou")
    if validate_command(_current_validation_args(root, quiet=quiet)) != 0:
        raise ValidationError("preflight: a validação do estado atual falhou")
    if not skip_updater_harness:
        updater_args = argparse.Namespace(
            package_zip=None,
            updater=None,
            timeout=180,
            quiet=quiet,
        )
        if updater_v2_test_command(updater_args) != 0:
            raise ValidationError("preflight: o harness do updater v2 falhou")
    ui_args = argparse.Namespace(quiet=quiet)
    if ui_smoke_command(ui_args) != 0:
        raise ValidationError("preflight: o smoke test da interface falhou")


def preflight_command(args: argparse.Namespace) -> int:
    root = repo_root()
    run_preflight(
        root,
        quiet=bool(getattr(args, "quiet", False)),
        skip_updater_harness=bool(getattr(args, "skip_updater_harness", False)),
        serial=bool(getattr(args, "serial", False)),
        workers=getattr(args, "workers", None),
    )
    if not getattr(args, "quiet", False):
        print("PASS: preflight completo")
    else:
        print("PASS: preflight")
    return 0


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Gates executáveis do SIG Windows")
    sub = result.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", help="validar o estado atual ou um pacote")
    validate.add_argument("--package-root", type=Path)
    validate.add_argument("--manifest", type=Path)
    validate.add_argument("--updater-metadata", type=Path)
    validate.add_argument("--warn-path", type=Path)
    validate.add_argument("--zip-path", type=Path)
    validate.add_argument("--require-build-info", action="store_true")
    validate.add_argument("--runtime-root", type=Path)
    validate.add_argument("--runtime-manifest", type=Path)
    validate.add_argument("--quiet", action="store_true")

    tests = sub.add_parser("tests", help="executar as regressões unitárias")
    tests.add_argument("--quiet", action="store_true")
    tests.add_argument("--serial", action="store_true", help="executar em processo único (diagnóstico)")
    tests.add_argument("--workers", type=int, help="número de workers paralelos por módulo")
    tests.add_argument("--visible", action="store_true", help="executar na área de trabalho visível")

    updater = sub.add_parser("updater-test", help="executar o updater real em diretório temporário")
    updater.add_argument("--package-zip", type=Path)
    updater.add_argument("--updater", type=Path)
    updater.add_argument("--timeout", type=int, default=120)
    updater.add_argument("--quiet", action="store_true")
    updater.add_argument("--visible", action="store_true", help="executar na área de trabalho visível")

    updater_v2 = sub.add_parser("updater-v2-test", help="testar o novo updater em cenários de falha")
    updater_v2.add_argument("--package-zip", type=Path)
    updater_v2.add_argument("--updater", type=Path)
    updater_v2.add_argument("--timeout", type=int, default=180)
    updater_v2.add_argument("--quiet", action="store_true")
    updater_v2.add_argument("--visible", action="store_true", help="executar na área de trabalho visível")

    preflight = sub.add_parser("preflight", help="executar todos os gates antes do build")
    preflight.add_argument("--quiet", action="store_true")
    preflight.add_argument("--skip-updater-harness", action="store_true", help="pular harness do updater (útil quando release/generated está vazio)")
    preflight.add_argument("--serial", action="store_true", help="executar a suíte em processo único")
    preflight.add_argument("--workers", type=int, help="número de workers paralelos na suíte")
    preflight.add_argument("--visible", action="store_true", help="executar na área de trabalho visível")

    ui_smoke = sub.add_parser("ui-smoke", help="verificar a construção da interface Tk")
    ui_smoke.add_argument("--quiet", action="store_true")
    ui_smoke.add_argument("--visible", action="store_true", help="executar na área de trabalho visível")

    syntax = sub.add_parser("syntax", help="verificar sintaxe Python sem dependências extras")
    syntax.add_argument("--quiet", action="store_true")

    release = sub.add_parser("release", help="clean build, gates, ZIP e manifesto")
    release.add_argument("--version", help="deve ser igual a APP_VERSION")
    release.add_argument(
        "--incremental",
        action="store_true",
        help=(
            "gera o package para publicação no R2 sem ZIP incremental; o full "
            "fica como *_full.zip para o GitHub"
        ),
    )
    release.add_argument(
        "--allow-same",
        action="store_true",
        help="permite smoke test local da versão atual; nunca publicar com essa opção",
    )
    release.add_argument("--runtime-root", type=Path)
    release.add_argument("--output-root", type=Path)
    release.add_argument("--updater-timeout", type=int, default=180)
    release.add_argument("--quiet", action="store_true")
    release.add_argument("--serial", action="store_true", help="executar a suíte em processo único")
    release.add_argument("--workers", type=int, help="número de workers paralelos na suíte")
    release.add_argument("--visible", action="store_true", help="executar na área de trabalho visível")
    return result


def main() -> int:
    args = parser().parse_args()
    if args.command in HIDDEN_DESKTOP_COMMANDS:
        reexec_rc = maybe_reexec_in_hidden_desktop(visible=bool(getattr(args, "visible", False)))
        if reexec_rc is not None:
            return reexec_rc
    try:
        if args.command == "validate":
            result = validate_command(args)
            if result == 0 and args.quiet:
                print("PASS: validate")
            return result
        if args.command == "tests":
            return tests_command(
                quiet=args.quiet,
                emit_summary=True,
                serial=args.serial,
                workers=args.workers,
            )
        if args.command == "updater-test":
            args.emit_summary = True
            return updater_test_command(args)
        if args.command == "updater-v2-test":
            args.emit_summary = True
            return updater_v2_test_command(args)
        if args.command == "preflight":
            return preflight_command(args)
        if args.command == "ui-smoke":
            result = ui_smoke_command(args)
            if result == 0 and args.quiet:
                print("PASS: ui-smoke")
            return result
        if args.command == "syntax":
            result = syntax_command(repo_root(), quiet=args.quiet)
            if result == 0 and args.quiet:
                print("PASS: syntax")
            return result
        if args.command == "release":
            return build_release(args)
        raise AssertionError(args.command)
    except (ValidationError, FileNotFoundError, json.JSONDecodeError, AssertionError) as exc:
        print(f"FAIL: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
