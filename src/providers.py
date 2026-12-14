"""Catalogo de provedores STT/texto, defaults de configuracao e leitura da selecao atual.

Para adicionar um provedor STT: (1) constantes aqui, (2) DEFAULT_SETTINGS aqui,
(3) campos de formulario em stt_clients.py, (4) rotulo na UI em sig_app.py.
Sem Tkinter; sem I/O proprio (recebe dicts de settings de quem chamou)."""

# `app_env` só é usado para o default dos sliders dependerem dos NÚCLEOS desta
# máquina (n/2) — não há ciclo: app_env não importa nenhum módulo do projeto.
from app_env import (
    default_local_asr_threads,
    default_parallelism,
    physical_cpu_count,
)


# API keys are supplied by the user in Settings and are never shipped in source.
IMEI_API_KEY = ""


DEFAULT_SETTINGS = {
    "convert_parallel": 8,
    "transcribe_parallel": 16,
    # VAD paralelo: nº de processos do VAD (cada worker é single-threaded, então
    # é quantos núcleos o VAD ocupa). Padrão = metade dos núcleos FÍSICOS desta
    # máquina, com arredondamento para cima em nº ímpar (regra do usuário, 13/09).
    "vad_parallel": default_parallelism(physical_cpu_count()),
    "grok_chunk_ms": 100,
    "grok_rest_requests": False,
    "transcription_server": "servidor",
    # Seletor independente da aba Ocorrência (microfone vermelho / ao vivo).
    "transcription_streaming_server": "servidor",
    # Threads dos motores locais (padrão: núcleos físicos − 1).
    "local_asr_offline_threads": default_local_asr_threads(physical_cpu_count()),
    "local_asr_streaming_threads": default_local_asr_threads(physical_cpu_count()),
    "multi_transcription_models": ["servidor"],
    "transcription_language": "pt",
    "transcription_language_custom": {},
    # Perfis de keywords do STT: várias listas nomeadas, uma ativa por vez.
    # A montagem do parâmetro continua sendo POR PROVEDOR (ver stt_provider_rules).
    "stt_keyword_profiles": {},
    "stt_keyword_profile": "",
    "text_model": "IA-Proxy",
    "text_reasoning": "low",
    "ia_proxy_model": "grok-latest",
    "ia_proxy_provider": "grok",
    "history_model": "IA-Proxy",
    "history_reasoning": "low",
    "history_proxy_model": "grok-latest",
    "statement_model": "IA-Proxy",
    "statement_reasoning": "low",
    "statement_proxy_model": "grok-latest",
    "parts_extraction": "uppercase",
    "parts_model": "IA-Proxy",
    "parts_proxy_model": "grok-latest",
    "parts_proxy_provider": "grok",
    "parts_reasoning": "low",
    "qualification_model": "IA-Proxy",
    "qualification_reasoning": "low",
    "qualification_proxy_model": "grok-latest",
    "grok_api_key": "",
    "deepseek_api_key": "",
    "deepgram_api_key": "",
    "assemblyai_api_key": "",
    "elevenlabs_api_key": "",
    "metamuse_api_key": "",
    "alibaba_api_key": "",
    "gcloud_api_key": "",
    "g_ai_studio_api_key": "",
    "gemini_language_mode": "pt-BR",
    "gemini_timestamps": False,
    "gemini_language_custom": "",
    # Lista PRÉ-COMPILADA de hotwords da Alibaba, POR MODELO alvo (a do
    # WebSocket não vale para o arquivo e vice-versa):
    # {"<target_model>": {"id": "vocab-sig-...", "terms": [...]}}.
    "alibaba_vocabulary_by_model": {},
    "deepgram_language_mode": "pt-BR",
    "deepgram_language_custom": "",
    "assemblyai_language_mode": "pt",
    "assemblyai_language_custom": "",
    "elevenlabs_language_mode": "pt",
    "elevenlabs_language_custom": "",
    "metamuse_language_mode": "pt",
    "metamuse_language_custom": "",
    "alibaba_language_mode": "pt",
    "alibaba_language_custom": "",
    "grok_language_mode": "pt",
    "grok_language_custom": "",
    "imei_api_key": IMEI_API_KEY,
    "police_name": "",
    "police_role": "",
    "police_station": "",
    "police_delegate": "",
    "police_city": "",
}


# Identificadores aceitos na PRIMEIRA palavra de cada linha do arquivo de
# importação de chaves (as linhas podem vir em qualquer ordem). O restante da
# linha é a chave. Regra do usuário (10/09): a primeira palavra é sempre o
# identificador, então nomes com espaço das versões antigas ("Meta Muse Voice",
# "Imei Check") deixam de existir como identificador.
API_KEY_IMPORT_FIELDS = {
    "deepseek": "deepseek_api_key",
    "xai": "grok_api_key",
    "meta": "metamuse_api_key",
    "metamuse": "metamuse_api_key",
    "elevenlabs": "elevenlabs_api_key",
    "deepgram": "deepgram_api_key",
    "assemblyai": "assemblyai_api_key",
    "alibaba": "alibaba_api_key",
    "gcloud": "gcloud_api_key",
    "gaistudio": "g_ai_studio_api_key",
    "gemini": "g_ai_studio_api_key",
    "imeicheck": "imei_api_key",
}

# Palavras que denunciam sobra do NOME do serviço depois do identificador
# (linha no formato antigo, com o nome em várias palavras). Sem esta guarda,
# "Meta Muse Voice <chave>" seria lido como identificador "Meta" + chave
# "Muse Voice <chave>" e gravaria uma chave errada em silêncio.
API_KEY_IMPORT_LEFTOVER_WORDS = frozenset(
    {"muse", "voice", "check", "fun", "asr", "qwen", "cloud", "api", "key", "chaves"}
)


GROK_API_NAME = "Grok STT"


GROK_STT_URL = "https://api.x.ai/v1/stt"


GROK_STT_WEBSOCKET_URL = "wss://api.x.ai/v1/stt"


DEEPGRAM_API_NAME = "Deepgram Nova 3"


DEEPGRAM_STT_URL = "https://api.deepgram.com/v1/listen"


DEEPGRAM_STT_WEBSOCKET_URL = "wss://api.deepgram.com/v1/listen"


ASSEMBLYAI_API_NAME = "AssemblyAI Universal-3.5 Pro"


ASSEMBLYAI_SYNC_URL = "https://sync.assemblyai.com/transcribe"


ASSEMBLYAI_WEBSOCKET_URL = "wss://streaming.assemblyai.com/v3/ws"


ELEVENLABS_API_NAME = "ElevenLabs Scribe v2 Realtime"


ELEVENLABS_STT_URL = "https://api.elevenlabs.io/v1/speech-to-text"


ELEVENLABS_WEBSOCKET_URL = "wss://api.elevenlabs.io/v1/speech-to-text/realtime"


META_MUSE_API_NAME = "Meta Muse Voice"


META_MUSE_STT_URL = "https://api.meta.ai/v1/asr/transcribe"


META_MUSE_STT_WEBSOCKET_URL = "wss://api.meta.ai/v1/asr/realtime"


META_MUSE_MODEL = "muse-voice-transcribe-1.0"


ALIBABA_API_NAME = "Alibaba Fun ASR/Qwen"


ALIBABA_REST_URL = "https://dashscope-intl.aliyuncs.com/api/v1/services/aigc/multimodal-generation/generation"


ALIBABA_WEBSOCKET_URL = "wss://dashscope-intl.aliyuncs.com/api-ws/v1/inference"


ALIBABA_REST_MODEL = "fun-asr-flash-2026-06-15"


ALIBABA_WS_MODEL = "qwen-audio-3.0-asr-flash-streaming"

GEMINI_API_NAME = "Gemini 3.5 Transcribe"
GEMINI_STT_MODEL = "gemini-3.5-transcribe"
GEMINI_LIVE_MODEL = "gemini-3.5-transcribe-live"
GEMINI_STT_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
GEMINI_WEBSOCKET_URL = "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"


GROK_TEXT_URL = "https://api.x.ai/v1/responses"


DEEPSEEK_TEXT_URL = "https://api.deepseek.com/chat/completions"


# Alias GENÉRICO do Grok (regra do usuário, 23/09): substitui o antigo
# "grok-4.6" em TODAS as requisições e em todas as referências de interface.
# O modelo non-reasoning (grok-4.20...) permanece igual.
GROK_TEXT_NAME = "grok-latest"


GROK_NON_REASONING_TEXT_NAME = "grok-4.20-0309-non-reasoning"


GROK_NON_REASONING_LEGACY_NAME = "grok-4.20-non-reasoning"


# Nome do modelo DeepSeek usado nas requisições. O provedor recomenda o nome
# "deepseek-flash" (10/09): os nomes legados "deepseek-v4-flash" e
# "deepseek-v4-flash-vision-exp" ainda são ACEITOS, mas os modelos foram
# aposentados — as requisições são servidas pelo DeepSeek-V4.1-Flash e cobradas
# no preço do Flash. Usar o nome atual evita trocar o app a cada modelo novo.
DEEPSEEK_TEXT_NAME = "deepseek-flash"


DEEPSEEK_LEGACY_NAMES = {
    "deepseek-v4-flash",
    "deepseek-v4-flash-vision-exp",
    "deepseek v4 flash",
    "deepseek v4-flash",
}


def migrate_text_model_name(value: str) -> str:
    """Nome de modelo de texto com os legados JÁ convertidos.

    Necessário antes de comparar com o catálogo (`read_text_models`): sem isto,
    um `history_model` antigo deixaria de casar com o catálogo e cairia
    silenciosamente no `text_model` geral (IA-Proxy) — trocando o provedor que
    o usuário tinha escolhido. Cobre o DeepSeek aposentado e os nomes
    anteriores do servidor local, guardados em
    `TEXT_MODEL_LEGACY_NAMES` — definido mais abaixo, junto das constantes.
    """
    candidate = str(value or "").strip()
    folded = candidate.casefold()
    if folded in DEEPSEEK_LEGACY_NAMES or folded.startswith("deepseek-v4-") or folded.startswith("deepseek v4"):
        return DEEPSEEK_TEXT_NAME
    return TEXT_MODEL_LEGACY_NAMES.get(folded, candidate)


IA_PROXY_NAME = "IA-Proxy"


IA_PROXY_PRIMARY_URL = "http://servidor:8500"


# Servidor de texto local ativo.
LOCAL_SERVER_BASE_URL = "http://servidor:8402"


LOCAL_SERVER_CHAT_URL = f"{LOCAL_SERVER_BASE_URL}/v1/chat/completions"


# Nome exibido e identificador enviado ao servidor local.
LOCAL_TEXT_SERVER_NAME = "servidor (local)"


_local_text_model_id = ""


def local_text_model_id() -> str:
    return _local_text_model_id


def set_local_text_model_id(model_id: str) -> None:
    global _local_text_model_id
    _local_text_model_id = str(model_id or "").strip()


def local_text_model_label(model_id: str = "") -> str:
    name = str(model_id or local_text_model_id()).replace("\\", "/").rsplit("/", 1)[-1]
    if name.lower().endswith(".gguf"):
        name = name[:-5]
    return f"servidor ({name})" if name else LOCAL_TEXT_SERVER_NAME


LOCAL_TEXT_SERVER_URL = LOCAL_SERVER_CHAT_URL


LOCAL_TEXT_SERVER_NAMES = {LOCAL_TEXT_SERVER_NAME}


# Nomes aceitos do servidor local (nome exibido ou id).
LOCAL_SERVER_NAMES = LOCAL_TEXT_SERVER_NAMES


# Nomes ANTIGOS que ainda existem em settings.json gravadas. Sem migrar, o
# valor velho não casa com o catálogo e a seleção cai silenciosamente no
# text_model geral (mesma família do bug do deepseek-v4-flash). Chave em
# casefold, porque `migrate_text_model_name` compara assim.
TEXT_MODEL_LEGACY_NAMES = {
    "grok-4.6": GROK_TEXT_NAME,
    "servidor (gemma-4-26b-a4b-abliterated)": LOCAL_TEXT_SERVER_NAME,
    "servidor (qwen-2.5-3b-instruct-abliterated)": LOCAL_TEXT_SERVER_NAME,
    "servidor (qwen2.5)": LOCAL_TEXT_SERVER_NAME,
    "qwen2.5-7b": LOCAL_TEXT_SERVER_NAME,
    "servidor (gemma4)": LOCAL_TEXT_SERVER_NAME,
    "gemma4": LOCAL_TEXT_SERVER_NAME,
}


def local_server_parameters(model: str, max_tokens: int | None = None) -> dict:
    """Parâmetros de texto do servidor local — fonte única dos modelos.

    O catálogo não declara `max_tokens`: o TextModelClient mede em cada
    chamada no `/tokenize` × 1.5. Ter uma fonte única evita que os dois dicts
    (catálogo e `selected_text_model`) divirjam.
    """
    parameters = {
        "model": model,
        "chat_template_kwargs": {"enable_thinking": False},
        "temperature": 0.0,
        "seed": 1,
        "top_k": 1,
        "top_p": 1,
    }
    if max_tokens:
        parameters["max_tokens"] = int(max_tokens)
    return parameters


GROK_TEXT_API_NAMES = {GROK_TEXT_NAME, GROK_NON_REASONING_TEXT_NAME}


DEEPSEEK_API_NAMES = {DEEPSEEK_TEXT_NAME}


PARTS_EXTRACTION_LABELS = {
    "uppercase": "Palavras em maiúsculas",
    "name_database": "Base de nomes",
    "ai": "IA",
}


# Servidor STT LOCAL (Granite NAR). É o único modelo que transcreve em fatias
# REST com intervalo ajustável — por isso é ele que "possui" o controle
# "- t = +" da tela de Ocorrência (a visibilidade do grupo é decidida por
# `is_local_granite_transcription_server`).
LOCAL_GRANITE_SERVER_NAME = "servidor"


LOCAL_GRANITE_SERVER_URL = "http://servidor:8100"


LOCAL_GRANITE_STT_MODEL = "granite-speech-4.1-2b-nar"


_local_granite_model_id = ""


def local_granite_model_id() -> str:
    return _local_granite_model_id


def set_local_granite_model_id(model_id: str) -> None:
    global _local_granite_model_id
    _local_granite_model_id = str(model_id or "").strip()


# O MESMO endpoint local roda Granite ou Nemotron, escolhido no painel do
# servidor. A descoberta é sempre o `/health` (campo `model`, ver
# GraniteUploader.refresh_local_granite_model): aqui só classificamos o
# identificador já lido. Nome desconhecido/sem detecção = "granite", que é o
# contrato histórico do app (só `files`, sem idioma/diarização/tempos).
LOCAL_NEMOTRON_MARKER = "nemotron"


def local_stt_engine(model_id: str | None = None) -> str:
    """Motor do servidor STT local: "granite" ou "nemotron"."""
    candidate = str(
        model_id if model_id is not None else (local_granite_model_id() or LOCAL_GRANITE_STT_MODEL)
    ).strip().casefold()
    return "nemotron" if LOCAL_NEMOTRON_MARKER in candidate else "granite"


def is_local_nemotron_transcription_server() -> bool:
    """True quando o servidor STT local está anunciando o Nemotron."""
    return local_stt_engine() == "nemotron"


# ---------------------------------------------------------------------------
# ASR 100% LOCAL (CPU) — modelos baixados sob demanda do R2 (`asr-models/`).
# Os nomes abaixo são SELETORES, não servidores de rede: `url` vazia e
# o motor real vive em `local_asr_engine` (offline) / streaming Nemotron.
# ---------------------------------------------------------------------------
LOCAL_ASR_QUALCOMM_NAME = "local_qualcomm_parakeet"
LOCAL_ASR_PARAKEET_V3_NAME = "local_parakeet_v3"
LOCAL_ASR_TAGARELA_NAME = "local_tagarela"
LOCAL_ASR_PARAKEET_PTBR_30S_NAME = "local_parakeet_ptbr_30s"
LOCAL_ASR_NEMOTRON_560_NAME = "local_nemotron_560ms"
LOCAL_ASR_NEMOTRON_1120_NAME = "local_nemotron_1120ms"
LOCAL_ASR_NEMOTRON_320_NAME = "local_nemotron_320ms"

LOCAL_ASR_OFFLINE_NAMES = (
    LOCAL_ASR_QUALCOMM_NAME,
    LOCAL_ASR_PARAKEET_V3_NAME,
    LOCAL_ASR_TAGARELA_NAME,
    LOCAL_ASR_PARAKEET_PTBR_30S_NAME,
)
LOCAL_ASR_STREAMING_NAMES = (
    LOCAL_ASR_NEMOTRON_320_NAME,
    LOCAL_ASR_NEMOTRON_560_NAME,
    LOCAL_ASR_NEMOTRON_1120_NAME,
)
LOCAL_ASR_ALL_NAMES = LOCAL_ASR_OFFLINE_NAMES + LOCAL_ASR_STREAMING_NAMES

LOCAL_ASR_MODEL_ID_BY_SERVER = {
    LOCAL_ASR_QUALCOMM_NAME: "qualcomm_parakeet_p",
    LOCAL_ASR_PARAKEET_V3_NAME: "parakeet_v3_int8",
    LOCAL_ASR_TAGARELA_NAME: "tagarela_int8",
    LOCAL_ASR_PARAKEET_PTBR_30S_NAME: "parakeet_ptbr_30s_int8",
    LOCAL_ASR_NEMOTRON_560_NAME: "nemotron_560ms_int8",
    LOCAL_ASR_NEMOTRON_1120_NAME: "nemotron_1120ms_int8",
    LOCAL_ASR_NEMOTRON_320_NAME: "nemotron_320ms_int8",
}
LOCAL_ASR_LABELS = {
    LOCAL_ASR_QUALCOMM_NAME: "Local (Qualcomm Parakeet) - CPU",
    LOCAL_ASR_PARAKEET_V3_NAME: "Local (Parakeet v3)",
    LOCAL_ASR_TAGARELA_NAME: "Local (TAGARELA PT-BR)",
    LOCAL_ASR_PARAKEET_PTBR_30S_NAME: "Local (Parakeet PT-BR 30s)",
    LOCAL_ASR_NEMOTRON_560_NAME: "Local (Nemotron 560 ms)",
    LOCAL_ASR_NEMOTRON_1120_NAME: "Local (Nemotron 1120 ms)",
    LOCAL_ASR_NEMOTRON_320_NAME: "Local (Nemotron 320 ms)",
}


def is_local_asr_offline_server(name: str) -> bool:
    return str(name or "").strip() in LOCAL_ASR_OFFLINE_NAMES


def is_local_asr_streaming_server(name: str) -> bool:
    return str(name or "").strip() in LOCAL_ASR_STREAMING_NAMES


def is_local_asr_server(name: str) -> bool:
    return str(name or "").strip() in LOCAL_ASR_ALL_NAMES


def local_asr_model_id_for_server(name: str) -> str | None:
    return LOCAL_ASR_MODEL_ID_BY_SERVER.get(str(name or "").strip())


def _local_asr_descriptors() -> list[dict]:
    descritores = []
    for name in LOCAL_ASR_ALL_NAMES:
        categoria = "offline" if name in LOCAL_ASR_OFFLINE_NAMES else "streaming"
        descritores.append(
            {
                "name": name,
                "url": "",
                "parameters": {"model": LOCAL_ASR_MODEL_ID_BY_SERVER[name]},
                "selected": False,
                "is_local_asr": True,
                "local_asr_category": categoria,
                "local_asr_model_id": LOCAL_ASR_MODEL_ID_BY_SERVER[name],
            }
        )
    return descritores


def _installed_local_model_ids() -> set[str]:
    """Import tardio: ``local_asr_store`` não importa ``providers`` (sem ciclo)."""
    try:
        from local_asr_store import installed_model_ids
        return set(installed_model_ids())
    except Exception:
        return set()


def _transcription_servers_for_category(category: str, installed_model_ids: set[str] | None = None) -> list[dict]:
    """Locais instalados da categoria no topo + remotos (fonte única dos dois seletores)."""
    instalados = _installed_local_model_ids() if installed_model_ids is None else set(installed_model_ids)
    locais = [
        server for server in _local_asr_descriptors()
        if server["local_asr_category"] == category
        and server["local_asr_model_id"] in instalados
    ]
    remotos = [
        server for server in read_transcription_servers()
        if not server.get("is_local_asr")
    ]
    return locais + remotos


def read_rest_transcription_servers(installed_model_ids: set[str] | None = None) -> list[dict]:
    """Catálogo do seletor REST/offline: locais offline instalados no topo."""
    return _transcription_servers_for_category("offline", installed_model_ids)


def read_streaming_transcription_servers(installed_model_ids: set[str] | None = None) -> list[dict]:
    """Catálogo do seletor Streaming/WebSocket: locais streaming instalados no topo."""
    return _transcription_servers_for_category("streaming", installed_model_ids)


def read_transcription_servers() -> list[dict]:
    servers = [
        {
            "name": LOCAL_GRANITE_SERVER_NAME,
            "url": LOCAL_GRANITE_SERVER_URL,
            "parameters": {"model": LOCAL_GRANITE_STT_MODEL},
            "selected": True,
        }
    ]
    grok_selected = any(server["name"] == GROK_API_NAME for server in servers if server["selected"])
    deepgram_selected = any(server["name"] == DEEPGRAM_API_NAME for server in servers if server["selected"])
    assemblyai_selected = any(server["name"] == ASSEMBLYAI_API_NAME for server in servers if server["selected"])
    elevenlabs_selected = any(server["name"] == ELEVENLABS_API_NAME for server in servers if server["selected"])
    metamuse_selected = any(server["name"] == META_MUSE_API_NAME for server in servers if server["selected"])
    alibaba_selected = any(server["name"] == ALIBABA_API_NAME for server in servers if server["selected"])
    gemini_selected = any(server["name"] == GEMINI_API_NAME for server in servers if server["selected"])
    api_selected = grok_selected or deepgram_selected or assemblyai_selected or elevenlabs_selected or metamuse_selected or alibaba_selected or gemini_selected
    plain_servers = [
        {**server, "selected": server["selected"] and not api_selected}
        for server in servers
        if server["name"] not in (GROK_API_NAME, DEEPGRAM_API_NAME, ASSEMBLYAI_API_NAME, ELEVENLABS_API_NAME, META_MUSE_API_NAME, ALIBABA_API_NAME, GEMINI_API_NAME)
    ]
    return plain_servers + [
        {
            "name": GEMINI_API_NAME,
            "url": GEMINI_STT_URL,
            "parameters": {"model": GEMINI_STT_MODEL},
            "selected": gemini_selected,
            "is_gemini_api": True,
        },
        {
            "name": GROK_API_NAME,
            "url": GROK_STT_URL,
            "parameters": {"model": "Speech to Text"},
            "selected": grok_selected,
            "is_grok_api": True,
        },
        {
            "name": DEEPGRAM_API_NAME,
            "url": DEEPGRAM_STT_URL,
            "parameters": {"model": "Nova 3"},
            "selected": deepgram_selected,
            "is_deepgram_api": True,
        },
        {
            "name": ASSEMBLYAI_API_NAME,
            "url": ASSEMBLYAI_SYNC_URL,
            "parameters": {"model": "Universal-3.5 Pro"},
            "selected": assemblyai_selected,
            "is_assemblyai_api": True,
        },
        {
            "name": ELEVENLABS_API_NAME,
            "url": ELEVENLABS_STT_URL,
            "parameters": {"model": "scribe_v2_realtime"},
            "selected": elevenlabs_selected,
            "is_elevenlabs_api": True,
        },
        {
            "name": META_MUSE_API_NAME,
            "url": META_MUSE_STT_URL,
            "parameters": {"model": META_MUSE_MODEL},
            "selected": metamuse_selected,
            "is_metamuse_api": True,
        },
        {
            "name": ALIBABA_API_NAME,
            "url": ALIBABA_REST_URL,
            "parameters": {"model": ALIBABA_REST_MODEL},
            "selected": alibaba_selected,
            "is_alibaba_api": True,
        },
    ] + _local_asr_descriptors()


def read_text_models() -> list[dict]:
    integrated_models = [
        {
            "name": IA_PROXY_NAME,
            "url": IA_PROXY_PRIMARY_URL,
            "parameters": {
                "model": GROK_TEXT_NAME,
                "temperature": 0.0,
                "max_output_tokens": 10000,
                "reasoning": {"effort": "low"},
            },
            "selected": True,
            "provider": "xai",
            "is_grok_api": False,
            "is_deepseek_api": False,
            "is_xai_proxy": True,
        },
        {
            "name": LOCAL_TEXT_SERVER_NAME,
            "url": LOCAL_TEXT_SERVER_URL,
            "parameters": local_server_parameters(local_text_model_id()),
            "selected": False,
            "provider": "servidor",
            "is_grok_api": False,
            "is_deepseek_api": False,
            "is_xai_proxy": False,
        },
        {
            "name": GROK_TEXT_NAME,
            "url": GROK_TEXT_URL,
            "parameters": {
                "model": GROK_TEXT_NAME,
                "temperature": 0.0,
                "max_output_tokens": 10000,
                "reasoning": {"effort": "low"},
            },
            "selected": False,
            "provider": "xai",
            "is_grok_api": True,
            "is_deepseek_api": False,
            "is_xai_proxy": False,
        },
        {
            "name": GROK_NON_REASONING_TEXT_NAME,
            "url": GROK_TEXT_URL,
            "parameters": {
                "model": GROK_NON_REASONING_TEXT_NAME,
                "temperature": 0.0,
                "max_output_tokens": 10000,
            },
            "selected": False,
            "provider": "xai",
            "is_grok_api": True,
            "is_deepseek_api": False,
            "is_xai_proxy": False,
        },
        {
            "name": DEEPSEEK_TEXT_NAME,
            "url": DEEPSEEK_TEXT_URL,
            "parameters": {
                "model": DEEPSEEK_TEXT_NAME,
                "temperature": 0.0,
                "max_tokens": 10000,
                "reasoning_effort": "none",
            },
            "selected": False,
            "provider": "deepseek",
            "is_grok_api": False,
            "is_deepseek_api": True,
            "is_xai_proxy": False,
        },
    ]
    return integrated_models


def selected_text_model_config(settings: dict, name_key: str = "text_model") -> dict:
    models = read_text_models()
    name = migrate_text_model_name(str(settings.get(name_key) or settings.get("text_model") or ""))
    return (
        next((model for model in models if model["name"] == name), None)
        or next((model for model in models if model["selected"]), None)
        or models[0]
    )


def text_model_label(model: dict) -> str:
    """Rótulo EXIBIDO de um modelo de texto nos menus (Configurações/Status).

    O servidor local mostra o modelo anunciado em /v1/models.
    Modelos cujo nome já é o identificador da requisição
    (IA-Proxy, Grok, DeepSeek) também saem limpos; o resto mantém o formato
    `nome (model)`. FONTE ÚNICA: os menus montam o rótulo por aqui.
    """
    name = str(model.get("name") or "")
    if name == LOCAL_TEXT_SERVER_NAME or model.get("provider") == "servidor":
        return local_text_model_label(str((model.get("parameters") or {}).get("model") or ""))
    if (
        name == IA_PROXY_NAME
        or name in GROK_TEXT_API_NAMES
        or name in DEEPSEEK_API_NAMES
        or name in LOCAL_SERVER_NAMES
    ):
        return name
    request_model = (model.get("parameters") or {}).get("model") or "modelo não informado"
    return f"{name} ({request_model})"


def selected_transcription_server(settings: dict) -> dict:
    servers = read_transcription_servers()
    name = settings.get("transcription_server")
    return (
        next((server for server in servers if server["name"] == name), None)
        or next((server for server in servers if server["selected"]), None)
        or servers[0]
    )


def transcription_server_label(server: dict) -> str:
    if server["name"] in LOCAL_ASR_LABELS:
        return LOCAL_ASR_LABELS[server["name"]]
    if server["name"] in {GROK_API_NAME, GEMINI_API_NAME}:
        return server["name"]
    model = server["parameters"].get("model", "modelo não informado")
    if server["name"] == LOCAL_GRANITE_SERVER_NAME:
        model = local_granite_model_id() or model
    return f"{server['name']} ({model})"


def selected_streaming_transcription_server(settings: dict) -> dict:
    """Servidor do seletor Streaming/WebSocket (microfone vermelho).

    Configurações antigas não têm a chave: herdam o ``transcription_server`` já
    migrado. Um modelo local offline-only nunca é válido aqui.
    """
    servers = read_transcription_servers()
    name = str(
        settings.get("transcription_streaming_server")
        or settings.get("transcription_server")
        or ""
    ).strip()
    server = next((item for item in servers if item["name"] == name), None)
    if server is None or server["name"] in LOCAL_ASR_OFFLINE_NAMES:
        return next(item for item in servers if item["name"] == LOCAL_GRANITE_SERVER_NAME)
    return server


def settings_for_streaming_transcription(settings: dict) -> dict:
    """Cópia de settings com ``transcription_server`` = seleção streaming.

    Permite reusar ``is_grok_transcription``, ``transcribe_url`` etc. sem
    duplicar a classificação por provedor.
    """
    selecionado = settings.copy()
    selecionado["transcription_server"] = selected_streaming_transcription_server(settings)["name"]
    return selecionado


def parse_api_keys_text(text: str) -> dict[str, str]:
    """Extrai chaves de linhas no formato ``Identificador chave``.

    A PRIMEIRA palavra é o identificador (Deepseek, xAI, Meta, ElevenLabs,
    Deepgram, AssemblyAI, Alibaba, ImeiCheck) e o restante da linha é a chave —
    as linhas podem vir em qualquer ordem. Espaços dentro da chave são ruído de
    formatação e são removidos (a chave de um provedor nunca tem espaços).
    Linhas vazias, sem chave, de identificador desconhecido ou que ainda tragam
    o nome do serviço em várias palavras (formato antigo) são ignoradas. Quando
    o identificador aparece mais de uma vez, a última chave informada prevalece.
    """
    imported: dict[str, str] = {}
    for raw_line in str(text).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        identifier, remainder = parts
        field_name = API_KEY_IMPORT_FIELDS.get(identifier.casefold())
        if not field_name:
            continue
        words = remainder.split()
        if not words:
            continue
        # Sobra do nome do serviço (formato antigo) não é chave.
        if words[0].casefold() in API_KEY_IMPORT_LEFTOVER_WORDS:
            continue
        api_key = "".join(words)
        if not api_key:
            continue
        imported[field_name] = api_key
    return imported


def fallback_text_model_for_missing_api_key(
    model_name: str,
    grok_api_key: str,
    deepseek_api_key: str,
) -> str:
    """Retorna o servidor local quando um modelo de texto direto perdeu sua chave."""
    candidate = str(model_name or "").strip()
    if candidate in GROK_TEXT_API_NAMES and not str(grok_api_key or "").strip():
        return LOCAL_TEXT_SERVER_NAME
    if candidate in DEEPSEEK_API_NAMES and not str(deepseek_api_key or "").strip():
        return LOCAL_TEXT_SERVER_NAME
    return candidate


def fallback_transcription_server_for_missing_api_key(
    server_name: str,
    grok_api_key: str,
    deepgram_api_key: str,
    assemblyai_api_key: str,
    elevenlabs_api_key: str,
    metamuse_api_key: str = "",
    alibaba_api_key: str = "",
    g_ai_studio_api_key: str = "",
) -> str:
    """Retorna o Granite NAR quando um servidor STT perdeu sua chave."""
    candidate = str(server_name or "").strip()
    api_keys = {
        GROK_API_NAME: grok_api_key,
        DEEPGRAM_API_NAME: deepgram_api_key,
        ASSEMBLYAI_API_NAME: assemblyai_api_key,
        ELEVENLABS_API_NAME: elevenlabs_api_key,
        META_MUSE_API_NAME: metamuse_api_key,
        ALIBABA_API_NAME: alibaba_api_key,
        GEMINI_API_NAME: g_ai_studio_api_key,
    }
    if candidate in api_keys and not str(api_keys[candidate] or "").strip():
        return DEFAULT_SETTINGS["transcription_server"]
    return candidate


def plausible_xai_api_key(value: str) -> bool:
    key = value.strip()
    return len(key) == 84 and key[:4].casefold() == "xai-"


def plausible_deepseek_api_key(value: str) -> bool:
    key = value.strip()
    return len(key) == 35 and key.startswith("sk-")


def plausible_elevenlabs_api_key(value: str) -> bool:
    key = (value or "").strip()
    return 20 <= len(key) <= 64 and all(
        char.isalnum() or char in "-_" for char in key
    )


def plausible_assemblyai_api_key(value: str) -> bool:
    key = (value or "").strip()
    return 32 <= len(key) <= 64 and all(
        char in "0123456789abcdefABCDEF" for char in key
    )


def settings_for_transcription_server(settings: dict, server_name: str) -> dict:
    selected = settings.copy()
    selected["transcription_server"] = server_name
    return selected


# Todos os provedores atuais têm uma rota REST para arquivos, incluindo Muse
# e Scribe v2. O nome histórico do ElevenLabs identifica também a configuração
# da aba Ocorrência; o lote usa model_id=scribe_v2.
REALTIME_ONLY_TRANSCRIPTION_SERVERS: frozenset[str] = frozenset()


def is_realtime_only_transcription_server(server_name: str) -> bool:
    """True para modelo exclusivo de WebSocket/ao vivo (não aceito em lote)."""
    candidate = str(server_name or "").strip()
    return (
        candidate in REALTIME_ONLY_TRANSCRIPTION_SERVERS
        or candidate in LOCAL_ASR_STREAMING_NAMES
    )


def is_local_granite_transcription_server(server_name: str) -> bool:
    """True para o servidor STT LOCAL (Granite NAR).

    É o ÚNICO modelo que ganha o controle "- t = +" (intervalo de tempo das
    fatias REST) na linha de controles da tela de Ocorrência: os provedores de
    API transcrevem por WebSocket/REST próprios e não têm esse parâmetro.
    Aceita tanto o NOME do servidor ("servidor") quanto o MODELO
    ("granite-speech-4.1-2b-nar"), porque a seleção circula nos dois formatos.
    """
    candidate = str(server_name or "").strip()
    if not candidate:
        return False
    return candidate in {LOCAL_GRANITE_SERVER_NAME, LOCAL_GRANITE_STT_MODEL}


# Nome do servidor STT -> provedor das regras de idioma/diarização
# (stt_provider_rules). O servidor local (Granite NAR) fica de fora: não tem
# parâmetro de idioma (mesma regra da aba Ocorrência e do app Android).
STT_PROVIDER_FLAGS = (
    ("gemini", "is_gemini_api"),
    ("grok", "is_grok_api"),
    ("deepgram", "is_deepgram_api"),
    ("assemblyai", "is_assemblyai_api"),
    ("elevenlabs", "is_elevenlabs_api"),
    ("metamuse", "is_metamuse_api"),
    ("alibaba", "is_alibaba_api"),
)


def transcription_provider_for_server(server_name: str) -> str | None:
    """Provedor de idioma de um servidor STT (None = servidor local/sem idioma)."""
    candidate = str(server_name or "").strip()
    if candidate in LOCAL_ASR_ALL_NAMES:
        return None
    for server in read_transcription_servers():
        if server["name"] != candidate:
            continue
        for provider, flag in STT_PROVIDER_FLAGS:
            if server.get(flag):
                return provider
        # Servidor local: só o Nemotron tem `language`; o Granite não tem
        # parâmetro de idioma e por isso continua devolvendo None.
        return "nemotron" if is_local_nemotron_transcription_server() else None
    return None


def transcription_providers_for_servers(server_names) -> list[str]:
    """Provedores de idioma do lote, na ordem de entrada e sem repetição."""
    providers: list[str] = []
    for name in server_names or []:
        provider = transcription_provider_for_server(name)
        if provider and provider not in providers:
            providers.append(provider)
    return providers


TEXT_TASK_KEYS = {
    "history": ("history_model", "history_reasoning", "history_proxy_model"),
    "statement": ("statement_model", "statement_reasoning", "statement_proxy_model"),
    "qualification": ("qualification_model", "qualification_reasoning", "qualification_proxy_model"),
}
