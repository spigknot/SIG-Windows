from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import verify_real_update as verify  # noqa: E402
from sync_common import R2_PUBLIC_HOST, SYNC_MANIFEST_MAX_BYTES  # noqa: E402


OLD = "20261214_001"
NEW = "20261231_001"
SUCCESS = "Atualização aplicada e validada."


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _Response:
    def __init__(self, body: bytes):
        self.body = body
        self.read_sizes: list[int] = []

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return self.body[:size]


class Scenario:
    """Instalação e R2 sintéticos; nenhum caminho real do usuário é usado."""

    def __init__(self, root: Path, *, download="ok", updater="ok", candidate=True,
                 keep=False, validator_error=None):
        self.root, self.download_mode, self.updater_mode = root, download, updater
        self.candidate, self.keep, self.validator_error = candidate, keep, validator_error
        self.install = root / "origem"
        self.install.mkdir(parents=True)
        self.write(self.install / "sig.exe", "APP=" + OLD)
        self.write(self.install / "SigUpdater.exe", "APP=" + OLD)
        self.write(self.install / "build-info.json", json.dumps({"version": OLD}))
        # Log antigo no alvo não pode provar a atualização desta rodada.
        self.write(self.install / "updater.log", SUCCESS + "\n")
        self.write(self.install / "prompts" / "velho.txt", "velho")
        self.new = {
            "sig.exe": ("APP=" + NEW).encode(),
            "SigUpdater.exe": ("APP=" + NEW).encode(),
            "build-info.json": json.dumps({"version": NEW}).encode(),
            "prompts/novo.txt": b"novo",
        }
        self.files = {
            rel: {"sha256": _sha(data), "size": len(data), "drive_id": "",
                  "github_url": f"https://{R2_PUBLIC_HOST}/objects/{_sha(data)}"}
            for rel, data in self.new.items()
        }
        self.state = {"version": NEW, "files": self.files}
        self.by_url = {entry["github_url"]: (rel, self.new[rel]) for rel, entry in self.files.items()}
        self.work_base = root / "base-de-trabalho"
        self.work_base.mkdir()
        self.sentinel = self.work_base / "preservar.txt"
        self.sentinel.write_text("não apagar", encoding="utf-8")
        self.settings = root / "settings-real.json"
        self.real_data = root / "dados-reais-do-sig"
        self.real_data.mkdir()
        self.settings = self.real_data / "settings.json"
        self.settings.write_bytes(b'"settings":"do usuario"\n')
        self.receipt = root / "recibo.json"
        self.digest = _sha(b'{"manifesto":"candidato"}')
        self.candidate_body = b'{"manifesto":"candidato"}'
        self.prod_body = b'{"manifesto":"producao"}'
        self.urls: list[str] = []
        self.downloaded: list[str] = []
        self.validator_calls: list[tuple[bytes, str]] = []
        self.commands: list[tuple[list[str], dict | None]] = []
        self.stopped: list[Path] = []
        self.after_apply = None
        self.manifest_override = None
        self.cleanup_fails = False

    @staticmethod
    def write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))

    def _version(self, executable: Path) -> str:
        text = Path(executable).read_text(encoding="utf-8")
        if not text.startswith("APP="):
            raise ValueError("executável sintético inválido")
        return text[4:]

    def _urlopen(self, request, timeout=30):
        url = request.full_url
        self.urls.append(url)
        if self.candidate:
            if url != f"https://{R2_PUBLIC_HOST}/staging/{self.digest}.json":
                raise AssertionError("URL inesperada: " + url)
            body = self.manifest_override if self.manifest_override is not None else self.candidate_body
        else:
            if url != f"https://{R2_PUBLIC_HOST}/sync_manifest.json":
                raise AssertionError("URL inesperada: " + url)
            body = self.manifest_override if self.manifest_override is not None else self.prod_body
        return _Response(body)

    def _download(self, url: str, destination: Path, progress_callback=None) -> str:
        self.downloaded.append(url)
        if url not in self.by_url:
            raise AssertionError("URL de objeto inesperada: " + url)
        data = self.by_url[url][1]
        mode = self.download_mode
        if mode == "interrupted":
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data[: max(1, len(data) // 2)])
            raise ConnectionError("conexão interrompida")
        if mode == "missing":
            return _sha(b"")
        if mode == "corrupt":
            data = b"X" + data[1:]
        elif mode == "truncated":
            data = data[: max(1, len(data) // 2)]
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        actual = _sha(data)
        return actual if mode != "bad_return" else _sha(b"outro retorno")

    def _validate_candidate(self, body: bytes, digest: str):
        self.validator_calls.append((body, digest))
        if self.validator_error is not None:
            raise self.validator_error
        if len(body) > SYNC_MANIFEST_MAX_BYTES or _sha(body) != digest:
            raise ValueError("tamanho ou SHA-256 do manifesto de ensaio divergente")
        return self.state

    def _validate_production(self, manifest):
        self.validator_calls.append((manifest, ""))
        if self.validator_error is not None:
            raise self.validator_error
        return self.state

    def _run(self, command, timeout=None, env=None, **_kwargs):
        self.commands.append((list(command), None if env is None else dict(env)))
        def option(name: str) -> str:
            return command[command.index(name) + 1]
        target, staged = Path(option("--target")), Path(option("--sync-staged"))
        version, log_file = option("--sync-version"), Path(option("--log"))
        if self.updater_mode != "skip_copy":
            for source in staged.rglob("*"):
                if source.is_file():
                    destination = target / source.relative_to(staged)
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, destination)
        removals = Path(option("--sync-removals"))
        for rel in removals.read_text(encoding="utf-8").splitlines():
            if rel:
                (target / rel).unlink(missing_ok=True)
        if self.updater_mode == "bad_build_info":
            self.write(target / "build-info.json", json.dumps({"version": OLD}))
        elif self.updater_mode == "extra_managed":
            self.write(target / "prompts" / "sobra.txt", "não removida")
        elif self.updater_mode == "missing_after":
            (target / "prompts" / "novo.txt").unlink()
        if self.updater_mode != "no_log":
            log_file.write_text(SUCCESS + "\n", encoding="utf-8")
        if self.after_apply is not None:
            self.after_apply(target)
        return subprocess.CompletedProcess(command, 1 if self.updater_mode == "returncode" else 0)

    def _stop(self, target: Path) -> None:
        self.stopped.append(target)
        if self.cleanup_fails:
            raise OSError("não foi possível encerrar")

    def run(self, *, candidate=None, with_receipt=None):
        candidate = self.candidate if candidate is None else candidate
        if with_receipt is None:
            with_receipt = candidate
        with_receipt = bool(with_receipt)
        argv = ["--install", str(self.install), "--work", str(self.work_base)]
        if candidate:
            argv += ["--candidate", self.digest]
        if with_receipt:
            argv += ["--receipt", str(self.receipt)]
        if self.keep:
            argv += ["--keep"]
        fake = types.ModuleType("sync_r2")
        fake.candidate_key = lambda digest: f"staging/{digest}.json"
        fake.validate_candidate = self._validate_candidate
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(verify, "maybe_reexec_in_hidden_desktop", return_value=None))
            stack.enter_context(patch.object(verify, "_settings_path", return_value=self.settings))
            stack.enter_context(patch.object(verify, "_real_sig_data_roots", return_value=(self.real_data,)))
            stack.enter_context(patch.object(verify, "_app_download", side_effect=self._download))
            stack.enter_context(patch.object(verify, "frozen_app_version", side_effect=self._version))
            stack.enter_context(patch.object(verify, "stop_copy_processes", side_effect=self._stop))
            stack.enter_context(patch.object(verify.subprocess, "run", side_effect=self._run))
            stack.enter_context(patch.object(verify.urllib.request, "urlopen", side_effect=self._urlopen))
            stack.enter_context(patch.object(verify, "validate_sync_manifest",
                                             side_effect=self._validate_production))
            stack.enter_context(patch.dict(sys.modules, {"sync_r2": fake}))
            with contextlib.redirect_stdout(self.output):
                result = verify.main(argv)
        return result


class ScenarioTestCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def new(self, **options) -> Scenario:
        scenario = Scenario(self.root / (self._testMethodName + str(len(list(self.root.iterdir())))), **options)
        scenario.output = io.StringIO()
        return scenario


class CandidateTests(ScenarioTestCase):
    def test_candidato_verifica_hash_obtem_estado_e_grava_recibo_somente_no_fim(self):
        s = self.new(candidate=True)
        self.assertEqual(0, s.run(with_receipt=True))
        self.assertEqual([f"https://{R2_PUBLIC_HOST}/staging/{s.digest}.json"], s.urls)
        self.assertEqual([(s.candidate_body, s.digest)], s.validator_calls)
        self.assertEqual(
            {"candidate": s.digest, "from_version": OLD, "version": NEW, "passed": True},
            json.loads(s.receipt.read_text(encoding="utf-8")),
        )
        self.assertEqual(b'"settings":"do usuario"\n', s.settings.read_bytes())
        self.assertEqual(OLD, s._version(s.install / "sig.exe"))

    def test_sem_candidato_le_o_manifesto_de_producao_sem_chamar_o_candidato(self):
        s = self.new(candidate=False)
        self.assertEqual(0, s.run(candidate=False, with_receipt=False))
        self.assertEqual([f"https://{R2_PUBLIC_HOST}/sync_manifest.json"], s.urls)
        self.assertEqual(1, len(s.validator_calls))
        self.assertFalse(s.receipt.exists())

    def test_manifesto_de_producao_invalido_ou_json_corrompido_falha_sem_copia(self):
        for invalid_json in (False, True):
            with self.subTest(invalid_json=invalid_json):
                s = self.new(candidate=False)
                s.validator_error = ValueError("assinatura inválida")
                if invalid_json:
                    s.manifest_override = b"{corrompido"
                self.assertEqual(1, s.run(candidate=False, with_receipt=False))
                self.assertEqual([], s.commands)
                self.assertEqual([], s.downloaded)

    def test_candidato_exige_digest_minusculo_e_recibo_exige_candidato(self):
        parser = verify.build_parser()
        for bad in ("A" * 64, "a" * 63, "g" * 64):
            with self.subTest(bad=bad), self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                parser.parse_args(["--candidate", bad])
        s = self.new(candidate=False)
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(io.StringIO()):
            verify.main(["--install", str(s.install), "--receipt", str(s.receipt)])
        self.assertEqual(2, caught.exception.code)
        self.assertEqual([], s.urls)
        self.assertFalse(s.receipt.exists())

    def test_hash_tamanho_e_validacao_do_candidato_falham_antes_de_baixar_objetos(self):
        cases = [
            ("hash divergente", b'{"manifesto":"outro"}', None),
            ("acima do limite", b"x" * (SYNC_MANIFEST_MAX_BYTES + 1), None),
            ("assinatura inválida", None, ValueError("assinatura inválida")),
        ]
        for name, override, validator_error in cases:
            with self.subTest(name=name):
                s = self.new(candidate=True, validator_error=validator_error)
                s.manifest_override = override
                if name == "acima do limite":
                    # O hash deve corresponder aos bytes, para que o limite seja o motivo da falha.
                    s.digest = _sha(override)
                result = s.run()
                self.assertEqual(1, result)
                self.assertEqual([], s.downloaded)
                self.assertEqual([], s.commands)
                self.assertFalse(s.receipt.exists())
                if name == "hash divergente":
                    self.assertEqual(1, len(s.validator_calls))
                    self.assertEqual((s.manifest_override, s.digest), s.validator_calls[0])

    def test_recibo_existente_nao_e_sobrescrito_nem_reutilizado(self):
        s = self.new(candidate=True)
        s.receipt.write_text('{"passed":true,"antigo":true}\n', encoding="utf-8")
        self.assertEqual(1, s.run(with_receipt=True))
        self.assertEqual('{"passed":true,"antigo":true}\n', s.receipt.read_text(encoding="utf-8"))
        self.assertEqual([], s.urls)
        self.assertEqual([], s.commands)

    def test_recibo_no_settings_ausente_e_dentro_dos_dados_reais_e_recusado(self):
        for target in ("settings.json", "asr_local", "outro.json"):
            with self.subTest(target=target):
                s = self.new(candidate=True)
                s.settings.unlink()
                s.receipt = s.real_data / target
                self.assertEqual(1, s.run(with_receipt=True), s.output.getvalue())
                self.assertEqual([], s.urls)
                self.assertEqual([], s.commands)
                self.assertFalse(s.receipt.exists())
                self.assertEqual([], list(s.real_data.iterdir()))

    def test_work_dentro_dos_dados_reais_e_recusado_sem_remover_nada(self):
        s = self.new(candidate=True)
        s.work_base = s.real_data / "asr_local"
        s.work_base.mkdir()
        preserved = s.work_base / "modelo.bin"
        preserved.write_bytes(b"dados alheios")
        self.assertEqual(1, s.run(), s.output.getvalue())
        self.assertEqual(b"dados alheios", preserved.read_bytes())
        self.assertEqual(["modelo.bin"], [p.name for p in s.work_base.iterdir()])
        self.assertEqual([], s.urls)
        self.assertEqual([], s.commands)

    def test_recibo_criado_na_corrida_nunca_e_sobrescrito(self):
        s = self.new(candidate=True)
        s.after_apply = lambda _target: s.write(s.receipt, "outro\n")
        self.assertEqual(1, s.run(with_receipt=True))
        self.assertEqual("outro\n", s.receipt.read_text(encoding="utf-8"))

    def test_candidato_exige_origem_estritamente_anterior(self):
        for version in (NEW, "20270101_001"):
            with self.subTest(version=version):
                s = self.new(candidate=True)
                s.write(s.install / "sig.exe", "APP=" + version)
                self.assertEqual(1, s.run())
                self.assertEqual([], s.commands)
                self.assertEqual([], s.downloaded)
                self.assertFalse(s.receipt.exists())


class IntegrityTests(ScenarioTestCase):
    def test_download_incompleto_corrompido_ausente_ou_com_retorno_errado_falha(self):
        for mode in ("corrupt", "truncated", "interrupted", "missing", "bad_return"):
            with self.subTest(mode=mode):
                s = self.new(download=mode)
                self.assertEqual(1, s.run(), s.output.getvalue())
                self.assertEqual([], s.commands)
                self.assertIn("RESULTADO: FAIL", s.output.getvalue())
                self.assertNotIn("RESULTADO: PASS", s.output.getvalue())
                self.assertFalse(s.receipt.exists())
                self.assertEqual(["preservar.txt"], [p.name for p in s.work_base.iterdir()])
                self.assertEqual(OLD, s._version(s.install / "sig.exe"))
                self.assertEqual(b'"settings":"do usuario"\n', s.settings.read_bytes())

    def test_updater_sem_sucesso_novo_ou_sem_integridade_nao_passa(self):
        for mode in ("returncode", "no_log", "bad_build_info", "skip_copy", "extra_managed",
                     "missing_after"):
            with self.subTest(mode=mode):
                s = self.new(updater=mode)
                self.assertEqual(1, s.run(), s.output.getvalue())
                self.assertFalse(s.receipt.exists())
                self.assertNotIn("RESULTADO: PASS", s.output.getvalue())
                self.assertEqual(["preservar.txt"], [p.name for p in s.work_base.iterdir()])
                self.assertEqual(OLD, s._version(s.install / "sig.exe"))

    def test_settings_real_mudanca_remocao_criacao_e_ausencia_sao_comparadas(self):
        def change(s):
            self.assertEqual(b'"settings":"do usuario"\n', s.settings.read_bytes())
            s.settings.write_bytes(b'"settings":"trocado!!"\n')
        for name, options, hook in (
            ("alterado", {}, change),
            ("removido", {}, lambda s: s.settings.unlink()),
            ("criado-apos-ausente", {}, lambda s: self.write(s.settings, "novo")),
            ("ausente-nos-dois", {"settings_absent": True}, None),
        ):
            with self.subTest(name=name):
                s = self.new(**({"download": "ok"}))
                if options.get("settings_absent"):
                    s.settings.unlink()
                s.after_apply = (lambda _target, hook=hook, s=s: hook(s)) if hook is not None else None
                result = s.run(with_receipt=True)
                self.assertEqual(0 if hook is None else 1, result, s.output.getvalue())
                self.assertEqual(hook is None, s.receipt.exists())
                self.assertEqual(["preservar.txt"], [p.name for p in s.work_base.iterdir()])

    def test_versao_da_origem_alterada_ou_removida_durante_o_teste_reprova(self):
        for mode in ("changed", "removed"):
            with self.subTest(mode=mode):
                s = self.new()
                def change(_target, mode=mode, s=s):
                    exe = s.install / "sig.exe"
                    if mode == "removed":
                        exe.unlink()
                    else:
                        self.write(exe, "APP=20261230_001")
                s.after_apply = change
                self.assertEqual(1, s.run(with_receipt=True), s.output.getvalue())
                self.assertFalse(s.receipt.exists())
                self.assertEqual(["preservar.txt"], [p.name for p in s.work_base.iterdir()])

    def test_ambiente_relancado_e_isolado_e_so_o_sig_da_copia_e_encerrado(self):
        s = self.new()
        before = os.environ.copy()
        self.assertEqual(0, s.run(), s.output.getvalue())
        self.assertEqual(before, os.environ)
        command, env = s.commands[0]
        target = Path(command[command.index("--target") + 1])
        self.assertEqual([target], s.stopped)
        self.assertEqual(target, s.work_base / Path(target).parent.name / "target")
        for key in ("APPDATA", "LOCALAPPDATA"):
            self.assertNotEqual(os.environ.get(key), env[key])
            self.assertTrue(Path(env[key]).resolve().is_relative_to(target.parent.resolve()))
            self.assertFalse(Path(env[key]).exists())
        self.assertEqual(s.sentinel.read_text(encoding="utf-8"), "não apagar")
        self.assertNotIn("--visible", command)

    def test_keep_preserva_a_subpasta_da_rodada_sem_apagar_o_work_base(self):
        s = self.new(keep=True)
        self.assertEqual(0, s.run())
        subdirs = [p for p in s.work_base.iterdir() if p.is_dir()]
        self.assertEqual(1, len(subdirs))
        self.assertTrue((subdirs[0] / "target" / "sig.exe").is_file())
        self.assertTrue(s.sentinel.is_file())

    def test_work_base_nao_e_apagado_mesmo_se_o_updater_reprovar(self):
        s = self.new(updater="returncode")
        self.assertEqual(1, s.run())
        self.assertEqual({"preservar.txt"}, {p.name for p in s.work_base.iterdir()})

    def test_falha_ao_encerrar_ou_limpar_reprova_e_nao_grava_recibo(self):
        s = self.new()
        s.cleanup_fails = True
        self.assertEqual(1, s.run(with_receipt=True), s.output.getvalue())
        self.assertFalse(s.receipt.exists())
        self.assertIn("não foi possível encerrar a cópia", s.output.getvalue())
        self.assertEqual(["preservar.txt"], [p.name for p in s.work_base.iterdir()])


class SettingsHashTests(unittest.TestCase):
    def test_hash_sha256_completo_distingue_ausente(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            with patch.object(verify, "_settings_path", return_value=path):
                self.assertEqual("ausente", verify.settings_hash())
                path.write_bytes(b"conteudo")
                expected = _sha(b"conteudo")
                self.assertEqual(expected, verify.settings_hash())
                self.assertEqual(64, len(expected))
                path.unlink()
                self.assertEqual("ausente", verify.settings_hash())


if __name__ == "__main__":
    unittest.main()
