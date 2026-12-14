"""Persistencia de settings.json: carregar, normalizar (com defaults), salvar.

Chaves persistidas sao COMPATIVEIS: nomes e defaults vem de providers.DEFAULT_SETTINGS
e nunca devem ser renomeados sem migracao."""

import json
import os
import shutil
import tempfile
from app_env import default_local_asr_threads, max_local_asr_threads, settings_path
from providers import (
    DEEPSEEK_API_NAMES,
    DEEPSEEK_LEGACY_NAMES,
    DEEPSEEK_TEXT_NAME,
    DEFAULT_SETTINGS,
    GROK_API_NAME,
    GROK_NON_REASONING_LEGACY_NAME,
    GROK_NON_REASONING_TEXT_NAME,
    GROK_TEXT_API_NAMES,
    GROK_TEXT_NAME,
    IA_PROXY_NAME,
    LOCAL_ASR_MODEL_ID_BY_SERVER,
    LOCAL_ASR_OFFLINE_NAMES,
    LOCAL_ASR_STREAMING_NAMES,
    PARTS_EXTRACTION_LABELS,
    LOCAL_TEXT_SERVER_NAME,
    TEXT_TASK_KEYS,
    fallback_transcription_server_for_missing_api_key,
    is_realtime_only_transcription_server,
    migrate_text_model_name,
    plausible_deepseek_api_key,
    plausible_xai_api_key,
    read_text_models,
    read_transcription_servers,
    selected_text_model_config,
    selected_transcription_server,
)
from stt_clients import alibaba_vocabulary_records
from stt_provider_rules import (
    DEFAULT_TRANSCRIPTION_LANGUAGE,
    KEY_TRANSCRIPTION_LANGUAGE,
    KEY_TRANSCRIPTION_LANGUAGE_CUSTOM,
    KEY_LANGUAGE_MODE,
    normalize_keyword_profiles,
    TRANSCRIPTION_LANGUAGE_OPTIONS,
)

# Último aviso de leitura (corrupção/recuperação); None quando o load foi limpo.
# A UI lê este atributo (ou o retorno de load_settings_with_warning) p/ avisar.
LAST_LOAD_WARNING: dict | None = None


def backup_settings_path():
    """Cópia da última gravação válida (settings.json.bak, ao lado do settings)."""
    return settings_path().with_name("settings.json.bak")


def corrupt_settings_path():
    """Cópia preservada do settings.json corrompido (settings.json.corrupt.bak)."""
    return settings_path().with_name("settings.json.corrupt.bak")


def _parse_settings_file(path) -> dict | None:
    """dict do JSON ou None (ilegível/não-dict). Não levanta."""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return parsed if isinstance(parsed, dict) else None


def load_settings_with_warning() -> tuple[dict, dict | None]:
    """Carrega e normaliza; devolve (settings, warning|None).

    Só as chaves PRESENTES no arquivo vão ao normalize — pré-preencher com
    DEFAULT_SETTINGS esconderia chaves ausentes e quebraria migrações (ex.:
    streaming herdando o REST em settings antigos). Arquivo inválido (JSON
    truncado ou topo não-dict) nunca some em silêncio: tenta o .bak válido e,
    sem ele, preserva a cópia corrompida antes de cair para os defaults.
    """
    global LAST_LOAD_WARNING
    path = settings_path()
    warning = None
    loaded: dict = {}
    if path.exists():
        kind = None
        error = ""
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            kind, error, parsed = "corrupt", str(exc), None
        if kind is None:
            if isinstance(parsed, dict):
                loaded = parsed
            else:
                kind = "invalid_shape"
                error = f"topo do JSON é {type(parsed).__name__}, não um objeto"
        if kind is not None:
            backup_path = None
            recovered = False
            restaurado = _parse_settings_file(backup_settings_path())
            if restaurado is not None:
                loaded = restaurado
                recovered = True
                backup_path = str(backup_settings_path())
            else:
                try:
                    shutil.copyfile(path, corrupt_settings_path())
                    backup_path = str(corrupt_settings_path())
                except OSError:
                    backup_path = None
            if recovered:
                message = ("As configurações estavam inválidas e a última cópia "
                           "válida (settings.json.bak) foi restaurada.")
            elif backup_path:
                message = ("Não foi possível ler as configurações; o arquivo "
                           f"original foi preservado em {backup_path} e os "
                           "padrões foram carregados.")
            else:
                message = ("Não foi possível ler as configurações; os padrões "
                           "foram carregados.")
            warning = {
                "kind": kind,
                "path": str(path),
                "backup_path": backup_path,
                "recovered_from_backup": recovered,
                "error": error,
                "message": message,
            }
    LAST_LOAD_WARNING = warning
    return normalize_settings(loaded), warning


def load_settings() -> dict:
    settings, _warning = load_settings_with_warning()
    return settings


def normalize_settings(data: dict) -> dict:
    clean = DEFAULT_SETTINGS.copy()
    clean["convert_parallel"] = max(1, clamp_int(data.get("convert_parallel"), 1, 256, DEFAULT_SETTINGS["convert_parallel"]))
    clean["transcribe_parallel"] = max(1, clamp_int(data.get("transcribe_parallel"), 1, 256, DEFAULT_SETTINGS["transcribe_parallel"]))
    # VAD paralelo: nº de processos do VAD (1 = arquivo por arquivo, como antes).
    # Sem a chave, vale o padrão da máquina (n/2 dos núcleos físicos).
    clean["vad_parallel"] = max(1, clamp_int(data.get("vad_parallel"), 1, 256, DEFAULT_SETTINGS["vad_parallel"]))
    clean["grok_chunk_ms"] = clamp_int(data.get("grok_chunk_ms"), 20, 2000, DEFAULT_SETTINGS["grok_chunk_ms"])
    for language_key, fallback in {
        "deepgram_language_mode": "pt-BR",
        "assemblyai_language_mode": "pt",
        "elevenlabs_language_mode": "pt",
        "metamuse_language_mode": "pt",
        "alibaba_language_mode": "pt",
        "grok_language_mode": "pt",
        "gemini_language_mode": "pt-BR",
    }.items():
        value = str(data.get(language_key) or "").strip()
        clean[language_key] = value or fallback
    for custom_key in (
        "deepgram_language_custom",
        "assemblyai_language_custom",
        "elevenlabs_language_custom",
        "metamuse_language_custom",
        "alibaba_language_custom",
        "grok_language_custom",
        "gemini_language_custom",
    ):
        clean[custom_key] = str(data.get(custom_key) or "").strip()
    # Idioma do seletor da aba Transcrição (auto/pt/en/es). Persistimos só a
    # OPÇÃO genérica: cada provedor monta o próprio parâmetro na requisição.
    language_option = str(data.get(KEY_TRANSCRIPTION_LANGUAGE) or "").strip().casefold()
    clean[KEY_TRANSCRIPTION_LANGUAGE] = (
        language_option
        if language_option in TRANSCRIPTION_LANGUAGE_OPTIONS
        else DEFAULT_TRANSCRIPTION_LANGUAGE
    )
    custom_languages = data.get(KEY_TRANSCRIPTION_LANGUAGE_CUSTOM)
    clean[KEY_TRANSCRIPTION_LANGUAGE_CUSTOM] = {
        provider: value.strip() for provider, value in custom_languages.items()
        if provider in KEY_LANGUAGE_MODE and isinstance(value, str)
    } if isinstance(custom_languages, dict) else {}
    clean["gemini_timestamps"] = data.get("gemini_timestamps") is True
    # Perfis de keywords + o perfil ativo. MIGRAÇÃO: settings antigos guardavam
    # uma lista única (`stt_keywords`) e um liga/desliga (`stt_keywords_enabled`)
    # — viram o perfil "Lista 1" (ativo apenas se estava ligado), sem perder
    # termos. Chaves legadas não são reescritas.
    perfis = normalize_keyword_profiles(data.get("stt_keyword_profiles"))
    perfil_ativo = str(data.get("stt_keyword_profile") or "").strip()
    if not perfis:
        # Migração do modelo antigo (lista única): os TERMOS viram o perfil
        # "Lista 1". O perfil NÃO nasce ativo — as keywords são sempre
        # desligadas por padrão e o usuário ativa manualmente a cada uso.
        perfis = normalize_keyword_profiles(data.get("stt_keywords"))
        if perfis:
            perfil_ativo = ""
    clean["stt_keyword_profiles"] = perfis
    if perfil_ativo and perfil_ativo not in perfis:
        perfil_ativo = ""      # perfil apagado/desconhecido = desligado
    clean["stt_keyword_profile"] = perfil_ativo
    rest_value = data.get("grok_rest_requests", DEFAULT_SETTINGS["grok_rest_requests"])
    clean["grok_rest_requests"] = (
        rest_value
        if isinstance(rest_value, bool)
        else str(rest_value).strip().casefold() in {"1", "true", "yes", "on"}
    )
    grok_api_key = str(data.get("grok_api_key") or "").strip()
    deepgram_api_key = str(data.get("deepgram_api_key") or "").strip()
    assemblyai_api_key = str(data.get("assemblyai_api_key") or "").strip()
    elevenlabs_api_key = str(data.get("elevenlabs_api_key") or "").strip()
    metamuse_api_key = str(data.get("metamuse_api_key") or "").strip()
    alibaba_api_key = str(data.get("alibaba_api_key") or "").strip()
    deepseek_api_key = str(data.get("deepseek_api_key") or "").strip()
    # Modelo local selecionado MAS ausente/desinstalado é PRESERVADO pelo nome
    # (nunca trocado pelo "servidor" de rede): selected_* devolve o descritor
    # local e quem inicia a operação bloqueia sem rede. Ver contrato no load.
    def _legacy_server_name(value) -> str:
        return {
            "Taguai-speech": "servidor",
            "Grok (API)": GROK_API_NAME,
        }.get(str(value or "").strip(), str(value or "").strip())

    def _fallback_api(name: str) -> str:
        return fallback_transcription_server_for_missing_api_key(
            name,
            grok_api_key,
            deepgram_api_key,
            assemblyai_api_key,
            elevenlabs_api_key,
            metamuse_api_key,
            alibaba_api_key,
            str(data.get("g_ai_studio_api_key") or "").strip(),
        )

    def _server_name_for(value) -> str:
        """Fonte única REST/streaming/multi: migração de nome legado + API sem chave."""
        return _fallback_api(_legacy_server_name(value))

    # read_transcription_servers inclui TODOS os descritores locais (instalados
    # ou não), então o nome local ausente-preservado passa neste teste e fica.
    server_names = {server["name"] for server in read_transcription_servers()}
    transcription_server = _server_name_for(
        data.get("transcription_server") or DEFAULT_SETTINGS["transcription_server"]
    )
    if transcription_server in LOCAL_ASR_STREAMING_NAMES:
        # Modelo de streaming não serve ao seletor REST/offline.
        transcription_server = DEFAULT_SETTINGS["transcription_server"]
    clean["transcription_server"] = (
        transcription_server
        if transcription_server in server_names
        else selected_transcription_server({})["name"]
    )

    # Seletor Streaming/WebSocket: migra settings antigas (sem a chave) a partir
    # do REST já migrado, desde que o valor sirva para streaming.
    streaming_raw = data.get("transcription_streaming_server")
    if streaming_raw is None or not str(streaming_raw).strip():
        streaming_server = (
            clean["transcription_server"]
            if clean["transcription_server"] not in LOCAL_ASR_OFFLINE_NAMES
            else DEFAULT_SETTINGS["transcription_streaming_server"]
        )
    else:
        streaming_server = _server_name_for(streaming_raw)
        if streaming_server in LOCAL_ASR_OFFLINE_NAMES:
            streaming_server = DEFAULT_SETTINGS["transcription_streaming_server"]
    clean["transcription_streaming_server"] = (
        streaming_server
        if streaming_server in server_names
        else DEFAULT_SETTINGS["transcription_streaming_server"]
    )

    multi_models = data.get("multi_transcription_models")
    if not isinstance(multi_models, (list, tuple)):
        multi_models = []
    normalized_multi_models = []
    for name in multi_models:
        candidate = _server_name_for(name)
        if candidate in LOCAL_ASR_STREAMING_NAMES:
            continue
        # Local offline ausente-preservado entra/não entra: o nome FICA (nada de
        # troca silenciosa por remoto); o lote bloqueia na UI sem o modelo.
        if candidate in server_names and not is_realtime_only_transcription_server(candidate):
            normalized_multi_models.append(candidate)
    clean["multi_transcription_models"] = list(dict.fromkeys(normalized_multi_models))[:3]

    max_local_threads = max_local_asr_threads()
    clean["local_asr_offline_threads"] = clamp_int(
        data.get("local_asr_offline_threads"), 1, max_local_threads,
        DEFAULT_SETTINGS["local_asr_offline_threads"],
    )
    clean["local_asr_streaming_threads"] = clamp_int(
        data.get("local_asr_streaming_threads"), 1, max_local_threads,
        DEFAULT_SETTINGS["local_asr_streaming_threads"],
    )
    per_model = data.get("local_asr_model_threads")
    model_ids = set(LOCAL_ASR_MODEL_ID_BY_SERVER.values())
    default_threads = default_local_asr_threads()
    clean["local_asr_model_threads"] = {
        model_id: clamp_int(value, 1, max_local_threads, default_threads)
        for model_id, value in (per_model.items() if isinstance(per_model, dict) else ())
        if model_id in model_ids
    }
    text_model_names = {model["name"] for model in read_text_models()}

    def proxy_model(value, provider):
        candidate = str(value or "").strip()
        # Nome legado do DeepSeek identifica o provedor por si só (não depende
        # do `provider` gravado): migra para o nome atual do modelo.
        if candidate.casefold() in DEEPSEEK_LEGACY_NAMES:
            return DEEPSEEK_TEXT_NAME
        if candidate in {GROK_TEXT_NAME, GROK_NON_REASONING_TEXT_NAME, DEEPSEEK_TEXT_NAME}:
            return candidate
        return DEEPSEEK_TEXT_NAME if str(provider or "").casefold() == "deepseek" else GROK_TEXT_NAME

    def normalize_reasoning(value, model_name, *, via_proxy: bool = False):
        candidate = str(value or "").casefold()
        if not model_name:
            return ""
        if model_name == GROK_NON_REASONING_TEXT_NAME:
            return ""
        if via_proxy:
            return "none" if model_name == DEEPSEEK_TEXT_NAME else "low"
        if model_name == DEEPSEEK_TEXT_NAME:
            return candidate if candidate in {"none", "low", "high", "max"} else "none"
        return candidate if candidate in {"low", "medium", "high", "xhigh"} else "low"

    text_model = str(data.get("text_model") or DEFAULT_SETTINGS["text_model"])
    legacy_text_model = text_model.casefold()
    if legacy_text_model in {"taguai-grok", "grok (api)"}:
        text_model = IA_PROXY_NAME if "api" not in legacy_text_model else GROK_TEXT_NAME
    elif legacy_text_model in {GROK_NON_REASONING_LEGACY_NAME, GROK_NON_REASONING_TEXT_NAME}:
        text_model = GROK_NON_REASONING_TEXT_NAME
    elif legacy_text_model.startswith("grok-4."):
        text_model = GROK_TEXT_NAME
    elif (
        legacy_text_model.startswith("deepseek-v4-")
        or legacy_text_model.startswith("deepseek v4")
        or legacy_text_model in DEEPSEEK_LEGACY_NAMES
    ):
        text_model = DEEPSEEK_TEXT_NAME
    text_model = migrate_text_model_name(text_model)
    clean["text_model"] = text_model if text_model in text_model_names else selected_text_model_config({})["name"]

    proxy_model_1 = proxy_model(
        data.get("ia_proxy_model"), data.get("ia_proxy_provider") or DEFAULT_SETTINGS["ia_proxy_provider"]
    )
    clean["ia_proxy_model"] = proxy_model_1
    clean["ia_proxy_provider"] = "deepseek" if proxy_model_1 == DEEPSEEK_TEXT_NAME else "grok"
    actual_model = proxy_model_1 if clean["text_model"] == IA_PROXY_NAME else clean["text_model"]
    clean["text_reasoning"] = normalize_reasoning(
        data.get("text_reasoning"),
        actual_model,
        via_proxy=clean["text_model"] == IA_PROXY_NAME,
    )
    extraction = str(data.get("parts_extraction") or DEFAULT_SETTINGS["parts_extraction"])
    clean["parts_extraction"] = (
        extraction if extraction in PARTS_EXTRACTION_LABELS else DEFAULT_SETTINGS["parts_extraction"]
    )
    parts_model = migrate_text_model_name(str(data.get("parts_model") or DEFAULT_SETTINGS["parts_model"]))
    clean["parts_model"] = (
        parts_model
        if parts_model in {
            IA_PROXY_NAME,
            LOCAL_TEXT_SERVER_NAME,
            GROK_NON_REASONING_TEXT_NAME,
            GROK_TEXT_NAME,
            DEEPSEEK_TEXT_NAME,
        }
        else DEFAULT_SETTINGS["parts_model"]
    )
    parts_proxy_provider = str(
        data.get("parts_proxy_provider") or DEFAULT_SETTINGS["parts_proxy_provider"]
    ).casefold()
    clean["parts_proxy_model"] = proxy_model(
        data.get("parts_proxy_model"), parts_proxy_provider
    )
    clean["parts_proxy_provider"] = (
        "deepseek"
        if clean["parts_proxy_model"] == DEEPSEEK_TEXT_NAME
        else "grok"
    )
    clean["grok_api_key"] = grok_api_key
    clean["deepgram_api_key"] = deepgram_api_key
    clean["assemblyai_api_key"] = assemblyai_api_key
    clean["elevenlabs_api_key"] = elevenlabs_api_key
    clean["metamuse_api_key"] = metamuse_api_key
    clean["alibaba_api_key"] = alibaba_api_key
    for key in ("gcloud_api_key", "g_ai_studio_api_key"):
        clean[key] = str(data.get(key) or "").strip()
    clean["alibaba_vocabulary_by_model"] = alibaba_vocabulary_records(data)
    clean["deepseek_api_key"] = deepseek_api_key
    clean["imei_api_key"] = str(data.get("imei_api_key") or "").strip()
    clean["police_name"] = str(data.get("police_name") or "").strip()
    clean["police_role"] = str(data.get("police_role") or "").strip()
    clean["police_station"] = str(data.get("police_station") or "").strip()
    clean["police_delegate"] = str(data.get("police_delegate") or "").strip()
    clean["police_city"] = str(data.get("police_city") or "").strip()
    if clean["text_model"] in GROK_TEXT_API_NAMES and not plausible_xai_api_key(clean["grok_api_key"]):
        clean["text_model"] = LOCAL_TEXT_SERVER_NAME
    if clean["text_model"] in DEEPSEEK_API_NAMES and not plausible_deepseek_api_key(clean["deepseek_api_key"]):
        clean["text_model"] = LOCAL_TEXT_SERVER_NAME
    if clean["parts_model"] in GROK_TEXT_API_NAMES and not plausible_xai_api_key(clean["grok_api_key"]):
        clean["parts_model"] = LOCAL_TEXT_SERVER_NAME
    if clean["parts_model"] == DEEPSEEK_TEXT_NAME and not plausible_deepseek_api_key(clean["deepseek_api_key"]):
        clean["parts_model"] = LOCAL_TEXT_SERVER_NAME
    # Modelos por tarefa (histórico, oitiva e qualificação) e raciocínio das
    # partes: preservados com fallback para as chaves gerais de texto.
    task_preserved: dict[str, object] = {}
    for task, keys in TEXT_TASK_KEYS.items():
        model_key, reasoning_key, proxy_key = keys
        raw_model = migrate_text_model_name(str(data.get(model_key) or ""))
        model_value = raw_model if raw_model in text_model_names else clean["text_model"]
        if model_value in GROK_TEXT_API_NAMES and not plausible_xai_api_key(grok_api_key):
            model_value = LOCAL_TEXT_SERVER_NAME
        elif model_value in DEEPSEEK_API_NAMES and not plausible_deepseek_api_key(deepseek_api_key):
            model_value = LOCAL_TEXT_SERVER_NAME
        task_preserved[model_key] = model_value
        task_preserved[proxy_key] = proxy_model(data.get(proxy_key), "grok")
        effective_model = task_preserved[proxy_key] if model_value == IA_PROXY_NAME else model_value
        task_preserved[reasoning_key] = normalize_reasoning(
            data.get(reasoning_key),
            effective_model,
            via_proxy=model_value == IA_PROXY_NAME,
        )
    clean.update(task_preserved)
    clean["parts_reasoning"] = normalize_reasoning(
        data.get("parts_reasoning"),
        clean["parts_proxy_model"] if clean["parts_model"] == IA_PROXY_NAME else clean["parts_model"],
        via_proxy=clean["parts_model"] == IA_PROXY_NAME,
    )
    # VAD removido
    return clean


def save_settings(data: dict) -> dict:
    """Grava atômico: temp no mesmo diretório → fsync → .bak do anterior válido → replace.

    Se qualquer etapa falhar, o settings.json atual fica intacto e o temp é
    removido (a exceção propaga como no write_text anterior).
    """
    clean = normalize_settings(data)
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(clean, ensure_ascii=False, indent=2)
    fd, tmp_name = tempfile.mkstemp(
        dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        if path.is_file() and _parse_settings_file(path) is not None:
            shutil.copyfile(path, backup_settings_path())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return clean


def local_asr_threads_for(settings: dict, model_id: str, category: str) -> int:
    """Resolve o ajuste do modelo, usando o valor legado da categoria como padrão."""
    saved = settings.get("local_asr_model_threads")
    value = saved.get(model_id) if isinstance(saved, dict) else None
    if value is None:
        value = settings.get(f"local_asr_{category}_threads")
    return clamp_int(value, 1, max_local_asr_threads(), default_local_asr_threads())


def clamp_int(value, minimum: int, maximum: int, fallback: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return max(minimum, min(maximum, number))
