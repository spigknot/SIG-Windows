"""Catálogo, download, instalação e exclusão dos modelos de ASR local (área F).

Responsabilidade única: gerenciar os arquivos dos modelos locais em
``%APPDATA%\\sig\\asr_local`` (download retomável com HTTP Range + SHA-256,
 instalacao em duas etapas, estado persistido e garbage collection do runtime
Sherpa-ONNX). ZERO Tkinter e zero conhecimento de ``providers`` — os IDs de
modelo são o contrato compartilhado.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from app_env import local_asr_dir
from domain_models import Cancelled

R2_ASR_MODELS_BASE_URL = "https://pub-abb3913e7d83457bae19e41b1e4020cc.r2.dev/asr-models"
PUBLIC_UA = "SIG-LocalASR/1.0 (+https://github.com/spigknot/SIG-Windows)"
RUNTIME_KEY = "sherpa_win_x64"
RUNTIME_VERSION = "2.0.4"
RUNTIME_DIRNAME = f"sherpa-onnx-v{RUNTIME_VERSION}-win-x64"
CHUNK_BYTES = 1024 * 1024

# Metadados fixos de UI (os hashes/tamanhos autoritativos vêm do manifest.json).
LOCAL_ASR_CATALOG = {
    "qualcomm_parakeet_p": {
        "category": "offline",
        "engine": "qualcomm_ort",
        "display_name": "Local (Qualcomm Parakeet) - CPU",
        "selector_label": "Local (Qualcomm Parakeet) - CPU",
        "description": "Transcrição full CPU.",
        "requires_runtime": None,
        "total_bytes": 2443721791,
        "ram_gb": 2.6,
        "recommendation_rank": 0,
        "pros": (
            "Mais rápido em CPU (~14–15× em 8 threads; áudio de 1 min em ~4–5 s); "
            "menor erro (WER ~5,8%) e melhor preservação de nomes/entidades (9/11) "
            "nos testes em PT-BR; excelente também em CPUs antigas sem AVX-512/VNNI."
        ),
        "cons": (
            "Download grande (~2,44 GB) e maior consumo de RAM (~2,6 GB); processa "
            "áudios longos em janelas de 13,2 s com costura automática."
        ),
        "files": (
            "encoder.onnx", "encoder.data", "decoder.onnx", "decoder.data",
            "joint.onnx", "joint.data", "tokenizer.json",
        ),
    },
    "parakeet_v3_int8": {
        "category": "offline",
        "engine": "sherpa_offline",
        "display_name": "Parakeet v3",
        "selector_label": "Local (Parakeet v3)",
        "description": "Leve. Áudio inteiro, sem costura de janelas.",
        "requires_runtime": RUNTIME_KEY,
        "total_bytes": 670576784,
        "ram_gb": 1.85,
        "recommendation_rank": 3,
        "pros": (
            "Download 3,6× menor (~671 MB), menos RAM, áudio inteiro sem costura "
            "de janelas, boa velocidade (~9–10× em 8 threads; 1 min em ~6–7 s), "
            "licença aberta NVIDIA CC-BY-4.0."
        ),
        "cons": (
            "Ligeiramente mais lento e com WER um pouco maior (~7,4% vs 5,8% no "
            "comparativo) que o Qualcomm Parakeet."
        ),
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
    "tagarela_int8": {
        "category": "offline",
        "engine": "sherpa_offline",
        "display_name": "TAGARELA PT-BR",
        "selector_label": "Local (TAGARELA PT-BR)",
        "description": "Ajustado para pt-BR. Full CPU.",
        "requires_runtime": RUNTIME_KEY,
        "total_bytes": 670576792,
        "ram_gb": 1.85,
        "recommendation_rank": 2,
        "pros": (
            "Download 3,6× menor (~671 MB), menos RAM, áudio inteiro sem costura "
            "de janelas, boa velocidade (~9,7× em 8 threads; WER micro 6,75% e "
            "9/11 entidades preservadas nos testes em PT-BR), licença CC-BY-4.0 "
            "em toda a cadeia (NVIDIA → fine-tune alexandreacff → exportação "
            "Sherpa-ONNX joaorura)."
        ),
        "cons": (
            "Ligeiramente mais lento e com WER um pouco maior (~6,8% vs 5,8% no "
            "comparativo) que o Qualcomm Parakeet."
        ),
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
    "parakeet_ptbr_30s_int8": {
        "category": "offline",
        "engine": "ort_nemo_tdt",
        "display_name": "Local (Parakeet PT-BR 30s)",
        "selector_label": "Local (Parakeet PT-BR 30s)",
        "description": "Ajustado para pt-BR. Full CPU (ONNX Runtime).",
        "requires_runtime": None,
        "total_bytes": 672858822,
        # Pico medido no smoke real: 848,43 MiB (0,83 GiB) em 8 threads.
        "ram_gb": 0.85,
        "recommendation_rank": 1,
        "pros": (
            "Fine-tune PT-BR do Parakeet TDT v3; download de ~673 MB; usa o "
            "ONNX Runtime já presente em vad_deps, sem runtime Sherpa; "
            "licença CC-BY-4.0."
        ),
        "cons": (
            "Limite de 30 s por bloco: áudios longos são segmentados com corte "
            "em baixa energia; desempenho e pico de RAM dependem da CPU local."
        ),
        "files": (
            "encoder-model.int8.onnx", "decoder_joint-model.int8.onnx",
            "nemo128.onnx", "vocab.txt", "config.json",
        ),
    },
    "nemotron_320ms_int8": {
        "category": "streaming",
        "engine": "sherpa_streaming",
        "display_name": "Local (Nemotron 320 ms)",
        "selector_label": "Local (Nemotron 320 ms)",
        "description": "Atualizações mais frequentes. Mais pesado.",
        "requires_runtime": RUNTIME_KEY,
        "chunk_ms": 320,
        "total_bytes": 682215471,
        "ram_gb": 0.8,
        "pros": (
            "Menor latência de parcial entre os modelos locais: chunks de 0,32 s "
            "e 1ª prévia em ~0,32 s; mesma precisão de referência do 560 ms nos "
            "testes em PT-BR e prefixo estabilizado sem \"pulos\"."
        ),
        "cons": (
            "Atualiza a cada 0,32 s e exige mais CPU contínua por segundo de áudio "
            "que os chunks de 560/1120 ms; em PCs fracos pode atrasar os chunks."
        ),
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
    "nemotron_560ms_int8": {
        "category": "streaming",
        "engine": "sherpa_streaming",
        "display_name": "Local (Nemotron 560 ms)",
        "selector_label": "Local (Nemotron 560 ms)",
        "description": "Bom equilíbrio entre atualizações e peso no CPU.",
        "requires_runtime": RUNTIME_KEY,
        "chunk_ms": 560,
        "total_bytes": 682215356,
        "ram_gb": 0.8,
        "pros": (
            "Melhor equilíbrio para microfone ao vivo: texto aparece rápido "
            "(chunks de 0,56 s, 1ª prévia ~0,56 s), menor WER (~5,8%), 100% dos "
            "chunks no prazo em CPUs de 4+ núcleos modernos, prefixo estabilizado "
            "sem \"pulos\"."
        ),
        "cons": (
            "Exige um pouco mais de CPU contínua que a versão 1120 ms; em PCs "
            "muito antigos/dual-core com vários programas abertos pode atrasar."
        ),
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
    "nemotron_1120ms_int8": {
        "category": "streaming",
        "engine": "sherpa_streaming",
        "display_name": "Local (Nemotron 1120 ms)",
        "selector_label": "Local (Nemotron 1120 ms)",
        "description": "Blocos maiores. Mais leve.",
        "requires_runtime": RUNTIME_KEY,
        "chunk_ms": 1120,
        "total_bytes": 682215474,
        "ram_gb": 0.8,
        "pros": (
            "Modo leve para PCs mais antigos ou com poucos núcleos: consome ~35% "
            "menos CPU que o 560 ms (6,2× tempo real em 8 threads; 2,4× mesmo em "
            "1 thread!), evitando engasgos em máquinas modestas."
        ),
        "cons": (
            "Chunks maiores (1,12 s), então o texto atualiza em passos um pouco "
            "mais espaçados e com WER levemente maior (~7,7% vs 5,8%)."
        ),
        "files": ("encoder.int8.onnx", "decoder.int8.onnx", "joiner.int8.onnx", "tokens.txt"),
    },
}


def _root(root_dir=None) -> Path:
    return Path(root_dir) if root_dir is not None else local_asr_dir()


def model_download_dir(model_id: str, root_dir=None) -> Path:
    return _root(root_dir) / "downloads" / model_id


def model_install_dir(model_id: str, root_dir=None) -> Path:
    return _root(root_dir) / "installed" / model_id


def runtime_download_dir(root_dir=None) -> Path:
    return _root(root_dir) / "downloads" / "_runtime_sherpa"


def runtime_install_dir(root_dir=None) -> Path:
    return _root(root_dir) / "runtime" / RUNTIME_DIRNAME


def _state_path(root_dir=None) -> Path:
    return _root(root_dir) / "state.json"


def _manifest_cache_path(root_dir=None) -> Path:
    return _root(root_dir) / "manifest_cache.json"


# 1.2: locks de módulo — runtime compartilhado e escrita atômica de JSON.
_RUNTIME_DOWNLOAD_LOCK = threading.Lock()
_STATE_LOCK = threading.Lock()
_STATE_JSON_NAMES = frozenset({"state.json", "manifest_cache.json"})

# Lost-update: serializa RMW do state e install/delete/download conflitantes.
# Per-raiz (RLock reentrante); consultas de status NUNCA adquirem este lock
# (leitura rápida sem bloqueio longo; a UI usa operations_in_progress()).
_OPS_LOCKS: dict[str, threading.RLock] = {}
_OPS_LOCKS_GUARD = threading.Lock()


def _ops_lock_key(root_dir=None) -> str:
    try:
        return str(_root(root_dir))
    except Exception:
        return f"root:{root_dir!r}"


def _ops_lock(root_dir=None) -> threading.RLock:
    key = _ops_lock_key(root_dir)
    with _OPS_LOCKS_GUARD:
        lock = _OPS_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _OPS_LOCKS[key] = lock
        return lock


def operations_in_progress(root_dir=None) -> bool:
    """Guarda sem bloqueio para a thread Tk: True se há operação em curso."""
    lock = _ops_lock(root_dir)
    if lock.acquire(blocking=False):
        try:
            return False
        finally:
            lock.release()
    return True


def _atomic_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(
        f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    )
    try:
        if path.name in _STATE_JSON_NAMES:
            with _STATE_LOCK:
                tmp.write_text(
                    json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                os.replace(tmp, path)
        else:
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _request(url: str, *, headers: dict | None = None, timeout: int = 60):
    req = urllib.request.Request(
        url, headers={"User-Agent": PUBLIC_UA, **(headers or {})}
    )
    return urllib.request.urlopen(req, timeout=timeout)


def load_manifest_cache(root_dir=None) -> dict | None:
    path = _manifest_cache_path(root_dir)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) and data.get("schema") == 1 else None


def fetch_remote_manifest(base_url=R2_ASR_MODELS_BASE_URL, root_dir=None, timeout=30) -> dict:
    """Baixa ``manifest.json`` com o User-Agent próprio e grava o cache local."""
    url = f"{str(base_url).rstrip('/')}/manifest.json"
    with _request(url, timeout=timeout) as response:
        data = json.loads(response.read().decode("utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1:
        raise RuntimeError("manifest.json do ASR local inválido (schema != 1)")
    _atomic_json(_manifest_cache_path(root_dir), data)
    return data


def _manifest(manifest=None, root_dir=None, *, allow_fetch=True) -> dict:
    if manifest is not None:
        return manifest
    cached = load_manifest_cache(root_dir)
    if cached is not None and _manifest_covers_catalog(cached):
        return cached
    if allow_fetch:
        refreshed = refresh_manifest_cache_if_stale(root_dir=root_dir)
        if refreshed is not None:
            return refreshed
    if cached is not None:
        return cached
    raise RuntimeError("manifest.json do ASR local indisponível (sem cache e sem rede)")


def _model_manifest_entry(manifest: dict, model_id: str) -> dict:
    modelos = (manifest or {}).get("models") or {}
    if model_id not in modelos:
        raise RuntimeError(f"modelo {model_id} ausente no manifest.json")
    return modelos[model_id]


def _manifest_covers_catalog(manifest) -> bool:
    modelos = (manifest or {}).get("models") or {}
    return all(mid in modelos for mid in LOCAL_ASR_CATALOG)


_MANIFEST_PENDING: dict[str, threading.Event] = {}
_MANIFEST_GUARD = threading.Lock()


def refresh_manifest_cache_if_stale(*, root_dir=None, timeout: int = 30) -> dict | None:
    """Somente workers. Compartilha a consulta em voo sem bloquear o estado local."""
    key = _ops_lock_key(root_dir)
    with _MANIFEST_GUARD:
        cached = load_manifest_cache(root_dir)
        if _manifest_covers_catalog(cached):
            return cached
        pending = _MANIFEST_PENDING.get(key)
        if pending is None:
            event = _MANIFEST_PENDING[key] = threading.Event()
    if pending is not None:
        pending.wait()
        return load_manifest_cache(root_dir) or cached
    try:
        return fetch_remote_manifest(root_dir=root_dir, timeout=timeout)
    except Exception:
        return cached
    finally:
        with _MANIFEST_GUARD:
            _MANIFEST_PENDING.pop(key, None)
            event.set()


def _runtime_files(manifest: dict) -> list[dict]:
    runtime = (manifest.get("runtime") or {}).get(RUNTIME_KEY) or {}
    return list(runtime.get("files") or [])


def _required_entries(manifest: dict, model_id: str, root_dir=None,
                      *, include_installed_runtime=True) -> tuple[list[dict], list[dict]]:
    """(arquivos do modelo, arquivos de runtime) que precisam estar em disco."""
    entry = _model_manifest_entry(manifest, model_id)
    model_files = list(entry.get("files") or [])
    runtime_files: list[dict] = []
    if entry.get("requires_runtime") == RUNTIME_KEY:
        runtime_ready = runtime_install_dir(root_dir).is_dir() and all(
            (runtime_install_dir(root_dir) / item["name"]).is_file()
            for item in _runtime_files(manifest)
        )
        if not (include_installed_runtime and runtime_ready):
            runtime_files = _runtime_files(manifest)
    return model_files, runtime_files


def _verified_marker(directory: Path) -> Path:
    return directory / ".verified.json"


def _read_verified(directory: Path) -> dict:
    path = _verified_marker(directory)
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _write_verified(directory: Path, entries: list[dict]) -> None:
    _atomic_json(
        _verified_marker(directory),
        {
            "files": {
                item["name"]: {"size": int(item["size"]), "sha256": item["sha256"]}
                for item in entries
            }
        },
    )


def _tamanho_registrado(valor) -> int | None:
    """int do tamanho registrado, aceitando 0 (arquivo vazio é válido)."""
    try:
        return int(valor)
    except (TypeError, ValueError):
        return None


def _files_match_verified(directory: Path, entries: list[dict]) -> bool:
    verified = _read_verified(directory).get("files") or {}
    for item in entries:
        path = directory / item["name"]
        record = verified.get(item["name"])
        if not path.is_file() or not isinstance(record, dict):
            return False
        registrado = _tamanho_registrado(record.get("size"))
        esperado = _tamanho_registrado(item.get("size"))
        if registrado is None or esperado is None:
            return False
        if path.stat().st_size != registrado or esperado != registrado:
            return False
    return True


def _download_one(url: str, destination: Path, *, size: int, sha256: str,
                  cancel_event=None, progress_cb=None, done_before: int = 0,
                  total_bytes: int = 0) -> None:
    """Baixa um arquivo com retomada ``Range`` e valida SHA-256 ao final."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    part = destination.with_name(destination.name + ".part")
    if cancel_event is not None and cancel_event.is_set():
        raise Cancelled()
    if (destination.is_file() and destination.stat().st_size == size
            and _sha256_file(destination) == sha256):
        part.unlink(missing_ok=True)
        if progress_cb is not None:
            progress_cb(done_before + size, total_bytes, destination.name)
        return
    offset = part.stat().st_size if part.exists() else 0
    if offset > size:
        part.unlink(missing_ok=True)
        offset = 0
    headers = {}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    try:
        response = _request(url, headers=headers, timeout=120)
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and offset:
            # O .part já pode estar completo: valida antes de decidir.
            if offset == size:
                digest = _sha256_file(part)
                if digest == sha256:
                    os.replace(part, destination)
                    return
            part.unlink(missing_ok=True)
            response = _request(url, timeout=120)
            offset = 0
        else:
            raise
    status = getattr(response, "status", 200)
    if offset and status == 206:
        mode = "ab"
    else:
        mode = "wb"
        offset = 0
    written = offset
    with response, part.open(mode) as handle:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise Cancelled()
            chunk = response.read(CHUNK_BYTES)
            if not chunk:
                break
            handle.write(chunk)
            written += len(chunk)
            if progress_cb is not None:
                progress_cb(done_before + written, total_bytes, destination.name)
    if cancel_event is not None and cancel_event.is_set():
        raise Cancelled()
    if written != size:
        if written > size:
            part.unlink(missing_ok=True)
        raise RuntimeError(
            f"download incompleto de {destination.name}: {written} != {size} bytes"
        )
    digest = _sha256_file(part)
    if digest != sha256:
        part.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA-256 inválido em {destination.name}: {digest} != {sha256}"
        )
    os.replace(part, destination)


def _download_entries(entries: list[dict], directory: Path, base_url: str,
                     *, cancel_event=None, progress_cb=None,
                     done_before: int = 0, total_bytes: int = 0) -> int:
    done = done_before
    for item in entries:
        url = f"{str(base_url).rstrip('/')}/{item['path']}"
        _download_one(
            url, directory / item["name"],
            size=int(item["size"]), sha256=str(item["sha256"]),
            cancel_event=cancel_event, progress_cb=progress_cb,
            done_before=done, total_bytes=total_bytes,
        )
        done += int(item["size"])
    return done


def _model_requires_runtime(model_id: str, manifest: dict | None = None) -> bool:
    if LOCAL_ASR_CATALOG.get(model_id, {}).get("requires_runtime") == RUNTIME_KEY:
        return True
    if manifest is not None:
        try:
            return _model_manifest_entry(manifest, model_id).get("requires_runtime") == RUNTIME_KEY
        except RuntimeError:
            return False
    return False


def download_model(model_id, *, manifest=None, root_dir=None, cancel_event=None,
                  progress_cb=None, base_url=R2_ASR_MODELS_BASE_URL) -> Path:
    """Baixa modelo (e runtime, se exigido) para ``downloads/`` com retomada."""
    if model_id not in LOCAL_ASR_CATALOG:
        raise RuntimeError(f"modelo local desconhecido: {model_id}")
    # Serializa download vs install/delete da mesma raiz (janela lost-update).
    with _ops_lock(root_dir):
        manifest = _manifest(manifest, root_dir)
        if manifest is not None:
            # O GC do runtime e o get_model_status só enxergam o cache em disco:
            # registrar o manifesto usado mantém delete/GC consistentes.
            _atomic_json(_manifest_cache_path(root_dir), manifest)
        model_entries, runtime_entries = _required_entries(manifest, model_id, root_dir)
        total = sum(int(item["size"]) for item in model_entries + runtime_entries)
        done = 0
        if runtime_entries:
            runtime_dir = runtime_download_dir(root_dir)
            # 1.2: serializa o runtime compartilhado; recheca dentro do lock.
            with _RUNTIME_DOWNLOAD_LOCK:
                if _runtime_installed(root_dir) or _files_match_verified(
                    runtime_dir, runtime_entries
                ):
                    done += sum(int(item["size"]) for item in runtime_entries)
                else:
                    done = _download_entries(
                        runtime_entries, runtime_dir, base_url,
                        cancel_event=cancel_event, progress_cb=progress_cb,
                        done_before=done, total_bytes=total,
                    )
                    _write_verified(runtime_dir, runtime_entries)
        target = model_download_dir(model_id, root_dir)
        _download_entries(
            model_entries, target, base_url,
            cancel_event=cancel_event, progress_cb=progress_cb,
            done_before=done, total_bytes=total,
        )
        _write_verified(target, model_entries)
        if _model_requires_runtime(model_id, manifest):
            # Reentrante (RLock): limpa o GC diferido sem deadlock.
            state_path = _state_path(root_dir)
            if state_path.is_file():
                state_tmp = _read_state(root_dir)
                if "pending_runtime_gc" in state_tmp:
                    state_tmp.pop("pending_runtime_gc", None)
                    _atomic_json(state_path, state_tmp)
        return target


def install_model(model_id, *, manifest=None, root_dir=None, validate_runtime_cb=None) -> Path:
    """Move o download verificado para ``installed/`` e registra em state.json."""
    # RMW do state + move de arquivos sob o lock de operações da raiz.
    with _ops_lock(root_dir):
        manifest = _manifest(manifest, root_dir)
        if manifest is not None:
            _atomic_json(_manifest_cache_path(root_dir), manifest)
        model_entries, runtime_entries = _required_entries(
            manifest, model_id, root_dir, include_installed_runtime=False
        )
        source = model_download_dir(model_id, root_dir)
        for item in model_entries:
            path = source / item["name"]
            if not path.is_file() or path.stat().st_size != int(item["size"]):
                raise RuntimeError(f"download ausente/incompleto: {item['name']}")
            if _sha256_file(path) != str(item["sha256"]):
                raise RuntimeError(f"SHA-256 inválido no download: {item['name']}")
        runtime_source = runtime_download_dir(root_dir)
        runtime_target = runtime_install_dir(root_dir)
        needs_runtime_move = bool(runtime_entries) and not _runtime_installed(root_dir)
        if runtime_entries and needs_runtime_move:
            for item in runtime_entries:
                path = runtime_source / item["name"]
                if not path.is_file() or _sha256_file(path) != str(item["sha256"]):
                    raise RuntimeError(f"runtime Sherpa ausente/corrompido: {item['name']}")
        target = model_install_dir(model_id, root_dir)
        target.mkdir(parents=True, exist_ok=True)
        runtime_target_preexistia = runtime_target.is_dir()
        moved: list[tuple[Path, Path]] = []
        try:
            for item in model_entries:
                src = source / item["name"]
                dst = target / item["name"]
                os.replace(src, dst)
                moved.append((src, dst))
            if needs_runtime_move:
                runtime_target.mkdir(parents=True, exist_ok=True)
                for item in runtime_entries:
                    src = runtime_source / item["name"]
                    dst = runtime_target / item["name"]
                    os.replace(src, dst)
                    moved.append((src, dst))
            if validate_runtime_cb is not None:
                validate_runtime_cb(model_id, target)
        except Exception:
            # Rollback: devolve os arquivos para downloads/ antes de propagar.
            for src, dst in reversed(moved):
                if dst.exists():
                    src.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(dst, src)
            try:
                target.rmdir()
            except OSError:
                pass
            # 1.3: rollback completo — remove o runtime se foi criado aqui e
            # ficou vazio após devolver os arquivos.
            if needs_runtime_move and not runtime_target_preexistia:
                try:
                    runtime_target.rmdir()
                except OSError:
                    pass
            raise
        state = _read_state(root_dir)
        models = state.setdefault("models", {})
        models[model_id] = {
            "installed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "version": str(_model_manifest_entry(manifest, model_id).get("version") or "1"),
            "files": [
                {"name": item["name"], "size": int(item["size"]), "sha256": item["sha256"]}
                for item in model_entries
            ],
            "requires_runtime": _model_manifest_entry(manifest, model_id).get("requires_runtime"),
        }
        state["schema"] = 1
        # 1.3: instalar/baixar modelo com runtime limpa o GC diferido pendente.
        if _model_requires_runtime(model_id, manifest):
            state.pop("pending_runtime_gc", None)
        _atomic_json(_state_path(root_dir), state)
        # 1.3: remove os marcadores .verified.json para que downloads/<model_id>/
        # e downloads/_runtime_sherpa/ sejam efetivamente apagados.
        try:
            _verified_marker(source).unlink(missing_ok=True)
        except OSError:
            pass
        if needs_runtime_move:
            try:
                _verified_marker(runtime_source).unlink(missing_ok=True)
            except OSError:
                pass
        for directory in (source, runtime_source if needs_runtime_move else source):
            try:
                if directory.is_dir() and not any(directory.iterdir()):
                    directory.rmdir()
            except OSError:
                pass
        return target


def _read_state(root_dir=None) -> dict:
    path = _state_path(root_dir)
    if not path.is_file():
        return {"schema": 1, "models": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"schema": 1, "models": {}}
    if not isinstance(data, dict):
        return {"schema": 1, "models": {}}
    data.setdefault("models", {})
    return data


def _runtime_installed(root_dir=None) -> bool:
    directory = runtime_install_dir(root_dir)
    return directory.is_dir() and all(
        (directory / name).is_file()
        for name in (
            "sherpa-onnx-c-api.dll", "onnxruntime.dll",
            "onnxruntime_providers_shared.dll",
        )
    )


def installed_model_ids(root_dir=None) -> set[str]:
    """Leitura rápida: presença + tamanho dos arquivos registrados no state."""
    state = _read_state(root_dir)
    installed = set()
    for model_id, record in (state.get("models") or {}).items():
        if model_id not in LOCAL_ASR_CATALOG or not isinstance(record, dict):
            continue
        directory = model_install_dir(model_id, root_dir)
        files = record.get("files") or []
        if not files:
            continue
        ok = True
        for item in files:
            path = directory / str(item.get("name") or "")
            esperado = _tamanho_registrado(item.get("size"))
            if esperado is None or not path.is_file() or path.stat().st_size != esperado:
                ok = False
                break
        if ok and record.get("requires_runtime") == RUNTIME_KEY and not _runtime_installed(root_dir):
            ok = False
        if ok:
            installed.add(model_id)
    return installed


def is_model_installed(model_id: str, root_dir=None) -> bool:
    return model_id in installed_model_ids(root_dir)


def _is_downloaded(model_id: str, manifest: dict, root_dir=None) -> bool:
    try:
        entry = _model_manifest_entry(manifest, model_id)
    except RuntimeError:
        return False
    if not _files_match_verified(model_download_dir(model_id, root_dir), entry.get("files") or []):
        return False
    if entry.get("requires_runtime") == RUNTIME_KEY:
        if _runtime_installed(root_dir):
            return True
        return _files_match_verified(runtime_download_dir(root_dir), _runtime_files(manifest))
    return True


def get_model_status(model_id, root_dir=None) -> dict:
    """Estado explícito: not_downloaded | downloaded | installed."""
    if model_id not in LOCAL_ASR_CATALOG:
        raise RuntimeError(f"modelo local desconhecido: {model_id}")
    catalog = LOCAL_ASR_CATALOG[model_id]
    # Chamado pelo Tk a cada cartão: não aguardar rede nem workers aqui.
    manifest = load_manifest_cache(root_dir)
    if is_model_installed(model_id, root_dir):
        state = "installed"
    elif manifest is not None and _is_downloaded(model_id, manifest, root_dir):
        state = "downloaded"
    else:
        state = "not_downloaded"
    # 1.4: em not_downloaded, soma TODOS os arquivos (exceto .verified.json),
    # não só *.part — cancela entre arquivos deixaria GB com partial == 0.
    partial = 0
    directory = model_download_dir(model_id, root_dir)
    if directory.is_dir():
        if state == "not_downloaded":
            for path in directory.iterdir():
                if not path.is_file() or path.name == ".verified.json":
                    continue
                try:
                    partial += path.stat().st_size
                except OSError:
                    pass
        else:
            for path in directory.glob("*.part"):
                try:
                    partial += path.stat().st_size
                except OSError:
                    pass
    return {
        "model_id": model_id,
        "state": state,
        "partial_bytes": partial,
        "category": catalog["category"],
        "selector_label": catalog["selector_label"],
        "display_name": catalog["display_name"],
        "total_bytes": int(catalog["total_bytes"]),
        "ram_gb": float(catalog["ram_gb"]),
        "requires_runtime": catalog.get("requires_runtime"),
        "installed_path": str(model_install_dir(model_id, root_dir)),
    }


def _dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def _registered_runtime_user_exists(root_dir=None, exclude_id: str | None = None) -> bool:
    """GC conservador: state.json ainda registra modelo que exige o runtime.

    Cobre a DLL parcialmente ausente: mesmo com `_runtime_installed() == False`
    (e portanto `installed_model_ids()` vazio), um registro com
    `requires_runtime == RUNTIME_KEY` — ou catálogo equivalente — ainda conta
    como usuário e impede a remoção do runtime.
    """
    state = _read_state(root_dir)
    for mid, record in (state.get("models") or {}).items():
        if exclude_id is not None and mid == exclude_id:
            continue
        if isinstance(record, dict) and record.get("requires_runtime") == RUNTIME_KEY:
            return True
        if LOCAL_ASR_CATALOG.get(mid, {}).get("requires_runtime") == RUNTIME_KEY:
            return True
    return False


def _other_runtime_user_exists(model_id: str, root_dir=None) -> bool:
    manifest = load_manifest_cache(root_dir)
    for other_id, catalog in LOCAL_ASR_CATALOG.items():
        if other_id == model_id or catalog.get("requires_runtime") != RUNTIME_KEY:
            continue
        if is_model_installed(other_id, root_dir):
            return True
        if manifest is not None and _is_downloaded(other_id, manifest, root_dir):
            return True
    # Conservador: registro órfão com DLL parcial ainda segura o runtime.
    return _registered_runtime_user_exists(root_dir, exclude_id=model_id)


def _any_runtime_user_exists(root_dir=None) -> bool:
    """Há algum modelo Sherpa instalado ou baixado (qualquer model_id)?"""
    manifest = load_manifest_cache(root_dir)
    for other_id, catalog in LOCAL_ASR_CATALOG.items():
        if catalog.get("requires_runtime") != RUNTIME_KEY:
            continue
        if is_model_installed(other_id, root_dir):
            return True
        if manifest is not None and _is_downloaded(other_id, manifest, root_dir):
            return True
    return _registered_runtime_user_exists(root_dir)


def delete_model_files(model_id, *, root_dir=None) -> dict:
    """Exclui downloads/instalação do modelo e faz GC do runtime compartilhado."""
    if model_id not in LOCAL_ASR_CATALOG:
        raise RuntimeError(f"modelo local desconhecido: {model_id}")
    with _ops_lock(root_dir):
        freed = 0
        for directory in (
            model_install_dir(model_id, root_dir),
            model_download_dir(model_id, root_dir),
        ):
            antes = _dir_size(directory)
            if directory.exists():
                shutil.rmtree(directory, ignore_errors=True)
            # 1.5: freed real (antes - depois) — nunca credita DLL presa no disco.
            depois = _dir_size(directory)
            freed += antes - depois
        state = _read_state(root_dir)
        if model_id in (state.get("models") or {}):
            del state["models"][model_id]
            _atomic_json(_state_path(root_dir), state)
        runtime_removed = False
        runtime_pending_restart = False
        if LOCAL_ASR_CATALOG[model_id].get("requires_runtime") == RUNTIME_KEY:
            if not _other_runtime_user_exists(model_id, root_dir):
                for directory in (runtime_install_dir(root_dir), runtime_download_dir(root_dir)):
                    antes = _dir_size(directory)
                    if directory.exists():
                        # Uma inferência ainda ativa (ou outro processo) pode
                        # manter a DLL bloqueada no Windows.
                        shutil.rmtree(directory, ignore_errors=True)
                    depois = _dir_size(directory)
                    freed += antes - depois
                runtime_removed = (
                    not runtime_install_dir(root_dir).exists()
                    and not runtime_download_dir(root_dir).exists()
                )
                # 1.5: DLL travada (sherpa-onnx-c-api.dll carregada) — GC diferido.
                if not runtime_removed and runtime_install_dir(root_dir).exists():
                    runtime_pending_restart = True
                    state = _read_state(root_dir)
                    state["pending_runtime_gc"] = True
                    _atomic_json(_state_path(root_dir), state)
        return {
            "freed_bytes": int(freed),
            "runtime_removed": bool(runtime_removed),
            "runtime_pending_restart": bool(runtime_pending_restart),
        }


def cleanup_pending_runtime(root_dir=None) -> bool:
    """Remove o runtime Sherpa pendente (GC diferido de DLL travada).

    Retorna True quando não há mais runtime em disco nem flag pendente.
    """
    with _ops_lock(root_dir):
        state = _read_state(root_dir)
        pendente = bool(state.get("pending_runtime_gc"))
        runtime_dir = runtime_install_dir(root_dir)
        download_dir = runtime_download_dir(root_dir)
        tem_usuario = _any_runtime_user_exists(root_dir)
        if tem_usuario:
            # Runtime voltou a ser necessário: só limpa a flag, sem apagar.
            if pendente:
                state.pop("pending_runtime_gc", None)
                _atomic_json(_state_path(root_dir), state)
            return False
        if not pendente and not runtime_dir.exists():
            # Nada a fazer; garante flag limpa se o diretório já sumiu.
            if "pending_runtime_gc" in state:
                state.pop("pending_runtime_gc", None)
                _atomic_json(_state_path(root_dir), state)
            return True
        if not pendente and runtime_dir.exists():
            # Sem usuário Sherpa: o runtime é órfão — tenta remover mesmo assim.
            pass
        for directory in (runtime_dir, download_dir):
            if directory.exists():
                shutil.rmtree(directory, ignore_errors=True)
        if not runtime_dir.exists() and not download_dir.exists():
            state = _read_state(root_dir)
            if "pending_runtime_gc" in state:
                state.pop("pending_runtime_gc", None)
                _atomic_json(_state_path(root_dir), state)
            return True
        # Ainda preso (DLL carregada): garante a flag para a próxima abertura.
        state = _read_state(root_dir)
        state["pending_runtime_gc"] = True
        _atomic_json(_state_path(root_dir), state)
        return False


def ensure_benchmark_audio(*, manifest=None, root_dir=None, cancel_event=None,
                           base_url=R2_ASR_MODELS_BASE_URL) -> Path:
    """Garante ``benchmark/bench_10s.wav`` com o SHA-256 do manifesto."""
    manifest = _manifest(manifest, root_dir)
    bench = (manifest.get("benchmark") or {}).get("bench_10s")
    if not bench:
        raise RuntimeError("benchmark bench_10s ausente no manifest.json")
    target = _root(root_dir) / "benchmark" / "bench_10s.wav"
    if target.is_file() and target.stat().st_size == int(bench["size"]):
        if _sha256_file(target) == str(bench["sha256"]):
            return target
        target.unlink(missing_ok=True)
    _download_one(
        f"{str(base_url).rstrip('/')}/{bench['path']}", target,
        size=int(bench["size"]), sha256=str(bench["sha256"]),
        cancel_event=cancel_event,
        progress_cb=None, done_before=0, total_bytes=int(bench["size"]),
    )
    return target


def catalog_entry(model_id: str) -> dict:
    if model_id not in LOCAL_ASR_CATALOG:
        raise RuntimeError(f"modelo local desconhecido: {model_id}")
    return LOCAL_ASR_CATALOG[model_id]