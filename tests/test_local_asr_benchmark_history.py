"""Vacinas da persistência do benchmark de ASR local (área F).

Cobre src/local_asr_benchmark_history.py: gravação por categoria com
substituição só no novo benchmark concluído, sobrevivência a JSON corrompido,
sanitização de entradas malformadas e compatibilidade de hardware. Zero Tk.
"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import local_asr_benchmark_history as hist
from local_asr_benchmark_history import (
    BENCHMARK_HISTORY_FILENAME,
    current_benchmark_hardware,
    format_history_timestamp,
    hardware_compatible,
    load_benchmark_history,
    record_benchmark_result,
)


def _resultado_valido(modelo="qualcomm_parakeet_p"):
    return {
        "category": "offline",
        "results": [
            {"model_id": modelo, "threads": 4, "load_s": 0.5,
             "elapsed_s": 3.3, "speed_x": 3.0, "rtf": 0.333},
            {"model_id": modelo, "threads": 8, "load_s": 0.4,
             "elapsed_s": 2.5, "speed_x": 4.0, "rtf": 0.25},
        ],
        "failures": [
            {"model_id": modelo, "threads": 16, "error": "OOM no load"},
        ],
        "recommendation": {
            "recommended_model_id": modelo,
            "recommended_threads": 8,
            "recommended_server_name": "local_qualcomm_parakeet",
            "needs_install": False,
            "reason": "maior velocidade",
        },
    }


class PersistenciaBenchmarkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root_dir = Path(self.tmp.name) / "asr"

    def test_grava_e_rele_por_categoria_sem_colar_categorias(self):
        record_benchmark_result(
            "offline", _resultado_valido(), hardware={"physical_cores": 18,
                                                      "total_ram_gb": 64.0},
            elapsed_seconds=12.5, root_dir=self.root_dir)
        record_benchmark_result(
            "streaming", _resultado_valido("nemotron_320ms_int8"),
            hardware={"physical_cores": 18, "total_ram_gb": 64.0},
            elapsed_seconds=9.0, root_dir=self.root_dir)
        estado = load_benchmark_history(self.root_dir)
        self.assertEqual(estado["version"], 1)
        self.assertIn("offline", estado["categories"])
        self.assertIn("streaming", estado["categories"])
        off = estado["categories"]["offline"]
        self.assertEqual([r["threads"] for r in off["results"]], [4, 8])
        self.assertEqual(off["recommendation"]["recommended_threads"], 8)
        self.assertEqual(off["failures"][0]["error"], "OOM no load")
        self.assertGreater(off["finished_at"], 0)
        self.assertAlmostEqual(off["elapsed_seconds"], 12.5, places=2)
        caminho = self.root_dir / BENCHMARK_HISTORY_FILENAME
        self.assertTrue(caminho.is_file())

    def test_novo_benchmark_concluido_substitui_o_da_categoria(self):
        record_benchmark_result(
            "offline", _resultado_valido(),
            hardware=current_benchmark_hardware(),
            elapsed_seconds=30.0, root_dir=self.root_dir)
        novo = _resultado_valido()
        novo["results"] = [{"model_id": "tagarela_int8", "threads": 2,
                            "speed_x": 6.0, "rtf": 0.166}]
        record_benchmark_result(
            "offline", novo, hardware=current_benchmark_hardware(),
            elapsed_seconds=5.0, root_dir=self.root_dir)
        estado = load_benchmark_history(self.root_dir)
        off = estado["categories"]["offline"]
        self.assertEqual([r["model_id"] for r in off["results"]],
                         ["tagarela_int8"])
        self.assertAlmostEqual(off["elapsed_seconds"], 5.0, places=2)

    def test_parakeet_v3_e_tagarela_convivem_no_historico(self):
        ambos = _resultado_valido()
        ambos["results"].append(
            {"model_id": "parakeet_v3_int8", "threads": 2,
             "speed_x": 9.0, "rtf": 0.111})
        ambos["results"].append(
            {"model_id": "tagarela_int8", "threads": 2,
             "speed_x": 9.7, "rtf": 0.103})
        record_benchmark_result(
            "offline", ambos, hardware=current_benchmark_hardware(),
            elapsed_seconds=10.0, root_dir=self.root_dir)
        off = load_benchmark_history(self.root_dir)["categories"]["offline"]
        ids = [r["model_id"] for r in off["results"]]
        self.assertIn("parakeet_v3_int8", ids)
        self.assertIn("tagarela_int8", ids)

    def test_registro_vazio_nao_sobrescreve_historico_anterior(self):
        record_benchmark_result(
            "offline", _resultado_valido(),
            hardware=current_benchmark_hardware(),
            elapsed_seconds=30.0, root_dir=self.root_dir)
        antes = load_benchmark_history(self.root_dir)
        # Benchmark sem nenhuma medição (ex.: nenhum modelo instalado).
        record_benchmark_result(
            "offline", {"results": [], "failures": [],
                        "recommendation": None},
            hardware=current_benchmark_hardware(),
            elapsed_seconds=1.0, root_dir=self.root_dir)
        depois = load_benchmark_history(self.root_dir)
        self.assertEqual(depois["categories"]["offline"],
                         antes["categories"]["offline"])

    def test_json_corrompido_ou_ausente_devolve_estado_vazio(self):
        self.assertEqual(load_benchmark_history(self.root_dir),
                         {"version": 1, "categories": {}})
        self.root_dir.mkdir(parents=True)
        (self.root_dir / BENCHMARK_HISTORY_FILENAME).write_text(
            "{isso não é json", encoding="utf-8")
        self.assertEqual(load_benchmark_history(self.root_dir),
                         {"version": 1, "categories": {}})

    def test_sanitizacao_descarta_entradas_malformadas(self):
        sujo = _resultado_valido()
        sujo["results"] = [
            {"model_id": "", "threads": 4},          # sem id
            {"model_id": "x", "threads": 0},         # threads inválida
            {"model_id": "y", "threads": "não"},     # threads não numérica
            "não-dict",
            {"model_id": "qualcomm_parakeet_p", "threads": 6,
             "speed_x": "2,5", "rtf": None},         # números inválidos caem
            {"model_id": "qualcomm_parakeet_p", "threads": 6,
             "speed_x": 2.5, "preview_text": "x" * 500},
        ]
        sujo["failures"] = [{"model_id": "z", "threads": 2}]
        record_benchmark_result(
            "offline", sujo, hardware={"physical_cores": 4,
                                       "total_ram_gb": 8.0},
            elapsed_seconds=None, root_dir=self.root_dir)
        off = load_benchmark_history(self.root_dir)["categories"]["offline"]
        self.assertEqual(len(off["results"]), 2)
        self.assertEqual(off["results"][0]["threads"], 6)
        self.assertNotIn("speed_x", off["results"][0])
        self.assertEqual(len(off["results"][1]["preview_text"]), 200)
        self.assertEqual(off["failures"][0]["model_id"], "z")
        self.assertEqual(off["hardware"]["physical_cores"], 4)
        self.assertEqual(off["elapsed_seconds"], 0.0)

    def test_hardware_compativel_exige_nucleos_e_ram_proximos(self):
        atual = current_benchmark_hardware()
        self.assertTrue(hardware_compatible(dict(atual), atual))
        outro_cores = dict(atual, physical_cores=atual["physical_cores"] + 2)
        self.assertFalse(hardware_compatible(outro_cores, atual))
        outra_ram = dict(atual, total_ram_gb=atual["total_ram_gb"] + 8.0)
        self.assertFalse(hardware_compatible(outra_ram, atual))
        jitter = dict(atual, total_ram_gb=atual["total_ram_gb"] + 0.2)
        self.assertTrue(hardware_compatible(jitter, atual))
        self.assertFalse(hardware_compatible(None, atual))
        self.assertFalse(hardware_compatible({"physical_cores": "x"}, atual))

    def test_format_history_timestamp_local(self):
        # Época conhecida: 2026-12-13 21:14 UTC → dia/mês podem variar no
        # fuso local; o formato é o contrato.
        texto = format_history_timestamp(1765661645)
        self.assertRegex(texto, r"^\d{2}/\d{2}/\d{4} \d{2}:\d{2}$")
        self.assertEqual(format_history_timestamp(None), "")
        self.assertEqual(format_history_timestamp(0), "")
        self.assertEqual(format_history_timestamp("abc"), "")

    def test_categorias_invalidas_sao_rejeitadas(self):
        with self.assertRaises(ValueError):
            record_benchmark_result("outra", _resultado_valido(),
                                    root_dir=self.root_dir)

    def test_arquivo_gravado_e_json_legivel_com_apenas_a_categoria_gravada(self):
        record_benchmark_result(
            "streaming", _resultado_valido("nemotron_320ms_int8"),
            hardware={"physical_cores": 8, "total_ram_gb": 16.0},
            elapsed_seconds=4.0, root_dir=self.root_dir)
        bruto = json.loads((self.root_dir / BENCHMARK_HISTORY_FILENAME)
                           .read_text(encoding="utf-8"))
        self.assertEqual(set(bruto), {"version", "categories"})
        self.assertEqual(
            set(bruto["categories"]), {"streaming"},
            "nenhuma categoria vazia é gravada à toa")
        self.assertNotIn("offline", bruto["categories"])


if __name__ == "__main__":
    unittest.main()
