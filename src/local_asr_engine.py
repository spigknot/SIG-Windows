"""Motores de ASR 100% local em CPU (área C — regra pura, ZERO Tk).

Reúne quatro implementações com paridade de bancada:

* Qualcomm Parakeet P (ONNX Runtime de ``vad_deps`` + frontend log-mel 128 +
  tokenizer Metaspace puro Python + laço TDT com guarda + janelas K1/W2/W2c);
* Parakeet v3 INT8 (Sherpa-ONNX offline C API);
* Nemotron 560/1120 ms (Sherpa-ONNX online C API + estabilização por palavra);
* benchmark de 10 s com recomendação objetiva de modelo/threads.

Nenhum import de Tkinter/``sig_app``. Os modelos e DLLs vêm de
``local_asr_store``; caminhos podem ser redirecionados por ``root_dir``.
"""
from __future__ import annotations

import ctypes
import gc
import json
import math
import os
import re
import sys
import threading
import time
import unicodedata
import wave
from pathlib import Path

from app_env import (
    app_base_dir,
    default_local_asr_threads,
    logical_cpu_count,
    physical_cpu_count,
    system_memory_gb,
)
from domain_models import Cancelled
from local_asr_store import (
    LOCAL_ASR_CATALOG,
    catalog_entry,
    installed_model_ids,
    is_model_installed,
    model_install_dir,
    runtime_install_dir,
)

np = None  # numpy carregado sob demanda (vad_deps no app; Python ativo em dev)
_ort = None
_DLL_DIR_HANDLES: list = []

SR = 16000
MARCA = "\u2581"
EPSILON = 1e-5
LOG_ZERO_GUARD_VALUE = 2.0 ** -24
MAXN = 1320
AMOSTRA_FRAME = 1280
K1_PASSO = 179040
K1_CTX = 16000
TOL_S = 0.4
LACUNA_MIN_S = 0.5


def _numpy():
    global np
    if np is None:
        deps = app_base_dir() / "vad_deps"
        if deps.is_dir():
            if str(deps) not in sys.path:
                sys.path.insert(0, str(deps))
            if os.name == "nt":
                for candidate in (deps, deps / "numpy.libs", deps / "onnxruntime" / "capi"):
                    if candidate.is_dir():
                        _DLL_DIR_HANDLES.append(os.add_dll_directory(str(candidate)))
        import numpy as _np
        np = _np
    return np


def _ensure_ort_dependencies():
    """Carrega ONNX Runtime somente para Qualcomm, após localizar vad_deps."""
    global _ort
    if _ort is not None:
        return _ort
    _numpy()
    import onnxruntime as ort
    _ort = ort
    return ort


def _load_sherpa_lib(root_dir=None):
    runtime = runtime_install_dir(root_dir).resolve()
    dll = runtime / "sherpa-onnx-c-api.dll"
    if not dll.is_file():
        raise RuntimeError(
            "runtime Sherpa-ONNX não instalado: instale um modelo local que o exija"
        )
    directory = os.add_dll_directory(str(runtime)) if os.name == "nt" else None
    try:
        return ctypes.CDLL(str(dll)), directory
    except BaseException:
        if directory is not None:
            directory.close()
        raise


def _release_sherpa_lib(lib, directory):
    try:
        if os.name == "nt":
            # CDLL não libera sua referência nativa ao ser coletado. Cada
            # engine libera somente o próprio LoadLibrary, após destruir st/rec.
            import _ctypes
            _ctypes.FreeLibrary(lib._handle)
    finally:
        if directory is not None:
            directory.close()


# ---------------------------------------------------------------------------
# Normalização N3 (paridade com E:/SIG2/R12/t01/scripts/norm_n3.py)
# ---------------------------------------------------------------------------
_UNIDADES = {
    "zero": 0, "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3,
    "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9,
    "dez": 10, "onze": 11, "doze": 12, "treze": 13, "quatorze": 14,
    "catorze": 14, "quinze": 15, "dezesseis": 16, "dezessete": 17,
    "dezoito": 18, "dezenove": 19,
}
_DEZENAS = {
    "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50,
    "sessenta": 60, "setenta": 70, "oitenta": 80, "noventa": 90,
}
_CENTENAS = {
    "cem": 100, "cento": 100, "duzentos": 200, "duzentas": 200,
    "trezentos": 300, "trezentas": 300, "quatrocentos": 400,
    "quatrocentas": 400, "quinhentos": 500, "quinhentas": 500,
    "seiscentos": 600, "seiscentas": 600, "setecentos": 700,
    "setecentas": 700, "oitocentos": 800, "oitocentas": 800,
    "novecentos": 900, "novecentas": 900,
}
_MILHAR = {"mil": 10 ** 3, "milhao": 10 ** 6, "milhoes": 10 ** 6,
           "bilhao": 10 ** 9, "bilhoes": 10 ** 9}
_PALAVRAS = {}
for _d in (_UNIDADES, _DEZENAS, _CENTENAS, _MILHAR):
    _PALAVRAS.update(_d)
_PALAVRAS_NUM = set(_PALAVRAS) | {"e"}
_DEC = "\x01"
_DIACRITICOS = dict.fromkeys(
    [c for c in range(0x300, 0x370)] + [c for c in range(0x1AB0, 0x1B00)], None
)


def _dobra(texto):
    return unicodedata.normalize("NFD", texto).translate(_DIACRITICOS)


def _norm_r05(texto):
    texto = unicodedata.normalize("NFC", texto or "").lower()
    texto = re.sub(r"[\ue000-\uf8ff]", " ", texto)
    return re.sub(r"\s+", " ", texto).strip()


def _converte_span(span):
    total, atual, achou = 0, 0, False
    for palavra in span:
        if palavra == "e":
            continue
        if palavra in _UNIDADES:
            atual += _UNIDADES[palavra]
            achou = True
        elif palavra in _DEZENAS:
            atual += _DEZENAS[palavra]
            achou = True
        elif palavra in _CENTENAS:
            atual += _CENTENAS[palavra]
            achou = True
        elif palavra in _MILHAR:
            total += (atual if atual else 1) * _MILHAR[palavra]
            atual = 0
            achou = True
        else:
            return None
    return (total + atual) if achou else None


def _numeros_por_extenso(texto):
    toks = texto.split()
    out = []
    i = 0
    while i < len(toks):
        d = _dobra(toks[i])
        if d not in _PALAVRAS_NUM or d == "e":
            out.append(toks[i])
            i += 1
            continue
        j, span = i, []
        while j < len(toks):
            u = _dobra(toks[j])
            if u not in _PALAVRAS_NUM:
                break
            if u == "e":
                if j + 1 < len(toks) and _dobra(toks[j + 1]) in _PALAVRAS_NUM \
                        and _dobra(toks[j + 1]) != "e":
                    span.append("e")
                    j += 1
                    continue
                break
            span.append(u)
            j += 1
        valor = _converte_span(span) if span else None
        artigo = len(span) == 1 and span[0] in ("um", "uma")
        multiplo_apos_digito = (
            len(span) == 1 and span[0] in _MILHAR and out and out[-1][-1:].isdigit()
        )
        if valor is None or artigo or multiplo_apos_digito:
            out.append(toks[i])
            i += 1
            continue
        out.append(str(valor))
        i = j
    return " ".join(out)


def norm_n3(texto):
    """Normalização N3 para comparar palavras na costura (não vai para a UI)."""
    texto = _norm_r05(texto)
    texto = re.sub(r"(?<![a-z0-9])sra\.?(?![a-z0-9])", "senhora", texto)
    texto = re.sub(r"(?<![a-z0-9])sr\.?(?![a-z0-9])", "senhor", texto)
    texto = re.sub(r"(?<=\d),(?=\d{1,2}(?!\d))", _DEC, texto)
    texto = re.sub(r"(?<=\d)\.(?=\d)", "", texto)
    texto = _numeros_por_extenso(texto)
    texto = re.sub(
        r"(\d+)\s*(mil|milhao|milhoes|bilhao|bilhoes)(?![\w])",
        lambda m: str(int(m.group(1)) * _MILHAR[_dobra(m.group(2))]),
        texto,
    )
    texto = re.sub(r"r\$\s*(\d[\d.]*(?:" + _DEC + r"\d+)?)", r"\1 reais", texto)
    texto = re.sub(r"r\$\s*", " ", texto)
    texto = re.sub(r"(?<=\d)[-./ ]+(?=\d)", "", texto)
    texto = re.sub(r"[^0-9a-z\u00c0-\u024f\s%\x01]", " ", texto)
    texto = texto.replace(_DEC, ",")
    return re.sub(r"\s+", " ", texto).strip()


# ---------------------------------------------------------------------------
# Frontend log-mel 128 (paridade com lib_frontend.py)
# ---------------------------------------------------------------------------
def _hz_to_mel(freqs):
    freqs = _numpy().asarray(freqs, dtype=_numpy().float64)
    f_sp = 200.0 / 3.0
    mels = freqs / f_sp
    min_log_hz = 1000.0
    min_log_mel = min_log_hz / f_sp
    logstep = _numpy().log(6.4) / 27.0
    log_t = freqs >= min_log_hz
    return _numpy().where(
        log_t,
        min_log_mel + _numpy().log(_numpy().maximum(freqs, 1e-12) / min_log_hz) / logstep,
        mels,
    )


def _mel_to_hz(mels):
    np_ = _numpy()
    mels = np_.asarray(mels, dtype=np_.float64)
    f_sp = 200.0 / 3.0
    freqs = f_sp * mels
    min_log_hz = 1000.0
    min_log_mel = min_log_hz / f_sp
    logstep = np_.log(6.4) / 27.0
    log_t = mels >= min_log_mel
    return np_.where(
        log_t, min_log_hz * np_.exp(logstep * (mels - min_log_mel)), freqs
    )


def _librosa_mel_filters(sr=16000, n_fft=512, n_mels=128, fmin=0.0, fmax=None):
    np_ = _numpy()
    if fmax is None:
        fmax = sr / 2.0
    fftfreqs = np_.fft.rfftfreq(n=n_fft, d=1.0 / sr)
    min_mel = _hz_to_mel(fmin)
    max_mel = _hz_to_mel(fmax)
    mels = np_.linspace(min_mel, max_mel, num=n_mels + 2)
    mel_f = _mel_to_hz(mels)
    fdiff = np_.diff(mel_f)
    ramps = np_.subtract.outer(mel_f, fftfreqs)
    weights = np_.zeros((n_mels, int(1 + n_fft // 2)), dtype=np_.float64)
    for i in range(n_mels):
        lower = -ramps[i] / fdiff[i]
        upper = ramps[i + 2] / fdiff[i + 1]
        weights[i] = np_.maximum(0.0, np_.minimum(lower, upper))
    enorm = 2.0 / (mel_f[2:n_mels + 2] - mel_f[:n_mels])
    weights *= enorm[:, np_.newaxis]
    return weights


def _stft_power(waveform, n_fft=512, hop_length=160, win_length=400):
    np_ = _numpy()
    x = np_.asarray(waveform, dtype=np_.float64)
    pad = n_fft // 2
    xp = np_.pad(x, (pad, pad), mode="constant")
    n = np_.arange(win_length, dtype=np_.float64)
    w = 0.5 - 0.5 * np_.cos(2.0 * np_.pi * n / (win_length - 1))
    left = (n_fft - win_length) // 2
    wfull = np_.zeros(n_fft, dtype=np_.float64)
    wfull[left:left + win_length] = w
    n_frames = 1 + (len(x) // hop_length)
    idx = np_.arange(n_fft)[None, :] + hop_length * np_.arange(n_frames)[:, None]
    frames = xp[idx] * wfull[None, :]
    spec = np_.fft.rfft(frames, n=n_fft, axis=1)
    return (spec.real ** 2 + spec.imag ** 2).T.astype(np_.float32)


class ParakeetFrontend:
    """Log-mel 128 + normalização por clipe (sem librosa/torch/soundfile)."""

    def __init__(self, feature_size=128, sampling_rate=16000, hop_length=160,
                 n_fft=512, win_length=400, preemphasis=0.97, max_frames=MAXN):
        self.feature_size = feature_size
        self.sampling_rate = sampling_rate
        self.hop_length = hop_length
        self.n_fft = n_fft
        self.win_length = win_length
        self.preemphasis = preemphasis
        self.max_frames = max_frames
        self.mel_filters = _librosa_mel_filters(
            sr=sampling_rate, n_fft=n_fft, n_mels=feature_size,
            fmin=0.0, fmax=sampling_rate / 2.0,
        ).astype(_numpy().float32)

    def __call__(self, wav, pad_to_max=True):
        np_ = _numpy()
        wav = np_.asarray(wav, dtype=np_.float32).reshape(-1)
        audio_len = len(wav)
        if audio_len == 0:
            feats = np_.zeros((0, self.feature_size), dtype=np_.float32)
            mask = np_.zeros((0,), dtype=np_.int32)
            if pad_to_max:
                feats = np_.zeros((self.max_frames, self.feature_size), dtype=np_.float32)
                mask = np_.zeros((self.max_frames,), dtype=np_.int32)
            return feats[None, :, :], mask[None, :]
        x = wav.copy()
        if self.preemphasis is not None:
            y = np_.empty_like(x)
            y[0] = x[0]
            y[1:] = x[1:] - self.preemphasis * x[:-1]
            x = y
        power = _stft_power(x, self.n_fft, self.hop_length, self.win_length)
        mel = self.mel_filters @ power
        mel = np_.log(mel + LOG_ZERO_GUARD_VALUE)
        feats = mel.T.astype(np_.float32)
        n_frames = feats.shape[0]
        feat_len = audio_len // self.hop_length
        mask = (np_.arange(n_frames) < feat_len).astype(np_.int32)
        m = mask[:, None].astype(np_.float32)
        feats_masked = feats * m
        # Guarda para clipes minúsculos: feat_len 0/1 não pode gerar NaN.
        divisor_media = max(1, feat_len)
        divisor_var = max(1, feat_len - 1)
        mean = feats_masked.sum(axis=0) / divisor_media
        variance = ((feats_masked - mean) ** 2 * m).sum(axis=0) / divisor_var
        std = np_.sqrt(variance)
        feats = (feats - mean) / (std + EPSILON)
        feats *= m
        if pad_to_max and n_frames < self.max_frames:
            pad = self.max_frames - n_frames
            feats = np_.pad(feats, ((0, pad), (0, 0)), mode="constant")
            mask = np_.pad(mask, (0, pad), mode="constant")
        return feats[None, :, :].astype(np_.float32), mask[None, :].astype(np_.int32)


class MetaspaceTokenizer:
    """Tokenizer do Parakeet (tokenizer.json) sem a crate ``tokenizers``."""

    SPECIAL_IDS = frozenset({0, 2, 8192})

    def __init__(self, tokenizer_json: Path):
        data = json.loads(Path(tokenizer_json).read_text(encoding="utf-8"))
        vocab = (data.get("model") or {}).get("vocab")
        if isinstance(vocab, dict):
            # Formato do NeMo (token -> id): ids válidos 0..8191; 8192 é o
            # blank do TDT e não está no vocab.
            pares = sorted(
                ((int(i), str(t)) for t, i in vocab.items()),
                key=lambda par: par[0],
            )
            ultimo = pares[-1][0] if pares else -1
            tabela = [""] * (ultimo + 1)
            for i, t in pares:
                if 0 <= i < len(tabela):
                    tabela[i] = t
            self.vocab = tabela
        else:
            # Formato HF BPE (lista de pares [token, id]).
            self.vocab = [item[0] for item in (vocab or [])]
        if len(self.vocab) < 8192:
            raise RuntimeError(
                f"tokenizer.json com vocab inesperado: {len(self.vocab)} entradas"
            )

    def id_to_token(self, token_id: int) -> str:
        if 0 <= int(token_id) < len(self.vocab):
            return str(self.vocab[int(token_id)])
        return ""

    def decode(self, ids) -> str:
        pieces = [
            self.id_to_token(i) for i in ids if int(i) not in self.SPECIAL_IDS
        ]
        return self.decode_pieces(pieces)

    def decode_pieces(self, pieces) -> str:
        texto = "".join(pieces).replace(MARCA, " ")
        return " ".join(texto.split())


# ---------------------------------------------------------------------------
# Laço TDT (paridade com laco_tdt.py)
# ---------------------------------------------------------------------------
BLANK = 8192
DEC_START = 8192
VOCAB = 8193
JOINT_OUT = 8198
MAX_SYM_TDT = 10
ENC_FRAMES = 165
TETO_SEGURANCA = MAX_SYM_TDT * ENC_FRAMES * 4


class LacoTDT:
    def __init__(self, dec, joint, guarda=True, limite_simbolos=None):
        self.dec = dec
        self.joint = joint
        self.guarda = bool(guarda)
        self.limite = MAX_SYM_TDT if limite_simbolos is None else int(limite_simbolos)

    def _dec_run(self, token, h, c):
        np_ = _numpy()
        return self.dec.run(
            None,
            {"token_id": np_.array([[token]], dtype=np_.int32), "h_in": h, "c_in": c},
        )

    def decode(self, enc, n_valid):
        np_ = _numpy()
        token = DEC_START
        h = np_.zeros((2, 1, 640), dtype=np_.float32)
        c = np_.zeros((2, 1, 640), dtype=np_.float32)
        d, h, c = self._dec_run(token, h, c)
        ids, steps = [], []
        t = 0
        nv = max(0, min(int(n_valid), enc.shape[1]))
        nao_blank_no_frame = 0
        teto = False
        forcados = []
        n_steps = 0
        while t < nv:
            if n_steps >= TETO_SEGURANCA:
                teto = True
                break
            logits = self.joint.run(
                None, {"enc_frame": enc[:, t:t + 1, :], "dec_out": d}
            )[0].reshape(-1)
            tok = int(np_.argmax(logits[0:VOCAB]))
            dur = int(np_.argmax(logits[VOCAB:JOINT_OUT]))
            n_steps += 1
            blank = tok == BLANK
            avancou_forcado = False
            if blank:
                frame_do_passo = t
                t += dur if dur > 0 else 1
                nao_blank_no_frame = 0
                steps.append({"frame": int(frame_do_passo), "token": tok,
                              "dur": int(dur), "ntok": n_steps,
                              "avancou_forcado": False, "blank": True})
            else:
                ids.append(tok)
                steps.append({"frame": int(t), "token": tok, "dur": int(dur),
                              "ntok": n_steps, "avancou_forcado": False,
                              "blank": False})
                d, h, c = self._dec_run(tok, h, c)
                if dur > 0:
                    t += dur
                    nao_blank_no_frame = 0
                else:
                    nao_blank_no_frame += 1
                    if self.guarda and nao_blank_no_frame >= self.limite:
                        t += 1
                        nao_blank_no_frame = 0
                        avancou_forcado = True
                        forcados.append({"frame": int(t - 1), "id": tok,
                                         "ntok": n_steps})
                        steps[-1]["avancou_forcado"] = True
        info = {"n_valid": int(nv), "steps": steps, "teto_global": bool(teto),
                "n_steps": int(n_steps), "avancos_forcados": forcados,
                "ids_final": ids}
        return ids, info


# ---------------------------------------------------------------------------
# Janelas K1 e costura W2/W2c (paridade com costura_r12/r13)
# ---------------------------------------------------------------------------
def planeja_janelas(n_amostras, fase_s=0.0, geometria="K1"):
    passo = K1_PASSO if geometria == "K1" else 115200
    ctx = K1_CTX if geometria == "K1" else 48000
    desloc = int(round(fase_s * SR))
    janelas = []
    for start in range(-desloc, n_amostras, passo):
        fs = max(0, start - ctx)
        fe = min(n_amostras, start + passo + ctx)
        fe = min(fe, fs + MAXN * 160)
        if fe <= fs:
            continue
        core = max(0, start)
        janelas.append({
            "core": (core, min(core + passo, n_amostras)),
            "fed": (fs, fe),
        })
    return janelas


def fronteiras_de(janelas, n_amostras):
    fronteiras = [0]
    for k in range(1, len(janelas)):
        fronteiras.append((janelas[k]["fed"][0] + janelas[k - 1]["fed"][1]) // 2)
    fronteiras.append(n_amostras)
    return fronteiras


def palavras_da_janela(janela):
    fs = janela["fed"][0]
    out, atual = [], None
    for pos, token in enumerate(janela["tokens"]):
        txt = token.get("texto") or ""
        inicio = fs + token["frame"] * AMOSTRA_FRAME
        fim = fs + (token["frame"] + max(1, token["dur"])) * AMOSTRA_FRAME
        nova = txt.startswith(MARCA) and txt != MARCA
        if atual is None or nova:
            if atual is not None:
                out.append(atual)
            atual = {"janela": janela["janela"], "toks": [],
                     "start": inicio, "end": fim}
        atual["toks"].append({"id": token["id"], "texto": txt, "pos": pos,
                              "start": inicio, "end": fim})
        atual["end"] = max(atual["end"], fim)
    if atual is not None:
        out.append(atual)
    for palavra in out:
        palavra["texto"] = "".join(x["texto"] for x in palavra["toks"])
        palavra["start_s"] = palavra["start"] / SR
        palavra["end_s"] = palavra["end"] / SR
        palavra["texto_norm"] = norm_n3(palavra["texto"])
        palavra["pos"] = palavra["toks"][0]["pos"]
    return out


def _dona(fronteiras, start_abs):
    lo, hi = 0, len(fronteiras) - 1
    while lo < hi - 1:
        mid = (lo + hi) // 2
        if fronteiras[mid] <= start_abs:
            lo = mid
        else:
            hi = mid
    return lo


def _sobreposicao(janelas):
    sobre = {}
    for k in range(1, len(janelas)):
        a = max(janelas[k - 1]["fed"][0], janelas[k]["fed"][0])
        b = min(janelas[k - 1]["fed"][1], janelas[k]["fed"][1])
        sobre[(k - 1, k)] = (a, b)
    return sobre


def _ocorrencias(dados):
    ocorrencias = []
    for janela in dados["janelas"]:
        for palavra in palavras_da_janela(janela):
            palavra["emissora"] = janela["janela"]
            ocorrencias.append(palavra)
    return ocorrencias


def _dedup(ocorrencias, janelas, fronteiras, n_amostras):
    sobre = _sobreposicao(janelas)
    por_janela = {}
    for palavra in ocorrencias:
        por_janela.setdefault(palavra["emissora"], []).append(palavra)
    consumidas = set()
    mantidas, descartadas, pares, truncadas = [], [], [], []
    for j in sorted(por_janela):
        for palavra in por_janela[j]:
            if id(palavra) in consumidas:
                continue
            palavra["dona"] = _dona(fronteiras, palavra["start"])
            if palavra["start"] >= n_amostras:
                truncadas.append(palavra)
                continue
            best = None
            vizinhos = []
            for k in (palavra["emissora"] - 1, palavra["emissora"] + 1):
                par = (min(k, palavra["emissora"]), max(k, palavra["emissora"]))
                intervalo = sobre.get(par)
                if intervalo is not None and intervalo[0] < intervalo[1] and k in por_janela:
                    vizinhos.append(k)
            for k in vizinhos:
                for outra in por_janela[k]:
                    if id(outra) in consumidas or outra["texto_norm"] != palavra["texto_norm"]:
                        continue
                    if abs(outra["start_s"] - palavra["start_s"]) > TOL_S:
                        continue
                    best = outra
                    break
                if best is not None:
                    break
            if best is None:
                mantidas.append(palavra)
                continue
            best["dona"] = _dona(fronteiras, best["start"])
            escolhida, perdedora = (
                (palavra, best)
                if palavra["dona"] == palavra["emissora"] else (best, palavra)
            )
            if (
                escolhida["dona"] != escolhida["emissora"]
                and palavra["dona"] != palavra["emissora"]
                and best["dona"] != best["emissora"]
            ):
                escolhida, perdedora = (
                    (palavra, best)
                    if palavra["emissora"] < best["emissora"] else (best, palavra)
                )
            consumidas.add(id(escolhida))
            consumidas.add(id(perdedora))
            mantidas.append(escolhida)
            descartadas.append(perdedora)
            pares.append({
                "ficou": escolhida["texto"], "ficou_janela": escolhida["emissora"],
                "perdeu": perdedora["texto"],
                "perdeu_janela": perdedora["emissora"],
                "start_s": round(escolhida["start_s"], 3),
            })
    mantidas.sort(key=lambda p: (p["start"], p["dona"], p["pos"]))
    return mantidas, descartadas, pares, truncadas


def costura_w1(dados):
    fronteiras = dados["fronteiras"]
    mantidas, descartadas, pares, truncadas = _dedup(
        _ocorrencias(dados), dados["janelas"], fronteiras, dados["n_amostras"]
    )
    return {"palavras": mantidas, "descartadas": descartadas, "pares": pares,
            "truncadas": truncadas, "unidade": "palavra",
            "B": fronteiras, "n_janelas": len(dados["janelas"])}


def _ancoras(pesq, pdir):
    ancoras, jbase = [], 0
    for i, esquerda in enumerate(pesq):
        for j in range(jbase, len(pdir)):
            direita = pdir[j]
            if esquerda["texto_norm"] != direita["texto_norm"]:
                continue
            if abs(esquerda["start_s"] - direita["start_s"]) <= TOL_S:
                ancoras.append((i, j))
                jbase = j + 1
                break
    return ancoras


def costura_w2(dados):
    w1 = costura_w1(dados)
    janelas = dados["janelas"]
    fronteiras = dados["fronteiras"]
    n = len(janelas)
    sobre = _sobreposicao(janelas)
    detalhe = []
    cortes = list(fronteiras)
    for k in range(1, n):
        a, b = sobre.get((k - 1, k), (0, 0))
        if a >= b:
            detalhe.append({"fronteira": k, "modo": "sem_sobreposicao",
                            "corte_s": fronteiras[k] / SR})
            continue
        pesq = [p for p in palavras_da_janela(janelas[k - 1])
                if p["end"] > a and p["start"] < b]
        pdir = [p for p in palavras_da_janela(janelas[k])
                if p["end"] > a and p["start"] < b]
        ancoras = _ancoras(pesq, pdir)
        if not ancoras:
            detalhe.append({"fronteira": k, "modo": "sem_consenso_W1",
                            "corte_s": fronteiras[k] / SR,
                            "n_esq": len(pesq), "n_dir": len(pdir)})
            continue
        candidatos = []
        for t, (i, j) in enumerate(ancoras):
            if t + 1 < len(ancoras):
                i2, j2 = ancoras[t + 1]
                corte = (pesq[i]["end"] + pdir[j2]["start"]) // 2
                candidatos.append((abs(corte - fronteiras[k]), corte, "entre_ancoras"))
            corte = (pesq[i]["end"] + pdir[j]["end"]) // 2
            candidatos.append((abs(corte - fronteiras[k]), corte, "fim_ancora"))
            corte = (pesq[i]["start"] + pdir[j]["start"]) // 2
            candidatos.append((abs(corte - fronteiras[k]), corte, "inicio_ancora"))
        candidatos.sort()
        _, corte, modo = candidatos[0]
        cortes[k] = max(0, min(dados["n_amostras"], corte))
        detalhe.append({"fronteira": k, "modo": modo,
                        "corte_s": cortes[k] / SR, "B_k_s": fronteiras[k] / SR,
                        "dist_s": round((cortes[k] - fronteiras[k]) / SR, 3),
                        "n_ancoras": len(ancoras), "n_esq": len(pesq),
                        "n_dir": len(pdir)})
    mantidas, descartadas = [], []
    for palavra in w1["palavras"]:
        j = palavra["emissora"]
        lo, hi = cortes[j], cortes[j + 1]
        if lo <= palavra["start"] < hi:
            mantidas.append(palavra)
            continue
        na_sobre = False
        for k in (j - 1, j):
            a, b = sobre.get((k, k + 1), (0, 0))
            if a < b and a <= palavra["start"] < b:
                na_sobre = True
                break
        if na_sobre:
            palavra["motivo_descarte"] = "fora_do_intervalo_na_sobreposicao"
            descartadas.append(palavra)
        else:
            mantidas.append(palavra)
    mantidas.sort(key=lambda p: (p["start"], p["dona"], p["pos"]))
    return {"palavras": mantidas, "descartadas": descartadas,
            "pares": w1["pares"], "truncadas": w1["truncadas"],
            "unidade": "palavra", "B": cortes,
            "detalhe_fronteiras": detalhe, "n_janelas": n}


def _mesma_palavra(a, b):
    return (
        a["texto_norm"] == b["texto_norm"]
        and abs(a["start_s"] - b["start_s"]) <= TOL_S
    )


def costura_w2c(dados):
    """W2 + cobertura de lacuna >= 0,5 s na sobreposição real (W2c)."""
    w2 = costura_w2(dados)
    janelas = dados["janelas"]
    n = len(janelas)
    fronteiras = dados["fronteiras"]
    n_amostras = dados["n_amostras"]
    sobre = _sobreposicao(janelas)
    palavras_por_janela = {
        janela["janela"]: palavras_da_janela(janela) for janela in janelas
    }
    mantidas = list(w2["palavras"])
    inseridas, fronteiras_diag = [], []
    for k in range(1, n):
        a, b = sobre.get((k - 1, k), (0, 0))
        diag = {"fronteira": k,
                "sobreposicao_s": [round(a / SR, 3), round(b / SR, 3)]}
        if a >= b:
            diag["modo"] = "sem_sobreposicao"
            fronteiras_diag.append(diag)
            continue
        pares = []
        core_k = janelas[k]["core"][0]
        t_ini, t_fim = max(a, core_k), b
        if t_ini < t_fim:
            pares.append((k, k - 1, t_ini, t_fim))
        t_ini2, t_fim2 = a, min(b, fronteiras[k])
        if t_ini2 < t_fim2:
            pares.append((k - 1, k, t_ini2, t_fim2))
        feito = False
        for dono, outra, ti, tf in pares:
            vetor_dono = [p for p in palavras_por_janela.get(dono, [])
                          if p["end"] > ti and p["start"] < tf]
            vetor_outra = [p for p in palavras_por_janela.get(outra, [])
                           if p["end"] > ti and p["start"] < tf]
            if vetor_dono or not vetor_outra:
                continue
            if (tf - ti) / SR < LACUNA_MIN_S:
                continue
            ja_tem = [p for p in mantidas
                      if p.get("emissora", p.get("janela")) == dono]
            novas = []
            for palavra in vetor_outra:
                if any(_mesma_palavra(palavra, p) for p in ja_tem):
                    continue
                if any(_mesma_palavra(palavra, p) for p in novas):
                    continue
                if palavra["start"] >= n_amostras:
                    continue
                novas.append(palavra)
            if not novas:
                continue
            for palavra in novas:
                palavra["origem"] = "cobertura"
                palavra["fronteira_cobertura"] = k
                if "dona" not in palavra:
                    palavra["dona"] = _dona(fronteiras, palavra["start"])
                mantidas.append(palavra)
                inseridas.append({
                    "fronteira": k, "dono": dono, "outra": outra,
                    "texto": palavra["texto_norm"],
                    "start_s": round(palavra["start_s"], 3),
                    "end_s": round(palavra["end_s"], 3),
                })
            diag["modo"] = "lacuna_preenchida"
            diag["dono"] = dono
            diag["outra"] = outra
            diag["trecho_s"] = [round(ti / SR, 3), round(tf / SR, 3)]
            diag["n_inseridas"] = len(novas)
            diag["inseridas"] = [p["texto_norm"] for p in novas]
            feito = True
            break
        if not feito and diag.get("modo") != "sem_sobreposicao":
            diag["modo"] = "sem_lacuna"
        fronteiras_diag.append(diag)
    mantidas.sort(key=lambda p: (p["start"], p["dona"], p["pos"]))
    return {"palavras": mantidas, "descartadas": w2["descartadas"],
            "pares": w2["pares"], "truncadas": w2["truncadas"],
            "unidade": "palavra", "B": w2["B"],
            "detalhe_fronteiras": w2.get("detalhe_fronteiras"),
            "n_janelas": n, "sobreposicao": fronteiras_diag,
            "inseridas_cobertura": inseridas,
            "n_inseridas_cobertura": len(inseridas)}


# ---------------------------------------------------------------------------
# Motor 1: Qualcomm Parakeet P (ORT + frontend + TDT + K1/W2c)
# ---------------------------------------------------------------------------
class QualcommParakeetEngine:
    def __init__(self, model_id="qualcomm_parakeet_p", *, model_dir=None,
                 threads=8, root_dir=None):
        self.model_id = model_id
        self.threads = max(1, int(threads))
        self.model_dir = Path(model_dir) if model_dir else model_install_dir(model_id, root_dir)
        if not self.model_dir.is_dir():
            raise RuntimeError(f"modelo {model_id} não instalado em {self.model_dir}")
        ort = _ensure_ort_dependencies()
        np_ = _numpy()
        options = ort.SessionOptions()
        options.intra_op_num_threads = self.threads
        options.inter_op_num_threads = 1
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._sessions = []
        self.encoder = ort.InferenceSession(
            str(self.model_dir / "encoder.onnx"), options,
            providers=["CPUExecutionProvider"],
        )
        self.decoder = ort.InferenceSession(
            str(self.model_dir / "decoder.onnx"), options,
            providers=["CPUExecutionProvider"],
        )
        self.joint = ort.InferenceSession(
            str(self.model_dir / "joint.onnx"), options,
            providers=["CPUExecutionProvider"],
        )
        self._sessions = [self.encoder, self.decoder, self.joint]
        self.frontend = ParakeetFrontend()
        self.tokenizer = MetaspaceTokenizer(self.model_dir / "tokenizer.json")
        self.laco = LacoTDT(self.decoder, self.joint)
        self._np = np_

    def close(self):
        for session in getattr(self, "_sessions", []):
            try:
                session.close()
            except Exception:
                pass
        self._sessions = []
        self.encoder = None
        self.decoder = None
        self.joint = None
        self.laco = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def _decode_janela(self, janela_pcm, numero, core, fed):
        feats, mask = self.frontend(janela_pcm, pad_to_max=False)
        f = self._np.zeros((MAXN, 128), dtype=self._np.float32)
        m = self._np.zeros((MAXN,), dtype=self._np.int32)
        k = min(feats.shape[1], MAXN)
        f[:k] = feats[0, :k]
        m[:k] = mask[0, :k]
        nv = min(int(m.sum()) // 8, MAXN // 8)
        enc = self.encoder.run(
            None,
            {"input_features": self._np.ascontiguousarray(
                f[None, :, :], dtype=self._np.float32),
             "attention_mask": self._np.ascontiguousarray(
                m[None, :], dtype=self._np.int32)},
        )[0]
        ids, info = self.laco.decode(enc, nv)
        tokens = []
        for step in info["steps"]:
            if int(step["token"]) == BLANK:
                continue
            tokens.append({
                "id": int(step["token"]),
                "frame": int(step["frame"]),
                "dur": int(step["dur"]),
                "texto": self.tokenizer.id_to_token(int(step["token"])),
                "ntok": int(step.get("ntok", -1)),
                "forcado": bool(step.get("avancou_forcado", False)),
            })
        return {"janela": numero, "core": [core[0], core[1]],
                "fed": [fed[0], fed[1]], "nv": int(nv),
                "mask_sum": int(m.sum()), "tokens": tokens,
                "teto_global": bool(info.get("teto_global", False)),
                "n_steps": int(info.get("n_steps", -1)),
                "n_forcados": len(info.get("avancos_forcados") or [])}

    def transcribe_pcm(self, pcm, cancel_event=None) -> str:
        np_ = _numpy()
        pcm = np_.asarray(pcm, dtype=np_.float32).reshape(-1)
        if pcm.size < 320:
            return ""
        janelas_plan = planeja_janelas(len(pcm), 0.0, "K1")
        janelas = []
        for numero, janela in enumerate(janelas_plan):
            if cancel_event is not None and cancel_event.is_set():
                raise Cancelled()
            fs, fe = janela["fed"]
            janelas.append(
                self._decode_janela(pcm[fs:fe], numero, janela["core"], janela["fed"])
            )
        if not janelas:
            return ""
        if len(janelas) == 1:
            return self.tokenizer.decode(
                [t["id"] for t in janelas[0]["tokens"]]
            ).strip()
        dados = {
            "fase_s": 0.0,
            "n_amostras": len(pcm),
            "janelas": janelas,
            "fronteiras": fronteiras_de(janelas_plan, len(pcm)),
            "geometria": "K1",
            "laco": "corrigido",
        }
        resultado = costura_w2c(dados)
        pieces = [
            token["texto"]
            for palavra in resultado["palavras"]
            for token in palavra["toks"]
        ]
        return self.tokenizer.decode_pieces(pieces).strip()

    def transcribe_wav(self, wav_path, cancel_event=None) -> str:
        pcm = read_wav_pcm16(wav_path)
        return self.transcribe_pcm(pcm, cancel_event=cancel_event)


def read_wav_pcm16(wav_path):
    """Lê WAV PCM 16 kHz mono 16-bit como float32 em [-1, 1]."""
    np_ = _numpy()
    with wave.open(str(wav_path), "rb") as source:
        params = (source.getnchannels(), source.getsampwidth(),
                  source.getframerate(), source.getcomptype())
        frames = source.readframes(source.getnframes())
    if params != (1, 2, SR, "NONE"):
        raise ValueError(f"WAV deve ser PCM 16 kHz mono 16-bit: {params}")
    if not frames:
        return np_.zeros((0,), dtype=np_.float32)
    return np_.frombuffer(frames, dtype=np_.int16).astype(np_.float32) / 32768.0


# ---------------------------------------------------------------------------
# ctypes: Sherpa-ONNX offline (v2.0.4) — layout conferido em c-api.h
# ---------------------------------------------------------------------------
class SherpaOnnxFeatureConfig(ctypes.Structure):
    _fields_ = [("sample_rate", ctypes.c_int32), ("feature_dim", ctypes.c_int32)]


class SherpaOnnxOfflineTransducerModelConfig(ctypes.Structure):
    _fields_ = [("encoder", ctypes.c_char_p), ("decoder", ctypes.c_char_p),
                ("joiner", ctypes.c_char_p)]


class _SingleModel(ctypes.Structure):
    _fields_ = [("model", ctypes.c_char_p)]


class SherpaOnnxOfflineWhisperModelConfig(ctypes.Structure):
    _fields_ = [
        ("encoder", ctypes.c_char_p), ("decoder", ctypes.c_char_p),
        ("language", ctypes.c_char_p), ("task", ctypes.c_char_p),
        ("tail_paddings", ctypes.c_int32),
        ("enable_token_timestamps", ctypes.c_int32),
        ("enable_segment_timestamps", ctypes.c_int32),
    ]


class SherpaOnnxOfflineSenseVoiceModelConfig(ctypes.Structure):
    _fields_ = [("model", ctypes.c_char_p), ("language", ctypes.c_char_p),
                ("use_itn", ctypes.c_int32)]


class SherpaOnnxOfflineMoonshineModelConfig(ctypes.Structure):
    _fields_ = [
        ("preprocessor", ctypes.c_char_p), ("encoder", ctypes.c_char_p),
        ("uncached_decoder", ctypes.c_char_p),
        ("cached_decoder", ctypes.c_char_p),
        ("merged_decoder", ctypes.c_char_p),
    ]


class SherpaOnnxOfflineFireRedAsrModelConfig(ctypes.Structure):
    _fields_ = [("encoder", ctypes.c_char_p), ("decoder", ctypes.c_char_p)]


class SherpaOnnxOfflineCanaryModelConfig(ctypes.Structure):
    _fields_ = [
        ("encoder", ctypes.c_char_p), ("decoder", ctypes.c_char_p),
        ("src_lang", ctypes.c_char_p), ("tgt_lang", ctypes.c_char_p),
        ("use_pnc", ctypes.c_int32),
    ]


class SherpaOnnxOfflineFunASRNanoModelConfig(ctypes.Structure):
    _fields_ = [
        ("encoder_adaptor", ctypes.c_char_p), ("llm", ctypes.c_char_p),
        ("embedding", ctypes.c_char_p), ("tokenizer", ctypes.c_char_p),
        ("system_prompt", ctypes.c_char_p), ("user_prompt", ctypes.c_char_p),
        ("max_new_tokens", ctypes.c_int32), ("temperature", ctypes.c_float),
        ("top_p", ctypes.c_float), ("seed", ctypes.c_int32),
        ("language", ctypes.c_char_p), ("itn", ctypes.c_int32),
        ("hotwords", ctypes.c_char_p),
    ]


class SherpaOnnxOfflineQwen3ASRModelConfig(ctypes.Structure):
    _fields_ = [
        ("conv_frontend", ctypes.c_char_p), ("encoder", ctypes.c_char_p),
        ("decoder", ctypes.c_char_p), ("tokenizer", ctypes.c_char_p),
        ("max_total_len", ctypes.c_int32), ("max_new_tokens", ctypes.c_int32),
        ("temperature", ctypes.c_float), ("top_p", ctypes.c_float),
        ("seed", ctypes.c_int32), ("hotwords", ctypes.c_char_p),
    ]


class SherpaOnnxOfflineCohereTranscribeModelConfig(ctypes.Structure):
    _fields_ = [
        ("encoder", ctypes.c_char_p), ("decoder", ctypes.c_char_p),
        ("language", ctypes.c_char_p), ("use_punct", ctypes.c_int32),
        ("use_itn", ctypes.c_int32),
    ]


class SherpaOnnxKaldiModelConfig(ctypes.Structure):
    _fields_ = [("model_dir", ctypes.c_char_p)]


class SherpaOnnxOfflineModelConfig(ctypes.Structure):
    _fields_ = [
        ("transducer", SherpaOnnxOfflineTransducerModelConfig),
        ("paraformer", _SingleModel),
        ("nemo_ctc", _SingleModel),
        ("whisper", SherpaOnnxOfflineWhisperModelConfig),
        ("tdnn", _SingleModel),
        ("tokens", ctypes.c_char_p),
        ("num_threads", ctypes.c_int32),
        ("debug", ctypes.c_int32),
        ("provider", ctypes.c_char_p),
        ("model_type", ctypes.c_char_p),
        ("modeling_unit", ctypes.c_char_p),
        ("bpe_vocab", ctypes.c_char_p),
        ("telespeech_ctc", ctypes.c_char_p),
        ("sense_voice", SherpaOnnxOfflineSenseVoiceModelConfig),
        ("moonshine", SherpaOnnxOfflineMoonshineModelConfig),
        ("fire_red_asr", SherpaOnnxOfflineFireRedAsrModelConfig),
        ("dolphin", _SingleModel),
        ("zipformer_ctc", _SingleModel),
        ("canary", SherpaOnnxOfflineCanaryModelConfig),
        ("wenet_ctc", _SingleModel),
        ("omnilingual", _SingleModel),
        ("medasr", _SingleModel),
        ("funasr_nano", SherpaOnnxOfflineFunASRNanoModelConfig),
        ("fire_red_asr_ctc", _SingleModel),
        ("qwen3_asr", SherpaOnnxOfflineQwen3ASRModelConfig),
        ("cohere_transcribe", SherpaOnnxOfflineCohereTranscribeModelConfig),
        ("w2v_bert_ctc", _SingleModel),
        ("kaldi", SherpaOnnxKaldiModelConfig),
    ]


class SherpaOnnxOfflineLMConfig(ctypes.Structure):
    _fields_ = [("model", ctypes.c_char_p), ("scale", ctypes.c_float)]


class SherpaOnnxHomophoneReplacerConfig(ctypes.Structure):
    _fields_ = [("dict_dir", ctypes.c_char_p), ("lexicon", ctypes.c_char_p),
                ("rule_fsts", ctypes.c_char_p)]


class SherpaOnnxOfflineCtcFstDecoderConfig(ctypes.Structure):
    _fields_ = [("graph", ctypes.c_char_p), ("max_active", ctypes.c_int32)]


class SherpaOnnxOfflineRecognizerConfig(ctypes.Structure):
    _fields_ = [
        ("feat_config", SherpaOnnxFeatureConfig),
        ("model_config", SherpaOnnxOfflineModelConfig),
        ("lm_config", SherpaOnnxOfflineLMConfig),
        ("decoding_method", ctypes.c_char_p),
        ("max_active_paths", ctypes.c_int32),
        ("hotwords_file", ctypes.c_char_p),
        ("hotwords_score", ctypes.c_float),
        ("rule_fsts", ctypes.c_char_p),
        ("rule_fars", ctypes.c_char_p),
        ("blank_penalty", ctypes.c_float),
        ("hr", SherpaOnnxHomophoneReplacerConfig),
        ("ctc_fst_decoder_config", SherpaOnnxOfflineCtcFstDecoderConfig),
    ]


class SherpaOnnxOnlineRecognizerConfig(ctypes.Structure):
    _fields_ = [
        ("sample_rate", ctypes.c_int32), ("feature_dim", ctypes.c_int32),
        ("enc", ctypes.c_char_p), ("dec", ctypes.c_char_p),
        ("joi", ctypes.c_char_p), ("para_enc", ctypes.c_char_p),
        ("para_dec", ctypes.c_char_p), ("zip2_model", ctypes.c_char_p),
        ("tokens", ctypes.c_char_p), ("num_threads", ctypes.c_int32),
        ("provider", ctypes.c_char_p), ("debug", ctypes.c_int32),
        ("model_type", ctypes.c_char_p), ("modeling_unit", ctypes.c_char_p),
        ("bpe_vocab", ctypes.c_char_p), ("tokens_buf", ctypes.c_char_p),
        ("tokens_buf_size", ctypes.c_int32), ("nemo_ctc", ctypes.c_char_p),
        ("tone_ctc", ctypes.c_char_p), ("kaldi", ctypes.c_char_p),
        ("decoding_method", ctypes.c_char_p),
        ("max_active_paths", ctypes.c_int32),
        ("enable_endpoint", ctypes.c_int32),
        ("r1", ctypes.c_float), ("r2", ctypes.c_float), ("r3", ctypes.c_float),
        ("hotwords_file", ctypes.c_char_p),
        ("hotwords_score", ctypes.c_float), ("cgraph", ctypes.c_char_p),
        ("cmax", ctypes.c_int32), ("rule_fsts", ctypes.c_char_p),
        ("rule_fars", ctypes.c_char_p), ("blank_penalty", ctypes.c_float),
        ("hotwords_buf", ctypes.c_char_p),
        ("hotwords_buf_size", ctypes.c_int32), ("hr_dict", ctypes.c_char_p),
        ("hr_lex", ctypes.c_char_p), ("hr_fsts", ctypes.c_char_p),
    ]


def _configure_offline_lib(lib):
    lib.SherpaOnnxCreateOfflineRecognizer.argtypes = [
        ctypes.POINTER(SherpaOnnxOfflineRecognizerConfig)]
    lib.SherpaOnnxCreateOfflineRecognizer.restype = ctypes.c_void_p
    lib.SherpaOnnxDestroyOfflineRecognizer.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxDestroyOfflineRecognizer.restype = None
    lib.SherpaOnnxCreateOfflineStream.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxCreateOfflineStream.restype = ctypes.c_void_p
    lib.SherpaOnnxDestroyOfflineStream.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxDestroyOfflineStream.restype = None
    lib.SherpaOnnxAcceptWaveformOffline.argtypes = [
        ctypes.c_void_p, ctypes.c_int32,
        ctypes.POINTER(ctypes.c_float), ctypes.c_int32,
    ]
    lib.SherpaOnnxAcceptWaveformOffline.restype = None
    lib.SherpaOnnxDecodeOfflineStream.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.SherpaOnnxDecodeOfflineStream.restype = None
    lib.SherpaOnnxGetOfflineStreamResultAsJson.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxGetOfflineStreamResultAsJson.restype = ctypes.c_void_p
    lib.SherpaOnnxDestroyOfflineStreamResultJson.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxDestroyOfflineStreamResultJson.restype = None


def _configure_online_lib(lib):
    lib.SherpaOnnxCreateOnlineRecognizer.argtypes = [
        ctypes.POINTER(SherpaOnnxOnlineRecognizerConfig)]
    lib.SherpaOnnxCreateOnlineRecognizer.restype = ctypes.c_void_p
    lib.SherpaOnnxDestroyOnlineRecognizer.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxDestroyOnlineRecognizer.restype = None
    lib.SherpaOnnxCreateOnlineStream.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxCreateOnlineStream.restype = ctypes.c_void_p
    lib.SherpaOnnxDestroyOnlineStream.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxDestroyOnlineStream.restype = None
    lib.SherpaOnnxOnlineStreamAcceptWaveform.argtypes = [
        ctypes.c_void_p, ctypes.c_int32,
        ctypes.POINTER(ctypes.c_float), ctypes.c_int32,
    ]
    lib.SherpaOnnxOnlineStreamAcceptWaveform.restype = None
    lib.SherpaOnnxIsOnlineStreamReady.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.SherpaOnnxIsOnlineStreamReady.restype = ctypes.c_int32
    lib.SherpaOnnxDecodeOnlineStream.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    lib.SherpaOnnxDecodeOnlineStream.restype = None
    lib.SherpaOnnxOnlineStreamInputFinished.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxOnlineStreamInputFinished.restype = None
    lib.SherpaOnnxGetOnlineStreamResultAsJson.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p]
    lib.SherpaOnnxGetOnlineStreamResultAsJson.restype = ctypes.c_void_p
    lib.SherpaOnnxDestroyOnlineStreamResultJson.argtypes = [ctypes.c_void_p]
    lib.SherpaOnnxDestroyOnlineStreamResultJson.restype = None
    lib.SherpaOnnxOnlineStreamSetOption.argtypes = [
        ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
    lib.SherpaOnnxOnlineStreamSetOption.restype = None


class SherpaOfflineParakeetEngine:
    """Parakeet v3 INT8 via Sherpa-ONNX offline C API (CPU)."""

    def __init__(self, model_id="parakeet_v3_int8", *, model_dir=None,
                 threads=8, root_dir=None):
        self.model_id = model_id
        self.threads = max(1, int(threads))
        self.model_dir = Path(model_dir) if model_dir else model_install_dir(model_id, root_dir)
        if not self.model_dir.is_dir():
            raise RuntimeError(f"modelo {model_id} não instalado em {self.model_dir}")
        self.lib, self._dll_directory = _load_sherpa_lib(root_dir)
        self.recognizer = None
        try:
            self._create_recognizer()
        except BaseException:
            self.close()
            raise

    def _create_recognizer(self):
        _configure_offline_lib(self.lib)
        self._keep = [
            str(self.model_dir / "encoder.int8.onnx").encode("utf-8"),
            str(self.model_dir / "decoder.int8.onnx").encode("utf-8"),
            str(self.model_dir / "joiner.int8.onnx").encode("utf-8"),
            str(self.model_dir / "tokens.txt").encode("utf-8"),
            b"cpu", b"nemo_transducer", b"greedy_search",
        ]
        config = SherpaOnnxOfflineRecognizerConfig()
        ctypes.memset(ctypes.byref(config), 0, ctypes.sizeof(config))
        config.feat_config.sample_rate = SR
        config.feat_config.feature_dim = 80
        config.model_config.transducer.encoder = self._keep[0]
        config.model_config.transducer.decoder = self._keep[1]
        config.model_config.transducer.joiner = self._keep[2]
        config.model_config.tokens = self._keep[3]
        config.model_config.num_threads = self.threads
        config.model_config.provider = self._keep[4]
        config.model_config.model_type = self._keep[5]
        config.decoding_method = self._keep[6]
        self.recognizer = self.lib.SherpaOnnxCreateOfflineRecognizer(
            ctypes.byref(config)
        )
        if not self.recognizer:
            raise RuntimeError("SherpaOnnxCreateOfflineRecognizer falhou")

    def close(self):
        if self.lib is None:
            return
        if self.recognizer:
            self.lib.SherpaOnnxDestroyOfflineRecognizer(self.recognizer)
            self.recognizer = None
        lib, self.lib = self.lib, None
        _release_sherpa_lib(lib, self._dll_directory)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def transcribe_pcm(self, pcm, cancel_event=None) -> str:
        np_ = _numpy()
        samples = np_.ascontiguousarray(pcm, dtype=np_.float32).reshape(-1)
        if samples.size == 0:
            return ""
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()
        stream = self.lib.SherpaOnnxCreateOfflineStream(self.recognizer)
        if not stream:
            raise RuntimeError("SherpaOnnxCreateOfflineStream falhou")
        try:
            ptr = samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
            self.lib.SherpaOnnxAcceptWaveformOffline(stream, SR, ptr, len(samples))
            self.lib.SherpaOnnxDecodeOfflineStream(self.recognizer, stream)
            raw = self.lib.SherpaOnnxGetOfflineStreamResultAsJson(stream)
            if not raw:
                return ""
            try:
                payload = json.loads(ctypes.string_at(raw).decode("utf-8"))
            finally:
                self.lib.SherpaOnnxDestroyOfflineStreamResultJson(raw)
            return str(payload.get("text") or "").strip()
        finally:
            self.lib.SherpaOnnxDestroyOfflineStream(stream)

    def transcribe_wav(self, wav_path, cancel_event=None) -> str:
        return self.transcribe_pcm(read_wav_pcm16(wav_path), cancel_event)


class WordStabilizer:
    """Prefixo estável por palavra (porta de EstabilizaPalavra.java)."""

    def __init__(self):
        self._stable: list[str] = []
        self._prev: list[str] | None = None
        self._last_tail = ""

    @staticmethod
    def palavras(texto):
        texto = (texto or "").strip()
        return texto.split() if texto else []

    @property
    def stable_text(self):
        return " ".join(self._stable)

    @property
    def tail_text(self):
        return self._last_tail

    def update(self, texto):
        palavras = self.palavras(texto)
        if self._prev is not None:
            i = len(self._stable)
            while (
                i < len(palavras) - 1
                and i < len(self._prev)
                and palavras[i] == self._prev[i]
            ):
                self._stable.append(palavras[i])
                i += 1
        cauda = " ".join(palavras[len(self._stable):])
        self._prev = palavras
        self._last_tail = cauda
        return self.stable_text, cauda

    def finalize(self, texto):
        palavras = self.palavras(texto)
        partes = list(self._stable) + palavras[len(self._stable):]
        return " ".join(partes).strip()


class SherpaStreamingNemotronEngine:
    """Nemotron 560/1120 ms via Sherpa-ONNX online C API (CPU)."""

    def __init__(self, model_id="nemotron_560ms_int8", *, model_dir=None,
                 threads=8, root_dir=None, chunk_ms=None):
        if model_id not in LOCAL_ASR_CATALOG:
            raise RuntimeError(f"modelo local desconhecido: {model_id}")
        self.model_id = model_id
        self.threads = max(1, int(threads))
        self.chunk_ms = int(
            chunk_ms or LOCAL_ASR_CATALOG[model_id].get("chunk_ms") or 560
        )
        self.chunk_samples = int(self.chunk_ms * 16)
        self.model_dir = Path(model_dir) if model_dir else model_install_dir(model_id, root_dir)
        if not self.model_dir.is_dir():
            raise RuntimeError(f"modelo {model_id} não instalado em {self.model_dir}")
        self.lib, self._dll_directory = _load_sherpa_lib(root_dir)
        self.recognizer = self.stream = None
        self._closed = False
        try:
            self._create_recognizer()
        except BaseException:
            self.close()
            raise

    def _create_recognizer(self):
        _configure_online_lib(self.lib)
        self._keep = [
            str(self.model_dir / "encoder.int8.onnx").encode("utf-8"),
            str(self.model_dir / "decoder.int8.onnx").encode("utf-8"),
            str(self.model_dir / "joiner.int8.onnx").encode("utf-8"),
            str(self.model_dir / "tokens.txt").encode("utf-8"),
            b"cpu", b"greedy_search", b"nemo_transducer",
        ]
        config = SherpaOnnxOnlineRecognizerConfig()
        ctypes.memset(ctypes.byref(config), 0, ctypes.sizeof(config))
        config.sample_rate = SR
        config.feature_dim = 80
        config.enc, config.dec, config.joi = self._keep[0], self._keep[1], self._keep[2]
        config.tokens = self._keep[3]
        config.num_threads = self.threads
        config.provider = self._keep[4]
        config.decoding_method = self._keep[5]
        config.model_type = self._keep[6]
        config.enable_endpoint = 0
        self.recognizer = self.lib.SherpaOnnxCreateOnlineRecognizer(
            ctypes.byref(config)
        )
        if not self.recognizer:
            raise RuntimeError("SherpaOnnxCreateOnlineRecognizer falhou")
        self.stream = self.lib.SherpaOnnxCreateOnlineStream(self.recognizer)
        if not self.stream:
            try:
                self.lib.SherpaOnnxDestroyOnlineRecognizer(self.recognizer)
            finally:
                self.recognizer = None
            raise RuntimeError("SherpaOnnxCreateOnlineStream falhou")
        self.lib.SherpaOnnxOnlineStreamSetOption(
            self.stream, b"language", b"pt-BR"
        )
        self.stabilizer = WordStabilizer()
        self._buffer = bytearray()
        self._closed = False

    def reset(self):
        """Reinicia só o stream para reuso da sessão já aquecida."""
        if self.lib is None or not self.recognizer:
            raise RuntimeError("engine de streaming sem recognizer ativo")
        if self.stream:
            self.lib.SherpaOnnxDestroyOnlineStream(self.stream)
            self.stream = None
        self.stream = self.lib.SherpaOnnxCreateOnlineStream(self.recognizer)
        if not self.stream:
            raise RuntimeError("SherpaOnnxCreateOnlineStream falhou")
        self.lib.SherpaOnnxOnlineStreamSetOption(
            self.stream, b"language", b"pt-BR"
        )
        self.stabilizer = WordStabilizer()
        self._buffer = bytearray()
        self._closed = False

    def _result_text(self):
        raw = self.lib.SherpaOnnxGetOnlineStreamResultAsJson(
            self.recognizer, self.stream
        )
        if not raw:
            return ""
        try:
            payload = json.loads(ctypes.string_at(raw).decode("utf-8"))
        finally:
            self.lib.SherpaOnnxDestroyOnlineStreamResultJson(raw)
        return str(payload.get("text") or "")

    def _process_block(self, bloco: bytes):
        np_ = _numpy()
        samples = np_.frombuffer(bloco, dtype=np_.int16).astype(np_.float32) / 32768.0
        ptr = samples.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        self.lib.SherpaOnnxOnlineStreamAcceptWaveform(
            self.stream, SR, ptr, len(samples)
        )
        while self.lib.SherpaOnnxIsOnlineStreamReady(self.recognizer, self.stream):
            self.lib.SherpaOnnxDecodeOnlineStream(self.recognizer, self.stream)
        return self.stabilizer.update(self._result_text())

    def accept_pcm_bytes(self, dados: bytes):
        """Acumula PCM int16 e processa chunks completos; devolve (estável, cauda)."""
        if self._closed:
            raise RuntimeError("engine de streaming já encerrada")
        self._buffer.extend(dados)
        bloco_bytes = self.chunk_samples * 2
        stable, tail = self.stabilizer.stable_text, self.stabilizer.tail_text
        while len(self._buffer) >= bloco_bytes:
            bloco = bytes(self._buffer[:bloco_bytes])
            del self._buffer[:bloco_bytes]
            stable, tail = self._process_block(bloco)
        return stable, tail

    def finish(self) -> str:
        if self._closed:
            return self.stabilizer.finalize(self.stabilizer.stable_text)
        self._closed = True
        try:
            if self._buffer:
                self._process_block(bytes(self._buffer))
                self._buffer.clear()
            self.lib.SherpaOnnxOnlineStreamInputFinished(self.stream)
            while self.lib.SherpaOnnxIsOnlineStreamReady(self.recognizer, self.stream):
                self.lib.SherpaOnnxDecodeOnlineStream(self.recognizer, self.stream)
            final_text = self._result_text()
            return self.stabilizer.finalize(final_text)
        finally:
            self.close()

    def close(self):
        self._closed = True
        if self.lib is None:
            return
        if self.stream:
            self.lib.SherpaOnnxDestroyOnlineStream(self.stream)
            self.stream = None
        if self.recognizer:
            self.lib.SherpaOnnxDestroyOnlineRecognizer(self.recognizer)
            self.recognizer = None
        lib, self.lib = self.lib, None
        _release_sherpa_lib(lib, self._dll_directory)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


# ---------------------------------------------------------------------------
# Fábrica e benchmark
# ---------------------------------------------------------------------------
LOCAL_ASR_SERVER_BY_MODEL_ID = {
    "qualcomm_parakeet_p": "local_qualcomm_parakeet",
    "parakeet_v3_int8": "local_parakeet_v3",
    "nemotron_560ms_int8": "local_nemotron_560ms",
    "nemotron_1120ms_int8": "local_nemotron_1120ms",
    "nemotron_320ms_int8": "local_nemotron_320ms",
}


def create_local_offline_engine(model_id, *, threads=8, root_dir=None):
    entry = catalog_entry(model_id)
    if entry["category"] != "offline":
        raise RuntimeError(f"{model_id} não é um modelo offline")
    if entry["engine"] == "qualcomm_ort":
        return QualcommParakeetEngine(model_id, threads=threads, root_dir=root_dir)
    return SherpaOfflineParakeetEngine(model_id, threads=threads, root_dir=root_dir)


def transcribe_local_offline_wav(model_id, wav_path, *, threads=8,
                                 root_dir=None, cancel_event=None) -> str:
    with create_local_offline_engine(
        model_id, threads=threads, root_dir=root_dir
    ) as engine:
        return engine.transcribe_wav(wav_path, cancel_event=cancel_event)


def benchmark_thread_points(physical_cores: int) -> list[int]:
    """1 e depois pares até ``nucleos + 4`` (1, 2, 4, 6...; pedido do usuário)."""
    n = max(1, int(physical_cores))
    return [1, *range(2, n + 5, 2)]


def _percentil(valores, pct):
    if not valores:
        return 0.0
    ordenados = sorted(valores)
    return float(ordenados[min(len(ordenados) - 1, int(pct / 100 * len(ordenados)))])


def _hardware_info():
    total, avail = system_memory_gb()
    return {
        "physical_cores": int(physical_cpu_count()),
        "logical_cores": int(logical_cpu_count()),
        "total_ram_gb": round(float(total), 2),
        "available_ram_gb": round(float(avail), 2),
    }


def recommend_from_benchmark_results(category, hardware, results, failures=None):
    """Regra objetiva de recomendação (testável sem hardware real).

    Só pontos com medição bem-sucedida contam: modelo sem nenhum resultado
    válido (todas as medições em ``failures``) nunca é recomendado como
    instalado, e nenhum valor de threads é inventado nesse caso.
    """
    hardware = dict(hardware or {})
    total_ram = float(hardware.get("total_ram_gb") or 0.0)
    avail_ram = float(hardware.get("available_ram_gb") or 0.0)
    fisicos = max(1, int(hardware.get("physical_cores") or 1))
    results = [
        r for r in (results or [])
        if r.get("model_id") and r.get("threads") and not r.get("error")
    ]
    falhas = list(failures or [])
    instalados = {r.get("model_id") for r in results}
    modelos_so_falha = ({f.get("model_id") for f in falhas if f.get("model_id")}
                        - instalados)
    recomendado = None
    threads = max(1, default_local_asr_threads(fisicos))
    motivo = ""
    needs_install = False

    def _melhor_ponto_valido():
        if not results:
            return None, None
        melhor = max(
            results,
            key=lambda r: (float(r.get("pct_on_time") or 0.0),
                           float(r.get("speed_x") or 0.0)),
        )
        return melhor.get("model_id"), int(melhor.get("threads") or 1)

    def _melhor_threads(model_id, *, limite_pct=99.0, limite_p95=None):
        candidatos = [r for r in results if r.get("model_id") == model_id]
        if not candidatos:
            return None
        if limite_p95 is not None:
            validos = [
                r for r in candidatos
                if float(r.get("pct_on_time") or 0.0) >= limite_pct
                and float(r.get("chunk_p95_ms") or 0.0) <= limite_p95
            ]
        else:
            validos = candidatos
        if not validos:
            return None
        if limite_p95 is not None:
            return min(int(r.get("threads") or 1) for r in validos)
        melhor_speed = max(float(r.get("speed_x") or 0.0) for r in validos)
        folga = [r for r in validos
                 if float(r.get("speed_x") or 0.0) >= melhor_speed / 1.10]
        escolhido = min(folga or validos, key=lambda r: int(r.get("threads") or 1))
        return int(escolhido.get("threads") or 1)

    def _melhor_speed(model_id):
        # Todos os pontos medidos contam, inclusive acima dos núcleos
        # físicos: o benchmark testa threads até núcleos+4 de propósito.
        pts = [r for r in results
               if r.get("model_id") == model_id
               and float(r.get("speed_x") or 0.0) > 0.0]
        if not pts:
            return 0.0
        return max(float(r.get("speed_x") or 0.0) for r in pts)

    if category == "offline":
        if not instalados and falhas:
            recomendado = None
            threads = None
            needs_install = False
            motivo = (
                "Todas as medições falharam; nenhuma recomendação pode ser "
                "feita sem uma medição bem-sucedida."
            )
        elif not instalados:
            recomendado = (
                "qualcomm_parakeet_p"
                if total_ram >= 12 and avail_ram >= 4
                else "parakeet_v3_int8"
            )
            threads = None
            needs_install = True
            motivo = (
                "Nenhum modelo offline instalado; recomendação por hardware "
                f"({total_ram:.0f} GB RAM, {fisicos} núcleos físicos)."
            )
        else:
            if "qualcomm_parakeet_p" in instalados and "parakeet_v3_int8" in instalados:
                if total_ram >= 12 and avail_ram >= 4:
                    q_speed = _melhor_speed("qualcomm_parakeet_p")
                    v_speed = _melhor_speed("parakeet_v3_int8")
                    maior = max(q_speed, v_speed)
                    if maior > 0 and abs(q_speed - v_speed) / maior <= 0.05:
                        recomendado = "qualcomm_parakeet_p"
                    elif q_speed >= v_speed:
                        recomendado = "qualcomm_parakeet_p"
                    else:
                        recomendado = "parakeet_v3_int8"
                    motivo = (
                        f"Comparativo medido neste PC: "
                        f"Qualcomm {q_speed:.2f}× vs Parakeet v3 {v_speed:.2f}×; "
                        f"escolhido {recomendado}."
                    )
                else:
                    recomendado = "parakeet_v3_int8"
                    motivo = "Parakeet v3 consome menos RAM para este PC."
            else:
                recomendado = next(iter(instalados))
                motivo = "Único modelo offline instalado."
            escolhido = _melhor_threads(recomendado)
            if escolhido:
                threads = escolhido
    else:
        if not instalados and falhas:
            recomendado = None
            threads = None
            needs_install = False
            motivo = (
                "Todas as medições falharam; nenhuma recomendação pode ser "
                "feita sem uma medição bem-sucedida."
            )
        elif not instalados:
            recomendado = (
                "nemotron_560ms_int8" if fisicos >= 4 else "nemotron_1120ms_int8"
            )
            threads = None
            needs_install = True
            motivo = (
                "Nenhum modelo streaming instalado; recomendação por hardware "
                f"({fisicos} núcleos físicos)."
            )
        else:
            threads_560 = _melhor_threads(
                "nemotron_560ms_int8", limite_pct=99.0, limite_p95=450.0
            )
            threads_320 = _melhor_threads(
                "nemotron_320ms_int8", limite_pct=99.0, limite_p95=320.0
            )
            if threads_560:
                recomendado = "nemotron_560ms_int8"
                threads = threads_560
                motivo = "Nemotron 560 ms cumpriu ≥99% dos chunks com p95 ≤ 450 ms."
            elif threads_320:
                recomendado = "nemotron_320ms_int8"
                threads = threads_320
                motivo = "Nemotron 320 ms cumpriu ≥99% dos chunks com p95 ≤ 320 ms."
            elif "nemotron_1120ms_int8" in instalados:
                recomendado = "nemotron_1120ms_int8"
                melhor_1120 = _melhor_threads(
                    "nemotron_1120ms_int8", limite_pct=99.0, limite_p95=1120.0
                )
                if melhor_1120:
                    threads = melhor_1120
                    motivo = "Nemotron 1120 ms é o modo leve que mantém folga neste PC."
                else:
                    # 1120 ∈ instalados ⇒ há resultado válido dele (cand_1120
                    # nunca é vazio neste ramo).
                    cand_1120 = [r for r in results
                                 if r.get("model_id") == "nemotron_1120ms_int8"]
                    melhor_ponto = max(
                        cand_1120,
                        key=lambda r: (float(r.get("pct_on_time") or 0.0),
                                       float(r.get("speed_x") or 0.0)),
                    )
                    threads = max(1, int(melhor_ponto.get("threads") or 1))
                    motivo = (
                        "Nemotron 1120 ms também apresentou atraso neste PC; "
                        f"melhor ponto medido: {threads} thread(s), "
                        f"{float(melhor_ponto.get('pct_on_time') or 0.0):.1f}% "
                        "no prazo, "
                        f"p95 {float(melhor_ponto.get('chunk_p95_ms') or 0.0):.0f} ms, "
                        f"{float(melhor_ponto.get('speed_x') or 0.0):.2f}×."
                    )
            elif "nemotron_1120ms_int8" in modelos_so_falha:
                # Instalado, mas todas as medições falharam: não oferecer.
                recomendado, threads = _melhor_ponto_valido()
                needs_install = False
                motivo = (
                    "Nemotron 1120 ms falhou em todas as medições; recomendado "
                    "o melhor ponto medido disponível."
                )
            elif ("nemotron_560ms_int8" in instalados
                  or "nemotron_320ms_int8" in instalados):
                recomendado = "nemotron_1120ms_int8"
                threads = None
                needs_install = True
                motivo = (
                    "Os modelos de menor latência atrasaram chunks; instale o "
                    "1120 ms para medir o modo leve."
                )
            else:
                recomendado = next(iter(instalados))
                motivo = "Único modelo streaming instalado."
    # Sem clamp para os núcleos físicos: a recomendação deve ser um ponto
    # efetivamente medido (o benchmark vai até núcleos+4 de propósito).
    # threads=None quando não há ponto medido que sustente a recomendação.
    threads = max(1, int(threads)) if threads else None
    return {
        "category": category,
        "recommended_model_id": recomendado,
        "recommended_server_name": LOCAL_ASR_SERVER_BY_MODEL_ID.get(recomendado),
        "recommended_threads": threads,
        "needs_install": bool(needs_install),
        "reason": motivo,
    }


def _duracao_wav_segundos(wav_path) -> float:
    """Duração real do WAV (nframes/framerate); 10.0 só se vazio/ilegível."""
    try:
        with wave.open(str(wav_path), "rb") as source:
            nframes = source.getnframes()
            framerate = source.getframerate()
        if framerate and nframes:
            duracao = float(nframes) / float(framerate)
            if duracao > 0.0:
                return duracao
    except Exception:
        pass
    try:
        dados = _read_pcm_bytes(wav_path)
        if dados:
            return len(dados) / float(2 * SR)
    except Exception:
        pass
    return 10.0


def run_local_asr_benchmark(category, bench_wav_path, root_dir=None,
                            cancel_event=None, progress_cb=None,
                            progress_detail_cb=None) -> dict:
    """Mede os modelos instalados da categoria no WAV de 10 s e recomenda.

    ``progress_detail_cb`` recebe eventos de progresso estruturados para a UI
    desenhar uma barra por modelo: ``{"tipo": "inicio", "modelos": [...]}`` e
    ``{"tipo": "progresso", "model_id", "done", "total"}``.
    """
    if category not in {"offline", "streaming"}:
        raise ValueError("category deve ser 'offline' ou 'streaming'")
    bench_wav_path = Path(bench_wav_path)
    hardware = _hardware_info()
    instalados = installed_model_ids(root_dir)
    modelos = [
        model_id for model_id, entry in LOCAL_ASR_CATALOG.items()
        if entry["category"] == category and model_id in instalados
    ]
    resultados = []
    falhas = []
    pontos = benchmark_thread_points(hardware["physical_cores"])
    duracao = _duracao_wav_segundos(bench_wav_path)

    def _progresso(mensagem):
        if progress_cb is not None:
            try:
                progress_cb(mensagem)
            except Exception:
                pass

    def _detalhe(payload):
        if progress_detail_cb is not None:
            try:
                progress_detail_cb(dict(payload))
            except Exception:
                pass

    def _cancelado():
        if cancel_event is not None and cancel_event.is_set():
            raise Cancelled()

    _detalhe({"tipo": "inicio", "modelos": list(modelos), "pontos": list(pontos)})
    for model_id in modelos:
        _detalhe({"tipo": "progresso", "model_id": model_id, "done": 0,
                  "total": len(pontos)})
        for indice, threads in enumerate(pontos, start=1):
            _cancelado()
            _progresso(f"Medindo {model_id} com {threads} thread(s)...")
            try:
                if category == "offline":
                    inicio_load = time.perf_counter()
                    engine = create_local_offline_engine(
                        model_id, threads=threads, root_dir=root_dir
                    )
                    load_s = time.perf_counter() - inicio_load
                    try:
                        _cancelado()
                        engine.transcribe_wav(bench_wav_path, cancel_event)
                        _cancelado()
                        inicio = time.perf_counter()
                        texto = engine.transcribe_wav(bench_wav_path, cancel_event)
                        elapsed = time.perf_counter() - inicio
                    finally:
                        try:
                            engine.close()
                        finally:
                            gc.collect()
                    resultados.append({
                        "model_id": model_id, "threads": threads,
                        "load_s": round(load_s, 3),
                        "elapsed_s": round(elapsed, 3),
                        "speed_x": round(duracao / elapsed, 2) if elapsed > 0 else 0.0,
                        "rtf": round(elapsed / duracao, 4),
                        "preview_text": (texto or "")[:160],
                    })
                else:
                    inicio_load = time.perf_counter()
                    engine = SherpaStreamingNemotronEngine(
                        model_id, threads=threads, root_dir=root_dir
                    )
                    load_s = time.perf_counter() - inicio_load
                    try:
                        _cancelado()
                        pcm = _read_pcm_bytes(bench_wav_path)
                        chunk_bytes = engine.chunk_samples * 2
                        for pos in range(0, len(pcm), chunk_bytes):
                            _cancelado()
                            engine.accept_pcm_bytes(pcm[pos:pos + chunk_bytes])
                        _cancelado()
                        engine.reset()
                        tempos = []
                        primeira = None
                        inicio = time.perf_counter()
                        ultimo = ("", "")
                        for pos in range(0, len(pcm), chunk_bytes):
                            _cancelado()
                            t0 = time.perf_counter()
                            ultimo = engine.accept_pcm_bytes(pcm[pos:pos + chunk_bytes])
                            tempos.append((time.perf_counter() - t0) * 1000.0)
                            if primeira is None and (ultimo[0] or ultimo[1]):
                                primeira = (time.perf_counter() - inicio) * 1000.0
                        _cancelado()
                        final = engine.finish()
                        elapsed = time.perf_counter() - inicio
                    finally:
                        engine.close()
                    p50 = _percentil(tempos, 50)
                    p95 = _percentil(tempos, 95)
                    resultados.append({
                        "model_id": model_id, "threads": threads,
                        "load_s": round(load_s, 3),
                        "elapsed_s": round(elapsed, 3),
                        "speed_x": round(duracao / elapsed, 2) if elapsed > 0 else 0.0,
                        "rtf": round(elapsed / duracao, 4),
                        "chunk_p50_ms": round(p50, 2),
                        "chunk_p95_ms": round(p95, 2),
                        "pct_on_time": round(
                            100.0 * sum(1 for t in tempos if t <= engine.chunk_ms)
                            / max(1, len(tempos)), 1
                        ),
                        "first_preview_ms": round(primeira or 0.0, 1),
                        "preview_text": (final or ultimo[0] or ultimo[1] or "")[:160],
                    })
            except Cancelled:
                raise
            except Exception as exc:
                falhas.append({"model_id": model_id, "threads": threads,
                               "error": str(exc)})
            _detalhe({"tipo": "progresso", "model_id": model_id,
                      "done": indice, "total": len(pontos)})
    _cancelado()
    recomendacao = recommend_from_benchmark_results(
        category, hardware, resultados, failures=falhas)
    return {
        "category": category,
        "hardware": hardware,
        "results": resultados,
        "failures": falhas,
        "recommendation": recomendacao,
    }


def _read_pcm_bytes(wav_path) -> bytes:
    with wave.open(str(wav_path), "rb") as source:
        params = (source.getnchannels(), source.getsampwidth(),
                  source.getframerate(), source.getcomptype())
        frames = source.readframes(source.getnframes())
    if params != (1, 2, SR, "NONE"):
        raise ValueError(f"WAV deve ser PCM 16 kHz mono 16-bit: {params}")
    return frames


def validate_installed_model_runtime(model_id: str, target_dir: Path,
                                     root_dir=None) -> None:
    """Validação rápida pós-instalação (sem carregar 2,4 GB na UI).

    Levanta RuntimeError se o runtime/DLL/tokenizer estiver corrompido,
    acionando o rollback automático de ``install_model``.
    """
    entry = catalog_entry(model_id)
    motor = entry.get("engine")
    alvo = Path(target_dir)
    if motor == "qualcomm_ort":
        _ensure_ort_dependencies()
        for nome in ("encoder.onnx", "decoder.onnx", "joint.onnx"):
            if not (alvo / nome).is_file():
                raise RuntimeError(
                    f"modelo {model_id} incompleto: falta {nome} em {alvo}"
                )
        MetaspaceTokenizer(alvo / "tokenizer.json")
        return
    if motor in ("sherpa_offline", "sherpa_streaming"):
        lib, directory = _load_sherpa_lib(root_dir)
        try:
            simbolo = ("SherpaOnnxCreateOfflineRecognizer"
                       if motor == "sherpa_offline"
                       else "SherpaOnnxCreateOnlineRecognizer")
            try:
                fn = getattr(lib, simbolo)
            except AttributeError:
                raise RuntimeError(
                    f"runtime Sherpa sem símbolo obrigatório {simbolo}"
                )
            if fn is None:
                raise RuntimeError(
                    f"runtime Sherpa sem símbolo obrigatório {simbolo}"
                )
        finally:
            _release_sherpa_lib(lib, directory)
        tokens = alvo / "tokens.txt"
        try:
            texto = tokens.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise RuntimeError(
                f"modelo {model_id} incompleto: falta tokens.txt em {alvo}"
            )
        except OSError as exc:
            raise RuntimeError(
                f"modelo {model_id} com tokens.txt ilegível: {exc}"
            )
        if not texto.strip():
            raise RuntimeError(
                f"modelo {model_id} com tokens.txt vazio em {alvo}"
            )
        return
    raise RuntimeError(f"motor desconhecido para {model_id}: {motor!r}")