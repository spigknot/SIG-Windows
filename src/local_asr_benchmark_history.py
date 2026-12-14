"""Histórico persistente de benchmark de ASR local (área F).

Responsabilidade única: gravar/ler o resultado do último benchmark por
categoria (offline/streaming) em ``<raiz>/benchmark_results.json``, de modo
que o worker grave mesmo com o modal fechado e o painel recomponha a tabela
ao reabrir. ZERO Tkinter e zero conhecimento de rede — o JSON é o contrato
compartilhado com ``local_asr_panel`` (que aplica as regras de exibição e de
validade da recomendação).
"""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

from app_env import (
    local_asr_dir,
    logical_cpu_count,
    physical_cpu_count,
    system_memory_gb,
)

BENCHMARK_HISTORY_FILENAME = "benchmark_results.json"

# Teto por categoria: um benchmark raro passa de algumas dezenas de linhas
# (modelos × pontos de thread); 400 mantém qualquer caso real com folga e
# impede crescimento indefinido de entradas legadas/corrompidas.
HISTORY_MAX_ENTRIES = 400

# Escrituras só acontecem no ``finally`` do worker; o lock cobre reabrir o
# modal em outra thread e gravação atômica via ``os.replace``.
_LOCK = threading.Lock()

_CATEGORIES = ("offline", "streaming")


def _history_path(root_dir=None) -> Path:
    base = Path(root_dir) if root_dir is not None else local_asr_dir()
    return base / BENCHMARK_HISTORY_FILENAME


def load_benchmark_history(root_dir=None) -> dict:
    """Estado normalizado ``{"version": 1, "categories": {...}}``.

    Arquivo ausente, JSON corrompido ou estrutura inesperada devolvem o
    estado vazio (a persistência é melhor-esforço; nunca derruba a UI).
    """
    caminho = _history_path(root_dir)
    with _LOCK:
        try:
            dados = json.loads(caminho.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"version": 1, "categories": {}}
    return _normalize_state(dados)


def record_benchmark_result(category, resultado, hardware=None,
                            elapsed_seconds=None, *, root_dir=None) -> dict:
    """Grava o resultado de UM benchmark concluído da categoria (substitui).

    Chamado pelo worker do painel no ``finally`` (com o modal já fechado ou
    não). ``resultado`` é o dict de ``run_local_asr_benchmark``; entradas
    malformadas são descartadas aqui para que o arquivo nunca contenha
    lixo que quebre a leitura. Retorna o estado atualizado.
    """
    if category not in _CATEGORIES:
        raise ValueError("category deve ser 'offline' ou 'streaming'")
    registro = _build_record(resultado, hardware, elapsed_seconds)
    with _LOCK:
        estado = _normalize_state(_read_raw(_history_path(root_dir)))
        if registro is not None:
            categorias = estado.setdefault("categories", {})
            categorias[category] = registro
        _write_atomic(_history_path(root_dir), estado)
    return estado


def current_benchmark_hardware() -> dict:
    """Hardware atual no mesmo formato de ``run_local_asr_benchmark``.

    Replica o ``_hardware_info`` do engine usando as mesmas funções públicas
    de ``app_env`` (sem acessar símbolo privado do engine).
    """
    total, avail = system_memory_gb()
    return {
        "physical_cores": int(physical_cpu_count()),
        "logical_cores": int(logical_cpu_count()),
        "total_ram_gb": round(float(total), 2),
        "available_ram_gb": round(float(avail), 2),
    }


def hardware_compatible(stored, current) -> bool:
    """Histórico só vale para a mesma quantidade de núcleos físicos e RAM.

    ``available_ram_gb`` é volátil e os pontos de thread dependem dos núcleos
    físicos; a RAM total entra na regra de recomendação do offline. Tolerância
    de 0,5 GB cobre jitter de leitura.
    """
    if not isinstance(stored, dict) or not isinstance(current, dict):
        return False
    try:
        if int(stored.get("physical_cores")) != int(current.get(
                "physical_cores")):
            return False
        return abs(
            float(stored.get("total_ram_gb") or 0.0)
            - float(current.get("total_ram_gb") or 0.0)
        ) < 0.5
    except (TypeError, ValueError):
        return False


def format_history_timestamp(epoch) -> str:
    """Carimbo local ``dd/mm/aaaa HH:MM``; vazio se o valor for inválido."""
    try:
        valor = float(epoch)
    except (TypeError, ValueError):
        return ""
    if valor <= 0:
        return ""
    return time.strftime("%d/%m/%Y %H:%M", time.localtime(valor))


def _read_raw(caminho: Path):
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _normalize_state(dados) -> dict:
    if not isinstance(dados, dict):
        return {"version": 1, "categories": {}}
    categorias = dados.get("categories")
    if not isinstance(categorias, dict):
        categorias = {}
    estado = {"version": 1, "categories": {}}
    for category in _CATEGORIES:
        registro = categorias.get(category)
        if isinstance(registro, dict):
            estado["categories"][category] = _sanitize_record(registro)
    return estado


def _build_record(resultado, hardware, elapsed_seconds) -> dict | None:
    if not isinstance(resultado, dict):
        return None
    results = _sanitize_results(resultado.get("results"))
    failures = _sanitize_failures(resultado.get("failures"))
    if not results and not failures:
        # Nada foi medido (ex.: nenhum modelo instalado): não sobrescrever
        # um histórico válido com um registro vazio.
        return None
    recomendacao = resultado.get("recommendation")
    try:
        elapsed = max(0.0, float(elapsed_seconds or 0.0))
    except (TypeError, ValueError):
        elapsed = 0.0
    registro = {
        "results": results,
        "failures": failures,
        "recommendation": dict(recomendacao)
        if isinstance(recomendacao, dict) else None,
        "hardware": dict(hardware) if isinstance(hardware, dict) else None,
        "elapsed_seconds": round(elapsed, 3),
        "finished_at": time.time(),
    }
    return _sanitize_record(registro)


def _sanitize_record(registro: dict) -> dict:
    results = _sanitize_results(registro.get("results"))
    failures = _sanitize_failures(registro.get("failures"))
    hardware = registro.get("hardware")
    recomendacao = registro.get("recommendation")
    try:
        elapsed = max(0.0, float(registro.get("elapsed_seconds") or 0.0))
    except (TypeError, ValueError):
        elapsed = 0.0
    try:
        finished = float(registro.get("finished_at") or 0.0)
    except (TypeError, ValueError):
        finished = 0.0
    return {
        "results": results[-HISTORY_MAX_ENTRIES:],
        "failures": failures[-HISTORY_MAX_ENTRIES:],
        "recommendation": dict(recomendacao)
        if isinstance(recomendacao, dict) else None,
        "hardware": dict(hardware) if isinstance(hardware, dict) else None,
        "elapsed_seconds": round(elapsed, 3),
        "finished_at": finished,
    }


def _sanitize_results(results) -> list[dict]:
    validos = []
    for raw in results or []:
        if not isinstance(raw, dict):
            continue
        model_id = raw.get("model_id")
        try:
            threads = int(raw.get("threads"))
        except (TypeError, ValueError):
            continue
        if not isinstance(model_id, str) or not model_id or threads <= 0:
            continue
        item = {"model_id": model_id, "threads": threads}
        for campo in ("load_s", "elapsed_s", "speed_x", "rtf",
                      "chunk_p50_ms", "chunk_p95_ms", "pct_on_time",
                      "first_preview_ms"):
            if raw.get(campo) is not None:
                try:
                    item[campo] = float(raw[campo])
                except (TypeError, ValueError):
                    pass
        preview = raw.get("preview_text")
        if isinstance(preview, str):
            item["preview_text"] = preview[:200]
        validos.append(item)
    return validos[-HISTORY_MAX_ENTRIES:]


def _sanitize_failures(failures) -> list[dict]:
    validos = []
    for raw in failures or []:
        if not isinstance(raw, dict):
            continue
        model_id = raw.get("model_id")
        try:
            threads = int(raw.get("threads"))
        except (TypeError, ValueError):
            continue
        if not isinstance(model_id, str) or not model_id or threads <= 0:
            continue
        erro = str(raw.get("error") or "").strip()[:300]
        validos.append({"model_id": model_id, "threads": threads,
                        "error": erro})
    return validos[-HISTORY_MAX_ENTRIES:]


def _write_atomic(caminho: Path, estado: dict) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    temporario = caminho.with_name(caminho.name + ".tmp")
    temporario.write_text(
        json.dumps(estado, ensure_ascii=False, indent=1),
        encoding="utf-8")
    os.replace(temporario, caminho)
