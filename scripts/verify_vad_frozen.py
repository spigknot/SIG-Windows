#!/usr/bin/env python3
"""Gate manual real da R1: compara o worker congelado com a referência R0.

Executar SOMENTE depois do build que incluir ``sig.exe --vad-worker``::

    python scripts/verify_vad_frozen.py
    python scripts/verify_vad_frozen.py --timeout 180

O teste chama ``dist/sig.exe --vad-worker`` e o worker da R0 (Python 3.11) com
o mesmo protocolo JSON por stdin, PATH sem Python, saída em CP1252 e nomes com
acentos. Para Silero e WebRTC, nos níveis 0–3, exige:

* três WAVs de fala sintética formântica detectados, com bytes idênticos aos da
  referência, mensagens equivalentes (fora o tempo variável) e segmentos que
  reconstroem exatamente o PCM gravado;
* um WAV com cabeçalho truncado rejeitado nas duas execuções, sem arquivo de
  saída e com ``error`` não vazio no worker congelado. A R0 conhecidamente
  devolve ``error=""`` nesse caso; só essa diferença é aceita e ela é a vacina
  contra o defeito 3.

Tudo é criado e apagado dentro de ``TemporaryDirectory``. O gate não abre o
aplicativo, não testa o disparo pela interface, PID, cancelamento ou Job
Object, não gera artefatos e não acessa a rede. Não faz parte do preflight:
o executável antigo não suporta ``--vad-worker`` e não deve ser executado.

Saída: ``PASS: vad-frozen ...`` e exit 0, ou ``FAIL: ...`` e exit 1.
"""

from __future__ import annotations

import argparse
import array
import hashlib
import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import wave
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
REFERENCE_SHA256 = "684c5c8ba1174ffe0cd249dd0a333deb659ab58e6ce9592acea3d1dfe0915dac"
REFERENCE_WORKER = ROOT / "release" / "generated" / "20261231_001" / "package" / "vad_worker.py"
FROZEN_EXE = ROOT / "dist" / "sig.exe"
SAMPLE_RATE = 16_000
MODES = ("silero", "webrtc")
LEVELS = ("0", "1", "2", "3")
SUCCESS_KEYS = {
    "input", "output", "ok", "input_bytes", "output_bytes", "elapsed_ms",
    "speech_duration", "total_duration", "segment_count",
}
FAILURE_KEYS = {"input", "output", "ok", "elapsed_ms", "error"}


class GateError(RuntimeError):
    """Falha do gate, já com contexto suficiente para a mensagem final."""


@dataclass(frozen=True)
class Fixture:
    name: str
    path: Path
    kind: str  # "fala" | "wav_invalido"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _emit(message: str) -> None:
    print(message, flush=True)


def _failures_detail(exc: subprocess.TimeoutExpired) -> str:
    def tail(value: bytes | str | None) -> str:
        if value is None:
            return ""
        if isinstance(value, bytes):
            value = value.decode("utf-8", errors="replace")
        return " ".join(value.splitlines())[-240:]

    return f" stdout={tail(exc.stdout)!r} stderr={tail(exc.stderr)!r}"


def _silence(rng: random.Random, seconds: float) -> list[int]:
    # Dither de ±1 LSB: não é fala, mas evita longas sequências iguais para que
    # os segmentos possam ser posicionados sem ambiguidade no PCM original.
    return [rng.choice((-1, 1)) for _ in range(round(seconds * SAMPLE_RATE))]


def _voice(
    rng: random.Random,
    seconds: float,
    base_f0: float,
    formant_shift: float,
    syllable_rate: float,
) -> list[int]:
    """Voz sintética determinística: fonte harmônica, formantes e fricativas."""
    count = round(seconds * SAMPLE_RATE)
    formants = (
        (730.0 + formant_shift, 90.0, 1.0),
        (1090.0 + formant_shift, 120.0, 0.8),
        (2440.0 + formant_shift, 180.0, 0.35),
    )
    phase = 0.0
    lowpass = 0.0
    samples: list[int] = []
    for index in range(count):
        t = index / SAMPLE_RATE
        # Sílabas com vales fundos; o envelope e o pitch evoluem continuamente.
        envelope = (math.sin(2 * math.pi * syllable_rate * t - 0.6) ** 2) ** 1.4
        f0 = (
            base_f0
            + 18.0 * math.sin(2 * math.pi * 1.1 * t)
            + 12.0 * math.sin(2 * math.pi * 4.6 * t)
            + 5.0 * math.sin(2 * math.pi * 23.0 * t)
        )
        phase += 2 * math.pi * f0 / SAMPLE_RATE
        moving = sum(
            140.0 * math.sin(2 * math.pi * (2.1 * k * t + k * 0.4)) for k in (1, 2)
        )
        voiced = 0.0
        for harmonic in range(1, 65):
            hz = harmonic * f0
            if hz > 6500.0:
                break
            weight = sum(
                gain * math.exp(-0.5 * ((hz - (center + moving)) / bandwidth) ** 2)
                for center, bandwidth, gain in formants
            )
            weight += 0.035 / harmonic**0.7
            voiced += weight * math.sin(harmonic * phase + 0.07 * harmonic * harmonic)
        voiced *= envelope * (0.86 + 0.14 * math.sin(2 * math.pi * 19.0 * t))
        noise = rng.uniform(-1.0, 1.0)
        lowpass = 0.65 * lowpass + 0.35 * noise
        highpass = noise - lowpass
        fricative = highpass * (
            0.15 + 0.55 * max(0.0, -math.sin(2 * math.pi * syllable_rate * t - 0.6))
        ) * (0.4 + 0.6 * (t < 0.08))
        raw = int((voiced * 0.36 + fricative * 0.8) * 9000) + rng.choice((-1, 1))
        samples.append(max(-32768, min(32767, raw)))
    return samples


def _write_wav(path: Path, samples: list[int]) -> None:
    values = array.array("h", samples)
    if sys.byteorder != "little":
        values.byteswap()
    with wave.open(str(path), "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(SAMPLE_RATE)
        target.writeframes(values.tobytes())


def _build_fixtures(directory: Path) -> list[Fixture]:
    directory.mkdir(parents=True, exist_ok=True)
    fixtures: list[Fixture] = []

    def speech(name: str, seed: int, parts: tuple[tuple[str, float | tuple[float, float, float, float]], ...]) -> None:
        rng = random.Random(seed)
        samples: list[int] = []
        for kind, value in parts:
            if kind == "pausa":
                samples.extend(_silence(rng, float(value)))
            else:
                assert isinstance(value, tuple)
                samples.extend(_voice(rng, *value))
        path = directory / name
        _write_wav(path, samples)
        fixtures.append(Fixture(name, path, "fala"))

    # Duas frases bem separadas: todos os níveis precisam conservar 2+ segmentos.
    speech(
        "Gravação do João.wav", 1011,
        (("pausa", 0.24), ("fala", (1.12, 112.0, 0.0, 3.7)), ("pausa", 0.95),
         ("fala", (0.98, 137.0, 130.0, 4.1)), ("pausa", 0.25)),
    )
    # Outra voz, pitch e timbre; pausas internas mais curtas e duração diferente.
    speech(
        "Áudio Índice.wav", 2027,
        (("pausa", 0.18), ("fala", (1.50, 104.0, 60.0, 3.4)), ("pausa", 0.30),
         ("fala", (1.05, 121.0, 220.0, 4.3)), ("pausa", 0.20)),
    )
    # Nome fora do cp1252 (日/京) além do til: stdout/stdin têm de permanecer UTF-8.
    speech(
        "Reunião — 日本語.wav", 3031,
        (("pausa", 0.20), ("fala", (0.86, 174.0, 240.0, 4.4)), ("pausa", 0.70),
         ("fala", (1.05, 143.0, 300.0, 3.0)), ("pausa", 0.20)),
    )
    invalid = directory / "Corrompido — cabeçalho truncado.wav"
    invalid.write_bytes(b"RIFF")  # na R0, o EOFError do wave.open tem str(exc) vazio
    fixtures.append(Fixture(invalid.name, invalid, "wav_invalido"))
    return fixtures


def _child_environment(work: Path) -> dict[str, str]:
    """Ambiente mínimo: nenhum diretório do PATH contém Python."""
    empty_bin = work / "PATH-sem-Python"
    empty_bin.mkdir(exist_ok=True)
    isolated = work / "isolado"
    variables: dict[str, str] = {}
    for name in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "TEMP", "TMP"):
        folder = isolated / name.lower()
        folder.mkdir(parents=True, exist_ok=True)
        variables[name] = str(folder)
    system_root = os.environ.get("SystemRoot") or r"C:\Windows"
    variables.update({
        "SYSTEMROOT": system_root,
        "WINDIR": system_root,
        "COMSPEC": os.environ.get("COMSPEC") or str(Path(system_root) / "System32" / "cmd.exe"),
        "OS": "Windows_NT",
        "PATH": str(empty_bin),
        "PYTHONIOENCODING": "cp1252",
        "PYTHONUTF8": "0",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONNOUSERSITE": "1",
        "PYTHONHASHSEED": "0",
    })
    if any(shutil.which(name, path=variables["PATH"]) for name in ("python", "python3", "py")):
        raise GateError("o PATH preparado para o worker contém Python")
    return variables


def _run_worker(
    label: str,
    command: list[str],
    dependencies: Path,
    fixtures: list[Fixture],
    output_dir: Path,
    work: Path,
    timeout: int,
) -> subprocess.CompletedProcess[bytes]:
    output_dir.mkdir(parents=True)
    request = {
        "vad_type": label.split("-", 1)[0],
        "level": label.rsplit("-", 1)[1],
        "vad_deps": str(dependencies),
        "files": [
            {"input": str(item.path), "output": str(output_dir / (Path(item.name).stem + ".vad.wav"))}
            for item in fixtures
        ],
    }
    payload = json.dumps(request, ensure_ascii=False).encode("utf-8")
    try:
        return subprocess.run(
            command,
            input=payload,
            capture_output=True,
            timeout=timeout,
            cwd=work,
            env=_child_environment(work),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GateError(
            f"{label}: tempo esgotado após {timeout}s ({Path(command[0]).name})" + _failures_detail(exc)
        ) from exc
    except OSError as exc:
        raise GateError(f"{label}: não foi possível iniciar {command[0]}: {exc}") from exc


def _parse_messages(
    completed: subprocess.CompletedProcess[bytes], label: str, count: int
) -> list[dict]:
    if completed.returncode != 0:
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise GateError(f"{label}: exit {completed.returncode}; stderr={stderr[-600:]!r}")
    if completed.stderr.strip():
        stderr = completed.stderr.decode("utf-8", errors="replace").strip()
        raise GateError(f"{label}: stderr não vazio: {stderr[-600:]!r}")
    try:
        text = completed.stdout.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise GateError(f"{label}: stdout não é UTF-8 válido: {exc}") from exc
    lines = text.splitlines()
    if len(lines) != count or any(not line.strip() for line in lines):
        preview = " | ".join(lines)[:600]
        raise GateError(f"{label}: esperava {count} mensagens JSONL, recebeu {len(lines)}: {preview!r}")
    messages: list[dict] = []
    for index, line in enumerate(lines, 1):
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise GateError(f"{label}: mensagem {index} não é JSON: {line[:240]!r}") from exc
        if not isinstance(item, dict):
            raise GateError(f"{label}: mensagem {index} não é objeto JSON: {line[:240]!r}")
        messages.append(item)
    return messages


def _read_pcm(path: Path) -> tuple[bytes, int, object]:
    try:
        with wave.open(str(path), "rb") as source:
            params = source.getparams()
            if (params.nchannels, params.sampwidth, params.framerate, params.comptype) != (
                1, 2, SAMPLE_RATE, "NONE",
            ):
                raise GateError(f"WAV fora do contrato PCM 16 kHz mono 16-bit: {path.name}: {params}")
            pcm = source.readframes(params.nframes)
    except (wave.Error, EOFError, OSError) as exc:
        raise GateError(f"não foi possível ler {path.name}: {exc}") from exc
    if len(pcm) != params.nframes * 2:
        raise GateError(f"PCM truncado em {path.name}: {len(pcm)} bytes para {params.nframes} quadros")
    return pcm, params.nframes, params


def _samples(pcm: bytes) -> array.array:
    result = array.array("h")
    result.frombytes(pcm)
    if sys.byteorder != "little":
        result.byteswap()
    return result


def _recover_segments(original: array.array, output: array.array) -> list[tuple[int, int]]:
    """Reconstrói no original os trechos contíguos que formaram o PCM de saída."""
    width = 16
    if len(output) < width:
        raise GateError(f"saída curta demais para validar segmentos: {len(output)} amostras")
    positions: dict[tuple[int, ...], list[int]] = defaultdict(list)
    for start in range(0, len(original) - width + 1):
        positions[tuple(original[start : start + width])].append(start)
    segments: list[tuple[int, int]] = []
    y = 0
    cursor = 0
    while y < len(output):
        if len(output) - y < width:
            raise GateError("sobra de saída menor que a janela de reconstrução de segmentos")
        candidates = positions.get(tuple(output[y : y + width]), ())
        best_start, best_length = -1, 0
        for start in candidates:
            if start < cursor:
                continue
            limit = min(len(output) - y, len(original) - start)
            length = width
            while length < limit and output[y + length] == original[start + length]:
                length += 1
            if length > best_length:
                best_start, best_length = start, length
        if best_start < 0:
            raise GateError(f"a saída não é uma concatenação contígua do PCM original (amostra {y})")
        segments.append((best_start, best_start + best_length))
        y += best_length
        cursor = best_start + best_length
    return segments


def _common_fields(item: dict, fixture: Fixture, output: Path, label: str) -> None:
    if item.get("input") != str(fixture.path):
        raise GateError(f"{label}/{fixture.name}: input devolvido difere do enviado: {item.get('input')!r}")
    if item.get("output") != str(output):
        raise GateError(f"{label}/{fixture.name}: output devolvido difere do enviado: {item.get('output')!r}")
    elapsed = item.get("elapsed_ms")
    if isinstance(elapsed, bool) or not isinstance(elapsed, (int, float)) or not math.isfinite(elapsed) or elapsed < 0:
        raise GateError(f"{label}/{fixture.name}: elapsed_ms inválido: {elapsed!r}")


def _check_success(
    item: dict, fixture: Fixture, output: Path, label: str, *, require_multiple: bool
) -> list[tuple[int, int]]:
    _common_fields(item, fixture, output, label)
    if item.get("ok") is not True or set(item) != SUCCESS_KEYS:
        raise GateError(f"{label}/{fixture.name}: mensagem de sucesso fora do contrato: {item!r}")
    if not output.is_file():
        raise GateError(f"{label}/{fixture.name}: ok=true sem arquivo de saída")
    source_pcm, source_frames, _ = _read_pcm(fixture.path)
    target_pcm, target_frames, _ = _read_pcm(output)
    original, result = _samples(source_pcm), _samples(target_pcm)
    if len(original) != source_frames or len(result) != target_frames or not result:
        raise GateError(f"{label}/{fixture.name}: quantidade de amostras divergente ou saída vazia")
    if item["input_bytes"] != fixture.path.stat().st_size or item["output_bytes"] != output.stat().st_size:
        raise GateError(f"{label}/{fixture.name}: input_bytes/output_bytes não conferem com os arquivos")
    if item["output_bytes"] != 44 + len(target_pcm):
        raise GateError(f"{label}/{fixture.name}: tamanho de saída diverge do cabeçalho PCM canônico")
    if isinstance(item["segment_count"], bool) or not isinstance(item["segment_count"], int):
        raise GateError(f"{label}/{fixture.name}: segment_count inválido")
    for key in ("speech_duration", "total_duration"):
        value = item[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise GateError(f"{label}/{fixture.name}: {key} inválido: {value!r}")
    segments = _recover_segments(original, result)
    kept = sum(end - start for start, end in segments)
    if (
        item["segment_count"] != len(segments)
        or kept != len(result)
        or not math.isclose(item["speech_duration"], kept / SAMPLE_RATE, rel_tol=0.0, abs_tol=1e-9)
        or not math.isclose(item["total_duration"], len(original) / SAMPLE_RATE, rel_tol=0.0, abs_tol=1e-9)
    ):
        raise GateError(
            f"{label}/{fixture.name}: metadados não conferem com os segmentos reconstruídos "
            f"{segments}: {item!r}"
        )
    # O worker mescla segmentos adjacentes; portanto há ao menos uma amostra omitida entre eles.
    if any(start <= prior_end for (_, prior_end), (start, _) in zip(segments, segments[1:])):
        raise GateError(f"{label}/{fixture.name}: segmentos sobrepostos/adjacentes: {segments}")
    if require_multiple and len(segments) < 2:
        raise GateError(f"{label}/{fixture.name}: a fixture multi-frase perdeu a separação: {segments}")
    return segments


def _check_failure(item: dict, fixture: Fixture, output: Path, label: str) -> None:
    _common_fields(item, fixture, output, label)
    if item.get("ok") is not False or set(item) != FAILURE_KEYS:
        raise GateError(f"{label}/{fixture.name}: falha fora do contrato: {item!r}")
    if output.exists():
        raise GateError(f"{label}/{fixture.name}: WAV inválido deixou arquivo de saída")


def _comparable(item: dict, output: Path, *, ignore_error: bool) -> dict:
    normalized = dict(item)
    normalized["output"] = "<saida>"
    normalized.pop("elapsed_ms", None)
    if ignore_error:
        normalized.pop("error", None)
    return normalized


def _validate_case(
    mode: str,
    level: str,
    fixtures: list[Fixture],
    reference_messages: list[dict],
    frozen_messages: list[dict],
    work: Path,
) -> tuple[list[int], int]:
    label = f"{mode}-{level}"
    ref_dir, frozen_dir = work / "ref" / label, work / "frozen" / label
    speech_counts: list[int] = []
    identical = 0
    for fixture, ref, frozen in zip(fixtures, reference_messages, frozen_messages):
        output_name = Path(fixture.name).stem + ".vad.wav"
        ref_output, frozen_output = ref_dir / output_name, frozen_dir / output_name
        if fixture.kind == "fala":
            ref_segments = _check_success(ref, fixture, ref_output, "referência", require_multiple=fixture is fixtures[0])
            frozen_segments = _check_success(
                frozen, fixture, frozen_output, "congelado", require_multiple=fixture is fixtures[0]
            )
            if _comparable(ref, ref_output, ignore_error=False) != _comparable(frozen, frozen_output, ignore_error=False):
                raise GateError(f"{label}/{fixture.name}: mensagens divergem da referência: {ref!r} vs {frozen!r}")
            if ref_segments != frozen_segments:
                raise GateError(f"{label}/{fixture.name}: segmentos divergem: {ref_segments} vs {frozen_segments}")
            if ref_output.read_bytes() != frozen_output.read_bytes():
                raise GateError(f"{label}/{fixture.name}: bytes do WAV de saída divergem da referência")
            speech_counts.append(len(frozen_segments))
            identical += 1
        else:
            _check_failure(ref, fixture, ref_output, "referência")
            _check_failure(frozen, fixture, frozen_output, "congelado")
            if _comparable(ref, ref_output, ignore_error=True) != _comparable(frozen, frozen_output, ignore_error=True):
                raise GateError(f"{label}/{fixture.name}: estrutura das mensagens de falha diverge: {ref!r} vs {frozen!r}")
            error = frozen["error"]
            if not isinstance(error, str) or not error.strip():
                raise GateError(f"{label}/{fixture.name}: erro vazio/inválido no worker congelado: {error!r}")
    return speech_counts, identical


def _validate_inputs(args: argparse.Namespace) -> tuple[Path, Path, Path, Path, Path]:
    reference, frozen, python = args.reference.resolve(), args.frozen.resolve(), args.python.resolve()
    if not reference.is_file():
        raise GateError(f"worker de referência ausente: {reference}")
    actual = _sha256_file(reference)
    if actual != REFERENCE_SHA256:
        raise GateError(f"a referência não é o worker R0 esperado (sha256 {actual})")
    if not frozen.is_file():
        raise GateError(f"executável congelado ausente (compile a R1 antes): {frozen}")
    if not python.is_file():
        raise GateError(f"Python 3.11 da referência ausente: {python}")
    reference_deps, frozen_deps = reference.parent / "vad_deps", frozen.parent / "vad_deps"
    for role, deps in (("referência", reference_deps), ("congelado", frozen_deps)):
        if not deps.is_dir():
            raise GateError(f"vad_deps ausente na {role}: {deps}")
    if args.timeout <= 0:
        raise GateError("--timeout deve ser positivo")
    return reference, frozen, python, reference_deps, frozen_deps


def run(args: argparse.Namespace) -> int:
    if os.name != "nt":
        raise GateError("gate do executável Windows: execute no Windows")
    reference, frozen, python, reference_deps, frozen_deps = _validate_inputs(args)
    with tempfile.TemporaryDirectory(prefix="sig-vad-frozen-") as folder:
        work = Path(folder)
        fixtures = _build_fixtures(work / "entradas")
        _emit(
            f"[0] entradas: {sum(1 for f in fixtures if f.kind == 'fala')} WAVs sintéticos "
            f"+ 1 WAV inválido; PATH={work / 'PATH-sem-Python'} (sem Python); "
            f"PYTHONIOENCODING=cp1252; referência R0 {REFERENCE_SHA256[:12]}…"
        )
        total_outputs = 0
        total_cases = 0
        for mode in MODES:
            for level in LEVELS:
                label = f"{mode}-{level}"
                _emit(f"[{label}] executando referência e congelado…")
                ref_completed = _run_worker(
                    label, [str(python), str(reference)], reference_deps, fixtures,
                    work / "ref" / label, work, args.timeout,
                )
                ref_messages = _parse_messages(ref_completed, f"{label} referência", len(fixtures))
                frozen_completed = _run_worker(
                    label, [str(frozen), "--vad-worker"], frozen_deps, fixtures,
                    work / "frozen" / label, work, args.timeout,
                )
                frozen_messages = _parse_messages(frozen_completed, f"{label} congelado", len(fixtures))
                segments, identical = _validate_case(mode, level, fixtures, ref_messages, frozen_messages, work)
                total_outputs += identical
                total_cases += 1
                _emit(
                    f"PASS {label}: mensagens={len(frozen_messages)} voz={len(segments)}/{identical} "
                    f"segmentos={segments} WAVs_idênticos={identical} invalid_wav=rejeitado_sem_erro_vazio"
                )
    _emit(
        f"PASS: vad-frozen R0 como referência, {total_cases} combinações Silero/WebRTC níveis 0–3, "
        f"{total_outputs} WAVs de saída byte-idênticos, segmentos/mensagens conferidos e erro inválido não vazio"
    )
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter, allow_abbrev=False
    )
    parser.add_argument("--reference", type=Path, default=REFERENCE_WORKER, help="worker R0 de referência (hash fixo)")
    parser.add_argument("--frozen", type=Path, default=FROZEN_EXE, help="sig.exe da R1 (não executar antes do build)")
    parser.add_argument("--python", type=Path, default=Path(sys.executable), help="Python 3.11 para rodar a referência")
    parser.add_argument("--timeout", type=int, default=120, help="timeout em segundos de cada worker (padrão: 120)")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    try:
        return run(_parser().parse_args(argv))
    except GateError as exc:
        _emit(f"FAIL: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
