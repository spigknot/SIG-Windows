"""Catálogo, download, instalação e exclusão dos modelos de ASR local.

Tudo contra um servidor HTTP local (127.0.0.1) com arquivos sintéticos —
nenhuma rede externa. Cobre a máquina de estados, a retomada HTTP Range, a
rejeição de SHA inválido, o GC do runtime Sherpa e a normalização de settings.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import local_asr_store as store
from domain_models import Cancelled

RUNTIME_NAMES = (
    "sherpa-onnx-c-api.dll",
    "onnxruntime.dll",
    "onnxruntime_providers_shared.dll",
)

MODEL_SPECS = {
    "qualcomm_parakeet_p": {
        "category": "offline", "engine": "qualcomm_ort", "requires_runtime": None,
        "files": ("encoder.onnx", "encoder.data", "decoder.onnx", "decoder.data",
                  "joint.onnx", "joint.data", "tokenizer.json"),
    },
    "parakeet_v3_int8": {
        "category": "offline", "engine": "sherpa_offline",
        "requires_runtime": "sherpa_win_x64",
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
    "tagarela_int8": {
        "category": "offline", "engine": "sherpa_offline",
        "requires_runtime": "sherpa_win_x64",
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
    "parakeet_ptbr_30s_int8": {
        "category": "offline", "engine": "ort_nemo_tdt", "requires_runtime": None,
        "files": ("encoder-model.int8.onnx", "decoder_joint-model.int8.onnx",
                  "nemo128.onnx", "vocab.txt", "config.json"),
    },
    "nemotron_560ms_int8": {
        "category": "streaming", "engine": "sherpa_streaming",
        "requires_runtime": "sherpa_win_x64",
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
    "nemotron_1120ms_int8": {
        "category": "streaming", "engine": "sherpa_streaming",
        "requires_runtime": "sherpa_win_x64",
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
    "nemotron_320ms_int8": {
        "category": "streaming", "engine": "sherpa_streaming",
        "requires_runtime": "sherpa_win_x64",
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
}


def _content(*parts: str, size: int = 2048) -> bytes:
    seed = ("conteudo-sintetico/" + "/".join(parts)).encode("utf-8")
    repeat = max(1, size // len(seed) + 1)
    return (seed * repeat)[:size]


class _Handler(BaseHTTPRequestHandler):
    arquivos: dict[str, bytes] = {}
    ranges_vistos: list[str] = []

    def _caminho(self) -> str | None:
        caminho = self.path.split("?", 1)[0]
        prefixo = "/asr-models/"
        if not caminho.startswith(prefixo):
            return None
        return caminho[len(prefixo):]

    def _responder(self, corpo: bool) -> None:
        chave = self._caminho()
        if chave is None or chave not in self.arquivos:
            self.send_response(404)
            self.end_headers()
            return
        dados = self.arquivos[chave]
        intervalo = self.headers.get("Range")
        if intervalo:
            type(self).ranges_vistos.append(intervalo)
            try:
                unidade, resto = intervalo.split("=", 1)
                inicio = int(resto.split("-")[0])
            except (ValueError, IndexError):
                inicio = 0
            if unidade.strip().lower() != "bytes" or inicio >= len(dados):
                self.send_response(416)
                self.end_headers()
                return
            parcial = dados[inicio:]
            self.send_response(206)
            self.send_header("Content-Length", str(len(parcial)))
            self.send_header("Content-Range", f"bytes {inicio}-{len(dados) - 1}/{len(dados)}")
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            if corpo:
                self.wfile.write(parcial)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(dados)))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        if corpo:
            self.wfile.write(dados)

    def do_GET(self) -> None:
        self._responder(True)

    def do_HEAD(self) -> None:
        self._responder(False)

    def log_message(self, *args) -> None:
        pass


def _montar_arquivos(tamanho_grande: int = 2048) -> tuple[dict[str, bytes], dict]:
    arquivos: dict[str, bytes] = {}
    modelos: dict = {}
    for model_id, spec in MODEL_SPECS.items():
        entradas = []
        for nome in spec["files"]:
            tamanho = (tamanho_grande if nome in {
                "encoder.int8.onnx", "encoder-model.int8.onnx"
            } else 2048)
            dados = _content(model_id, nome, size=tamanho)
            caminho = f"arquivos/{model_id}/{nome}"
            arquivos[caminho] = dados
            entradas.append({
                "name": nome, "path": caminho, "size": len(dados),
                "sha256": hashlib.sha256(dados).hexdigest(),
            })
        modelos[model_id] = {
            "category": spec["category"],
            "engine": spec["engine"],
            "requires_runtime": spec["requires_runtime"],
            "display_name": model_id,
            "selector_label": f"Local ({model_id})",
            "total_bytes": sum(e["size"] for e in entradas),
            "files": entradas,
        }
    runtime = []
    for nome in RUNTIME_NAMES:
        dados = _content("runtime", nome)
        caminho = f"runtime/{nome}"
        arquivos[caminho] = dados
        runtime.append({
            "name": nome, "path": caminho, "size": len(dados),
            "sha256": hashlib.sha256(dados).hexdigest(),
        })
    bench = _content("benchmark", "bench_10s.wav", size=4096)
    arquivos["benchmark/bench_10s.wav"] = bench
    manifesto = {
        "schema": 1,
        "base_path": "asr-models",
        "runtime": {"sherpa_win_x64": {"version": "2.0.4", "files": runtime}},
        "benchmark": {"bench_10s": {
            "path": "benchmark/bench_10s.wav", "duration_s": 10.0,
            "size": len(bench), "sha256": hashlib.sha256(bench).hexdigest()}},
        "models": modelos,
    }
    arquivos["manifest.json"] = (
        json.dumps(manifesto, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
    return arquivos, manifesto


class ServidorLocal:
    def __init__(self, arquivos: dict[str, bytes]):
        _Handler.arquivos = dict(arquivos)
        _Handler.ranges_vistos = []
        self.httpd = HTTPServer(("127.0.0.1", 0), _Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base_url(self) -> str:
        porta = self.httpd.server_address[1]
        return f"http://127.0.0.1:{porta}/asr-models"

    def fechar(self) -> None:
        self.httpd.shutdown()
        self.thread.join(timeout=5)
        self.httpd.server_close()


class LocalAsrStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "asr"
        arquivos, self.manifesto = _montar_arquivos()
        self.servidor = ServidorLocal(arquivos)
        self.addCleanup(self.servidor.fechar)

    def test_catalogo_tem_os_7_modelos_com_labels_e_pros_contras(self):
        self.assertEqual(
            set(store.LOCAL_ASR_CATALOG),
            {"qualcomm_parakeet_p", "parakeet_v3_int8", "tagarela_int8",
             "parakeet_ptbr_30s_int8", "nemotron_560ms_int8",
             "nemotron_1120ms_int8", "nemotron_320ms_int8"},
        )
        esperados = {
            "qualcomm_parakeet_p": (
                "offline", "Local (Qualcomm Parakeet) - CPU"),
            "parakeet_v3_int8": ("offline", "Local (Parakeet v3)"),
            "tagarela_int8": ("offline", "Local (TAGARELA PT-BR)"),
            "parakeet_ptbr_30s_int8": (
                "offline", "Local (Parakeet PT-BR 30s)"),
            "nemotron_560ms_int8": ("streaming", "Local (Nemotron 560 ms)"),
            "nemotron_1120ms_int8": (
                "streaming", "Local (Nemotron 1120 ms)"),
            "nemotron_320ms_int8": ("streaming", "Local (Nemotron 320 ms)"),
        }
        for model_id, (categoria, rotulo) in esperados.items():
            with self.subTest(modelo=model_id):
                entrada = store.LOCAL_ASR_CATALOG[model_id]
                self.assertEqual(entrada["category"], categoria)
                self.assertEqual(entrada["selector_label"], rotulo)
                self.assertTrue(entrada["pros"].strip())
                self.assertTrue(entrada["cons"].strip())
        nova = store.LOCAL_ASR_CATALOG["parakeet_ptbr_30s_int8"]
        self.assertEqual(nova["engine"], "ort_nemo_tdt")
        self.assertIsNone(nova["requires_runtime"])
        self.assertEqual(nova["total_bytes"], 672858822)
        self.assertEqual(
            nova["files"],
            ("encoder-model.int8.onnx", "decoder_joint-model.int8.onnx",
             "nemo128.onnx", "vocab.txt", "config.json"),
        )
        offline = [
            mid for mid, entrada in store.LOCAL_ASR_CATALOG.items()
            if entrada["category"] == "offline"
        ]
        self.assertEqual(
            offline,
            ["qualcomm_parakeet_p", "parakeet_v3_int8", "tagarela_int8",
             "parakeet_ptbr_30s_int8"],
        )
        self.assertEqual(
            store.LOCAL_ASR_CATALOG["nemotron_320ms_int8"]["chunk_ms"], 320)
        # Ordem dos cartões/seletor streaming: 320 ms, 560 ms, 1120 ms.
        streaming = [
            mid for mid, entrada in store.LOCAL_ASR_CATALOG.items()
            if entrada["category"] == "streaming"
        ]
        self.assertEqual(
            streaming,
            ["nemotron_320ms_int8", "nemotron_560ms_int8",
             "nemotron_1120ms_int8"],
        )

    def test_seletor_streaming_inclui_n560_instalado_na_ordem_pedida(self):
        from providers import (
            LOCAL_ASR_STREAMING_NAMES,
            read_streaming_transcription_servers,
            transcription_server_label,
        )

        instalados = {"nemotron_320ms_int8", "nemotron_560ms_int8",
                      "nemotron_1120ms_int8"}
        servidores = read_streaming_transcription_servers(instalados)
        locais = [s for s in servidores if s.get("is_local_asr")]
        self.assertEqual(
            [s["name"] for s in locais],
            ["local_nemotron_320ms", "local_nemotron_560ms",
             "local_nemotron_1120ms"],
        )
        self.assertEqual(
            [transcription_server_label(s) for s in locais],
            ["Local (Nemotron 320 ms)", "Local (Nemotron 560 ms)",
             "Local (Nemotron 1120 ms)"],
        )
        self.assertIn("local_nemotron_560ms", LOCAL_ASR_STREAMING_NAMES)
        # Só o N560 instalado: continua visível sozinho entre os locais.
        so560 = [
            s["name"] for s in read_streaming_transcription_servers(
                {"nemotron_560ms_int8"})
            if s.get("is_local_asr")
        ]
        self.assertEqual(so560, ["local_nemotron_560ms"])

    def test_status_com_cache_defasado_atualiza_e_nao_levanta(self):
        mid = "nemotron_320ms_int8"
        antigo = json.loads(json.dumps(self.manifesto))
        antigo["models"].pop(mid)
        cache = store._manifest_cache_path(self.root)
        store._atomic_json(cache, antigo)
        original = store.fetch_remote_manifest
        def fake_fetch(**kw):
            return original(base_url=self.servidor.base_url, **kw)
        with patch.object(store, "fetch_remote_manifest", side_effect=fake_fetch) as fetch:
            self.assertEqual(store.get_model_status(mid, self.root)["state"], "not_downloaded")
            fetch.assert_not_called()
            store.refresh_manifest_cache_if_stale(root_dir=self.root)
            self.assertIn(mid, store.load_manifest_cache(self.root)["models"])
            store.refresh_manifest_cache_if_stale(root_dir=self.root)
            store.get_model_status(mid, self.root)
            fetch.assert_called_once()
        store._atomic_json(cache, antigo)
        with patch.object(store, "fetch_remote_manifest", side_effect=RuntimeError("sem rede")) as fetch:
            self.assertEqual(store.refresh_manifest_cache_if_stale(root_dir=self.root), antigo)
            for model in store.LOCAL_ASR_CATALOG:
                self.assertEqual(store.get_model_status(model, self.root)["state"], "not_downloaded")
            fetch.assert_called_once()
            self.assertEqual(store.load_manifest_cache(self.root), antigo)

    def test_maquina_de_estados_download_install_delete(self):
        base = self.servidor.base_url
        manifesto = store.fetch_remote_manifest(
            base_url=base, root_dir=self.root)
        self.assertEqual(manifesto["schema"], 1)
        for model_id in MODEL_SPECS:
            with self.subTest(modelo=model_id):
                self.assertEqual(
                    store.get_model_status(model_id, self.root)["state"],
                    "not_downloaded",
                )
                store.download_model(
                    model_id, manifest=manifesto, root_dir=self.root,
                    base_url=base)
                self.assertEqual(
                    store.get_model_status(model_id, self.root)["state"],
                    "downloaded",
                )
                store.install_model(
                    model_id, manifest=manifesto, root_dir=self.root)
                self.assertEqual(
                    store.get_model_status(model_id, self.root)["state"],
                    "installed",
                )
        self.assertEqual(set(store.installed_model_ids(self.root)), set(MODEL_SPECS))
        for model_id in MODEL_SPECS:
            with self.subTest(modelo=model_id):
                store.delete_model_files(model_id, root_dir=self.root)
                self.assertEqual(
                    store.get_model_status(model_id, self.root)["state"],
                    "not_downloaded",
                )
        self.assertEqual(store.installed_model_ids(self.root), set())

    def test_eof_prematuro_retoma_e_destino_valido_nao_rebaixa(self):
        from io import BytesIO
        target = self.root / 'encoder.data'
        payload = b'abcd'
        kwargs = dict(size=len(payload), sha256=hashlib.sha256(payload).hexdigest())
        tail = BytesIO(b'cd')
        tail.status = 206
        with patch.object(store, '_request', side_effect=[BytesIO(b'ab'), tail]) as request:
            with self.assertRaisesRegex(RuntimeError, 'incompleto'):
                store._download_one('mock', target, **kwargs)
            self.assertTrue(target.with_suffix('.data.part').exists(), 'EOF descartou o progresso')
            store._download_one('mock', target, **kwargs)
            self.assertEqual(request.call_args.kwargs['headers'], {'Range': 'bytes=2-'})
            store._download_one('mock', target, **kwargs)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(target.read_bytes(), payload)

    def test_retomada_http_range_preserva_part_e_valida_sha(self):
        arquivos, manifesto = _montar_arquivos(tamanho_grande=2_600_000)
        self.servidor.fechar()
        self.servidor = ServidorLocal(arquivos)
        base = self.servidor.base_url
        cancel = threading.Event()
        chamadas = {"n": 0}

        def progresso(_feitos, _total, _nome):
            # Os 3 arquivos do runtime + tokens pequenos passam primeiro; o
            # cancelamento cai no meio do encoder de 2,6 MB (3 blocos).
            chamadas["n"] += 1
            if chamadas["n"] >= 5:
                cancel.set()

        with self.assertRaises(Cancelled):
            store.download_model(
                "tagarela_int8", manifest=manifesto, root_dir=self.root,
                cancel_event=cancel, progress_cb=progresso, base_url=base)
        partes = list(
            (self.root / "downloads" / "tagarela_int8").glob("*.part"))
        self.assertTrue(partes, "o .part deveria ter sido preservado")
        self.assertGreater(
            store.get_model_status("tagarela_int8", self.root)["partial_bytes"], 0)
        store.download_model(
            "tagarela_int8", manifest=manifesto, root_dir=self.root,
            base_url=base)
        self.assertTrue(
            any(r.startswith("bytes=") for r in _Handler.ranges_vistos),
            "a retomada deveria usar HTTP Range (206)",
        )
        self.assertEqual(
            store.get_model_status("tagarela_int8", self.root)["state"],
            "downloaded",
        )
        self.assertEqual(
            list((self.root / "downloads" / "tagarela_int8").glob("*.part")), [])

    def test_sha_invalido_remove_corrompido_e_nao_promove(self):
        arquivos, manifesto = _montar_arquivos()
        manifesto = json.loads(json.dumps(manifesto))
        alvo = manifesto["models"]["tagarela_int8"]["files"][0]
        alvo["sha256"] = "0" * 64
        with self.assertRaises(RuntimeError):
            store.download_model(
                "tagarela_int8", manifest=manifesto, root_dir=self.root,
                base_url=self.servidor.base_url)
        destino = (self.root / "downloads" / "tagarela_int8" / alvo["name"])
        self.assertFalse(destino.exists())
        self.assertEqual(
            store.get_model_status("tagarela_int8", self.root)["state"],
            "not_downloaded",
        )

    def test_gc_do_runtime_sherpa_remove_so_no_ultimo(self):
        base = self.servidor.base_url
        store.fetch_remote_manifest(base_url=base, root_dir=self.root)
        for model_id in ("tagarela_int8", "nemotron_560ms_int8"):
            store.download_model(
                model_id, manifest=self.manifesto, root_dir=self.root,
                base_url=base)
            store.install_model(
                model_id, manifest=self.manifesto, root_dir=self.root)
        runtime = self.root / "runtime" / store.RUNTIME_DIRNAME
        self.assertTrue(runtime.is_dir())
        resultado = store.delete_model_files(
            "tagarela_int8", root_dir=self.root)
        self.assertFalse(resultado["runtime_removed"])
        self.assertTrue(runtime.is_dir())
        resultado = store.delete_model_files(
            "nemotron_560ms_int8", root_dir=self.root)
        self.assertTrue(resultado["runtime_removed"])
        self.assertFalse(runtime.exists())
        self.assertGreater(resultado["freed_bytes"], 0)

    def test_retomada_multi_arquivo_pula_concluido_sem_rebaixar(self):
        # 1.1/1.2: modelo multi-arquivo (Qualcomm, 7 arquivos, sem runtime)
        # já concluído não dispara HTTP de novo e reporta progresso.
        base = self.servidor.base_url
        store.download_model(
            "qualcomm_parakeet_p", manifest=self.manifesto,
            root_dir=self.root, base_url=base)
        alvo = self.root / "downloads" / "qualcomm_parakeet_p"
        self.assertTrue((alvo / ".verified.json").is_file())
        progresso = []
        with patch.object(store, "_request") as pedido:
            pedido.side_effect = AssertionError("não deveria rebaixar concluído")
            store.download_model(
                "qualcomm_parakeet_p", manifest=self.manifesto,
                root_dir=self.root, base_url=base,
                progress_cb=lambda feitos, total, nome: progresso.append((nome, feitos)),
            )
            self.assertEqual(pedido.call_count, 0)
        # 1.1: cada arquivo pulado ainda reporta progresso (done_before+size).
        self.assertEqual(len(progresso), 7)
        self.assertEqual(progresso[-1][1], sum(
            int(e["size"]) for e in self.manifesto["models"]["qualcomm_parakeet_p"]["files"]))
        # Arquivos seguem íntegros após a retomada sem rede.
        for item in self.manifesto["models"]["qualcomm_parakeet_p"]["files"]:
            destino = alvo / item["name"]
            self.assertTrue(destino.is_file())
            self.assertEqual(destino.stat().st_size, int(item["size"]))

    def test_install_model_remove_verificado_e_limpa_downloads(self):
        # 1.3: .verified.json removido e downloads/<model> apagado ao instalar.
        base = self.servidor.base_url
        store.download_model(
            "tagarela_int8", manifest=self.manifesto,
            root_dir=self.root, base_url=base)
        fonte = self.root / "downloads" / "tagarela_int8"
        self.assertTrue((fonte / ".verified.json").is_file())
        destino = store.install_model(
            "tagarela_int8", manifest=self.manifesto, root_dir=self.root)
        self.assertTrue(destino.is_dir())
        self.assertFalse(fonte.exists(), "downloads/<model_id> deveria sumir")
        self.assertFalse(
            (self.root / "downloads" / "_runtime_sherpa").exists(),
            "downloads/_runtime_sherpa deveria sumir após mover o runtime",
        )
        self.assertEqual(
            store.get_model_status("tagarela_int8", self.root)["state"],
            "installed",
        )

    def test_parakeet_ptbr_30s_instala_sem_runtime_sherpa(self):
        base = self.servidor.base_url
        store.download_model(
            "parakeet_ptbr_30s_int8", manifest=self.manifesto,
            root_dir=self.root, base_url=base)
        destino = store.install_model(
            "parakeet_ptbr_30s_int8", manifest=self.manifesto,
            root_dir=self.root, validate_runtime_cb=lambda _mid, _alvo: None)
        self.assertTrue(destino.is_dir())
        for nome in store.LOCAL_ASR_CATALOG["parakeet_ptbr_30s_int8"]["files"]:
            self.assertTrue((destino / nome).is_file(), nome)
        self.assertFalse((self.root / "runtime").exists())
        self.assertEqual(
            store.get_model_status(
                "parakeet_ptbr_30s_int8", self.root)["state"],
            "installed",
        )

    def test_parakeet_ptbr_30s_rollback_devolve_os_cinco_arquivos(self):
        import tempfile as _tf
        raiz = Path(_tf.mkdtemp())
        self.addCleanup(
            lambda: __import__("shutil").rmtree(raiz, ignore_errors=True))
        store.download_model(
            "parakeet_ptbr_30s_int8", manifest=self.manifesto,
            root_dir=raiz, base_url=self.servidor.base_url)

        def _falha(_mid, _target):
            raise RuntimeError("ONNX corrompido (simulado)")

        with self.assertRaises(RuntimeError):
            store.install_model(
                "parakeet_ptbr_30s_int8", manifest=self.manifesto,
                root_dir=raiz, validate_runtime_cb=_falha)
        fonte = raiz / "downloads" / "parakeet_ptbr_30s_int8"
        for nome in store.LOCAL_ASR_CATALOG["parakeet_ptbr_30s_int8"]["files"]:
            self.assertTrue((fonte / nome).is_file(), nome)
        self.assertFalse((raiz / "installed" / "parakeet_ptbr_30s_int8").exists())
        self.assertFalse((raiz / "runtime").exists())

    def test_install_model_rollback_remove_runtime_criado_e_devolve(self):
        # 1.3: falha no validate_runtime_cb devolve tudo e limpa runtime criado aqui.
        import tempfile as _tf
        raiz = Path(_tf.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(raiz, ignore_errors=True))
        base = self.servidor.base_url
        store.download_model(
            "tagarela_int8", manifest=self.manifesto,
            root_dir=raiz, base_url=base)

        def _falha(_mid, _target):
            raise RuntimeError("runtime corrompido (simulado)")

        with self.assertRaises(RuntimeError):
            store.install_model(
                "tagarela_int8", manifest=self.manifesto, root_dir=raiz,
                validate_runtime_cb=_falha)
        # Arquivos devolvidos para downloads/ e nada em installed/.
        fonte = raiz / "downloads" / "tagarela_int8"
        self.assertTrue((fonte / "encoder.int8.onnx").is_file())
        self.assertFalse((raiz / "installed" / "tagarela_int8").exists())
        self.assertFalse(
            (raiz / "runtime" / store.RUNTIME_DIRNAME).exists(),
            "runtime criado nesta chamada e esvaziado deveria ser removido",
        )

    def test_instalar_ou_baixar_limpa_pending_runtime_gc(self):
        # 1.3: instalar/baixar modelo com runtime limpa a flag pendente.
        base = self.servidor.base_url
        store.fetch_remote_manifest(base_url=base, root_dir=self.root)
        estado_path = self.root / "state.json"
        estado_path.parent.mkdir(parents=True, exist_ok=True)
        estado_path.write_text(
            json.dumps({"schema": 1, "models": {}, "pending_runtime_gc": True}),
            encoding="utf-8",
        )
        store.download_model(
            "tagarela_int8", manifest=self.manifesto,
            root_dir=self.root, base_url=base)
        dados = json.loads(estado_path.read_text(encoding="utf-8"))
        self.assertNotIn("pending_runtime_gc", dados)
        estado_path.write_text(
            json.dumps({"schema": 1, "models": {}, "pending_runtime_gc": True}),
            encoding="utf-8",
        )
        store.install_model(
            "tagarela_int8", manifest=self.manifesto, root_dir=self.root)
        dados = json.loads(estado_path.read_text(encoding="utf-8"))
        self.assertNotIn("pending_runtime_gc", dados)

    def test_status_partial_soma_arquivo_completo_sem_part(self):
        # 1.4: cancelar entre arquivos deixa GB sem .part — partial > 0.
        alvo = self.root / "downloads" / "tagarela_int8"
        alvo.mkdir(parents=True, exist_ok=True)
        blob = b"x" * 1234
        (alvo / "encoder.int8.onnx").write_bytes(blob)
        (alvo / ".verified.json").write_text('{"files": {}}', encoding="utf-8")
        store.fetch_remote_manifest(
            base_url=self.servidor.base_url, root_dir=self.root)
        status = store.get_model_status("tagarela_int8", self.root)
        self.assertEqual(status["state"], "not_downloaded")
        self.assertEqual(status["partial_bytes"], 1234)

    def test_delete_freed_real_e_pending_gc_e_cleanup(self):
        # 1.5: freed = antes - depois; DLL presa grava pending + cleanup remove.
        base = self.servidor.base_url
        store.fetch_remote_manifest(base_url=base, root_dir=self.root)
        store.download_model(
            "tagarela_int8", manifest=self.manifesto,
            root_dir=self.root, base_url=base)
        store.install_model(
            "tagarela_int8", manifest=self.manifesto, root_dir=self.root)
        runtime_dir = self.root / "runtime" / store.RUNTIME_DIRNAME
        self.assertTrue(runtime_dir.is_dir())
        esperado_modelo = (
            store._dir_size(self.root / "installed" / "tagarela_int8")
            + store._dir_size(self.root / "downloads" / "tagarela_int8")
        )
        esperado_runtime = (
            store._dir_size(runtime_dir)
            + store._dir_size(self.root / "downloads" / "_runtime_sherpa")
        )
        real_rmtree = __import__("shutil").rmtree

        def _prende_runtime(path, ignore_errors=False, **_kw):
            p = Path(str(path))
            if p == runtime_dir:
                # Simula WinError 32: DLL carregada — nada é removido.
                return None
            return real_rmtree(path, ignore_errors=ignore_errors, **_kw)

        with patch.object(store.shutil, "rmtree", side_effect=_prende_runtime):
            resultado = store.delete_model_files(
                "tagarela_int8", root_dir=self.root)
        # freed só conta o que realmente sumiu (modelo, não o runtime preso).
        self.assertEqual(resultado["freed_bytes"], esperado_modelo)
        self.assertFalse(resultado["runtime_removed"])
        self.assertTrue(resultado.get("runtime_pending_restart"))
        dados = json.loads(
            (self.root / "state.json").read_text(encoding="utf-8"))
        self.assertTrue(dados.get("pending_runtime_gc"))
        self.assertTrue(runtime_dir.is_dir())
        # Destrava: cleanup remove o runtime e limpa a flag.
        self.assertTrue(store.cleanup_pending_runtime(self.root))
        self.assertFalse(runtime_dir.exists())
        dados = json.loads(
            (self.root / "state.json").read_text(encoding="utf-8"))
        self.assertNotIn("pending_runtime_gc", dados)
        # Sem usuário Sherpa e sem runtime: idempotente.
        self.assertTrue(store.cleanup_pending_runtime(self.root))
        _ = esperado_runtime  # documenta o total que o GC liberou em disco

    def test_downloads_simultaneos_sherpa_sem_corrupcao(self):
        # 1.2: dois modelos Sherpa em paralelo dividem o runtime sem corromper.
        base = self.servidor.base_url
        erros: list = []

        def _baixa(modelo):
            try:
                store.download_model(
                    modelo, manifest=self.manifesto, root_dir=self.root,
                    base_url=base)
            except Exception as exc:  # noqa: BLE001
                erros.append(exc)

        fios = [
            threading.Thread(target=_baixa, args=(m,))
            for m in ("nemotron_560ms_int8", "nemotron_1120ms_int8")
        ]
        for fio in fios:
            fio.start()
        for fio in fios:
            fio.join(timeout=120)
        self.assertEqual(erros, [])
        for modelo in ("nemotron_560ms_int8", "nemotron_1120ms_int8"):
            with self.subTest(modelo=modelo):
                alvo = self.root / "downloads" / modelo
                entradas = self.manifesto["models"][modelo]["files"]
                self.assertTrue(
                    store._files_match_verified(alvo, entradas))
                for item in entradas:
                    destino = alvo / item["name"]
                    self.assertEqual(destino.stat().st_size, int(item["size"]))
                    self.assertEqual(
                        store._sha256_file(destino), str(item["sha256"]))
        runtime_dir = self.root / "downloads" / "_runtime_sherpa"
        self.assertTrue(
            store._files_match_verified(
                runtime_dir, self.manifesto["runtime"]["sherpa_win_x64"]["files"]))

    def test_atomic_json_tmp_unico_sem_residuo(self):
        # 1.2: nome tmp por pid/tid e limpeza no erro; sem .tmp residual.
        caminho = self.root / "state.json"
        store._atomic_json(caminho, {"schema": 1, "models": {}})
        store._atomic_json(caminho, {"schema": 1, "models": {}, "x": 1})
        self.assertEqual(list(self.root.glob("*.tmp")), [])
        vistos = set()
        real_replace = store.os.replace

        def _observa(src, dst):
            vistos.add(Path(str(src)).name)
            return real_replace(src, dst)

        with patch.object(store.os, "replace", side_effect=_observa):
            store._atomic_json(caminho, {"schema": 1})
        self.assertTrue(vistos)
        for nome in vistos:
            self.assertIn(str(store.os.getpid()), nome)
        self.assertEqual(list(self.root.glob("*.tmp")), [])

    def test_ops_lock_por_raiz_reentrante_e_guarda_tk(self):
        # Lock de operações: mesma raiz → mesmo RLock; raízes distintas → locks
        # distintos; reentrante; guarda não-bloqueante para a thread Tk.
        lock_a = store._ops_lock(self.root)
        lock_b = store._ops_lock(self.root)
        self.assertIs(lock_a, lock_b)
        outro = self.root.parent / "outra_raiz"
        self.assertIsNot(store._ops_lock(outro), lock_a)
        self.assertIsInstance(lock_a, type(threading.RLock()))
        lock_a.acquire()
        lock_a.acquire()  # reentrante: mesmo fio pode aninhar
        lock_a.release()
        lock_a.release()
        self.assertFalse(store.operations_in_progress(self.root))
        # Guarda para a thread Tk: outro fio vê o lock retido (sem bloquear).
        lock_a.acquire()
        try:
            vistos: list = []
            fio = threading.Thread(
                target=lambda: vistos.append(
                    store.operations_in_progress(self.root)))
            fio.start()
            fio.join(timeout=30)
            self.assertFalse(fio.is_alive())
            self.assertEqual(vistos, [True])
        finally:
            lock_a.release()
        self.assertFalse(store.operations_in_progress(self.root))

    def test_state_rmw_barreira_mostra_janela_e_lock_corrige(self):
        # Determinístico via Barrier (sem sleep): RMW cru perde update; sob
        # _ops_lock ambos os registros sobrevivem.
        caminho = store._state_path(self.root)
        store._atomic_json(caminho, {"schema": 1, "models": {}})
        barreira = threading.Barrier(2)

        def _rmw_cru(tag):
            local = store._read_state(self.root)
            barreira.wait(timeout=30)  # ambos leram a mesma base vazia
            local.setdefault("models", {})[tag] = {
                "installed_at": "t", "version": "1", "files": [],
                "requires_runtime": None}
            store._atomic_json(caminho, local)

        fios = [threading.Thread(target=_rmw_cru, args=(t,)) for t in ("a", "b")]
        for fio in fios:
            fio.start()
        for fio in fios:
            fio.join(timeout=30)
        final = store._read_state(self.root)
        # O segundo write sobrescreve o primeiro: janela documentada.
        self.assertEqual(len(final.get("models", {})), 1)
        # Correção: largada simultânea, RMW inteiro sob o lock → sem perda.
        store._atomic_json(caminho, {"schema": 1, "models": {}})
        largada = threading.Barrier(2)

        def _rmw_lock(tag):
            largada.wait(timeout=30)  # fora do lock: sem deadlock
            with store._ops_lock(self.root):
                local = store._read_state(self.root)
                local.setdefault("models", {})[tag] = {
                    "installed_at": "t", "version": "1", "files": [],
                    "requires_runtime": None}
                store._atomic_json(caminho, local)

        fios = [threading.Thread(target=_rmw_lock, args=(t,)) for t in ("a", "b")]
        for fio in fios:
            fio.start()
        for fio in fios:
            fio.join(timeout=30)
        final = store._read_state(self.root)
        self.assertEqual(set(final.get("models", {})), {"a", "b"})

    def test_install_delete_usam_mesmo_lock_da_raiz(self):
        # Serialização por fiação: install e delete adquirem o mesmo lock.
        base = self.servidor.base_url
        store.download_model(
            "tagarela_int8", manifest=self.manifesto,
            root_dir=self.root, base_url=base)
        real_lock = store._ops_lock(self.root)
        vistos: list = []
        real_factory = store._ops_lock

        def _espiao(root_dir=None):
            obtido = real_factory(root_dir)
            vistos.append(obtido)
            return obtido

        with patch.object(store, "_ops_lock", side_effect=_espiao):
            store.install_model(
                "tagarela_int8", manifest=self.manifesto, root_dir=self.root)
            store.delete_model_files("tagarela_int8", root_dir=self.root)
        self.assertGreaterEqual(len(vistos), 2)
        for obtido in vistos:
            self.assertIs(obtido, real_lock)

    def test_status_nao_bloqueia_com_ops_lock_retido(self):
        # Consulta de status nunca adquire lock longo: retorna mesmo com o
        # lock de operações retido por outro fio (guarda da thread Tk).
        store.fetch_remote_manifest(
            base_url=self.servidor.base_url, root_dir=self.root)
        trava = store._ops_lock(self.root)
        trava.acquire()
        saidas: list = []
        try:
            fio = threading.Thread(
                target=lambda: saidas.append(
                    store.get_model_status("tagarela_int8", self.root)))
            fio.start()
            fio.join(timeout=30)
            self.assertFalse(fio.is_alive(), "status bloqueou no lock de operações")
        finally:
            trava.release()
        self.assertEqual(saidas[0]["state"], "not_downloaded")
        self.assertFalse(store.operations_in_progress(self.root))

    def test_gc_conservador_com_registro_e_dll_parcial(self):
        # Registro com requires_runtime + DLL parcial: GC não remove o runtime.
        store.fetch_remote_manifest(
            base_url=self.servidor.base_url, root_dir=self.root)
        estado = {"schema": 1, "models": {
            "tagarela_int8": {
                "installed_at": "2026-12-11T00:00:00Z", "version": "1",
                "files": [{"name": "encoder.int8.onnx", "size": 8,
                           "sha256": "x"}],
                "requires_runtime": "sherpa_win_x64"}}}
        (self.root / "state.json").write_text(
            json.dumps(estado), encoding="utf-8")
        runtime_dir = self.root / "runtime" / store.RUNTIME_DIRNAME
        runtime_dir.mkdir(parents=True, exist_ok=True)
        # DLL parcialmente ausente: só 1 das 3 presentes.
        (runtime_dir / "sherpa-onnx-c-api.dll").write_bytes(b"0" * 16)
        self.assertFalse(store._runtime_installed(self.root))
        resultado = store.delete_model_files(
            "nemotron_1120ms_int8", root_dir=self.root)
        self.assertFalse(resultado["runtime_removed"])
        self.assertFalse(resultado.get("runtime_pending_restart"))
        self.assertTrue(runtime_dir.is_dir())
        # Cleanup também preserva: há usuário registrado.
        self.assertFalse(store.cleanup_pending_runtime(self.root))
        self.assertTrue(runtime_dir.is_dir())
        dados = json.loads(
            (self.root / "state.json").read_text(encoding="utf-8"))
        self.assertIn("tagarela_int8", dados.get("models", {}))

    def test_ensure_benchmark_audio_baixa_e_valida(self):
        caminho = store.ensure_benchmark_audio(
            manifest=self.manifesto, root_dir=self.root,
            base_url=self.servidor.base_url)
        self.assertTrue(caminho.is_file())
        self.assertEqual(
            caminho.stat().st_size,
            self.manifesto["benchmark"]["bench_10s"]["size"],
        )


class NormalizeSettingsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.env = patch.dict(os.environ, {"APPDATA": self.temp.name})
        self.env.start()
        self.addCleanup(self.env.stop)
        sys.path.insert(0, str(ROOT / "src"))
        import settings_store
        import providers
        self.settings_store = settings_store
        self.providers = providers

    def _fabricar_instalado(self, model_id: str, arquivos: list[str], tamanho: int = 16):
        from app_env import local_asr_dir
        raiz = local_asr_dir()
        estado = {"schema": 1, "models": {
            model_id: {
                "installed_at": "2026-12-11T00:00:00Z",
                "version": "1",
                "files": [{"name": n, "size": tamanho, "sha256": "x"} for n in arquivos],
                "requires_runtime": None,
            }
        }}
        (raiz / "state.json").parent.mkdir(parents=True, exist_ok=True)
        (raiz / "state.json").write_text(
            json.dumps(estado), encoding="utf-8")
        destino = raiz / "installed" / model_id
        destino.mkdir(parents=True, exist_ok=True)
        for nome in arquivos:
            (destino / nome).write_bytes(b"0" * tamanho)

    def test_migracao_herda_streaming_do_rest(self):
        limpo = self.settings_store.normalize_settings(
            {"transcription_server": "servidor"})
        self.assertEqual(limpo["transcription_streaming_server"], "servidor")

    def test_local_offline_ausente_e_preservado_sem_fallback_rede(self):
        # 3.1: modelo local selecionado mas desinstalado/ausente NÃO pode virar
        # "servidor" silenciosamente — o nome fica para a UI bloquear sem rede.
        limpo = self.settings_store.normalize_settings(
            {"transcription_server": "local_qualcomm_parakeet"})
        self.assertEqual(limpo["transcription_server"], "local_qualcomm_parakeet")
        selecionado = self.providers.selected_transcription_server(limpo)
        self.assertEqual(selecionado["name"], "local_qualcomm_parakeet")
        self.assertTrue(selecionado.get("is_local_asr"))

    def test_local_streaming_ausente_e_preservado(self):
        limpo = self.settings_store.normalize_settings(
            {"transcription_streaming_server": "local_nemotron_560ms"})
        self.assertEqual(limpo["transcription_streaming_server"],
                         "local_nemotron_560ms")
        selecionado = self.providers.selected_streaming_transcription_server(limpo)
        self.assertEqual(selecionado["name"], "local_nemotron_560ms")
        self.assertTrue(self.providers.is_local_asr_streaming_server(
            selecionado["name"]))
        via_streaming = self.providers.settings_for_streaming_transcription(limpo)
        self.assertEqual(via_streaming["transcription_server"],
                         "local_nemotron_560ms")

    def test_multi_preserva_local_offline_ausente(self):
        limpo = self.settings_store.normalize_settings(
            {"transcription_server": "servidor",
             "multi_transcription_models": ["local_qualcomm_parakeet", "servidor"]})
        self.assertIn("local_qualcomm_parakeet",
                      limpo["multi_transcription_models"])

    def test_refinamento_antigo_nao_substitui_rest(self):
        key = 'transcription_refinement_server'
        self.assertNotIn(key, self.providers.DEFAULT_SETTINGS)
        limpo = self.settings_store.normalize_settings(
            {'transcription_server': 'local_tagarela', key: 'servidor'})
        self.assertNotIn(key, limpo)
        self.assertEqual(limpo['transcription_server'], 'local_tagarela')

    def test_parakeet_v3_e_tagarela_coexistem_com_threads_separadas(self):
        limpo = self.settings_store.normalize_settings({
            "transcription_server": "local_parakeet_v3",
            "local_asr_model_threads": {
                "parakeet_v3_int8": 5, "tagarela_int8": 7},
        })
        self.assertEqual(limpo["transcription_server"], "local_parakeet_v3")
        self.assertEqual(limpo["local_asr_model_threads"], {
            "parakeet_v3_int8": 5, "tagarela_int8": 7})
        self.assertEqual(self.settings_store.local_asr_threads_for(
            limpo, "tagarela_int8", "offline"), 7)

    def test_migracao_streaming_via_arquivo_antigo(self):
        # 3.5: arquivo antigo sem a chave de streaming deve herdar o REST no
        # LOAD (não só no normalize direto).
        from app_env import settings_path
        caminho = settings_path()
        caminho.write_text(json.dumps({
            "transcription_server": self.providers.GROK_API_NAME,
            "grok_api_key": "xai-" + "x" * 80}), encoding="utf-8")
        limpo = self.settings_store.load_settings()
        self.assertEqual(limpo["transcription_server"],
                         self.providers.GROK_API_NAME)
        self.assertEqual(limpo["transcription_streaming_server"],
                         self.providers.GROK_API_NAME)

    def test_load_corrompido_recupera_bak_e_avisa(self):
        from app_env import settings_path
        caminho = settings_path()
        bak = caminho.with_name("settings.json.bak")
        bak.write_text(json.dumps(
            {"transcription_server": "local_qualcomm_parakeet",
             "police_name": "Recuperado"}), encoding="utf-8")
        caminho.write_text("{json truncado", encoding="utf-8")
        limpo, aviso = self.settings_store.load_settings_with_warning()
        self.assertIsNotNone(aviso)
        self.assertEqual(aviso["kind"], "corrupt")
        self.assertTrue(aviso["recovered_from_backup"])
        self.assertEqual(limpo["police_name"], "Recuperado")
        self.assertEqual(limpo["transcription_server"],
                         "local_qualcomm_parakeet")
        self.assertIs(self.settings_store.LAST_LOAD_WARNING, aviso)

    def test_load_corrompido_sem_bak_usa_defaults_e_preserva_copia(self):
        from app_env import settings_path
        caminho = settings_path()
        caminho.write_text("{json truncado", encoding="utf-8")
        limpo, aviso = self.settings_store.load_settings_with_warning()
        self.assertEqual(aviso["kind"], "corrupt")
        self.assertFalse(aviso["recovered_from_backup"])
        self.assertEqual(limpo["transcription_server"], "servidor")
        copia = caminho.with_name("settings.json.corrupt.bak")
        self.assertEqual(copia.read_text(encoding="utf-8"), "{json truncado")
        self.assertTrue(aviso["message"])

    def test_load_topo_nao_dict_e_corrupcao(self):
        from app_env import settings_path
        caminho = settings_path()
        caminho.write_text("[1, 2, 3]", encoding="utf-8")
        _limpo, aviso = self.settings_store.load_settings_with_warning()
        self.assertEqual(aviso["kind"], "invalid_shape")

    def test_save_atomico_guarda_bak_do_anterior(self):
        from app_env import settings_path
        caminho = settings_path()
        salvar = self.settings_store.save_settings
        salvar({"transcription_server": "servidor", "police_name": "Antes"})
        salvo = json.loads(caminho.read_text(encoding="utf-8"))
        self.assertEqual(salvo["police_name"], "Antes")
        salvar({"transcription_server": "servidor", "police_name": "Depois"})
        bak = json.loads(caminho.with_name("settings.json.bak").read_text(
            encoding="utf-8"))
        self.assertEqual(bak["police_name"], "Antes")
        restantes = [p.name for p in caminho.parent.iterdir()
                     if p.name.endswith(".tmp")]
        self.assertEqual(restantes, [])

    def test_categorias_providers_via_helper(self):
        resto = self.providers.read_rest_transcription_servers(
            installed_model_ids={"qualcomm_parakeet_p"})
        self.assertEqual(resto[0]["name"], "local_qualcomm_parakeet")
        streaming = self.providers.read_streaming_transcription_servers(
            installed_model_ids={"nemotron_560ms_int8", "nemotron_320ms_int8"})
        self.assertEqual([s["name"] for s in streaming[:2]],
                         ["local_nemotron_320ms", "local_nemotron_560ms"])

    def test_local_offline_instalado_e_mantido(self):
        self._fabricar_instalado(
            "qualcomm_parakeet_p", ["encoder.onnx"], tamanho=16)
        limpo = self.settings_store.normalize_settings(
            {"transcription_server": "local_qualcomm_parakeet"})
        self.assertEqual(
            limpo["transcription_server"], "local_qualcomm_parakeet")

    def test_parakeet_ptbr_30s_provider_e_settings_round_trip(self):
        arquivos = list(
            store.LOCAL_ASR_CATALOG["parakeet_ptbr_30s_int8"]["files"])
        self._fabricar_instalado(
            "parakeet_ptbr_30s_int8", arquivos, tamanho=16)
        limpo = self.settings_store.normalize_settings({
            "transcription_server": "local_parakeet_ptbr_30s",
            "multi_transcription_models": [
                "local_parakeet_ptbr_30s", "servidor"],
        })
        self.assertEqual(
            limpo["transcription_server"], "local_parakeet_ptbr_30s")
        self.assertIn(
            "local_parakeet_ptbr_30s",
            limpo["multi_transcription_models"],
        )
        selecionado = self.providers.selected_transcription_server(limpo)
        self.assertEqual(selecionado["name"], "local_parakeet_ptbr_30s")
        self.assertTrue(selecionado.get("is_local_asr"))
        self.assertEqual(
            self.providers.local_asr_model_id_for_server(
                "local_parakeet_ptbr_30s"),
            "parakeet_ptbr_30s_int8",
        )
        self.assertEqual(
            self.providers.transcription_server_label(
                {"name": "local_parakeet_ptbr_30s"}),
            "Local (Parakeet PT-BR 30s)",
        )

    def test_catalogo_e_providers_tem_os_mesmos_rotulos_offline(self):
        for servidor in self.providers.LOCAL_ASR_OFFLINE_NAMES:
            model_id = self.providers.LOCAL_ASR_MODEL_ID_BY_SERVER[servidor]
            with self.subTest(servidor=servidor):
                self.assertEqual(
                    self.providers.LOCAL_ASR_LABELS[servidor],
                    store.LOCAL_ASR_CATALOG[model_id]["selector_label"],
                )

    def test_streaming_nunca_entra_no_rest_e_multi_bloqueia_streaming(self):
        limpo = self.settings_store.normalize_settings(
            {"transcription_server": "local_nemotron_560ms",
             "transcription_streaming_server": "local_nemotron_560ms",
             "multi_transcription_models": ["local_nemotron_560ms", "servidor"]})
        self.assertEqual(limpo["transcription_server"], "servidor")
        self.assertNotIn("local_nemotron_560ms", limpo["multi_transcription_models"])

    def test_teto_de_threads_usa_nucleos_fisicos_mais_quatro(self):
        from app_env import max_local_asr_threads
        with patch('app_env.logical_cpu_count', return_value=36):
            for cores, teto in ((1, 5), (2, 6), (3, 7), (4, 8), (18, 22)):
                self.assertEqual(max_local_asr_threads(cores), teto)

    def test_clamp_das_threads(self):
        from app_env import max_local_asr_threads
        teto = max_local_asr_threads()
        limpo = self.settings_store.normalize_settings(
            {"local_asr_offline_threads": 99999, "local_asr_streaming_threads": 0})
        self.assertEqual(limpo["local_asr_offline_threads"], teto)
        self.assertEqual(limpo["local_asr_streaming_threads"], 1)


if __name__ == "__main__":
    unittest.main()
