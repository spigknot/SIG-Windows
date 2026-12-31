#!/usr/bin/env python3
"""Mede log, Configurações e atraso da UI usando o código compilado do sig.exe.

Uso (Python 3.11 de 64 bits, o mesmo dos builds):

    python scripts/measure_ui_frozen.py
    python scripts/measure_ui_frozen.py --exe dist/sig.exe
    python scripts/measure_ui_frozen.py --log-samples 5 --config-samples 20

Roda sempre no desktop oculto SigGates. Não abre o aplicativo como processo
separado: carrega os módulos do PYZ e o código principal do CArchive no Python
lidos do pacote em uso, com suas extensões nativas em `_internal/`. O
executável é conferido antes/depois e não é gravado. Recursos são
lidos do pacote; dados modificáveis vão para uma pasta temporária própria,
removida ao final. Rede e diálogos modais são bloqueados. Não mede a partida do
exe, suas threads de atualização, tarefas reais nem o hardware de áudio. O
tempo inclui as chamadas Python/Tk e a pintura no desktop oculto, mas não o
bootloader do exe. Saída: JSON em stdout; erro fatal em stderr, com exit 1.

Definições: cada amostra de log parte de um Text vazio e envia 2000 mensagens
`activity` (não substituíveis); o tempo pára quando as 2000 estão exibidas na
Text. Chamar `_poll_ui_queue` repetidamente atende tanto a fila antiga quanto
o orçamento + `_ui_pending` da versão nova, sem contar atraso de timer ocioso.
Configurações é `open_settings()` + `root.update()` até a janela existir.
Ociosidade e carga usam um ticker de 10 ms; p50/p95/p99 usam interpolação
linear das observações (os arrays brutos e n também são emitidos). A carga
sintética replica a anterior (3 estados + linha viva a cada 100 ms, com uma
mensagem `activity` a cada três ciclos; 100 linhas na árvore e o log de 2000
linhas permanece populado). Mantenha outras medições e builds fora do período:
mesmo um processo concorrente muda bastante os p95. Os padrões fazem 3
amostras de log, 15 de Configurações, 4 s ocioso e 8 s sob carga.

`--trace-file` é só diagnóstico: registra marcos e pilhas Python, mantendo o
JSON fora desse arquivo. O medidor não escreve resultados no repositório.
"""
from __future__ import annotations

import argparse
import faulthandler
import gc
import hashlib
import importlib
import importlib.abc
import importlib.machinery
import json
import marshal
import math
import os
import re
import shutil
import statistics
import sys
import tempfile
import threading
import time
import traceback
import types
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))
from hidden_desktop import current_desktop_name, reexec_in_hidden_desktop  # noqa: E402


class OfflineError(OSError):
    """Qualquer tentativa de saída de rede durante a medição."""


class _Loader(importlib.abc.Loader):
    def __init__(self, records, archive, internal):
        self.records, self.archive, self.internal = records, archive, internal

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        name = module.__name__
        code = self.archive.extract(name)
        if code is None:
            raise ImportError(f"sem código para {name} no PYZ")
        self.records[name] = hashlib.sha256(marshal.dumps(code)).hexdigest()
        module.__file__ = self.get_filename(name)
        exec(code, module.__dict__)

    def get_filename(self, fullname):
        return str(self.internal / (fullname.replace(".", "/") + ".pyc"))

    def is_package(self, fullname):
        return self.archive.toc[fullname][0] == 1


class _Finder(importlib.abc.MetaPathFinder):
    def __init__(self, records, archive, internal):
        self.records, self.archive, self.internal = records, archive, internal

    def find_spec(self, fullname, path=None, target=None):
        entry = self.archive.toc.get(fullname)
        if entry is None:
            return None
        is_package = entry[0] == 1
        spec = importlib.machinery.ModuleSpec(
            fullname, _Loader(self.records, self.archive, self.internal),
            origin=str(self.internal / (fullname.replace(".", "/") + ".pyc")),
            is_package=is_package,
        )
        spec.has_location = True
        if is_package:
            spec.submodule_search_locations = [
                str(self.internal / fullname.replace(".", "/"))
            ]
        return spec


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _version_in(code) -> str:
    versions = set()

    def visit(current):
        for value in current.co_consts:
            if isinstance(value, str) and re.fullmatch(r"\d{8}_\d{3}", value):
                versions.add(value)
            elif hasattr(value, "co_consts"):
                visit(value)

    visit(code)
    if len(versions) != 1:
        raise RuntimeError("não foi possível identificar uma única versão no código compilado")
    return next(iter(versions))


def _percentile(values: list[float], percentile: int) -> float:
    """Percentil por interpolação linear entre as duas observações vizinhas."""
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile / 100
    lower = math.floor(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * fraction, 3)


def _delay_stats(samples: list[float]) -> dict:
    if not samples:
        raise RuntimeError("nenhuma amostra de atraso da UI")
    return {
        "n": len(samples),
        "p50": round(statistics.median(samples), 3),
        "p95": _percentile(samples, 95),
        "p99": _percentile(samples, 99),
        "max": round(max(samples), 3),
    }


def _block_network():
    import http.client
    import socket
    import urllib.request

    def refuse(*_args, **_kwargs):
        raise OfflineError("rede indisponível durante a medição")

    for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex", "create_connection"):
        setattr(socket, name, refuse)
    for cls in (importlib.import_module("http.client").HTTPConnection,
                importlib.import_module("http.client").HTTPSConnection):
        cls.connect = refuse
    urllib.request.urlopen = refuse

    def offline_audit(event, _args):
        if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                     "socket.gethostbyaddr"}:
            raise OfflineError("rede indisponível durante a medição")

    sys.addaudithook(offline_audit)


@contextmanager
def _no_modal():
    from tkinter import commondialog

    original = commondialog.Dialog.show

    def reject(_dialog, *_args, **_kwargs):
        raise RuntimeError("diálogo modal inesperado durante a medição")

    commondialog.Dialog.show = reject
    try:
        yield
    finally:
        commondialog.Dialog.show = original


def _line_count_box(box) -> int:
    # Texto vazio: "1.0"; N linhas terminadas em \n: "N+1.0".
    return max(0, int(str(box.index("end-1c")).split(".")[0]) - 1)


def _clear_log(app) -> None:
    box = app.activity_log
    box.configure(state="normal")
    box.delete("1.0", "end")
    box.configure(state="disabled")
    app._activity_log_tail_following = True


def _drain_log(app, root, expected: int, timeout: float) -> dict:
    """Drena até N linhas exibidas. Atende ui_queue e _ui_pending (R2)."""
    box = app.activity_log
    queue_ms = 0.0
    for i in range(expected):
        t = time.perf_counter()
        app._queue("activity", f"arquivo {i:04d} linha de teste do log")
        queue_ms += time.perf_counter() - t
    started = time.perf_counter()
    calls = 0
    shown = _line_count_box(box)
    while shown < expected:
        if time.perf_counter() - started > timeout:
            raise RuntimeError(f"o log não exibiu {expected} linhas em {timeout} s (exibidas: {shown})")
        app._poll_ui_queue()
        calls += 1
        root.update()
        shown = _line_count_box(box)
        if shown > expected:
            raise RuntimeError(f"o log exibiu {shown} linhas; esperadas {expected}")
    elapsed = (time.perf_counter() - started) * 1000
    lines = box.get("1.0", "end-1c").splitlines()
    if (len(lines) != expected or len(lines[0]) < 11 or len(lines[-1]) < 11
            or lines[0][10:] != "arquivo 0000 linha de teste do log"
            or lines[-1][10:] != f"arquivo {expected - 1:04d} linha de teste do log"):
        raise RuntimeError("o texto exibido não corresponde aos eventos enviados")
    if not app.ui_queue.empty() or getattr(app, "_ui_pending", None):
        raise RuntimeError("a fila ainda contém mensagens após exibir todas as linhas")
    return {"ms": round(elapsed, 3), "queue_ms": round(queue_ms * 1000, 3),
            "poll_calls": calls, "visible_lines": len(lines)}


def _spin(root, seconds: float) -> None:
    token = root.after(max(1, round(seconds * 1000)), root.quit)
    root.mainloop()
    try:
        root.after_cancel(token)
    except Exception:
        pass


def _ui_latency(root, seconds: float) -> dict:
    samples: list[float] = []
    expected = [time.perf_counter() + 0.010]

    def tick():
        now = time.perf_counter()
        samples.append(max(0.0, now - expected[0]) * 1000)
        expected[0] = now + 0.010
        token = root.after(10, tick)
        tick.token = token

    tick.token = root.after(10, tick)
    stop = root.after(max(1, round(seconds * 1000)), root.quit)
    try:
        root.mainloop()
    finally:
        for token in (tick.token, stop):
            try:
                root.after_cancel(token)
            except Exception:
                pass
    return _delay_stats(samples)


def _trace(path: str | None, message: str) -> None:
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {message}\n")


def _measure(exe: Path, args) -> dict:
    trace_file = getattr(args, "trace_file", None)
    trace_handle = open(trace_file, "a", encoding="utf-8") if trace_file else None
    if trace_handle:
        faulthandler.dump_traceback_later(15, repeat=True, file=trace_handle)
    try:
        return _measure_inner(exe, args, trace_file)
    finally:
        faulthandler.cancel_dump_traceback_later()
        if trace_handle:
            trace_handle.close()


def _measure_inner(exe: Path, args, trace_file: str | None) -> dict:
    def mark(message):
        _trace(trace_file, message)

    mark("inicio")
    if os.name != "nt" or sys.version_info[:2] != (3, 11) or sys.maxsize < 2 ** 32:
        raise RuntimeError("use Windows com Python 3.11 de 64 bits, o interpretador do build")
    if (current_desktop_name() or "").casefold() != "siggates":
        raise RuntimeError("recusado: a medição só pode rodar no desktop oculto SigGates")
    exe = exe.resolve()
    package, internal = exe.parent, exe.parent / "_internal"
    for required in (exe, internal / "_tkinter.pyd", internal / "_tcl_data", internal / "_tk_data",
                     package / "modelos", package / "prompts"):
        if not required.exists():
            raise RuntimeError(f"pacote incompleto para o medidor: {required.name}")
    sha_before = _sha256(exe)

    # Ferramentas de leitura do arquivo precisam estar carregadas antes de retirar
    # as dependências Python da máquina; o código do aplicativo vem só do exe.
    from PyInstaller.archive.readers import CArchiveReader

    with tempfile.TemporaryDirectory(prefix="sig-ui-frozen-") as folder:
        work = Path(folder)
        app_root = work / "app"
        for name in ("modelos", "prompts"):
            shutil.copytree(package / name, app_root / name)
        for name in ("appdata", "localappdata", "temp", "home"):
            (work / name).mkdir(parents=True, exist_ok=True)
        os.environ.update({
            "APPDATA": str(work / "appdata"),
            "LOCALAPPDATA": str(work / "localappdata"),
            "TEMP": str(work / "temp"), "TMP": str(work / "temp"),
            "USERPROFILE": str(work / "home"), "HOME": str(work / "home"),
            "TCL_LIBRARY": str(internal / "_tcl_data"),
            "TK_LIBRARY": str(internal / "_tk_data"),
            "PYTHONNOUSERSITE": "1",
        })
        tempfile.tempdir = str(work / "temp")
        _block_network()

        root_dir = ROOT.resolve()
        clean_path = []
        for entry in sys.path:
            path = Path(entry or os.getcwd()).resolve()
            if path == root_dir or root_dir in path.parents or "site-packages" in str(path).casefold():
                continue
            clean_path.append(str(path))
        sys.path[:] = [str(internal), *clean_path]
        sys.meta_path[:] = [finder for finder in sys.meta_path
                            if not type(finder).__module__.startswith("_distutils_hack")]
        dll_handle = os.add_dll_directory(str(internal))
        sys.dont_write_bytecode = True
        sys._MEIPASS = str(internal)  # type: ignore[attr-defined]
        sys.frozen = True  # type: ignore[attr-defined]
        sys.executable = str(exe)
        sys.argv[:] = [str(exe)]

        archive_reader = CArchiveReader(str(exe))
        main_code = marshal.loads(archive_reader.extract("sig_app"))
        main_sha = hashlib.sha256(marshal.dumps(main_code)).hexdigest()
        embedded_version = _version_in(main_code)
        archive = archive_reader.open_embedded_archive("PYZ.pyz")
        records: dict[str, str] = {"sig_app": main_sha}
        finder = _Finder(records, archive, internal)
        sys.meta_path.insert(0, finder)
        importlib.invalidate_caches()
        preloaded = set(sys.modules)
        mark("antes app_env")
        app_env = importlib.import_module("app_env")
        app_env.app_base_dir = lambda: app_root
        app_env.project_root = lambda: app_root

        import tkinter as tk

        sig_app = types.ModuleType("sig_app")
        sig_app.__file__ = str(internal / "sig_app.pyc")
        sig_app.__package__ = ""
        sig_app.__spec__ = importlib.machinery.ModuleSpec(
            "sig_app", loader=None, origin=sig_app.__file__,
        )
        sig_app.__spec__.has_location = True
        sys.modules["sig_app"] = sig_app
        mark("antes exec sig_app")
        exec(main_code, sig_app.__dict__)
        mark("depois exec sig_app")

        foreign = []
        for name, module in list(sys.modules.items()):
            if name in preloaded or not name.split(".")[0] in {
                "sig_app", "app_env", "documents", "prompt_store", "providers", "settings_store",
                "transcriptions_panel", "ffmpeg_tools_panel", "domain_models", "stt_clients",
                "http_clients", "ui_widgets", "reporting", "local_asr_engine", "local_asr_store",
            }:
                continue
            path = getattr(module, "__file__", "") or ""
            if path and not Path(path).resolve().is_relative_to(internal):
                foreign.append(name)
        if foreign:
            raise RuntimeError("módulos do aplicativo fora do pacote: " + ", ".join(foreign[:6]))
        if "sig_app" not in records or records["sig_app"] != main_sha:
            raise RuntimeError("o módulo principal não foi carregado do CArchive")

        # Controles operacionais: sem autoatualização, hardware de áudio ou tarefas
        # antigas do FFmpeg. O código medido (classe, fila, log, Configurações) não muda.
        sig_app.SigApp._start_update_check = lambda self: None
        sig_app.SigApp._refresh_microphone_availability = lambda self: None
        sig_app.FfmpegToolsPanel._load_available_accelerations = lambda self: None
        sig_app.FfmpegToolsPanel._offer_ffmpeg_recovery = lambda self: None

        callback_errors: list[str] = []
        root = None
        app = None
        try:
            with _no_modal():
                root = tk.Tk()
                mark("tk criado")
                root.withdraw()
                root.report_callback_exception = lambda exc, value, tb: callback_errors.append(
                    f"{type(exc).__name__}: {value}"
                )
                app = sig_app.SigApp(root)
                mark("app construido")
                root.report_callback_exception = lambda exc, value, tb: callback_errors.append(
                    f"{type(exc).__name__}: {value}"
                )
                root.deiconify()
                root.update()
                mark("primeira atualizacao")
                _spin(root, args.warmup_seconds)
                mark("fim aquecimento")
                if callback_errors:
                    raise RuntimeError("exceção em callback de inicialização: " + callback_errors[0])
                screen = {"width": root.winfo_screenwidth(), "height": root.winfo_screenheight(),
                          "dpi": round(root.winfo_fpixels("1i"))}
                app.select_main_tab("files")
                root.update()

                log_records = []
                for _ in range(args.log_samples):
                    _clear_log(app)
                    root.update()
                    mark("antes drenar log")
                    log_records.append(_drain_log(app, root, 2000, args.op_timeout))
                    mark("depois drenar log " + str(log_records[-1]["ms"]))
                log_times = [row["ms"] for row in log_records]
                if any(callback_errors):
                    raise RuntimeError("exceção durante o log: " + callback_errors[0])

                config_times = []
                for _ in range(args.config_samples):
                    mark("antes abrir configuracoes")
                    before = set(root.winfo_children())
                    started = time.perf_counter()
                    app.open_settings()
                    root.update()
                    mark("depois abrir configuracoes")
                    config_times.append((time.perf_counter() - started) * 1000)
                    new_windows = [child for child in root.winfo_children()
                                   if isinstance(child, tk.Toplevel) and child not in before]
                    if len(new_windows) != 1 or str(new_windows[0].title()) != "Configurações":
                        raise RuntimeError("open_settings não abriu exatamente uma janela Configurações")
                    for child in new_windows:
                        child.destroy()
                    root.update()
                if callback_errors:
                    raise RuntimeError("exceção durante Configurações: " + callback_errors[0])
                config_times = [round(value, 3) for value in config_times]

                idle = _ui_latency(root, args.idle_seconds)
                mark("fim ociosidade")
                if callback_errors:
                    raise RuntimeError("exceção em ociosidade: " + callback_errors[0])
                from domain_models import AudioJob  # evita paths reais; não cria arquivos

                paths = [Path(f"arquivo_{i:03d}.ogg") for i in range(100)]
                for path in paths:
                    app.tree_items[path] = app.tree.insert("", "end", values=(path.name, "100 KB", "Aguardando"))
                root.update()
                stop = threading.Event()
                counter = {"cycles": 0}

                def produce():
                    i = 0
                    while not stop.wait(0.1):
                        path = paths[i % 100]
                        app._queue("job", path, "Convertendo")
                        app._queue("tree_size", path, f"{i} KB")
                        app._queue("progress", i % 100)
                        app._queue("activity_line", "conv", f"Convertendo arquivos: {i % 100}/100")
                        if i % 3 == 0:
                            app._queue("activity", f"arquivo {i:04d} convertido em 1,2 s")
                        i += 1
                        counter["cycles"] = i

                producer = threading.Thread(target=produce, daemon=True)
                producer.start()
                try:
                    mark("antes latencia sob carga")
                    loaded = _ui_latency(root, args.load_seconds)
                    mark("depois latencia sob carga")
                finally:
                    stop.set()
                    producer.join(timeout=5)
                if producer.is_alive():
                    raise RuntimeError("produtor sintético não encerrou")
                root.update()
                if callback_errors:
                    raise RuntimeError("exceção em callbacks durante a carga: " + callback_errors[0])
            mark("encerrando")
            if _sha256(exe) != sha_before:
                raise RuntimeError("o executável mudou durante a medição")
            package_exts = {name.split(".")[0] for name, path in sys.modules.items()
                            if (getattr(path, "__file__", "") or "").lower().endswith(".pyd")
                            and Path(path.__file__).resolve().is_relative_to(internal)}
            return {
                "medicao": "ui_frozen",
                "versao_no_exe": embedded_version,
                "exe_sha256": sha_before,
                "codigo_principal_sha256": main_sha,
                "modulos_compilados_carregados": len(records),
                "origem_codigo_aplicacao": "PYZ/CArchive de sig.exe",
                "python": platform_version(),
                "cpus_logicos": os.cpu_count(),
                "desktop": current_desktop_name(),
                "tela": screen,
                "bibliotecas_nativas_do_pacote": sorted(package_exts),
                "controles": ["sem atualização automática", "sem consulta de áudio", "sem sondagem FFmpeg",
                              "rede bloqueada", "diálogos modais reprovam", "APPDATA/TEMP isolados"],
                "modo_log": "uma fila cheia; drenagem até 2000 linhas exibidas, sem espera de timer",
                "log": {"eventos": 2000, "amostras": log_records,
                        "mediana_ms": round(statistics.median(log_times), 3),
                        "p95_ms": _percentile(log_times, 95)},
                "configuracoes": {"amostras_ms": config_times,
                                  "mediana_ms": round(statistics.median(config_times), 3),
                                  "p95_ms": _percentile(config_times, 95),
                                  "p95_metodo": "interpolacao_linear"},
                "atraso_ui_ms": {"ocioso": idle, "carga": loaded,
                                 "carga_s": args.load_seconds, "ciclos_sinteticos": counter["cycles"]},
                "erros_callback": callback_errors,
            }
        finally:
            if app is not None:
                try:
                    tools = getattr(app, "ffmpeg_tools", None)
                    if tools is not None:
                        tools.shutdown()
                except Exception:
                    pass
            if root is not None:
                try:
                    for child in list(root.winfo_children()):
                        try:
                            child.destroy()
                        except Exception:
                            pass
                    root.destroy()
                except Exception:
                    pass
            gc.collect()
            dll_handle.close()


def platform_version() -> str:
    return ".".join(str(part) for part in sys.version_info[:3])


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter,
                                     allow_abbrev=False)
    parser.add_argument("--exe", type=Path, default=ROOT / "dist" / "sig.exe")
    parser.add_argument("--log-samples", type=int, default=3)
    parser.add_argument("--config-samples", type=int, default=15)
    parser.add_argument("--warmup-seconds", type=float, default=1.5)
    parser.add_argument("--idle-seconds", type=float, default=4.0)
    parser.add_argument("--load-seconds", type=float, default=8.0)
    parser.add_argument("--op-timeout", type=float, default=30.0)
    parser.add_argument("--trace-file", help="diagnóstico opcional: registrar etapas e pilhas Python")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if any(value <= 0 for value in (args.warmup_seconds, args.idle_seconds, args.load_seconds,
                                    args.op_timeout, args.log_samples, args.config_samples)):
        raise SystemExit("todos os prazos e quantidades devem ser positivos")
    if os.name == "nt":
        completed = reexec_in_hidden_desktop(
            list(sys.argv if argv is None else [sys.argv[0], *argv]), visible=False, capture_output=False,
        )
        if completed is not None:
            return completed.returncode
    try:
        result = _measure(args.exe, args)
    except Exception as exc:
        print(f"FAIL: medicao UI congelada: {type(exc).__name__}: {exc}", file=sys.stderr)
        traceback.print_exc()
        return 1
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
