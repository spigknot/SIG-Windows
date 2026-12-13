"""Motores de ASR local: frontend, tokenizer, costura, estabilizador e benchmark.

Tudo puro e determinístico, sem rede, sem DLL e sem áudio real: paridade das
regras (K1/W2/W2c, TDT, EstabilizaPalavra) e a lógica de recomendação.
"""
from __future__ import annotations

import ctypes
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import local_asr_engine as engine


def _janela(numero, fed, core, palavras):
    """Janela sintética: cada palavra vira 1 token '▁palavra' no frame dado."""
    tokens = []
    for frame, palavra in palavras:
        tokens.append({"id": 100 + frame, "frame": frame, "dur": 1,
                       "texto": "\u2581" + palavra})
    return {"janela": numero, "core": core, "fed": fed, "nv": 165,
            "mask_sum": 1320, "tokens": tokens,
            "teto_global": False, "n_steps": len(tokens), "n_forcados": 0}


@unittest.skipUnless(os.name == "nt", "carregador e bloqueio de DLL do Windows")
class SherpaRuntimeLifetimeTest(unittest.TestCase):
    def test_fechar_ultimo_engine_libera_runtime_para_exclusao(self):
        from local_asr_store import delete_model_files, runtime_install_dir

        # Uma DLL nativa real copiada para o runtime isolado. Só a API do
        # reconhecedor é simulada: o Windows carrega e bloqueia o arquivo.
        dll_origem = Path(os.environ["SystemRoot"]) / "System32" / "version.dll"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            runtime = runtime_install_dir(tmp)
            runtime.mkdir(parents=True)
            dll = runtime / "sherpa-onnx-c-api.dll"
            shutil.copyfile(dll_origem, dll)

            def configurar(lib):
                lib.SherpaOnnxCreateOfflineRecognizer = Mock(return_value=1)
                lib.SherpaOnnxDestroyOfflineRecognizer = Mock()

            with patch.object(engine, "_configure_offline_lib", configurar):
                with engine.SherpaOfflineParakeetEngine(model_dir=tmp, root_dir=tmp):
                    with engine.SherpaOfflineParakeetEngine(model_dir=tmp, root_dir=tmp):
                        pass
                    with self.assertRaises(PermissionError):
                        dll.unlink()
                info = delete_model_files("parakeet_v3_int8", root_dir=tmp)
                self.assertTrue(info["runtime_removed"])
                self.assertFalse(runtime.exists())


class FrontendTest(unittest.TestCase):
    def test_numpy_do_vad_deps_disponivel_sem_carregar_ort(self):
        with tempfile.TemporaryDirectory() as tmp:
            deps = Path(tmp) / "vad_deps"
            deps.mkdir()
            (deps / "numpy.py").write_text("VENDORED = True", encoding="utf-8")
            with patch.object(engine, "app_base_dir", return_value=Path(tmp)), \
                    patch.object(engine, "np", None), \
                    patch.object(engine, "_ort", None), \
                    patch.object(sys, "path", sys.path[:]), \
                    patch.dict(sys.modules):
                del sys.modules["numpy"]
                self.assertTrue(engine._numpy().VENDORED)
                self.assertIsNone(engine._ort)

    def test_shape_1320_e_sem_nan_nem_inf(self):
        fe = engine.ParakeetFrontend()
        for segundos in (1.0, 0.05, 0.01):
            n = int(16000 * segundos)
            wav = np.random.default_rng(7).standard_normal(n).astype(np.float32)
            feats, mask = fe(wav)
            with self.subTest(segundos=segundos):
                self.assertEqual(feats.shape, (1, 1320, 128))
                self.assertEqual(mask.shape, (1, 1320))
                self.assertTrue(np.all(np.isfinite(feats)))

    def test_silencio_e_clipe_minusculo(self):
        fe = engine.ParakeetFrontend()
        feats, _mask = fe(np.zeros(16000, dtype=np.float32))
        self.assertEqual(feats.shape, (1, 1320, 128))
        self.assertTrue(np.all(np.isfinite(feats)))
        feats, _mask = fe(np.zeros(100, dtype=np.float32))
        self.assertTrue(np.all(np.isfinite(feats)))

    def test_audio_vazio_nao_quebra(self):
        fe = engine.ParakeetFrontend()
        feats, mask = fe(np.zeros(0, dtype=np.float32))
        self.assertEqual(feats.shape, (1, 1320, 128))
        self.assertTrue(np.all(np.isfinite(feats)))


class TokenizerTest(unittest.TestCase):
    def test_decode_troca_marcador_por_espaco(self):
        tok = engine.MetaspaceTokenizer.__new__(engine.MetaspaceTokenizer)
        tok.vocab = ["<blk>", "a", "b", "\u2581ol\u00e1", "\u2581mundo"]
        texto = tok.decode_pieces(["\u2581ol\u00e1", "\u2581mundo"])
        self.assertEqual(texto, "olá mundo")

    def test_decode_descarta_especiais(self):
        tok = engine.MetaspaceTokenizer.__new__(engine.MetaspaceTokenizer)
        tok.vocab = ["<blk>", "x", "y", "\u2581a", "\u2581b"]
        self.assertEqual(tok.decode([0, 3, 2, 8192, 4]), "a b")

    def test_vocab_curto_e_rejeitado(self):
        import json
        import tempfile
        with tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", delete=False, encoding="utf-8") as tmp:
            json.dump({"model": {"vocab": [["a", 0]]}}, tmp)
            caminho = tmp.name
        try:
            with self.assertRaises(RuntimeError):
                engine.MetaspaceTokenizer(caminho)
        finally:
            Path(caminho).unlink(missing_ok=True)

    def test_formato_dict_do_nemo_e_aceito(self):
        import json
        import tempfile
        vocab = {f"tok{i}": i for i in range(8192)}
        vocab["\u2581ol\u00e1"] = 100
        with tempfile.NamedTemporaryFile(
                mode="w", suffix=".json", delete=False, encoding="utf-8") as tmp:
            json.dump({"model": {"vocab": vocab}}, tmp)
            caminho = tmp.name
        try:
            tok = engine.MetaspaceTokenizer(caminho)
            self.assertEqual(len(tok.vocab), 8192)
            self.assertEqual(tok.id_to_token(100), "\u2581ol\u00e1")
            self.assertEqual(tok.id_to_token(8192), "")
            self.assertEqual(tok.decode([100, 8192]), "olá")
        finally:
            Path(caminho).unlink(missing_ok=True)


class CosturaTest(unittest.TestCase):
    def _dados_w1(self):
        # Fronteira em 15000: "world" aparece nas duas janelas (~15 ms de
        # diferença); W1 mantém uma só ocorrência, sem duplicar.
        janelas = [
            _janela(0, (0, 20000), (0, 179040),
                    [(0, "hello"), (10, "world")]),
            _janela(1, (10000, 30000), (10000, 189040),
                    [(2, "world"), (8, "today")]),
        ]
        return {"fase_s": 0.0, "n_amostras": 30000, "janelas": janelas,
                "fronteiras": [0, 15000, 30000], "geometria": "K1",
                "laco": "corrigido"}

    def test_w2_dedup_sem_duplicar_palavra_da_fronteira(self):
        resultado = engine.costura_w2(self._dados_w1())
        textos = [p["texto_norm"] for p in resultado["palavras"]]
        self.assertEqual(textos.count("world"), 1)
        self.assertIn("hello", textos)
        self.assertIn("today", textos)

    def test_w2_mantem_ocorrencia_sem_duplicata(self):
        dados = self._dados_w1()
        dados["janelas"][1]["tokens"] = [
            {"id": 200, "frame": 8, "dur": 1, "texto": "\u2581today"}]
        resultado = engine.costura_w2(dados)
        textos = [p["texto_norm"] for p in resultado["palavras"]]
        self.assertIn("hello", textos)
        self.assertIn("today", textos)

    def test_w2c_cobre_lacuna_maior_que_meio_segundo(self):
        # Dono (janela 1) sem palavra em T=(30000,40000); a outra janela tem:
        # W2c insere com origem=cobertura, sem duplicar.
        janelas = [
            _janela(0, (0, 41000), (0, 179040),
                    [(20, "primeira"), (22, "segunda")]),
            _janela(1, (20000, 60000), (30000, 209040),
                    [(30, "distante")]),
        ]
        # start janela0: 0+20*1280=25600 (fora de T); ajustar para dentro:
        janelas[0]["tokens"] = [
            {"id": 1, "frame": 24, "dur": 1, "texto": "\u2581dentro"},
            {"id": 2, "frame": 26, "dur": 1, "texto": "\u2581lacuna"},
        ]
        janelas[1]["tokens"] = [
            {"id": 3, "frame": 30, "dur": 1, "texto": "\u2581distante"}]
        dados = {"fase_s": 0.0, "n_amostras": 60000, "janelas": janelas,
                 "fronteiras": [0, 25000, 60000], "geometria": "K1",
                 "laco": "corrigido"}
        w2 = engine.costura_w2(dados)
        w2c = engine.costura_w2c(dados)
        inseridas = [p for p in w2c["palavras"] if p.get("origem") == "cobertura"]
        self.assertTrue(inseridas, "W2c deveria cobrir a lacuna")
        textos = [p["texto_norm"] for p in w2c["palavras"]]
        for texto in {p["texto_norm"] for p in inseridas}:
            self.assertEqual(textos.count(texto), 1)
        starts = [p["start"] for p in w2c["palavras"]]
        self.assertEqual(starts, sorted(starts))
        self.assertGreaterEqual(len(w2c["palavras"]), len(w2["palavras"]))


class WordStabilizerTest(unittest.TestCase):
    def test_prefixo_monotonico_sem_retratacao(self):
        stab = engine.WordStabilizer()
        parciais = [
            "o laudo pericial",
            "o laudo pericial concluiu",
            "o laudo pericial concluiu que",
            "o laudo pericial concluiu que houve",
        ]
        vistos = []
        for parcial in parciais:
            estavel, _cauda = stab.update(parcial)
            vistos.append(estavel)
        for anterior, posterior in zip(vistos, vistos[1:]):
            self.assertTrue(
                not anterior or posterior == anterior
                or posterior.startswith(anterior + " "),
                f"prefixo retrocedeu: {anterior!r} -> {posterior!r}",
            )

    def test_promocao_so_apos_duas_parciais_iguais_e_nao_ultima(self):
        stab = engine.WordStabilizer()
        estavel, _cauda = stab.update("ataque de")
        self.assertEqual(estavel, "")
        estavel, _cauda = stab.update("ataque de fúria")
        # "ataque" e "de" repetem na mesma posição e não são a última: promovem.
        self.assertEqual(estavel, "ataque de")

    def test_finalize_incorpora_a_cauda(self):
        stab = engine.WordStabilizer()
        stab.update("o auto de")
        stab.update("o auto de prisão")
        self.assertEqual(stab.finalize("o auto de prisão em flagrante"),
                         "o auto de prisão em flagrante")


class StructsTest(unittest.TestCase):
    def test_offline_tem_640_bytes(self):
        self.assertEqual(
            ctypes.sizeof(engine.SherpaOnnxOfflineRecognizerConfig), 640)

    def test_online_tem_280_bytes(self):
        self.assertEqual(
            ctypes.sizeof(engine.SherpaOnnxOnlineRecognizerConfig), 280)


class RecomendacaoTest(unittest.TestCase):
    def test_offline_pc_forte_prefere_qualcomm(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 32.0,
                    "available_ram_gb": 20.0}
        resultados = [
            {"model_id": "qualcomm_parakeet_p", "threads": 7,
             "speed_x": 14.0, "rtf": 0.07},
            {"model_id": "parakeet_v3_int8", "threads": 7,
             "speed_x": 9.0, "rtf": 0.11},
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "qualcomm_parakeet_p")
        self.assertEqual(rec["recommended_server_name"], "local_qualcomm_parakeet")
        self.assertFalse(rec["needs_install"])

    def test_offline_escolhe_mais_rapido_medido_mesmo_com_ram_folgada(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 32,
                    "available_ram_gb": 20}
        resultados = [
            {"model_id": "qualcomm_parakeet_p", "threads": 7, "speed_x": 1},
            {"model_id": "parakeet_v3_int8", "threads": 4, "speed_x": 9},
        ]
        rec = engine.recommend_from_benchmark_results("offline", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "parakeet_v3_int8")
        self.assertEqual(rec["recommended_threads"], 4)

    def test_streaming_prefere_menos_threads_que_cumprem_o_prazo(self):
        resultados = [
            {"model_id": "nemotron_560ms_int8", "threads": 4, "speed_x": 2,
             "pct_on_time": 100, "chunk_p95_ms": 400},
            {"model_id": "nemotron_560ms_int8", "threads": 8, "speed_x": 5,
             "pct_on_time": 100, "chunk_p95_ms": 200},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", {"physical_cores": 8}, resultados)
        self.assertEqual(rec["recommended_threads"], 4)

    def test_offline_pc_fraco_prefere_parakeet_v3(self):
        hardware = {"physical_cores": 4, "total_ram_gb": 8.0,
                    "available_ram_gb": 2.0}
        resultados = [
            {"model_id": "qualcomm_parakeet_p", "threads": 3,
             "speed_x": 8.0, "rtf": 0.125},
            {"model_id": "parakeet_v3_int8", "threads": 3,
             "speed_x": 6.0, "rtf": 0.166},
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "parakeet_v3_int8")

    def test_offline_sem_modelo_recomenda_por_hardware(self):
        rec = engine.recommend_from_benchmark_results(
            "offline",
            {"physical_cores": 8, "total_ram_gb": 16.0, "available_ram_gb": 8.0},
            [],
        )
        self.assertEqual(rec["recommended_model_id"], "qualcomm_parakeet_p")
        self.assertTrue(rec["needs_install"])

    def test_streaming_560_no_prazo_e_preferido(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 16.0,
                    "available_ram_gb": 8.0}
        resultados = [
            {"model_id": "nemotron_560ms_int8", "threads": 7,
             "speed_x": 5.0, "rtf": 0.2,
             "pct_on_time": 100.0, "chunk_p95_ms": 300.0},
            {"model_id": "nemotron_1120ms_int8", "threads": 7,
             "speed_x": 6.0, "rtf": 0.16,
             "pct_on_time": 100.0, "chunk_p95_ms": 500.0},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "nemotron_560ms_int8")
        self.assertEqual(rec["recommended_server_name"], "local_nemotron_560ms")

    def test_streaming_320_no_prazo_e_preferido_quando_560_atrasa(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 16.0,
                    "available_ram_gb": 8.0}
        resultados = [
            {"model_id": "nemotron_560ms_int8", "threads": 7,
             "speed_x": 3.0, "rtf": 0.33,
             "pct_on_time": 95.0, "chunk_p95_ms": 700.0},
            {"model_id": "nemotron_1120ms_int8", "threads": 7,
             "speed_x": 6.0, "rtf": 0.16,
             "pct_on_time": 100.0, "chunk_p95_ms": 500.0},
            {"model_id": "nemotron_320ms_int8", "threads": 4,
             "speed_x": 4.0, "rtf": 0.25,
             "pct_on_time": 100.0, "chunk_p95_ms": 250.0},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "nemotron_320ms_int8")
        self.assertEqual(rec["recommended_server_name"], "local_nemotron_320ms")
        self.assertEqual(rec["recommended_threads"], 4)
        self.assertIn("320 ms", rec["reason"])

    def test_streaming_560_continua_preferido_quando_cumpre(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 16.0,
                    "available_ram_gb": 8.0}
        resultados = [
            {"model_id": "nemotron_560ms_int8", "threads": 4,
             "speed_x": 5.0, "rtf": 0.2,
             "pct_on_time": 100.0, "chunk_p95_ms": 300.0},
            {"model_id": "nemotron_320ms_int8", "threads": 4,
             "speed_x": 4.0, "rtf": 0.25,
             "pct_on_time": 100.0, "chunk_p95_ms": 250.0},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "nemotron_560ms_int8")

    def test_streaming_560_atrasado_cai_para_1120(self):
        hardware = {"physical_cores": 2, "total_ram_gb": 8.0,
                    "available_ram_gb": 4.0}
        resultados = [
            {"model_id": "nemotron_560ms_int8", "threads": 1,
             "speed_x": 1.5, "rtf": 0.66,
             "pct_on_time": 80.0, "chunk_p95_ms": 700.0},
            {"model_id": "nemotron_1120ms_int8", "threads": 1,
             "speed_x": 2.4, "rtf": 0.41,
             "pct_on_time": 100.0, "chunk_p95_ms": 900.0},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "nemotron_1120ms_int8")

    def test_streaming_so_560_atrasado_sugere_instalar_1120(self):
        hardware = {"physical_cores": 2, "total_ram_gb": 8.0,
                    "available_ram_gb": 4.0}
        resultados = [
            {"model_id": "nemotron_560ms_int8", "threads": 1,
             "speed_x": 1.5, "rtf": 0.66,
             "pct_on_time": 80.0, "chunk_p95_ms": 700.0},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "nemotron_1120ms_int8")
        self.assertTrue(rec["needs_install"])

    def test_threads_respeitam_nucleos_fisicos(self):
        hardware = {"physical_cores": 4, "total_ram_gb": 32.0,
                    "available_ram_gb": 20.0}
        resultados = [
            {"model_id": "qualcomm_parakeet_p", "threads": 3,
             "speed_x": 10.0, "rtf": 0.1},
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, resultados)
        self.assertLessEqual(rec["recommended_threads"], 4)

    def test_pontos_de_threads_comecam_em_1_e_vao_ate_nucleo_mais_4(self):
        self.assertEqual(engine.benchmark_thread_points(1), [1, 2, 4])
        self.assertEqual(engine.benchmark_thread_points(4), [1, 2, 4, 6, 8])
        self.assertEqual(engine.benchmark_thread_points(6),
                         [1, 2, 4, 6, 8, 10])
        self.assertEqual(engine.benchmark_thread_points(18),
                         [1, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20, 22])


class Secao2RecommendVelocidadeRealTest(unittest.TestCase):
    """Vacina 2.1: offline compara velocidades medidas; streaming 1120 atrasado."""

    def test_offline_v3_mais_rapido_vence_mesmo_com_ram_folgada_e_cita_velocidades(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 32.0,
                    "available_ram_gb": 20.0}
        resultados = [
            {"model_id": "qualcomm_parakeet_p", "threads": 7,
             "speed_x": 9.0, "rtf": 0.11},
            {"model_id": "parakeet_v3_int8", "threads": 7,
             "speed_x": 14.0, "rtf": 0.07},
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "parakeet_v3_int8")
        self.assertIn("14", rec["reason"])
        self.assertIn("9", rec["reason"])
        self.assertNotIn("Qualcomm é o mais rápido", rec["reason"])
        self.assertLessEqual(rec["recommended_threads"], 8)

    def test_offline_empate_tecnico_5porcento_prefere_qualcomm(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 32.0,
                    "available_ram_gb": 20.0}
        resultados = [
            {"model_id": "qualcomm_parakeet_p", "threads": 7,
             "speed_x": 10.0, "rtf": 0.10},
            {"model_id": "parakeet_v3_int8", "threads": 7,
             "speed_x": 10.4, "rtf": 0.096},
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "qualcomm_parakeet_p")

    def test_offline_considera_pontos_com_threads_acima_dos_fisicos(self):
        # Os pontos acima dos nucleos fisicos sao medidos de proposito
        # (nucleos+4): a comparacao deve usa-los, nao descarta-los.
        hardware = {"physical_cores": 4, "total_ram_gb": 32.0,
                    "available_ram_gb": 20.0}
        resultados = [
            {"model_id": "qualcomm_parakeet_p", "threads": 8,
             "speed_x": 20.0, "rtf": 0.05},
            {"model_id": "qualcomm_parakeet_p", "threads": 4,
             "speed_x": 5.0, "rtf": 0.20},
            {"model_id": "parakeet_v3_int8", "threads": 4,
             "speed_x": 7.0, "rtf": 0.14},
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "qualcomm_parakeet_p")
        self.assertEqual(rec["recommended_threads"], 8)

    def test_offline_recomenda_ponto_medido_acima_dos_fisicos_sem_clamp(self):
        hardware = {"physical_cores": 4, "total_ram_gb": 32.0,
                    "available_ram_gb": 20.0}
        resultados = [
            {"model_id": "qualcomm_parakeet_p", "threads": 8,
             "speed_x": 10.0, "rtf": 0.1},
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, resultados)
        self.assertEqual(rec["recommended_threads"], 8)

    def test_streaming_recomenda_ponto_valido_acima_dos_fisicos(self):
        hardware = {"physical_cores": 4, "total_ram_gb": 16.0,
                    "available_ram_gb": 8.0}
        resultados = [
            {"model_id": "nemotron_560ms_int8", "threads": 1,
             "speed_x": 1.0, "rtf": 1.0,
             "pct_on_time": 80.0, "chunk_p95_ms": 700.0},
            {"model_id": "nemotron_560ms_int8", "threads": 8,
             "speed_x": 3.0, "rtf": 0.33,
             "pct_on_time": 100.0, "chunk_p95_ms": 390.0},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "nemotron_560ms_int8")
        self.assertEqual(rec["recommended_threads"], 8)

    def test_todas_as_medicoes_falharam_nao_recomenda_modelo_algum(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 32.0,
                    "available_ram_gb": 20.0}
        falhas = [
            {"model_id": "qualcomm_parakeet_p", "threads": 2,
             "error": "boom"},
            {"model_id": "parakeet_v3_int8", "threads": 2,
             "error": "boom"},
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, [], failures=falhas)
        self.assertIsNone(rec["recommended_model_id"])
        self.assertIsNone(rec["recommended_server_name"])
        self.assertIsNone(rec["recommended_threads"])
        self.assertFalse(rec["needs_install"])
        self.assertIn("falharam", rec["reason"].lower())

    def test_streaming_1120_sem_medicao_valida_nao_e_recomendado(self):
        # N1120 instalado mas TODAS as medicoes dele falharam: nao pode ser
        # oferecido como instalado bom, nem virar sugestao de instalacao.
        hardware = {"physical_cores": 8, "total_ram_gb": 16.0,
                    "available_ram_gb": 8.0}
        resultados = [
            {"model_id": "nemotron_560ms_int8", "threads": 1,
             "speed_x": 1.5, "rtf": 0.66,
             "pct_on_time": 80.0, "chunk_p95_ms": 700.0},
        ]
        falhas = [
            {"model_id": "nemotron_1120ms_int8", "threads": 1,
             "error": "boom"},
            {"model_id": "nemotron_1120ms_int8", "threads": 2,
             "error": "boom"},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", hardware, resultados, failures=falhas)
        self.assertEqual(rec["recommended_model_id"], "nemotron_560ms_int8")
        self.assertEqual(rec["recommended_threads"], 1)
        self.assertFalse(rec["needs_install"])

    def test_streaming_1120_atrasado_escolhe_melhor_ponto_e_explica_atraso(self):
        hardware = {"physical_cores": 8, "total_ram_gb": 16.0,
                    "available_ram_gb": 8.0}
        resultados = [
            {"model_id": "nemotron_1120ms_int8", "threads": 1,
             "speed_x": 2.0, "rtf": 0.5,
             "pct_on_time": 80.0, "chunk_p95_ms": 1500.0},
            {"model_id": "nemotron_1120ms_int8", "threads": 2,
             "speed_x": 2.5, "rtf": 0.4,
             "pct_on_time": 85.0, "chunk_p95_ms": 1400.0},
        ]
        rec = engine.recommend_from_benchmark_results(
            "streaming", hardware, resultados)
        self.assertEqual(rec["recommended_model_id"], "nemotron_1120ms_int8")
        self.assertEqual(rec["recommended_threads"], 2)
        self.assertFalse(rec["needs_install"])
        self.assertIn("atraso", rec["reason"].lower())
        self.assertLessEqual(rec["recommended_threads"], 8)


class Secao2QualcommEngineTest(unittest.TestCase):
    """Vacina 2.2: close() zera referências; _decode_janela usa buffers contíguos."""

    def test_close_zera_encoder_decoder_joint_laco(self):
        eng = engine.QualcommParakeetEngine.__new__(
            engine.QualcommParakeetEngine)
        eng._sessions = [Mock(close=Mock()), Mock(close=Mock())]
        eng.encoder = Mock()
        eng.decoder = Mock()
        eng.joint = Mock()
        eng.laco = Mock()
        eng.close()
        self.assertIsNone(eng.encoder)
        self.assertIsNone(eng.decoder)
        self.assertIsNone(eng.joint)
        self.assertIsNone(eng.laco)
        self.assertEqual(eng._sessions, [])

    def test_decode_janela_passa_arrays_contiguos_com_dtypes(self):
        import numpy as _np
        eng = engine.QualcommParakeetEngine.__new__(
            engine.QualcommParakeetEngine)
        eng._np = _np
        eng.frontend = Mock(return_value=(
            _np.zeros((1, 10, 128), dtype=_np.float32),
            _np.ones((1, 10), dtype=_np.int32),
        ))
        capturado = {}

        def fake_run(nome):
            def _run(nada, feeds):
                capturado["feats"] = feeds["input_features"]
                capturado["mask"] = feeds["attention_mask"]
                return [_np.zeros((1, 165, 8198), dtype=_np.float32)]
            return _run

        eng.encoder = Mock()
        eng.encoder.run = fake_run("enc")
        eng.decoder = Mock()
        eng.joint = Mock()
        eng.joint.run = fake_run("joint")
        eng.laco = Mock()
        eng.laco.decode = Mock(return_value=([], {"steps": []}))
        eng.tokenizer = Mock()
        eng.tokenizer.id_to_token = Mock(return_value="")
        with patch.object(_np, "ascontiguousarray",
                          wraps=_np.ascontiguousarray) as spy:
            eng._decode_janela(_np.zeros(16000, dtype=_np.float32),
                               0, (0, 16000), (0, 16000))
            self.assertGreaterEqual(spy.call_count, 2)
        self.assertTrue(capturado["feats"].flags["C_CONTIGUOUS"])
        self.assertTrue(capturado["mask"].flags["C_CONTIGUOUS"])
        self.assertEqual(capturado["feats"].dtype, _np.float32)
        self.assertEqual(capturado["mask"].dtype, _np.int32)


class Secao2SherpaEnginesTest(unittest.TestCase):
    """Vacina 2.3: offline contíguo; streaming sem vazamento + reset()."""

    def _offline_engine_com_lib_mockada(self):
        eng = engine.SherpaOfflineParakeetEngine.__new__(
            engine.SherpaOfflineParakeetEngine)
        eng.lib = Mock()
        eng.recognizer = 1234
        eng._dll_directory = None
        return eng

    def test_offline_transcribe_pcm_usa_ascontiguousarray(self):
        import numpy as _np
        eng = self._offline_engine_com_lib_mockada()
        pcm_base = _np.arange(3200, dtype=_np.float32)
        pcm_nao_contiguo = pcm_base[::2]
        self.assertFalse(pcm_nao_contiguo.flags["C_CONTIGUOUS"])
        stream_fake = 999
        eng.lib.SherpaOnnxCreateOfflineStream = Mock(return_value=stream_fake)
        eng.lib.SherpaOnnxAcceptWaveformOffline = Mock()
        eng.lib.SherpaOnnxDecodeOfflineStream = Mock()
        raw_json = b'{"text": "ola mundo"}'

        def _fake_get(stream):
            buf = ctypes.create_string_buffer(raw_json)
            return ctypes.cast(buf, ctypes.c_void_p).value

        eng.lib.SherpaOnnxGetOfflineStreamResultAsJson = Mock(
            side_effect=lambda stream: 1)
        with patch.object(engine.ctypes, "string_at",
                          return_value=raw_json), \
                patch.object(_np, "ascontiguousarray",
                             wraps=_np.ascontiguousarray) as spy:
            texto = eng.transcribe_pcm(pcm_nao_contiguo)
            self.assertEqual(texto, "ola mundo")
            self.assertTrue(spy.called)

    def test_streaming_falha_no_stream_destroi_recognizer_antes_de_raise(self):
        with tempfile.TemporaryDirectory() as tmp:
            model_dir = Path(tmp)
            model_dir.mkdir(exist_ok=True)
            lib = Mock()
            lib.SherpaOnnxCreateOnlineRecognizer = Mock(return_value=777)
            lib.SherpaOnnxCreateOnlineStream = Mock(return_value=0)
            lib.SherpaOnnxDestroyOnlineRecognizer = Mock()
            with patch.object(engine, "_load_sherpa_lib",
                              return_value=(lib, None)), \
                    patch.object(engine.SherpaStreamingNemotronEngine,
                                 "close") as close_mock:
                with self.assertRaises(RuntimeError):
                    engine.SherpaStreamingNemotronEngine(
                        model_id="nemotron_560ms_int8", model_dir=str(model_dir),
                        threads=1, root_dir=tmp)
                lib.SherpaOnnxDestroyOnlineRecognizer.assert_called_once_with(777)
                close_mock.assert_called()

    def test_streaming_reset_reseta_estabilizador_e_buffer_mantendo_recognizer(self):
        inst = engine.SherpaStreamingNemotronEngine.__new__(
            engine.SherpaStreamingNemotronEngine)
        inst.lib = Mock()
        inst.recognizer = 555
        inst.stream = 111
        inst._dll_directory = None
        inst._closed = True
        inst.stabilizer = engine.WordStabilizer()
        inst.stabilizer.update("o laudo pericial concluiu")
        inst._buffer = bytearray(b"\x01\x02\x03")
        inst.lib.SherpaOnnxDestroyOnlineStream = Mock()
        inst.lib.SherpaOnnxCreateOnlineStream = Mock(return_value=222)
        inst.lib.SherpaOnnxOnlineStreamSetOption = Mock()
        inst.reset()
        self.assertEqual(inst.recognizer, 555)
        self.assertEqual(inst.stream, 222)
        inst.lib.SherpaOnnxDestroyOnlineStream.assert_called_once_with(111)
        inst.lib.SherpaOnnxOnlineStreamSetOption.assert_called_once_with(
            222, b"language", b"pt-BR")
        self.assertEqual(inst.stabilizer.stable_text, "")
        self.assertEqual(inst.stabilizer.tail_text, "")
        self.assertEqual(bytes(inst._buffer), b"")
        self.assertFalse(inst._closed)


class Secao2BenchmarkTest(unittest.TestCase):
    """Vacina 2.4: duração real do WAV; offline com gc; streaming usa reset()."""

    def _wav_2s(self, caminho: Path):
        import wave as _wave
        import struct as _struct
        n = 16000 * 2
        with _wave.open(str(caminho), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(_struct.pack("<" + "h" * n, *([0] * n)))

    def test_offline_usa_duracao_real_do_wav(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)
            fake = Mock()
            fake.transcribe_wav = Mock(return_value="texto")
            fake.close = Mock()
            # load 0.1s, medição 0.5s sobre WAV de 2.0s => speed 4.0 (não 20.0)
            relogio = iter([100.0, 100.1, 200.0, 200.5])
            with patch.object(engine, "installed_model_ids",
                              return_value={"qualcomm_parakeet_p"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 32.0,
                                               "available_ram_gb": 20.0}), \
                    patch.object(engine, "create_local_offline_engine",
                                 return_value=fake) as _cria, \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[4]), \
                    patch.object(engine.time, "perf_counter",
                                 side_effect=lambda: next(relogio)):
                saida = engine.run_local_asr_benchmark("offline", wav,
                                                       root_dir=tmp)
            ponto = saida["results"][0]
            self.assertAlmostEqual(ponto["elapsed_s"], 0.5, places=2)
            self.assertAlmostEqual(ponto["speed_x"], 4.0, places=2)
            self.assertAlmostEqual(ponto["rtf"], 0.25, places=2)

    def test_offline_libera_memoria_com_gc_entre_pontos(self):
        import gc as _gc
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)
            fake = Mock()
            fake.transcribe_wav = Mock(return_value="t")
            fake.close = Mock()
            with patch.object(engine, "installed_model_ids",
                              return_value={"qualcomm_parakeet_p"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 32.0,
                                               "available_ram_gb": 20.0}), \
                    patch.object(engine, "create_local_offline_engine",
                                 return_value=fake), \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[4]), \
                    patch.object(_gc, "collect",
                                 wraps=_gc.collect) as spy_gc:
                engine.run_local_asr_benchmark("offline", wav, root_dir=tmp)
                self.assertTrue(spy_gc.called)
            fake.close.assert_called()

    def test_streaming_warmup_usa_reset_sem_reinstanciar(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)
            instanciacoes = []

            class FakeStreamEngine:
                def __init__(self, *a, **k):
                    self.chunk_samples = 8960
                    self.chunk_ms = 560
                    self.closed = False
                    self.reset_calls = 0
                    self.finish_calls = 0
                    instanciacoes.append(self)

                def accept_pcm_bytes(self, dados):
                    return ("", "")

                def reset(self):
                    self.reset_calls += 1
                    for inst in instanciacoes:
                        inst._reset_total = getattr(inst, "_reset_total",
                                                    0) + 1

                def finish(self):
                    self.finish_calls += 1
                    return "final"

                def close(self):
                    self.closed = True

            with patch.object(engine, "installed_model_ids",
                              return_value={"nemotron_560ms_int8"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 16.0,
                                               "available_ram_gb": 8.0}), \
                    patch.object(engine, "SherpaStreamingNemotronEngine",
                                 FakeStreamEngine), \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[4]):
                engine.run_local_asr_benchmark("streaming", wav,
                                               root_dir=tmp)
            self.assertEqual(len(instanciacoes), 1)
            self.assertEqual(instanciacoes[0].reset_calls, 1)
            self.assertEqual(instanciacoes[0].finish_calls, 1)

    def test_progress_detail_emite_inicio_e_cada_ponto_em_ordem(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)
            fake = Mock()
            fake.transcribe_wav = Mock(return_value="texto")
            fake.close = Mock()
            eventos = []
            with patch.object(engine, "installed_model_ids",
                              return_value={"qualcomm_parakeet_p",
                                            "parakeet_v3_int8"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 32.0,
                                               "available_ram_gb": 20.0}), \
                    patch.object(engine, "create_local_offline_engine",
                                 return_value=fake), \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[4, 8]):
                engine.run_local_asr_benchmark(
                    "offline", wav, root_dir=tmp,
                    progress_detail_cb=eventos.append)
            sequencia = [(e["tipo"], e.get("model_id"), e.get("done"),
                          e.get("total")) for e in eventos]
            self.assertEqual(sequencia, [
                ("inicio", None, None, None),
                ("progresso", "qualcomm_parakeet_p", 0, 2),
                ("progresso", "qualcomm_parakeet_p", 1, 2),
                ("progresso", "qualcomm_parakeet_p", 2, 2),
                ("progresso", "parakeet_v3_int8", 0, 2),
                ("progresso", "parakeet_v3_int8", 1, 2),
                ("progresso", "parakeet_v3_int8", 2, 2),
            ])
            self.assertEqual(eventos[0]["modelos"],
                             ["qualcomm_parakeet_p", "parakeet_v3_int8"])
            self.assertEqual(eventos[0]["pontos"], [4, 8])

    def test_falha_isolada_vai_para_failures_e_progresso_continua(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)

            class FakeOfflineEngine:
                def __init__(self, model_id, threads):
                    self.model_id = model_id
                    self.threads = threads

                def transcribe_wav(self, caminho, cancel_event=None):
                    if (self.model_id == "qualcomm_parakeet_p"
                            and self.threads == 2):
                        raise RuntimeError("boom qualcomm 2")
                    return "texto"

                def close(self):
                    pass

            def _cria(model_id, threads=8, root_dir=None):
                return FakeOfflineEngine(model_id, threads)

            eventos = []
            with patch.object(engine, "installed_model_ids",
                              return_value={"qualcomm_parakeet_p",
                                            "parakeet_v3_int8"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 32.0,
                                               "available_ram_gb": 20.0}), \
                    patch.object(engine, "create_local_offline_engine",
                                 side_effect=_cria), \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[2, 4]):
                saida = engine.run_local_asr_benchmark(
                    "offline", wav, root_dir=tmp,
                    progress_detail_cb=eventos.append)
            # results: somente pontos validos (a falha nao vira resultado)
            self.assertEqual(
                [(r["model_id"], r["threads"]) for r in saida["results"]],
                [("qualcomm_parakeet_p", 4),
                 ("parakeet_v3_int8", 2), ("parakeet_v3_int8", 4)])
            # failures: dicts model_id/threads/error
            self.assertEqual(saida["failures"], [
                {"model_id": "qualcomm_parakeet_p", "threads": 2,
                 "error": "boom qualcomm 2"},
            ])
            # progresso: done inclui a falha (qualcomm chega a 2 mesmo falhando)
            sequencia = [(e.get("model_id"), e.get("done"))
                         for e in eventos if e["tipo"] == "progresso"]
            self.assertEqual(sequencia, [
                ("qualcomm_parakeet_p", 0), ("qualcomm_parakeet_p", 1),
                ("qualcomm_parakeet_p", 2),
                ("parakeet_v3_int8", 0), ("parakeet_v3_int8", 1),
                ("parakeet_v3_int8", 2),
            ])

    def test_cancelamento_no_warmup_streaming_interrompe_sem_reiniciar(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)
            cancel = engine.threading.Event()
            chamadas = {"accept": 0, "reset": 0}

            class FakeStreamEngine:
                def __init__(self, *a, **k):
                    self.chunk_samples = 8960
                    self.chunk_ms = 560

                def accept_pcm_bytes(self, dados):
                    chamadas["accept"] += 1
                    cancel.set()
                    return ("", "")

                def reset(self):
                    chamadas["reset"] += 1

                def finish(self):
                    return "final"

                def close(self):
                    pass

            with patch.object(engine, "installed_model_ids",
                              return_value={"nemotron_560ms_int8"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 16.0,
                                               "available_ram_gb": 8.0}), \
                    patch.object(engine, "SherpaStreamingNemotronEngine",
                                 FakeStreamEngine), \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[4]):
                with self.assertRaises(engine.Cancelled):
                    engine.run_local_asr_benchmark(
                        "streaming", wav, root_dir=tmp, cancel_event=cancel)
            # interrompe ja no warm-up: so o 1o chunk foi aceito
            self.assertEqual(chamadas["accept"], 1)
            self.assertEqual(chamadas["reset"], 0)

    def test_todas_as_medicoes_falharem_nao_inventa_recomendacao(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)

            class FakeOfflineEngine:
                def transcribe_wav(self, caminho, cancel_event=None):
                    raise RuntimeError("engine quebrada")

                def close(self):
                    pass

            with patch.object(engine, "installed_model_ids",
                              return_value={"parakeet_v3_int8"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 32.0,
                                               "available_ram_gb": 20.0}), \
                    patch.object(engine, "create_local_offline_engine",
                                 return_value=FakeOfflineEngine()), \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[2, 4]):
                saida = engine.run_local_asr_benchmark("offline", wav,
                                                       root_dir=tmp)
            self.assertEqual(saida["results"], [])
            self.assertEqual(len(saida["failures"]), 2)
            rec = saida["recommendation"]
            self.assertIsNone(rec["recommended_model_id"])
            self.assertIsNone(rec["recommended_threads"])
            self.assertFalse(rec["needs_install"])

    def test_cancelamento_apos_ultima_medicao_interrompe(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)
            cancel = engine.threading.Event()
            feitas = {"n": 0}

            class FakeOfflineEngine:
                def transcribe_wav(self, caminho, cancel_event=None):
                    feitas["n"] += 1
                    if feitas["n"] == 2:  # medicao (apos warm-up) do unico ponto
                        cancel.set()
                    return "texto"

                def close(self):
                    pass

            with patch.object(engine, "installed_model_ids",
                              return_value={"parakeet_v3_int8"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 32.0,
                                               "available_ram_gb": 20.0}), \
                    patch.object(engine, "create_local_offline_engine",
                                 return_value=FakeOfflineEngine()), \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[4]):
                with self.assertRaises(engine.Cancelled):
                    engine.run_local_asr_benchmark(
                        "offline", wav, root_dir=tmp, cancel_event=cancel)

    def _streaming_fake(self, cancel, ao_aceitar=None):
        estado = {"accept": 0, "reset": 0, "finish": 0, "closed": False}

        class FakeStreamEngine:
            def __init__(self, *a, **k):
                self.chunk_samples = 8960
                self.chunk_ms = 560
                estado["inst"] = self

            def accept_pcm_bytes(self, dados):
                estado["accept"] += 1
                if ao_aceitar is not None:
                    ao_aceitar(estado["accept"])
                return ("", "")

            def reset(self):
                estado["reset"] += 1

            def finish(self):
                estado["finish"] += 1
                return "final"

            def close(self):
                estado["closed"] = True

        return FakeStreamEngine, estado

    def _run_streaming_fake(self, tmp, fake_cls, cancel):
        wav = Path(tmp) / "bench.wav"
        self._wav_2s(wav)
        with patch.object(engine, "installed_model_ids",
                          return_value={"nemotron_560ms_int8"}), \
                patch.object(engine, "_hardware_info",
                             return_value={"physical_cores": 8,
                                           "logical_cores": 8,
                                           "total_ram_gb": 16.0,
                                           "available_ram_gb": 8.0}), \
                patch.object(engine, "SherpaStreamingNemotronEngine",
                             fake_cls), \
                patch.object(engine, "benchmark_thread_points",
                             return_value=[4]):
            return engine.run_local_asr_benchmark(
                "streaming", wav, root_dir=tmp, cancel_event=cancel)

    def test_cancelamento_ao_carregar_fecha_engine_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "bench.wav"
            self._wav_2s(wav)
            cancel = engine.threading.Event()
            fechada = {"close": False}

            class FakeOfflineEngine:
                def transcribe_wav(self, caminho, cancel_event=None):
                    return "texto"

                def close(self):
                    fechada["close"] = True

            def _cria(model_id, threads=8, root_dir=None):
                cancel.set()
                return FakeOfflineEngine()

            with patch.object(engine, "installed_model_ids",
                              return_value={"parakeet_v3_int8"}), \
                    patch.object(engine, "_hardware_info",
                                 return_value={"physical_cores": 8,
                                               "logical_cores": 8,
                                               "total_ram_gb": 32.0,
                                               "available_ram_gb": 20.0}), \
                    patch.object(engine, "create_local_offline_engine",
                                 side_effect=_cria), \
                    patch.object(engine, "benchmark_thread_points",
                                 return_value=[4]):
                with self.assertRaises(engine.Cancelled):
                    engine.run_local_asr_benchmark(
                        "offline", wav, root_dir=tmp, cancel_event=cancel)
            self.assertTrue(fechada["close"])

    def test_cancelamento_ao_carregar_fecha_engine_streaming(self):
        with tempfile.TemporaryDirectory() as tmp:
            cancel = engine.threading.Event()
            fake_cls, estado = self._streaming_fake(cancel)

            class CancelaNoLoad(fake_cls):
                def __init__(self, *a, **k):
                    super().__init__(*a, **k)
                    cancel.set()

            with self.assertRaises(engine.Cancelled):
                self._run_streaming_fake(tmp, CancelaNoLoad, cancel)
            self.assertTrue(estado["closed"])

    def test_cancelamento_apos_warmup_nao_reseta_nem_mede(self):
        with tempfile.TemporaryDirectory() as tmp:
            cancel = engine.threading.Event()
            # WAV de 2 s / chunks de 8960 amostras = 4 chunks de warm-up;
            # cancela no ultimo chunk do warm-up.
            def ao_aceitar(n):
                if n == 4:
                    cancel.set()

            fake_cls, estado = self._streaming_fake(cancel, ao_aceitar)
            with self.assertRaises(engine.Cancelled):
                self._run_streaming_fake(tmp, fake_cls, cancel)
            self.assertEqual(estado["reset"], 0)
            self.assertEqual(estado["finish"], 0)
            self.assertTrue(estado["closed"])

    def test_cancelamento_antes_do_finish_nao_finaliza(self):
        with tempfile.TemporaryDirectory() as tmp:
            cancel = engine.threading.Event()
            # 4 chunks de warm-up + 4 de medicao; cancela no ultimo da medicao.
            def ao_aceitar(n):
                if n == 8:
                    cancel.set()

            fake_cls, estado = self._streaming_fake(cancel, ao_aceitar)
            with self.assertRaises(engine.Cancelled):
                self._run_streaming_fake(tmp, fake_cls, cancel)
            self.assertEqual(estado["finish"], 0)
            self.assertTrue(estado["closed"])


class Secao2ValidateRuntimeTest(unittest.TestCase):
    """Vacina 2.5: validate_installed_model_runtime()."""

    def test_existe_e_exportado(self):
        self.assertTrue(callable(engine.validate_installed_model_runtime))

    def test_qualcomm_falha_sem_onnx(self):
        with tempfile.TemporaryDirectory() as tmp:
            alvo = Path(tmp)
            (alvo / "tokenizer.json").write_text(
                '{"model": {"vocab": []}}', encoding="utf-8")
            with patch.object(engine, "_ensure_ort_dependencies",
                              return_value=Mock()):
                with self.assertRaises(RuntimeError):
                    engine.validate_installed_model_runtime(
                        "qualcomm_parakeet_p", alvo, root_dir=tmp)

    def test_qualcomm_tokenizer_invalido_falha_rapido(self):
        import json as _json
        with tempfile.TemporaryDirectory() as tmp:
            alvo = Path(tmp)
            for nome in ("encoder.onnx", "decoder.onnx", "joint.onnx"):
                (alvo / nome).write_bytes(b"fake")
            (alvo / "tokenizer.json").write_text(
                _json.dumps({"model": {"vocab": [["a", 0]]}}),
                encoding="utf-8")
            with patch.object(engine, "_ensure_ort_dependencies",
                              return_value=Mock()):
                with self.assertRaises(RuntimeError):
                    engine.validate_installed_model_runtime(
                        "qualcomm_parakeet_p", alvo, root_dir=tmp)

    def test_sherpa_tokens_vazio_falha(self):
        with tempfile.TemporaryDirectory() as tmp:
            alvo = Path(tmp)
            (alvo / "tokens.txt").write_text("   \n", encoding="utf-8")
            lib = Mock()
            lib.SherpaOnnxCreateOfflineRecognizer = Mock()
            with patch.object(engine, "_load_sherpa_lib",
                              return_value=(lib, None)), \
                    patch.object(engine, "_release_sherpa_lib"):
                with self.assertRaises(RuntimeError):
                    engine.validate_installed_model_runtime(
                        "parakeet_v3_int8", alvo, root_dir=tmp)

    def test_sherpa_streaming_simbolo_ausente_falha(self):
        with tempfile.TemporaryDirectory() as tmp:
            alvo = Path(tmp)
            (alvo / "tokens.txt").write_text("a\nb\n", encoding="utf-8")
            lib = Mock(spec=[])
            with patch.object(engine, "_load_sherpa_lib",
                              return_value=(lib, None)), \
                    patch.object(engine, "_release_sherpa_lib"):
                with self.assertRaises(RuntimeError):
                    engine.validate_installed_model_runtime(
                        "nemotron_560ms_int8", alvo, root_dir=tmp)


class OrtNemoTdtEngineTest(unittest.TestCase):
    """Motor onnx-asr fundido: TDT, janelas de 30 s, dispatch e validação."""

    @staticmethod
    def _logits(np_, token, duracao, vocab_size=4, duracoes=5):
        valores = np_.full(vocab_size + duracoes, -10.0, dtype=np_.float32)
        valores[int(token)] = 10.0
        valores[vocab_size + int(duracao)] = 10.0
        return valores

    def _engine_fake(self, np_):
        eng = engine.OrtNemoTdtParakeetEngine.__new__(
            engine.OrtNemoTdtParakeetEngine)
        eng._np = np_
        eng.vocab = ("<unk>", " a", " b", "<blk>")
        eng.vocab_size = 4
        eng.blank_id = 3
        eng.max_tokens_per_frame = 2
        eng._estado_inicial = lambda: ("estado", -1)
        eng.last_steps = []
        eng.last_windows = []
        return eng

    def test_loop_tdt_fundido_guarda_duracao_zero_e_avanca(self):
        import numpy as np_
        eng = self._engine_fake(np_)
        chamadas = []
        roteiro = [
            (1, 0, ("estado", 0)),
            (2, 0, ("estado", 1)),
            (3, 1, ("estado", 2)),
        ]

        def passo(frame, token, estado):
            chamadas.append((frame, token, estado))
            tok, dur, novo = roteiro[len(chamadas) - 1]
            return self._logits(np_, tok, dur), novo

        eng._passo_decoder = passo
        resultado = eng._decode_tdt(np_.zeros((2, 4)), 2)
        self.assertEqual(resultado["ids"], [1, 2])
        self.assertEqual([s["frame"] for s in resultado["steps"]], [0, 0, 1])
        self.assertTrue(resultado["steps"][1]["avancou_forcado"])
        self.assertFalse(resultado["steps"][2]["avancou_forcado"])
        self.assertEqual(chamadas[1][1], 1)
        self.assertEqual(chamadas[2][1], 2)

    def test_cancelamento_dentro_do_loop_tdt(self):
        import threading
        import numpy as np_
        from domain_models import Cancelled
        eng = self._engine_fake(np_)
        cancel = threading.Event()

        def passo(_frame, _token, estado):
            cancel.set()
            return self._logits(np_, 1, 0), estado

        eng._passo_decoder = passo
        with self.assertRaises(Cancelled):
            eng._decode_tdt(np_.zeros((1, 4)), 1, cancel)

    def test_janelas_30s_sem_sobreposicao_nem_duplicacao(self):
        import numpy as np_
        total = 35 * engine.SR
        janelas = engine.planeja_janelas_nemo_tdt(
            total, np_.ones(total, dtype=np_.float32))
        self.assertGreaterEqual(len(janelas), 2)
        self.assertEqual(janelas[0][0], 0)
        self.assertEqual(janelas[-1][1], total)
        for anterior, atual in zip(janelas, janelas[1:]):
            self.assertEqual(anterior[1], atual[0])
        for inicio, fim in janelas:
            self.assertLessEqual(fim - inicio, engine.NEMO_TDT_MAX_SAMPLES)

        eng = self._engine_fake(np_)
        vistos = []

        def nucleo(pcm, cancel_event=None):
            vistos.append(len(pcm))
            return {"texto": "bloco", "steps": []}

        eng._transcrever_nucleo = nucleo
        texto = eng.transcribe_pcm(np_.ones(total, dtype=np_.float32))
        self.assertEqual(sum(vistos), total)
        self.assertEqual(len(vistos), len(janelas))
        self.assertEqual(texto, "bloco bloco")

    def test_dispatch_ort_nemo_tdt_e_motor_desconhecido(self):
        entrada = {"category": "offline", "engine": "ort_nemo_tdt"}
        sentinela = object()
        with patch.object(engine, "catalog_entry", return_value=entrada), \
                patch.object(engine, "OrtNemoTdtParakeetEngine",
                             return_value=sentinela) as fabrica:
            self.assertIs(
                engine.create_local_offline_engine(
                    "parakeet_ptbr_30s_int8", threads=3),
                sentinela,
            )
            fabrica.assert_called_once_with(
                "parakeet_ptbr_30s_int8", threads=3, root_dir=None)
        with patch.object(
                engine, "catalog_entry",
                return_value={"category": "offline", "engine": "outro"}):
            with self.assertRaises(RuntimeError):
                engine.create_local_offline_engine("desconhecido")

    def test_close_e_idempotente(self):
        eng = engine.OrtNemoTdtParakeetEngine.__new__(
            engine.OrtNemoTdtParakeetEngine)
        eng._sessions = [Mock(), Mock()]
        eng.preprocessor = Mock()
        eng.encoder = Mock()
        eng.decoder_joint = Mock()
        eng.close()
        eng.close()
        self.assertEqual(eng._sessions, [])
        self.assertIsNone(eng.preprocessor)
        self.assertIsNone(eng.encoder)
        self.assertIsNone(eng.decoder_joint)

    def _preencher_modelo_valido(self, alvo: Path):
        for nome in engine.LOCAL_ASR_CATALOG["parakeet_ptbr_30s_int8"]["files"]:
            (alvo / nome).write_bytes(b"onnx")
        (alvo / "config.json").write_text(json.dumps({
            "model_type": "nemo-conformer-tdt",
            "features_size": 128,
            "subsampling_factor": 8,
        }), encoding="utf-8")
        (alvo / "vocab.txt").write_text(
            "<unk> 0\n a 1\n<blk> 2\n", encoding="utf-8")

    @staticmethod
    def _ort_fake(sessoes):
        ort = Mock()
        ort.SessionOptions.return_value = Mock(
            intra_op_num_threads=0, inter_op_num_threads=0)
        ort.InferenceSession.side_effect = sessoes
        return ort

    def test_validate_ort_nemo_tdt_sucesso(self):
        with tempfile.TemporaryDirectory() as tmp:
            alvo = Path(tmp)
            self._preencher_modelo_valido(alvo)
            sessoes = [Mock(), Mock(), Mock()]
            ort = self._ort_fake(sessoes)
            with patch.object(engine, "_ensure_ort_dependencies",
                              return_value=ort):
                engine.validate_installed_model_runtime(
                    "parakeet_ptbr_30s_int8", alvo, root_dir=tmp)
            self.assertEqual(ort.InferenceSession.call_count, 3)

    def test_validate_ort_nemo_tdt_arquivo_ausente_falha(self):
        with tempfile.TemporaryDirectory() as tmp:
            alvo = Path(tmp)
            self._preencher_modelo_valido(alvo)
            (alvo / "nemo128.onnx").unlink()
            with patch.object(engine, "_ensure_ort_dependencies",
                              return_value=self._ort_fake([])):
                with self.assertRaisesRegex(RuntimeError, "incompleto"):
                    engine.validate_installed_model_runtime(
                        "parakeet_ptbr_30s_int8", alvo, root_dir=tmp)

    def test_validate_ort_nemo_tdt_onnx_corrompido_falha(self):
        with tempfile.TemporaryDirectory() as tmp:
            alvo = Path(tmp)
            self._preencher_modelo_valido(alvo)
            ort = self._ort_fake([Mock(), RuntimeError("grafo inválido")])
            with patch.object(engine, "_ensure_ort_dependencies",
                              return_value=ort):
                with self.assertRaisesRegex(RuntimeError, "inválido"):
                    engine.validate_installed_model_runtime(
                        "parakeet_ptbr_30s_int8", alvo, root_dir=tmp)

    def test_validate_ort_nemo_tdt_vocab_sem_blank_falha(self):
        with tempfile.TemporaryDirectory() as tmp:
            alvo = Path(tmp)
            self._preencher_modelo_valido(alvo)
            (alvo / "vocab.txt").write_text("<unk> 0\n a 1\n", encoding="utf-8")
            with patch.object(engine, "_ensure_ort_dependencies",
                              return_value=self._ort_fake([])):
                with self.assertRaisesRegex(RuntimeError, "blk"):
                    engine.validate_installed_model_runtime(
                        "parakeet_ptbr_30s_int8", alvo, root_dir=tmp)


class RecomendacaoNModelosTest(unittest.TestCase):
    """Recomendação offline para 1, 2, 3+ modelos, RAM e desempate de 5%."""

    hardware_alto = {
        "physical_cores": 8, "total_ram_gb": 32.0,
        "available_ram_gb": 20.0,
    }

    @staticmethod
    def _r(model_id, threads, speed):
        return {
            "model_id": model_id, "threads": threads,
            "speed_x": speed, "rtf": round(1.0 / speed, 4),
        }

    def test_tres_modelos_escolhe_mais_rapido_e_cita_todos(self):
        resultados = [
            self._r("qualcomm_parakeet_p", 7, 10.0),
            self._r("parakeet_v3_int8", 7, 8.0),
            self._r("parakeet_ptbr_30s_int8", 4, 14.0),
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", self.hardware_alto, resultados)
        self.assertEqual(
            rec["recommended_model_id"], "parakeet_ptbr_30s_int8")
        self.assertEqual(
            rec["recommended_server_name"], "local_parakeet_ptbr_30s")
        self.assertEqual(rec["recommended_threads"], 4)
        for nome in ("Qualcomm", "Parakeet v3", "Parakeet PT-BR 30s"):
            self.assertIn(nome, rec["reason"])

    def test_ram_baixa_prioriza_leves_e_desempate_de_5_porcento(self):
        hardware = {
            "physical_cores": 8, "total_ram_gb": 8.0,
            "available_ram_gb": 2.0,
        }
        resultados = [
            self._r("qualcomm_parakeet_p", 7, 20.0),
            self._r("parakeet_v3_int8", 7, 9.0),
            self._r("parakeet_ptbr_30s_int8", 4, 9.4),
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", hardware, resultados)
        self.assertEqual(
            rec["recommended_model_id"], "parakeet_ptbr_30s_int8")
        self.assertIn("RAM baixa", rec["reason"])
        self.assertIn("Qualcomm", rec["reason"])
        self.assertIn("Parakeet v3", rec["reason"])

    def test_empate_tres_modelos_e_deterministico(self):
        base = [
            self._r("qualcomm_parakeet_p", 7, 10.0),
            self._r("parakeet_v3_int8", 7, 10.4),
            self._r("parakeet_ptbr_30s_int8", 7, 10.3),
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", self.hardware_alto, base)
        self.assertEqual(rec["recommended_model_id"], "qualcomm_parakeet_p")
        self.assertIn("Empate técnico", rec["reason"])
        sem_qualcomm = [
            item for item in base
            if item["model_id"] != "qualcomm_parakeet_p"
        ]
        rec2 = engine.recommend_from_benchmark_results(
            "offline", self.hardware_alto, sem_qualcomm)
        self.assertEqual(
            rec2["recommended_model_id"], "parakeet_ptbr_30s_int8")

    def test_threads_do_novo_modelo_usam_tolerancia_de_10_porcento(self):
        resultados = [
            self._r("parakeet_ptbr_30s_int8", 2, 5.0),
            self._r("parakeet_ptbr_30s_int8", 4, 10.0),
            self._r("parakeet_ptbr_30s_int8", 8, 10.5),
        ]
        rec = engine.recommend_from_benchmark_results(
            "offline", self.hardware_alto, resultados)
        self.assertEqual(rec["recommended_model_id"], "parakeet_ptbr_30s_int8")
        self.assertEqual(rec["recommended_threads"], 4)


if __name__ == "__main__":
    unittest.main()
