"""Identidade, caminhos e capacidade da maquina.

Responsabilidade unica: responder 'onde fica isto' (pastas, arquivos de
configuracao, host da maquina) e 'quanto esta maquina aguenta' (opcoes de
paralelismo por numero de nucleos). Nao le nem grava dados; nao conhece Tkinter.
Extraido de sig_app.py sem alteracao de comportamento (__file__ resolve para
o mesmo src/ de sig_app.py)."""

import os
import socket
import sys
from pathlib import Path


APP_NAME = "sig"


IMEI_HISTORY_FILE = "imei_history.txt"
QRCODE_HISTORY_FILE = "qrcode_history.jsonl"


def resource_path(relative: str) -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / relative
    return Path(__file__).resolve().parents[1] / relative


def app_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        executable_dir = Path(sys.executable).resolve().parent
        # Uma atualização antiga pode ter deixado o executável dentro de uma
        # subpasta (por exemplo, dist/g). O diretório principal é identificado
        # pelos recursos que o SIG precisa para funcionar.
        runtime_markers = ("ffmpeg.exe", "ffplay.exe", "vad_deps")
        for candidate in (executable_dir, *executable_dir.parents[:4]):
            if any((candidate / marker).exists() for marker in runtime_markers):
                return candidate
        return executable_dir
    return Path(__file__).resolve().parents[1]


def ffprobe_path(base: Path) -> Path:
    """Prefira a sonda sincronizada; dist e instalações antigas usam a raiz."""
    managed = base / '_internal' / 'tools' / 'ffprobe.exe'
    return managed if managed.is_file() else base / 'ffprobe.exe'


def project_root() -> Path:
    """Raiz do projeto — contém assets/, dist/, src/, sig.spec."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent.parent
    return Path(__file__).resolve().parents[1]


def settings_path() -> Path:
    base = Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base / "settings.json"


def hostname_online(hostname: str) -> bool:
    """True se o hostname resolve na rede (ex.: o servidor local 'servidor')."""
    try:
        socket.gethostbyname(hostname)
        return True
    except OSError:
        return False


def imei_history_path() -> Path:
    return settings_path().parent / IMEI_HISTORY_FILE


def qrcode_history_path() -> Path:
    return settings_path().parent / QRCODE_HISTORY_FILE


def physical_cpu_count() -> int:
    """Número de NÚCLEOS físicos da máquina — nunca threads de hardware.

    O SIG dimensiona os sliders de paralelismo por núcleos: `os.cpu_count()`
    devolve processadores LÓGICOS, e num Xeon de 18 núcleos isso dá 36 (18 × 2
    threads) — errado para a regra do usuário (1, 2, 3, ..., n, 3n/2, ..., 4n),
    que é definida em núcleos. No Windows a contagem vem de
    `GetLogicalProcessorInformationEx(RelationProcessorCore)`, que devolve uma
    entrada por núcleo físico (confirmado com o WMI: 18 núcleos / 36 threads).
    Fora do Windows, ou se a chamada falhar, cai em `os.cpu_count()`.
    """
    if os.name == "nt":
        nucleos = _windows_physical_core_count()
        if nucleos:
            return nucleos
    return max(1, os.cpu_count() or 1)


def _windows_physical_core_count() -> int | None:
    """Núcleos físicos via API do Windows; `None` se não for possível medir.

    Cada entrada do buffer começa com [RELATIONSHIP:DWORD][SIZE:DWORD] seguidos
    do conteúdo, então os registros são percorridos pelo próprio tamanho — sem
    depender do layout interno (que muda entre as versões do Windows).
    """
    try:
        import ctypes
        from ctypes import wintypes

        relation_processor_core = 0
        kernel32 = ctypes.windll.kernel32
        tamanho = wintypes.DWORD(0)
        # Primeira chamada: só para descobrir o tamanho necessário.
        kernel32.GetLogicalProcessorInformationEx(
            relation_processor_core, None, ctypes.byref(tamanho)
        )
        if tamanho.value <= 0:
            return None
        buffer = ctypes.create_string_buffer(tamanho.value)
        if not kernel32.GetLogicalProcessorInformationEx(
            relation_processor_core, buffer, ctypes.byref(tamanho)
        ):
            return None
        dados = buffer.raw
        offset = 0
        nucleos = 0
        while offset + 8 <= tamanho.value:
            relationship = int.from_bytes(dados[offset:offset + 4], "little")
            registro = int.from_bytes(dados[offset + 4:offset + 8], "little")
            if registro <= 0:
                break
            if relationship == relation_processor_core:
                nucleos += 1
            offset += registro
        return nucleos or None
    except Exception:
        return None


def cpu_parallel_options(cpu_count: int) -> list[int]:
    """Opções de Conversões paralelas: n/2, n, 2n e 4n núcleos (exemplos do
    usuário: 6 núcleos -> 3, 6, 12, 24; Xeon 18 -> 9, 18, 36, 72)."""
    half = max(1, cpu_count // 2)
    return sorted({half, cpu_count, cpu_count * 2, cpu_count * 4})


def default_parallelism(cpu_count: int) -> int:
    """Valor padrão das slidebars de paralelismo: metade dos núcleos (n/2).

    Tratamento inteligente para número ímpar de núcleos (regra do usuário):
    - arredonda n/2 para o inteiro mais próximo, sem nunca zerar;
    - 1 núcleo  -> 1 (n/2 = 0.5 -> 1, nunca 0);
    - 3 núcleos -> 2 (n/2 = 1.5 -> 2, não 1);
    - 5 núcleos -> 3 (n/2 = 2.5 -> 3);
    - 18 núcleos -> 9 (n/2 = 9).
    """
    return max(1, (cpu_count + 1) // 2)


def vad_parallel_options(cpu_count: int) -> list[int]:
    """Opções do slider "VAD": TODOS os inteiros de 1 até n (núcleos FÍSICOS).

    Regra do usuário (13/09): o VAD roda em processos separados e cada processo
    é single-threaded (a sessão ONNX usa 1 thread), então o valor é literalmente
    quantos núcleos o VAD ocupa — n opções, sem passos e sem teto artificial
    (ao contrário de Conversões, n + 6 opções até 4n, e Requisições, 2..16).
    """
    return list(range(1, max(1, int(cpu_count)) + 1))


def logical_cpu_count() -> int:
    """Threads lógicas do SO (isola ``os.cpu_count`` fora da UI).

    ``open_settings`` não pode chamar ``os.cpu_count`` diretamente (vacina
    AST): todo acesso passa por aqui.
    """
    return max(1, os.cpu_count() or 1)


def default_local_asr_threads(physical_cores: int | None = None) -> int:
    """Threads padrão do ASR local: núcleos físicos − 1 (mínimo 1)."""
    nucleos = physical_cpu_count() if physical_cores is None else int(physical_cores)
    return max(1, nucleos - 1)


def max_local_asr_threads(physical_cores: int | None = None) -> int:
    """Teto do seletor de threads por modelo: núcleos físicos + 4."""
    nucleos = physical_cpu_count() if physical_cores is None else int(physical_cores)
    return max(1, nucleos) + 4


def system_memory_gb() -> tuple[float, float]:
    """(total_gb, disponível_gb) via GlobalMemoryStatusEx; (0, 0) em falha."""
    if os.name != "nt":
        return (0.0, 0.0)
    try:
        import ctypes
        from ctypes import wintypes

        class MEMORYSTATUSEX(ctypes.Structure):
            _fields_ = [
                ("dwLength", wintypes.DWORD),
                ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = MEMORYSTATUSEX()
        status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return (0.0, 0.0)
        gib = 1024.0 ** 3
        return (status.ullTotalPhys / gib, status.ullAvailPhys / gib)
    except Exception:
        return (0.0, 0.0)


def local_asr_dir() -> Path:
    """Raiz dos modelos locais: ``%APPDATA%\\sig\\asr_local``."""
    return settings_path().parent / "asr_local"
