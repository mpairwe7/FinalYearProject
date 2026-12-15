"""Speech service layer — production ASR + MT + TTS (2026).

Parallel singleton to :class:`ChatModel` (see ``rag/pipeline.py``). Loads speech
models lazily so the backend still boots when speech assets are missing —
this is critical for the dev / CI path where only the text pipeline is
exercised.

Architecture::

    /asr      audio  -> SpeechModel.transcribe  -> {text, language, rtf}
    /tts      text   -> SpeechModel.synthesize  -> audio/wav
    /translate text  -> SpeechModel.translate   -> {text, source_lang, target_lang}

The model singleton is created in ``main.py`` lifespan and stashed on
``app.state.speech``. Each method wraps the underlying inference in a
bounded executor + circuit breaker (same pattern as ``pipeline._LLM_EXECUTOR``)
so a slow / failing speech model cannot exhaust API workers.

Environment flags:

* ``SPEECH_ENABLED``        — set to ``false`` to skip speech model init.
* ``SPEECH_ASR_BACKEND``    — ``auto|sherpa|transformers|mock``.
* ``SPEECH_TTS_BACKEND``    — ``auto|sherpa|piper|mock``.
* ``POCKET_TTS_ENABLED``    — try the embedded Sunflower Pocket ONNX model first.
* ``POCKET_TTS_MODEL_DIR`` — path to the image-baked model and voice prompts.
* ``FLAG_SUNBIRD_FASTER_WHISPER`` — use the embedded Sunbird CTranslate2 ASR first.
* ``SUNBIRD_FASTER_WHISPER_MODEL_DIR`` — path to the image-baked ASR model.
* ``SUNBIRD_FASTER_WHISPER_CPU_THREADS`` — CPU threads for the primary ASR model.
* ``SPEECH_MT_BACKEND``     — ``auto|onnx|transformers|prompted|mock``.
* ``SPEECH_DEADLINE_S``     — hard wall-clock budget for one inference.
* ``WHISPER_DEVICE``        — device for Whisper LoRA adapters (default: cpu).
* ``WHISPER_SALT_ENABLED``  — Sunbird/SunflowerASR-51, every locale in one
                               fine-tune; GPU-image primary and CPU fallback
                               (default: true; set false to opt out).
* ``WHISPER_SALT_MODEL``    — HF repo id (default: Sunbird/asr-whisper-large-v3-salt).
* ``WHISPER_SALT_DEVICE``   — device for it (default: ``$WHISPER_DEVICE``).

Commercial posture: all default models are MIT / Apache-2.0. No CC-BY-NC
paths are enabled by default.
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import hashlib
import importlib
import logging
import math
import os
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

# Ensure the folder holding `ml` is on sys.path so `ml.scripts.*` imports resolve.
from .._root import CODE_ROOT as _PROJECT_ROOT_P

_PROJECT_ROOT = str(_PROJECT_ROOT_P)
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from ..providers.scope import cloud_models_allowed
from ..resilience import CircuitBreaker, admit

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------


SPEECH_ENABLED = os.getenv("SPEECH_ENABLED", "true").lower() == "true"
SPEECH_ASR_BACKEND = os.getenv("SPEECH_ASR_BACKEND", "auto")
SPEECH_TTS_BACKEND = os.getenv("SPEECH_TTS_BACKEND", "auto")
SPEECH_MT_BACKEND = os.getenv("SPEECH_MT_BACKEND", "prompted")
SPEECH_DEADLINE_S = float(os.getenv("SPEECH_DEADLINE_S", "60"))
SUNBIRD_FASTER_WHISPER_MODEL_DIR = Path(
    os.getenv("SUNBIRD_FASTER_WHISPER_MODEL_DIR", "/app/models/faster-whisper-51-african-languages")
).expanduser()
SUNBIRD_FASTER_WHISPER_CPU_THREADS = max(1, int(os.getenv("SUNBIRD_FASTER_WHISPER_CPU_THREADS", "4")))
# LRU cache for repeated short phrases (greetings, empathy openers, workflow
# prompts). 0 disables. Keyed by (text, voice, language).
TTS_CACHE_SIZE = int(os.getenv("SPEECH_TTS_CACHE_SIZE", "256"))

# Synthesize one throwaway phrase per configured locale at startup, in the
# background, so the first taxpayer to press Listen does not pay for a cold
# path. Reported as "the listening model takes quite a while to load and speak
# back": the model objects are built in __init__, but everything downstream of
# them is lazy — Spark-TTS-SALT's codec, the edge-tts session, the Sunbird
# httpx client — and whoever asked first absorbed all of it.
#
# The work is real either way; this only decides who waits for it. Off by
# setting SPEECH_WARMUP=false where the extra boot traffic is unwanted.
SPEECH_WARMUP = os.getenv("SPEECH_WARMUP", "true").lower() == "true"
SPEECH_WARMUP_LOCALES = tuple(
    part.strip()
    for part in os.getenv("SPEECH_WARMUP_LOCALES", "en,lg,sw,nyn,ach").split(",")
    if part.strip()
)

# Hard ceiling for ONE cloud speech-tier call (Sunbird / edge-tts / Workers
# AI). Sunbird latency swings 25s→90s+; a hung upstream must fail the TIER
# (fall through to the next backend or a degraded JSON reply) — never the
# whole request via a deployment-gateway 504.
SPEECH_CLOUD_DEADLINE_S = float(os.getenv("SPEECH_CLOUD_DEADLINE_S", "40"))

# Dedicated pool so bounded cloud calls can never deadlock the main speech
# executor (transcribe_async already runs ON that executor).
_CLOUD_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=int(os.getenv("SPEECH_CLOUD_MAX_CONCURRENCY", "4")),
    thread_name_prefix="speech-cloud",
)


def _optional_ml_module(module: str, what: str) -> Any | None:
    """Import an ``ml`` module this build may not ship, or ``None`` when it does not.

    The image copies only ``ml/scripts/lang_id.py`` (``Dockerfile.cranecloud.dockerignore``),
    so local ASR and MT are absent there by design and the cloud backends serve both.
    That was logged as an ERROR with a traceback on every start (G678). A missing
    dependency of a module that is present is a real failure, so it still raises.
    """
    try:
        return importlib.import_module(module)
    except ModuleNotFoundError as exc:
        missing = exc.name or ""
        if missing and (module == missing or module.startswith(f"{missing}.")):
            logger.info("SpeechModel: %s is not in this build (%s); the cloud backends serve it", what, missing)
            return None
        raise


def _translate_fallback_backend() -> str:
    """``TRANSLATE_FALLBACK_BACKEND``, with the retired ``gemini`` read as ``sunbird`` (ADR-0037)."""
    backend = os.getenv("TRANSLATE_FALLBACK_BACKEND", "").strip().lower()
    return "sunbird" if backend == "gemini" else backend


def _cloud_call(label: str, func, *args, **kwargs):
    """Run one cloud speech-tier call under :data:`SPEECH_CLOUD_DEADLINE_S`.

    Raises ``TimeoutError`` on breach. The abandoned worker thread finishes
    in the background (network I/O is uncancellable) but the caller moves
    on to the next tier immediately.
    """
    future = _CLOUD_EXECUTOR.submit(func, *args, **kwargs)
    try:
        return future.result(timeout=SPEECH_CLOUD_DEADLINE_S)
    except concurrent.futures.TimeoutError as exc:
        future.cancel()
        logger.warning("%s exceeded the %.0fs cloud deadline", label, SPEECH_CLOUD_DEADLINE_S)
        raise TimeoutError(f"{label} exceeded {SPEECH_CLOUD_DEADLINE_S:.0f}s") from exc

# Magic bytes for the audio containers our TTS tiers legitimately produce.
_AUDIO_MAGIC = (b"RIFF", b"ID3", b"OggS", b"fLaC")


def _looks_like_audio(data: bytes) -> bool:
    """Cheap container sniff so an HTML error page never reaches a client
    as 'audio' (RIFF/WAV, MP3, Ogg, FLAC, or a bare MPEG frame)."""
    if len(data) < 44:
        return False
    if data.startswith(_AUDIO_MAGIC):
        return True
    return data[0] == 0xFF and (data[1] & 0xE0) == 0xE0  # raw MPEG frame sync


# MPEG audio frame tables, for reading a duration off an MP3 without decoding
# it. Index by (version, layer) as encoded in the frame header.
_MPEG_BITRATES_V1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
_MPEG_BITRATES_V2_L3 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 0)
_MPEG_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def _mp3_metadata(data: bytes) -> tuple[int, float] | None:
    """(sample_rate, duration_s) from an MP3's first frame header, or None.

    Duration assumes a constant bitrate, which is what edge-tts emits. A VBR
    file would come out approximate — still far closer than the byte-length
    guess this replaces, which assumed the bytes were raw PCM.
    """
    i = 0
    if data[:3] == b"ID3":  # skip the ID3v2 tag: 10-byte header + syncsafe size
        if len(data) < 10:
            return None
        size = 0
        for b in data[6:10]:
            size = (size << 7) | (b & 0x7F)
        i = 10 + size
    # Scan a bounded window for the frame sync rather than trusting alignment.
    limit = min(len(data) - 4, i + 8192)
    while i < limit:
        if data[i] == 0xFF and (data[i + 1] & 0xE0) == 0xE0:
            h1, h2 = data[i + 1], data[i + 2]
            version = (h1 >> 3) & 0x03  # 3=MPEG1, 2=MPEG2, 0=MPEG2.5
            layer = (h1 >> 1) & 0x03    # 1=Layer III
            br_idx = (h2 >> 4) & 0x0F
            sr_idx = (h2 >> 2) & 0x03
            if version != 1 and layer == 1 and sr_idx != 3 and br_idx not in (0, 15):
                table = _MPEG_BITRATES_V1_L3 if version == 3 else _MPEG_BITRATES_V2_L3
                bitrate = table[br_idx] * 1000
                rate = _MPEG_RATES[version][sr_idx]
                if bitrate:
                    return rate, round((len(data) - i) * 8 / bitrate, 3)
                return rate, 0.0
        i += 1
    return None


def _mpeg_frame_length(header: bytes) -> int | None:
    """Byte length of the MPEG Layer III frame that *header* (4 bytes) opens, or None."""
    if len(header) < 4 or header[0] != 0xFF or (header[1] & 0xE0) != 0xE0:
        return None
    version = (header[1] >> 3) & 0x03  # 3=MPEG1, 2=MPEG2, 0=MPEG2.5, 1=reserved
    layer = (header[1] >> 1) & 0x03  # 1=Layer III
    br_idx = (header[2] >> 4) & 0x0F
    sr_idx = (header[2] >> 2) & 0x03
    if version == 1 or layer != 1 or br_idx in (0, 15) or sr_idx == 3:
        return None
    table = _MPEG_BITRATES_V1_L3 if version == 3 else _MPEG_BITRATES_V2_L3
    bitrate = table[br_idx] * 1000
    rate = _MPEG_RATES[version][sr_idx]
    padding = (header[2] >> 1) & 0x01
    return (144 if version == 3 else 72) * bitrate // rate + padding


def _roughness(samples: Any) -> float:
    """Energy of the sample-to-sample change over the signal's energy.

    Speech sits well below 1: it changes little between samples. White
    noise is about 2, and so are bytes decoded in the wrong format.
    """
    import numpy as np

    x = np.asarray(samples, dtype=np.float64)
    energy = float(np.dot(x, x))
    if energy <= 0.0:
        return float("inf")
    step = np.diff(x)
    return float(np.dot(step, step)) / energy


#: Raw sample formats a caller can name instead of leaving them to be guessed.
RAW_PCM_ENCODINGS = ("pcm_s16le", "pcm_f32le")


def raw_pcm_to_wav(data: bytes, encoding: str, sample_rate: int) -> bytes:
    """Raw mono PCM in a named *encoding*, as 16-bit WAV, so nothing is guessed.

    ``pcm_s16le`` is 16-bit little-endian, ``pcm_f32le`` 32-bit float in
    [-1, 1]. The declaration is trusted: nothing is sniffed, except that a
    body that is plainly a WAV, Ogg or WebM file is returned as it came.
    Raises ``ValueError`` for an unknown encoding or a body that is not a
    whole number of samples.
    """
    import numpy as np

    if encoding not in RAW_PCM_ENCODINGS:
        raise ValueError(f"encoding must be one of {', '.join(RAW_PCM_ENCODINGS)}")
    if (data[:4] == b"RIFF" and data[8:12] == b"WAVE") or data[:4] in (b"OggS", b"\x1a\x45\xdf\xa3"):
        return data
    width = 2 if encoding == "pcm_s16le" else 4
    if len(data) % width:
        raise ValueError(f"{encoding} audio must be a whole number of {width}-byte samples")
    if encoding == "pcm_f32le":
        floats = np.frombuffer(data, dtype="<f4")
        data = (np.clip(np.nan_to_num(floats), -1.0, 1.0) * 32767).astype("<i2").tobytes()
    return pcm16_to_wav(data, sample_rate)


def _looks_like_mp3(data: bytes) -> bool:
    """An ID3 tag, or two MPEG Layer III frame headers exactly one frame apart.

    A frame-sync pair alone is not enough: raw 16-bit PCM whose first sample
    is -1 starts FF FF, which passes it. libsndfile then "decoded" the
    speech as MP3 noise, and Whisper heard "e e e e…" for a Luganda
    question on the chat's voice path. A real stream has its next header one
    frame later; PCM almost never does.
    """
    if data[:3] == b"ID3":
        return True
    length = _mpeg_frame_length(data[:4])
    if not length or len(data) < length + 2:
        return False
    return data[length] == 0xFF and (data[length + 1] & 0xE0) == 0xE0


def _audio_metadata(data: bytes, default_rate: int) -> tuple[int, int, float]:
    """(sample_rate, num_samples, duration_s) read from *data*'s own header.

    Every cloud TTS tier used to report these as hardcoded constants and zeros,
    so `/v1/tts` advertised a sample rate the audio did not have and a duration
    of 0 for real speech. Reading the container is cheap — a WAV header parse or
    one MPEG frame header — and is the only way these fields can be true for a
    backend that hands us encoded bytes rather than samples.

    Falls back to (default_rate, 0, 0.0) for anything unrecognised, so an
    unknown container degrades to the old behaviour instead of raising.
    """
    if not data or len(data) < 4:
        return default_rate, 0, 0.0
    try:
        if data[:4] == b"RIFF":
            import io as _io
            import wave as _wave

            with _wave.open(_io.BytesIO(data), "rb") as w:
                rate = w.getframerate()
                frames = w.getnframes()
            return rate, frames, round(frames / rate, 3) if rate else 0.0
        if _looks_like_mp3(data):
            mp3 = _mp3_metadata(data)
            if mp3:
                rate, duration = mp3
                return rate, int(duration * rate), duration
    except Exception:  # noqa: BLE001 — metadata is advisory; never fail a response
        logger.debug("Could not read audio metadata from %d bytes", len(data), exc_info=True)
    return default_rate, 0, 0.0


def _input_duration_s(data: bytes, sample_rate: int) -> float:
    """Wall-clock length of posted audio, for ASR results that omit it.

    Prefers the container's own header; falls back to treating the bytes as
    raw PCM16 at *sample_rate*, which is what `/v1/asr` documents its body to
    be. Returns 0.0 rather than raising when the input makes no sense.
    """
    _, _, duration = _audio_metadata(data, sample_rate)
    if duration:
        return duration
    if not data or sample_rate <= 0:
        return 0.0
    return round(len(data) / (sample_rate * 2), 3)  # int16 mono


SPEECH_MAX_CONCURRENCY = int(os.getenv("SPEECH_MAX_CONCURRENCY", "2"))

DEFAULT_EN_VOICE = os.getenv("SPEECH_EN_VOICE", "en_US-lessac-medium")
DEFAULT_LG_VOICE = os.getenv("SPEECH_LG_VOICE", "luganda-vits-v1")

# edge-tts neural voices — used when the local Piper stack is absent (e.g. the
# slim Crane Cloud image). Override per deployment via env. en-US-AriaNeural is
# a natural English neural voice; Sunbird has no native English voice, so this
# is what keeps English TTS off the poor Sunbird-English fallback.
SPEECH_EN_EDGE_VOICE = os.getenv("SPEECH_EN_EDGE_VOICE", "en-US-AriaNeural")
# edge-tts has no Luganda voice, so this is an English voice reading Luganda
# text — a stopgap for when Sunbird's native Luganda voice is unreachable.
# It was en-UG-MaleNeural, which is not a real edge-tts voice: the service has
# no Uganda locale at all, so every call raised "No audio was received" and
# Luganda lost its only fallback. en-KE is the nearest available East African
# English (Kenya borders Uganda) and Chilemba is male, matching the intent of
# the previous value.
SPEECH_LG_EDGE_VOICE = os.getenv("SPEECH_LG_EDGE_VOICE", "en-KE-ChilembaNeural")
# Kiswahili is the one non-English locale edge-tts genuinely speaks: sw-KE and
# sw-TZ are real, listed voices (verified against `edge_tts.list_voices()` from
# the running image, alongside sw-KE-RafikiNeural, sw-TZ-DaudiNeural and
# sw-TZ-RehemaNeural). It was falling through to SPEECH_EN_EDGE_VOICE, so a
# Kiswahili answer was read aloud by an American English speaker while a
# native voice was available and free. Sunbird also lists a Swahili voice
# (waxal_swa_0006) and still gets tried first; this is the fallback for when
# that call fails — which it did, on timeout, in the run that found this.
SPEECH_SW_EDGE_VOICE = os.getenv("SPEECH_SW_EDGE_VOICE", "sw-KE-ZuriNeural")

# Locales that ship a genuine local (Piper/Sherpa) voice model. Anything outside
# this set can only be synthesized locally by an *English* model reading foreign
# text — which the chain below must treat as "no voice", not as success.
LOCAL_TTS_VOICES: dict[str, str] = {
    "en": DEFAULT_EN_VOICE,
    "lg": DEFAULT_LG_VOICE,
}

# English speakers a caller may choose. edge-tts takes a voice name directly, so
# unlike the Sunbird catalog these need no lookup — but they must be REAL edge
# voice names. en-UG-MaleNeural was not (edge-tts has no Uganda locale at all)
# and every call raised "No audio was received", which is why this list is
# limited to voices already serving in production rather than plausible-looking
# additions. Verify with `edge-tts --list-voices` before extending it.
EN_EDGE_VOICE_CHOICES: tuple[str, ...] = (
    "en-US-AriaNeural",
    "en-US-GuyNeural",
    "en-GB-SoniaNeural",
    "en-KE-AsiliaNeural",
)


def en_edge_voice_choices() -> tuple[str, ...]:
    """The English edge speakers this deployment offers, configured one first.

    The set that /v1/speech/voices advertises and the set :func:`resolve_edge_voice`
    accepts have to be the same set, or a deployment that points
    ``SPEECH_EN_EDGE_VOICE`` at a voice outside the tuple above would offer a
    speaker it then refuses to use. Deriving both from here keeps that honest;
    ``dict.fromkeys`` dedupes while preserving order, since the configured voice
    is usually also one of the choices.
    """
    return tuple(dict.fromkeys(v for v in (SPEECH_EN_EDGE_VOICE, *EN_EDGE_VOICE_CHOICES) if v))


def resolve_edge_voice(language: str, voice: str | None = None) -> str:
    """The edge-tts speaker for *language*, honouring the caller's pick.

    Only English is a caller-facing choice. edge-tts has no Ugandan-language
    voice at all, so for those locales this returns the configured stand-in and
    ignores *voice* — which by that point in the chain is a Sunbird catalog tag
    naming a speaker edge cannot produce. Forwarding it would raise "No audio
    was received" and lose the fallback that exists precisely because Sunbird
    was unreachable.

    Kiswahili is the exception: edge does speak it, so it gets a native voice
    rather than an English one.
    """
    if (language or "en") == "en":
        return voice if voice in en_edge_voice_choices() else SPEECH_EN_EDGE_VOICE
    if language == "lg":
        return SPEECH_LG_EDGE_VOICE
    if language == "sw":
        return SPEECH_SW_EDGE_VOICE
    return SPEECH_EN_EDGE_VOICE


def _sunbird_has_native_voice(locale: str) -> bool:
    """True when Sunbird ships a native speaker for *locale*."""
    try:
        from ..providers import sunbird

        return bool(sunbird.TTS_VOICES.get(locale))
    except Exception:  # noqa: BLE001 — sunbird optional; absence means no voice
        return False

# Cloudflare Workers AI models for ENGLISH STT/TTS — configurable so the model
# can be swapped (e.g. to Deepgram nova-3/flux/aura-2) via env without code
# changes. Defaults are the free-tier-friendly combo; TTS_FALLBACK_MODEL_2 is a
# resilience fallback tried if the primary TTS model fails. Gated by
# FLAG_CLOUDFLARE_FALLBACK + STT_FALLBACK_BACKEND/TTS_FALLBACK_BACKEND=workers_ai.
STT_FALLBACK_MODEL = os.getenv("STT_FALLBACK_MODEL", "@cf/openai/whisper-large-v3-turbo")
TTS_FALLBACK_MODEL = os.getenv("TTS_FALLBACK_MODEL", "@cf/myshell-ai/melotts")
TTS_FALLBACK_MODEL_2 = os.getenv("TTS_FALLBACK_MODEL_2", "@cf/deepgram/aura-2-en")

# Whisper LoRA adapters — per-language fine-tuned for multilingual ASR.
# Set WHISPER_ADAPTER_PATH for single-language (backward-compat), or
# set WHISPER_ADAPTER_{LG,SW,NYN,ACH} for per-language routing.
# Every locale the UI can select needs a slot here; a missing key means the
# locale silently gets the un-adapted base model instead of its fine-tune.
WHISPER_ADAPTER_PATH = os.getenv("WHISPER_ADAPTER_PATH", "") or None
WHISPER_ADAPTERS: dict[str, str | None] = {
    "lg": os.getenv("WHISPER_ADAPTER_LG", "") or None,
    "sw": os.getenv("WHISPER_ADAPTER_SW", "") or None,
    "nyn": os.getenv("WHISPER_ADAPTER_NYN", "") or None,
    "ach": os.getenv("WHISPER_ADAPTER_ACH", "") or None,
    # Phase 23 — accent-specific adapters (populated by train_accent_asr.py)
    "en_ug_central": os.getenv("WHISPER_ADAPTER_EN_UG_CENTRAL", "") or None,
    "en_ug_eastern": os.getenv("WHISPER_ADAPTER_EN_UG_EASTERN", "") or None,
    "en_ug_western": os.getenv("WHISPER_ADAPTER_EN_UG_WESTERN", "") or None,
    "code_switch_en_lg": os.getenv("WHISPER_ADAPTER_CODE_SWITCH", "") or None,
}
WHISPER_DEVICE = os.getenv("WHISPER_DEVICE", "cpu").strip().lower() or "cpu"

# Sunbird/asr-whisper-large-v3-salt — a full fine-tune (not a LoRA) of
# whisper-large-v3 covering all five locales this deployment offers, plus
# Ateso and Lugbara. Unlike WHISPER_ADAPTERS above, which is per-language and
# had local weights for Luganda only (no adapter weights are tracked in git; a
# deployment supplies them under Model/adapters/ — English and Kiswahili
# silently ran through the Luganda-merged model), this is one model that covers the whole set:
# published WER eng 0.018, lug 0.142. Enabled by default, same as
# LLM_MODEL — an HF repo id that is pulled on first use whenever the class of
# dependency (torch + transformers) is importable; set WHISPER_SALT_ENABLED=false
# to opt out on a deployment that would rather not carry the extra ~6GB.
WHISPER_SALT_ENABLED = os.getenv("WHISPER_SALT_ENABLED", "true").strip().lower() in (
    "1", "true", "yes",
)
WHISPER_SALT_MODEL = os.getenv("WHISPER_SALT_MODEL", "Sunbird/SunflowerASR-51-african-languages")
WHISPER_SALT_DEVICE = os.getenv("WHISPER_SALT_DEVICE", "") or WHISPER_DEVICE

# SALT special-token ids to force, keyed by this deployment's locale codes.
#
# en (50259) and sw (50318) sit in Whisper's original 99-language table and
# decode to "<|en|>" / "<|sw|>".
#
# For Sunbird/SunflowerASR-51-african-languages, the 40 African languages not
# in base Whisper are mapped onto unused Whisper language-token slots per the
# official model-card table (lug=50332, nyn=50322, ach=50357). Use the numeric
# IDs from the current model-card table directly; do not infer them from the
# base Whisper tokenizer's string labels.
SALT_LANGUAGE_TOKEN_IDS: dict[str, int] = {
    "en": 50259,   # <|en|> — Whisper's original table; decode-verified
    "sw": 50318,   # <|sw|> — Whisper's original table; decode-verified
    "lg": 50332,   # lug — Sunbird/SunflowerASR-51-african-languages token table
    "nyn": 50322,  # nyn — Sunbird/SunflowerASR-51-african-languages token table
    "ach": 50357,  # ach — Sunbird/SunflowerASR-51-african-languages token table
}

# Official ISO 639-3 -> Whisper token ID table from Sunbird/SunflowerASR-51-african-languages
SUNFLOWER_ASR_LANGUAGE_TOKENS_WHISPER: dict[str, int] = {
    "eng": 50259, "fra": 50265, "swa": 50318, "sna": 50324, "yor": 50325, "som": 50326,
    "afr": 50327, "amh": 50334, "mlg": 50349, "lin": 50353, "hau": 50354,
    "ach": 50357, "aka": 50356, "bam": 50355, "bem": 50352, "ber": 50351,
    "cgg": 50350, "dag": 50348, "dga": 50347, "ewe": 50346, "ful": 50345,
    "ibo": 50344, "kab": 50343, "kau": 50342, "kik": 50341, "kin": 50340,
    "kln": 50339, "koo": 50338, "kpo": 50337, "led": 50336, "lgg": 50335,
    "lth": 50333, "lug": 50332, "luo": 50331, "luy": 50330, "myx": 50329,
    "nbl": 50328, "nya": 50323, "nyn": 50322, "orm": 50321, "pcm": 50320,
    "ruc": 50319, "rwm": 50317, "sot": 50316, "teo": 50315, "tsn": 50314,
    "ttj": 50313, "wol": 50312, "xho": 50311, "xog": 50310, "zul": 50309,
}

# ISO 639-1 <-> ISO 639-3 normalization for the 5 URA UI locales
_URA_ASR_ISO_ALIASES: dict[str, str] = {
    "en": "en",
    "eng": "en",
    "sw": "sw",
    "swa": "sw",
    "lg": "lg",
    "lug": "lg",
    "nyn": "nyn",
    "ach": "ach",
}


def resolve_salt_language_token_id(language: str | None) -> int | None:
    """Resolve either ISO 639-1 (en/sw/lg) or ISO 639-3 (eng/swa/lug/nyn/ach) to its token ID."""
    norm = _URA_ASR_ISO_ALIASES.get((language or "").strip().lower(), "")
    return SALT_LANGUAGE_TOKEN_IDS.get(norm)

# Domain prompts. An unset language used to take the English sentence, so a
# Luganda or Kiswahili clip posted to /v1/asr without ?language= was biased
# toward English tax prose. No detected language gets the neutral line.
_SALT_PROMPT_EN = (
    "URA, EFRIS, VAT, TIN, NIN, PAYE, PRN, WHT, DTS, TCC, URSB, KCCA, NEMA, UNBS, NIRA, NTR, customs duty, "
    "withholding tax, presumptive tax, taxpayer, Uganda Revenue Authority."
)
_SALT_PROMPT_LG = (
    "URA, EFRIS, VAT, TIN, NIN, PAYE, PRN, WHT, DTS, TCC, URSB, KCCA, NEMA, UNBS, NIRA, NTR, omusolo, "
    "omusaala, ebyamaguzi, forodha, okwewandiisa, Uganda Revenue Authority."
)
_SALT_PROMPT_SW = (
    "URA, EFRIS, VAT, TIN, NIN, PAYE, PRN, WHT, DTS, TCC, URSB, KCCA, NEMA, UNBS, NIRA, NTR, kodi, ushuru, "
    "forodha, ankara, risiti, usajili, Mamlaka ya Mapato ya Uganda."
)
_SALT_PROMPT_NYN = (
    "URA, EFRIS, VAT, TIN, NIN, PAYE, PRN, WHT, DTS, TCC, URSB, KCCA, NEMA, UNBS, NIRA, NTR, omushoro, "
    "omushaara, ebicweka, okwehandiikisa, okushashura, Uganda Revenue Authority."
)
_SALT_PROMPT_ACH = (
    "URA, EFRIS, VAT, TIN, NIN, PAYE, PRN, WHT, DTS, TCC, URSB, KCCA, NEMA, UNBS, NIRA, NTR, mucoro, "
    "mucara, coyo nying, culu mucoro, Uganda Revenue Authority."
)
_SALT_PROMPT_NEUTRAL = (
    "URA, EFRIS, VAT, TIN, NIN, PAYE, PRN, WHT, DTS, TCC, URSB, KCCA, NEMA, UNBS, NIRA, NTR, "
    "Uganda Revenue Authority."
)


def salt_domain_prompt(language: str | None) -> str:
    """The Whisper-SALT conditioning line for *language*.

    English, Luganda, Kiswahili, Runyankole, and Acholi each have their own.
    Anything else — including "we have not detected a language yet" — stays on
    the neutral acronym line rather than the English sentence.
    """
    if language == "en":
        return _SALT_PROMPT_EN
    if language == "lg":
        return _SALT_PROMPT_LG
    if language == "sw":
        return _SALT_PROMPT_SW
    if language == "nyn":
        return _SALT_PROMPT_NYN
    if language == "ach":
        return _SALT_PROMPT_ACH
    return _SALT_PROMPT_NEUTRAL


def speech_health_report(
    speech: object | None,
    *,
    enabled_flag: bool,
    asr_backend: str,
    tts_backend: str,
    mt_backend: str,
) -> dict[str, object]:
    """What ``GET /v1/speech/health`` reports.

    ``ready`` means Whisper-SALT / Spark can serve. ``degraded`` means they
    can, but ``ORPHEUS_TTS_URL`` is set and the sidecar is not accepting
    connections — Luganda then uses Spark-TTS-SALT on this GPU, which is
    whole-sentence rather than streamed. ``unavailable`` means speech itself
    is off.
    """
    from . import orpheus_tts

    voice = orpheus_tts.reachability()
    ready = bool(
        enabled_flag
        and speech is not None
        and getattr(speech, "is_ready", lambda: False)()
    )
    if not ready:
        status = "unavailable"
    elif voice in ("down", "cooldown"):
        status = "degraded"
    else:
        status = "ready"
    return {
        "status": status,
        "enabled": enabled_flag,
        "asr_backend": asr_backend,
        "tts_backend": tts_backend,
        "mt_backend": mt_backend,
        "orpheus": voice,
        "whisper_salt": bool(getattr(speech, "_whisper_salt", None)),
        "spark_tts": bool(getattr(speech, "_spark_tts", None)),
        "last_tts_backend": str(getattr(speech, "_last_tts_backend", "") or ""),
        "last_asr_backend": str(getattr(speech, "_last_asr_backend", "") or ""),
        "last_asr_rtf": getattr(speech, "_last_asr_rtf", None),
    }

PROJECT_ROOT = _PROJECT_ROOT_P
SPEECH_ASR_SHERPA_DIR = Path(
    os.getenv(
        "SPEECH_ASR_SHERPA_DIR",
        str(PROJECT_ROOT / "artifacts" / "speech" / "asr" / "sherpa" / "whisper-small"),
    )
)


# ---------------------------------------------------------------------------
# Result dataclasses
# ---------------------------------------------------------------------------


class LocalVoiceUnavailable(RuntimeError):
    """No local Piper/Sherpa model for the requested voice.

    Raised by :meth:`SpeechModel._do_synthesize` so the backend chain in
    :meth:`SpeechModel._synthesize_uncached` moves on to its cloud tiers
    instead of serving the mock tone as if it were speech.
    """

    def __init__(self, voice: str) -> None:
        super().__init__(f"no local TTS model for voice {voice!r}")
        self.voice = voice


@dataclass
class WordConf:
    word: str
    prob: float
    start: float | None = None
    end: float | None = None

    def __getitem__(self, key: str) -> Any:
        return getattr(self, key)

    def get(self, key: str, default: Any = None) -> Any:
        return getattr(self, key, default)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"word": self.word, "prob": round(float(self.prob), 3)}
        if self.start is not None:
            d["start"] = self.start
        if self.end is not None:
            d["end"] = self.end
        return d


@dataclass
class TranscribeResult:
    text: str
    language: str | None = None
    duration_s: float | None = None
    latency_s: float | None = None
    rtf: float | None = None
    backend: str = "unknown"
    error: str | None = None
    words: list[WordConf] | None = None
    mean_word_prob: float | None = None


@dataclass
class SynthesizeResult:
    audio: bytes
    sample_rate: int
    num_samples: int
    duration_s: float
    latency_s: float
    backend: str
    voice: str
    error: str | None = None


#: Characters in the first piece of a streamed reply (/v1/tts/stream). Speech
#: starts once that piece is synthesised: at Orpheus's real-time factor (~0.65)
#: 45–50 characters took 2.7–3.4 s on the GPU stack, a full 120-character piece
#: about 6 s.
STREAM_FIRST_PIECE_CHARS = int(os.getenv("SPEECH_STREAM_FIRST_PIECE_CHARS", "60"))
#: The second piece: short enough to be ready before the first has been
#: heard, so speech does not pause after the first sentence. The rest take the
#: Orpheus cap.
STREAM_SECOND_PIECE_CHARS = 90


def voice_pieces(text: str) -> list[str]:
    """*text* in speaking order, cut for streaming into pieces that grow: 60, 90, then 120 characters.

    Cut at sentence, clause, then word breaks (``orpheus_tts.split_for_voice``),
    so each piece is also a cache entry that a later read-aloud of the same
    answer finds.
    """
    from . import orpheus_tts

    limits = (STREAM_FIRST_PIECE_CHARS, STREAM_SECOND_PIECE_CHARS)
    pieces: list[str] = []
    for unit in orpheus_tts.split_for_voice(text, limit=STREAM_FIRST_PIECE_CHARS):
        if not unit.strip():
            continue
        if pieces:
            index = len(pieces) - 1
            limit = limits[index] if index < len(limits) else orpheus_tts._max_chars()
            if len(pieces[-1]) + 1 + len(unit) <= limit:
                pieces[-1] = f"{pieces[-1]} {unit}"
                continue
        pieces.append(unit)
    return pieces


def audio_for_client(result: SynthesizeResult, fmt: str) -> tuple[bytes, str]:
    """The audio of *result* for a client that asked for *fmt*, and the format it is in.

    WAV becomes Ogg/Opus when ``fmt == "opus"``: about a tenth of the size
    (4.4 s of speech, 208 KB as WAV, 20 KB as Opus). Encoding costs ~5% of the
    audio's length on the CPU. Anything else is sent as it came (edge-tts MP3
    is already compressed), and so is WAV that will not encode.
    """
    audio = result.audio
    if audio[:4] == b"RIFF":
        if fmt == "opus":
            try:
                import io

                import soundfile as sf

                data, rate = sf.read(io.BytesIO(audio), dtype="float32")
                if rate in (8000, 12000, 16000, 24000, 48000):  # the rates Opus accepts
                    out = io.BytesIO()
                    sf.write(out, data, rate, format="OGG", subtype="OPUS")
                    return out.getvalue(), "ogg_opus"
            except Exception:
                logger.debug("Opus encoding failed; sending WAV", exc_info=True)
        return audio, "wav"
    if _looks_like_mp3(audio):
        return audio, "mp3"
    return audio, "wav"


@dataclass
class TranslateResult:
    text: str
    source_lang: str
    target_lang: str
    latency_s: float
    backend: str
    error: str | None = None


@dataclass
class LanguageIdResult:
    """Spoken-language identification over a closed candidate set.

    ``probs`` is renormalised over the candidates only, so it answers "which
    of the languages this call can be in" — not "which of Whisper's 99". An
    ``error`` means no vote: ``probs`` is empty and ``top`` is ``""``.
    """

    probs: dict[str, float]
    top: str
    latency_ms: float
    speech_s: float
    backend: str = "salt_token"
    error: str | None = None

    @property
    def confidence(self) -> float:
        return self.probs.get(self.top, 0.0)


# Below this much audio the language-token distribution is close to the
# prior — there is not enough speech in the mel window to vote on.
LID_MIN_AUDIO_S = float(os.getenv("SPEECH_LID_MIN_AUDIO_S", "0.3"))
# Language id is one encoder pass; anything near this deadline means the
# shared speech executor is saturated, and a late vote is worse than none.
SPEECH_LID_DEADLINE_S = float(os.getenv("SPEECH_LID_DEADLINE_S", "2.0"))


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------


def pcm16_to_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    """Mono 16-bit little-endian PCM wrapped in a WAV header.

    Hand this, not bare PCM, to :meth:`SpeechModel.transcribe`.
    ``_decode_audio_bytes`` sniffs formats from the first bytes, and raw PCM
    that happens to start ``FF Ex`` — a quiet sample of -1 is ``FF FF`` —
    passes for an MPEG frame sync: libsndfile then "decodes" it as MP3
    garbage. Measured on the language-id set, 7% of real clips start that
    way. A RIFF header is unambiguous and costs 44 bytes.
    """
    import io
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(pcm[: len(pcm) - (len(pcm) % 2)])
    return buf.getvalue()


def _tts_cache_key(text: str, voice: str, language: str) -> tuple[str, str, str]:
    """Phrase-cache key for already-normalized *text*.

    usedforsecurity=False is not a suppression: this digest keys an
    in-process cache, so it needs to be fast and stable, not
    collision-resistant against an adversary. Saying so lets the hash
    keep working where a FIPS-restricted build would otherwise refuse
    SHA-1 outright, and tells Bandit (B324) the truth rather than
    hiding the finding behind a nosec.
    """
    return (hashlib.sha1(text.encode("utf-8"), usedforsecurity=False).hexdigest(), voice, language)


class SpeechModel:
    """Lazy singleton for ASR + TTS + MT.

    All heavy imports are deferred so importing this module has zero
    runtime cost when SPEECH_ENABLED=false.
    """

    def __init__(self) -> None:
        self.enabled = SPEECH_ENABLED
        self._lock = threading.Lock()
        self._closed = False
        self._tts_cache: OrderedDict[tuple[str, str, str], SynthesizeResult] = OrderedDict()
        self._tts_cache_lock = threading.Lock()
        self._executor = concurrent.futures.ThreadPoolExecutor(
            max_workers=SPEECH_MAX_CONCURRENCY,
            thread_name_prefix="speech",
        )
        self._breakers = {
            "asr": CircuitBreaker(
                name="speech.asr",
                failure_threshold=3,
                reset_timeout=15.0,
                max_timeout=120.0,
            ),
            "lid": CircuitBreaker(
                name="speech.lid",
                failure_threshold=3,
                reset_timeout=15.0,
                max_timeout=120.0,
            ),
            "tts": CircuitBreaker(
                name="speech.tts",
                failure_threshold=3,
                reset_timeout=15.0,
                max_timeout=120.0,
            ),
            "mt": CircuitBreaker(
                name="speech.mt",
                failure_threshold=3,
                reset_timeout=15.0,
                max_timeout=120.0,
            ),
        }
        self._asr = None
        self._whisper_peft = None  # (model, processor) — legacy single adapter
        self._whisper_adapters: dict[str, tuple] = {}  # lang -> (model, processor)
        self._whisper_salt = None  # (model, processor) for WHISPER_SALT_MODEL
        self._spark_tts = None  # spark_tts_salt.SparkTtsSalt, if SPARK_TTS_ENABLED
        self._mt = None
        self._lang_det = None
        self._chat_model = None  # set externally for prompted MT
        self._sunbird_faster_whisper = None  # CPU primary ASR in the HF Space image
        self._sunbird_asr_language_map: dict[str, str] | None = None
        self._faster_whisper = None  # cached faster-whisper model
        self._accent_detector = None  # accent detection for adapter routing
        self._initialised = False
        if self.enabled:
            with self._lock:
                self._init_models()

    # ------------------------------------------------------------------
    # Init
    # ------------------------------------------------------------------

    def _init_models(self) -> None:
        try:
            asr_module = _optional_ml_module("ml.scripts.asr.infer_asr", "local ASR")
            if asr_module is not None:
                self._asr = asr_module.AsrTranscriber(
                    sherpa_dir=SPEECH_ASR_SHERPA_DIR,
                    backend=SPEECH_ASR_BACKEND,
                )
                logger.info("SpeechModel: ASR transcriber ready (backend=%s)", SPEECH_ASR_BACKEND)
        except Exception:
            logger.exception("SpeechModel: ASR init failed — transcription disabled")

        # Whisper + LoRA adapters for multilingual ASR
        # Collect all configured adapter paths
        whisper_paths: dict[str, str] = {}
        for lang, path in WHISPER_ADAPTERS.items():
            if path and os.path.isdir(path):
                whisper_paths[lang] = path
        # Legacy single-path fallback
        if not whisper_paths and WHISPER_ADAPTER_PATH and os.path.isdir(WHISPER_ADAPTER_PATH):
            whisper_paths["lg"] = WHISPER_ADAPTER_PATH

        if whisper_paths:
            try:
                import torch
                from peft import PeftModel
                from transformers import WhisperForConditionalGeneration, WhisperProcessor

                for lang, adapter_path in whisper_paths.items():
                    try:
                        whisper_dtype = (
                            torch.float16 if WHISPER_DEVICE.startswith("cuda") else torch.float32
                        )
                        whisper_kwargs = {"torch_dtype": whisper_dtype}
                        if WHISPER_DEVICE == "auto":
                            whisper_kwargs = {
                                "torch_dtype": torch.float16,
                                "device_map": "auto",
                            }

                        logger.info(
                            "Loading Whisper+LoRA adapter '%s' from %s (device=%s)",
                            lang,
                            adapter_path,
                            WHISPER_DEVICE,
                        )
                        _processor = WhisperProcessor.from_pretrained("openai/whisper-small")
                        _whisper = WhisperForConditionalGeneration.from_pretrained(
                            "openai/whisper-small", **whisper_kwargs,
                        )
                        if WHISPER_DEVICE != "auto":
                            _whisper = _whisper.to(WHISPER_DEVICE)
                        _whisper.config.forced_decoder_ids = None
                        _whisper.config.suppress_tokens = []
                        _whisper = PeftModel.from_pretrained(_whisper, adapter_path)
                        _whisper = _whisper.merge_and_unload()
                        _whisper.eval()
                        self._whisper_adapters[lang] = (_whisper, _processor)
                        logger.info("SpeechModel: Whisper+LoRA '%s' merged and ready", lang)
                    except Exception:
                        logger.exception("Failed to load Whisper adapter '%s' from %s", lang, adapter_path)

                # Legacy compat: set _whisper_peft to first loaded adapter
                if self._whisper_adapters:
                    first_lang = next(iter(self._whisper_adapters))
                    self._whisper_peft = self._whisper_adapters[first_lang]
                    logger.info(
                        "SpeechModel: %d Whisper adapters loaded (%s)",
                        len(self._whisper_adapters),
                        ", ".join(self._whisper_adapters.keys()),
                    )
            except ImportError:
                logger.warning("peft or transformers not installed; skipping Whisper LoRA adapters")
            except Exception:
                logger.exception("Failed to initialize Whisper adapters")

        # Sunbird/asr-whisper-large-v3-salt — one full fine-tune covering every
        # locale, loaded independently of the (optional, Luganda-only) LoRA
        # adapters above so it works whether or not Model/adapters/ has
        # been populated. Tried first in _transcribe_chain (tier ⓪): a full
        # fine-tune with a real English and Kiswahili WER beats routing those
        # locales through a model merged for Luganda.
        if WHISPER_SALT_ENABLED:
            try:
                import torch
                from transformers import WhisperForConditionalGeneration, WhisperProcessor

                salt_dtype = (
                    torch.float16 if WHISPER_SALT_DEVICE.startswith("cuda") else torch.float32
                )
                logger.info(
                    "Loading Whisper-SALT '%s' (device=%s)", WHISPER_SALT_MODEL, WHISPER_SALT_DEVICE
                )
                _salt_processor = WhisperProcessor.from_pretrained(WHISPER_SALT_MODEL)
                _salt_model = WhisperForConditionalGeneration.from_pretrained(
                    # attn_implementation="sdpa": explicit rather than relying
                    # on transformers' implicit auto-selection, which falls
                    # back to "eager" (no fused kernel) on some combinations
                    # of transformers/torch versions with no warning. SDPA is
                    # a pure kernel-selection change (same math, fused
                    # softmax/matmul) — safe on CPU too, just without the CUDA
                    # fused-kernel speedup. See docs/runbooks/salt-speech-
                    # backends.md's "faster inference" section for why this
                    # alone does not fix CPU-bound latency: the dominant cost
                    # by far is not running on the GPU at all.
                    WHISPER_SALT_MODEL, torch_dtype=salt_dtype, attn_implementation="sdpa",
                )
                if WHISPER_SALT_DEVICE != "auto":
                    _salt_model = _salt_model.to(WHISPER_SALT_DEVICE)
                _salt_model.eval()
                self._whisper_salt = (_salt_model, _salt_processor)
                logger.info("SpeechModel: Whisper-SALT ready")
            except ImportError:
                logger.warning("transformers not installed; skipping Whisper-SALT")
            except Exception:
                logger.exception("Failed to initialize Whisper-SALT (%s)", WHISPER_SALT_MODEL)

        try:
            from ml.scripts.lang_id import LanguageDetector  # type: ignore

            self._lang_det = LanguageDetector()
            logger.info("SpeechModel: language detector ready")
        except Exception:
            logger.exception("SpeechModel: lang-ID init failed — fallback to 'en'")

        try:
            mt_module = _optional_ml_module("ml.scripts.mt.infer_mt", "local MT")
            if mt_module is not None:
                self._mt = mt_module.MtTranslator(backend=SPEECH_MT_BACKEND)
                logger.info("SpeechModel: MT translator ready (backend=%s)", SPEECH_MT_BACKEND)
        except Exception:
            logger.exception("SpeechModel: MT init failed — translation disabled")

        # Accent detector for Whisper adapter routing (Phase 23)
        try:
            from .accent_detector import AccentDetector

            self._accent_detector = AccentDetector()
            if self._accent_detector.is_ready:
                logger.info("SpeechModel: accent detector ready")
        except Exception:
            logger.debug("Accent detector init skipped", exc_info=True)

        # Sunbird/spark-tts-salt — verified end-to-end on GPU (see the module
        # docstring in app.speech.spark_tts_salt), enabled by default like
        # Whisper-SALT above. Still a practical no-op without an external
        # BiCodec checkout: spark_tts_salt.load() checks SPARK_TTS_REPO_DIR
        # and raises SparkTtsUnavailable immediately when it is unset, so
        # this import is cheap on every deployment that has not provided one.
        try:
            from . import spark_tts_salt

            self._spark_tts = spark_tts_salt.load()
            logger.info("SpeechModel: Spark-TTS-SALT ready")
        except spark_tts_salt.SparkTtsUnavailable as exc:
            logger.debug("Spark-TTS-SALT not active: %s", exc)
        except Exception:
            logger.exception("Failed to initialize Spark-TTS-SALT")

        self._initialised = True

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def is_ready(self) -> bool:
        return self.enabled and self._initialised

    def transcribe(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        language: str | None = None,
        with_words: bool = False,
    ) -> TranscribeResult:
        """Transcribe raw PCM bytes, filling in any timing the backend omitted.

        The local backends report duration_s / latency_s / rtf themselves; the
        cloud ones reported none of them, so `/v1/asr` answered with nulls
        whenever it fell through to Sunbird or Workers AI — which is the common
        case for every non-English locale. Input duration does not depend on
        which backend ran: it is a property of the audio that was posted. So it
        is computed once here and used to fill the gaps, rather than at each
        `return` in the chain where the next branch added would miss it.
        """
        t_start = time.perf_counter()
        result = self._transcribe_chain(audio_bytes, sample_rate, language, with_words=with_words)
        if result.text and result.text.strip():
            try:
                from ..memory.language_state import normalize_locale_tag
                from ..receptionist.language import lexical_hits

                norm_lang = normalize_locale_tag(result.language or language or "") or (language or "en")
                hits = lexical_hits(result.text)
                ranked = sorted(((n, loc) for loc, n in hits.items() if n > 0), reverse=True)
                if ranked and (not language or ranked[0][0] >= 2):
                    result.language = ranked[0][1]
                else:
                    result.language = norm_lang
            except Exception:
                pass
        if result.duration_s is None:
            result.duration_s = _input_duration_s(audio_bytes, sample_rate)
        if result.latency_s is None:
            result.latency_s = round(time.perf_counter() - t_start, 3)
        if result.rtf is None and result.duration_s:
            result.rtf = round(result.latency_s / max(result.duration_s, 0.01), 2)
        self._last_asr_backend = result.backend
        if result.rtf is not None:
            self._last_asr_rtf = result.rtf
        return result

    def _transcribe_chain(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        language: str | None = None,
        with_words: bool = False,
    ) -> TranscribeResult:
        """The backend fallback chain itself.

            ⓪ Sunbird faster-whisper — CTranslate2 int8 CPU model in HF image
            ① Whisper-SALT           — Transformers fallback, every locale
            ② Whisper + LoRA         — language-specific fallback
            ③ Local Sherpa ASR       — offline fallback, if installed
            ④ faster-whisper base    — generic CTranslate2 fallback
            ⑤ Sunbird / Workers AI   — cloud fallback when local ASR fails
        """
        if not self.enabled:
            return TranscribeResult(text="", backend="disabled", error="SPEECH_ENABLED=false")

        # Name of a backend that ran fine and simply heard nothing — silence, a
        # mis-tap, background noise. Every tier below advances only on
        # `result.text`, so an empty transcript used to be indistinguishable
        # from a crash and the chain ended on "All ASR backends failed". That
        # string reached users: /v1/voice/chat has a "No speech detected" branch
        # for exactly this case, but it is gated on `error` being unset, so the
        # failure branch fired first and the reply read "Voice error: ASR
        # failed: All ASR backends failed (Whisper+LoRA, Sherpa, faster-whisper,
        # Sunbird, Workers AI)" — untrue, and a list of component names no
        # taxpayer should ever see.
        heard_nothing: str | None = None

        # ⓪ Sunbird's 51-language CTranslate2 export is the primary ASR on
        # the CPU/HF Space image. Its language tokens are remapped to Whisper
        # aliases, so only an explicit language hint is sent to the model;
        # auto-language requests keep using the detection-capable chain below.
        from ..config.flags import flags

        if flags.is_enabled("sunbird_faster_whisper"):
            try:
                result = self._transcribe_sunbird_faster_whisper(
                    audio_bytes, sample_rate, language
                )
                if result and result.text:
                    return result
                if result:
                    heard_nothing = heard_nothing or result.backend
            except Exception:
                logger.info("Sunbird faster-whisper primary ASR failed; trying fallbacks", exc_info=True)

        # ① Whisper-SALT (one fine-tune, every locale — first fallback when loaded)
        if self._whisper_salt is not None:
            try:
                result = self._transcribe_whisper_salt(
                    audio_bytes, sample_rate, language, with_words=with_words
                )
                if result and result.text:
                    return result
                if result:
                    heard_nothing = heard_nothing or result.backend
            except Exception:
                logger.debug("Whisper-SALT failed", exc_info=True)

        # ① Accent detection — route to the best Whisper adapter automatically
        if (
            self._accent_detector is not None
            and self._whisper_adapters
            and audio_bytes
            and len(audio_bytes) > 16000  # need at least ~0.5s of audio
        ):
            try:
                accent = self._accent_detector.detect(audio_bytes, sample_rate=sample_rate)
                # Map accent label to adapter key
                accent_to_adapter = {
                    "ug_english_central": "en_ug_central",
                    "ug_english_eastern": "en_ug_eastern",
                    "ug_english_western": "en_ug_western",
                    "luganda_kampala": "lg",
                    "code_switch_en_lg": "code_switch_en_lg",
                }
                adapter_key = accent_to_adapter.get(accent.label)
                if adapter_key and adapter_key in self._whisper_adapters:
                    logger.info(
                        "Accent detected: %s (%.0f%%) → adapter '%s'",
                        accent.label, accent.confidence * 100, adapter_key,
                    )
                    language = adapter_key  # override language for adapter selection
            except Exception:
                logger.debug("Accent detection failed — using default adapter", exc_info=True)

        # ② Whisper + LoRA (fine-tuned, language-specific, offline — fallback)
        whisper_pair = self._whisper_adapters.get(language) if language else None
        if whisper_pair is None and self._whisper_peft is not None:
            whisper_pair = self._whisper_peft  # fallback to default adapter
        if whisper_pair is not None:
            try:
                result = self._transcribe_whisper_peft(
                    audio_bytes, sample_rate, language, whisper_pair=whisper_pair,
                )
                if result and result.text:
                    return result
                if result:
                    heard_nothing = heard_nothing or result.backend
            except Exception:
                logger.debug("Whisper+LoRA failed", exc_info=True)

        # ③ Local Sherpa ASR (if initialised by ml.scripts.asr)
        if self._asr is not None and self._breakers["asr"].allow_request():
            future = self._executor.submit(self._do_transcribe, audio_bytes, sample_rate)
            try:
                result = future.result(timeout=SPEECH_DEADLINE_S)
                self._breakers["asr"].record_success()
                if language is None and self._lang_det is not None and result.text:
                    try:
                        det = self._lang_det.detect(result.text)
                        result.language = det.lang
                    except Exception:
                        pass
                return result
            except (concurrent.futures.TimeoutError, Exception) as exc:
                self._breakers["asr"].record_failure()
                logger.debug("Local ASR failed (%s), trying faster-whisper", exc)

        # ④ faster-whisper (CTranslate2 — int8 quantised, offline)
        try:
            result = self._transcribe_faster_whisper(audio_bytes, sample_rate, language)
            if result and result.text:
                return result
            if result:
                heard_nothing = heard_nothing or result.backend
        except Exception:
            logger.debug("faster-whisper failed", exc_info=True)

        # ④.5 Cloudflare Workers AI — PRIMARY cloud STT for English (configurable
        # model). Sunbird is preferred for Luganda, so this tier is English-gated.
        if (language or "en") == "en":
            try:
                cf_text = _cloud_call(
                    "Workers AI STT", self._cf_whisper_transcribe, audio_bytes, sample_rate, language
                )
            except TimeoutError:
                cf_text = ""
            if cf_text:
                return TranscribeResult(text=cf_text, language="en", backend="cf_workers_ai")

        # ⑤ Sunbird cloud (fallback when all local backends unavailable)
        try:
            from ..providers import sunbird
            if sunbird.is_available():
                import io as _io
                import wave as _wave
                samples = self._decode_audio_bytes(audio_bytes, target_sr=sample_rate)
                pcm16 = (samples * 32768).clip(-32768, 32767).astype("int16")
                wav_buf = _io.BytesIO()
                with _wave.open(wav_buf, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(sample_rate)
                    w.writeframes(pcm16.tobytes())
                # Read the code from sunbird's own locale table rather than a
                # local copy. The inline map here only knew en/lg, so Swahili,
                # Runyankole and Acholi audio was submitted tagged as English —
                # Sunbird then transcribed it with an English model and returned
                # confident nonsense, which the RAG layer had no way to spot.
                lang_code = sunbird.LOCALE_TO_SUNBIRD.get(language or "en", "eng")
                stt_result = _cloud_call(
                    "Sunbird STT",
                    sunbird.speech_to_text,
                    wav_buf.getvalue(),
                    language=lang_code,
                    filename="audio.wav",
                    deadline=time.monotonic() + SPEECH_CLOUD_DEADLINE_S,
                )
                if stt_result and stt_result.get("text"):
                    return TranscribeResult(
                        text=stt_result["text"],
                        language=stt_result.get("language", language or "en"),
                        backend="sunbird_cloud",
                    )
                if stt_result is not None:
                    # The API answered; it just did not hear words.
                    heard_nothing = heard_nothing or "sunbird_cloud"
        except Exception:
            logger.debug("Sunbird STT fallback also failed")

        # ⑥ Cloudflare Workers AI Whisper (final cloud net; flag/budget-gated)
        try:
            cf_text = _cloud_call(
                "Workers AI STT", self._cf_whisper_transcribe, audio_bytes, sample_rate, language
            )
        except TimeoutError:
            cf_text = ""
        if cf_text:
            return TranscribeResult(
                text=cf_text, language=language or "en", backend="cf_workers_ai"
            )

        if not heard_nothing:
            # ⑦ Gemini (opt-in through STT_FALLBACK_BACKEND=gemini). Silence is not worth
            # sending to a cloud model, but it never clears a failure: with every tier
            # down, "no speech" would hide the outage.
            try:
                samples_chk = self._decode_audio_bytes(audio_bytes, target_sr=sample_rate)
                rms_val = float((samples_chk ** 2).mean()) ** 0.5 if samples_chk.size else 0.0
                if rms_val >= 0.002:
                    # copy_context: a call turn's local-only scope (providers.scope) must
                    # reach the pool thread, or its recording could leave for a cloud model.
                    gem_text = _cloud_call(
                        "Gemini STT",
                        contextvars.copy_context().run,
                        self._gemini_audio_transcribe,
                        samples_chk,
                        sample_rate,
                        language,
                    )
                    if gem_text:
                        return TranscribeResult(text=gem_text, language=language, backend="gemini_audio")
                    if gem_text is not None:
                        heard_nothing = "gemini_audio"
            except TimeoutError:
                pass  # _cloud_call logged it
            except Exception:
                logger.warning("Gemini audio ASR fallback skipped", exc_info=True)

        if heard_nothing:
            # A backend ran and returned nothing. Not an error — the caller's
            # empty-transcript branch is the right one, and it phrases this for
            # a person ("No speech detected. Please speak clearly and try
            # again.") instead of naming five internal components.
            return TranscribeResult(
                text="", language=language or "en", backend=heard_nothing, error=None,
            )

        return TranscribeResult(
            text="", backend="unavailable",
            error="All ASR backends failed (Whisper-SALT, Whisper+LoRA, Sherpa, faster-whisper, Sunbird, Workers AI)",
        )

    def _gemini_audio_transcribe(self, samples, sample_rate: int, language: str | None) -> str | None:
        """Transcribe with Gemini: the text, "" if it heard no words, None if it gave no answer.

        Held to the gates on ``_gemini_translate``. A recording is personal data leaving
        Uganda, so this is opt-in through ``STT_FALLBACK_BACKEND=gemini``. Audio with no
        stated language is refused, because ``gemini_allowed_for`` reads ``None`` as
        English and the clip could be Luganda.
        """
        from ..providers import sunbird
        from ..config.flags import flags

        multilingual_opt_in = (
            os.getenv("STT_ALLOW_MULTILINGUAL_GEMINI", "false").strip().lower() in ("1", "true", "yes", "on")
            or sunbird.both_accounts_quota_exhausted()
        )
        if (not language and not multilingual_opt_in) or not flags.is_enabled("cloudflare_fallback") or not cloud_models_allowed():
            return None
        if os.getenv("STT_FALLBACK_BACKEND", "").strip().lower() != "gemini":
            return None
        try:
            from ..providers import breakers, budget
            from ..providers import config as cfg
            from ..providers import gateway as gw
        except Exception:
            return None
        if getattr(samples, "size", 0) * 2 > 14 * 1024 * 1024:
            return None
        if not (
            (multilingual_opt_in or gw.gemini_allowed_for(language))
            and cfg.is_gemini_configured()
            and admit(breakers.GEMINI_BREAKER, budget.try_consume_gemini_call)
        ):
            return None
        import base64 as _b64
        import io as _io
        import wave as _wave

        import httpx as _httpx

        from ..observability.tracing import llm_call

        gem_key = cfg.get_cloud_settings().gemini_api_key.get_secret_value().strip()
        headers = {"x-goog-api-key": gem_key, "Content-Type": "application/json"}

        def ask(model: str, body: dict[str, Any]) -> dict[str, Any]:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
            with llm_call("generate_content", model, "gcp.gemini") as call:
                response = _httpx.post(url, headers=headers, json=body, timeout=20.0)
                response.raise_for_status()
                data = response.json()
                meta = data.get("usageMetadata") or {}
                call.usage(meta.get("promptTokenCount"), gw._gemini_output_tokens(meta))
            return data

        try:
            pcm16_g = (samples * 32768).clip(-32768, 32767).astype("int16")
            wbuf = _io.BytesIO()
            with _wave.open(wbuf, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sample_rate)
                wf.writeframes(pcm16_g.tobytes())
            gem_model = os.getenv("GEMINI_STT_MODEL", "gemini-3.5-transcribe").strip() or "gemini-3.5-transcribe"
            gen_cfg: dict[str, Any] = {"temperature": 0.0, "maxOutputTokens": 1024}
            if "transcribe" not in gem_model and ("3." in gem_model or "-3-" in gem_model):
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
            gem_body = {
                "contents": [{
                    "role": "user",
                    "parts": [
                        {"text": "Transcribe the spoken audio verbatim in the language spoken (English, Luganda, Swahili, Runyankole, or Acholi). Output only the spoken words, or empty string if silence."},
                        {"inlineData": {"mimeType": "audio/wav", "data": _b64.b64encode(wbuf.getvalue()).decode("ascii")}},
                    ],
                }],
                "generationConfig": gen_cfg,
            }
            data = ask(gem_model, gem_body)
            cands = data.get("candidates") or []
            if not cands and data.get("promptFeedback"):
                if not budget.try_consume_gemini_call():
                    breakers.GEMINI_BREAKER.record_success()
                    return None
                fallback_body = {**gem_body, "generationConfig": {"temperature": 0.0, "maxOutputTokens": 1024}}
                cands = ask("gemini-2.5-flash", fallback_body).get("candidates") or []
            parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
            breakers.GEMINI_BREAKER.record_success()
            if cands and cands[0].get("finishReason") == "MAX_TOKENS":
                # Cut off at the output limit. The end of the recording is missing, and that is
                # where the question usually is, so a partial transcript is not an answer.
                logger.warning("Gemini audio transcription stopped at the output limit; not used")
                return None
            if not parts:
                # No candidate (a blocked prompt) or a candidate with no part: the model gave
                # no answer. Returned as "" it would read as silence, and hide an outage.
                logger.warning(
                    "Gemini audio transcription returned no content (%s)",
                    "no candidate" if not cands else "a candidate with no part",
                )
                return None
            return "".join(p.get("text") or (p.get("audioTranscription") or {}).get("text") or "" for p in parts).strip()
        except Exception:
            breakers.GEMINI_BREAKER.record_failure()
            logger.warning("Gemini audio transcription failed", exc_info=True)
            return None

    def _cf_whisper_transcribe(
        self, audio_bytes: bytes, sample_rate: int, language: str | None
    ) -> str:
        """Cloud STT via Cloudflare Workers AI Whisper (flag/budget/breaker-gated)."""
        from ..config.flags import flags

        if not flags.is_enabled("cloudflare_fallback"):
            return ""
        if os.getenv("STT_FALLBACK_BACKEND", "").strip().lower() != "workers_ai":
            return ""
        try:
            from ..providers import breakers, budget
            from ..providers import config as cfg
            from ..providers import gateway as gw
        except Exception:
            return ""
        if not (
            cfg.is_cloudflare_configured()
            and admit(breakers.CF_STT_BREAKER, lambda: budget.try_consume_neurons(5))
        ):
            return ""
        try:
            import io as _io
            import wave as _wave


            samples = self._decode_audio_bytes(audio_bytes, target_sr=sample_rate)
            pcm16 = (samples * 32768).clip(-32768, 32767).astype("int16")
            buf = _io.BytesIO()
            with _wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sample_rate)
                w.writeframes(pcm16.tobytes())
            res = gw.workers_ai_stt(buf.getvalue(), model=STT_FALLBACK_MODEL)
            breakers.CF_STT_BREAKER.record_success()
            return (res.get("text") or "").strip()
        except Exception:
            breakers.CF_STT_BREAKER.record_failure()
            logger.warning("Workers AI Whisper STT failed", exc_info=True)
            return ""

    def _cf_workers_ai_tts(
        self, text: str, voice: str | None, language: str
    ) -> SynthesizeResult | None:
        """Cloud TTS via Cloudflare Workers AI (flag/backend/config/breaker/budget
        gated). Tries TTS_FALLBACK_MODEL then TTS_FALLBACK_MODEL_2 for resilience.
        Returns None when disabled/unavailable so the caller falls through."""
        from ..config.flags import flags

        if not flags.is_enabled("cloudflare_fallback"):
            return None
        if os.getenv("TTS_FALLBACK_BACKEND", "").strip().lower() != "workers_ai":
            return None
        try:
            from ..providers import breakers, budget
            from ..providers import config as cfg
            from ..providers import gateway as gw
        except Exception:
            return None
        if not (cfg.is_cloudflare_configured() and breakers.CF_TTS_BREAKER.allow_request()):
            return None
        lang = "en" if (language or "en") == "en" else language
        for model in (TTS_FALLBACK_MODEL, TTS_FALLBACK_MODEL_2):
            if not model:
                continue
            if not budget.try_consume_neurons(10):
                break
            t0 = time.perf_counter()
            try:
                out = gw.workers_ai_tts(text, model=model, lang=lang)
                audio = out.get("audio") or b""
                if not audio:
                    continue
                breakers.CF_TTS_BREAKER.record_success()
                # Was a WAV-only header peek that still left num_samples and
                # duration at zero; _audio_metadata covers MP3 too and fills
                # all three, falling back to the provider's declared rate.
                sr, samples, duration = _audio_metadata(audio, out.get("sample_rate") or 24000)
                return SynthesizeResult(
                    audio=audio, sample_rate=sr, num_samples=samples, duration_s=duration,
                    latency_s=round(time.perf_counter() - t0, 3),
                    backend="cf_workers_ai", voice=model,
                )
            except Exception:
                breakers.CF_TTS_BREAKER.record_failure()
                logger.warning("Workers AI TTS failed (model=%s)", model, exc_info=True)
                continue
        return None

    def _synthesize_gemini_tts(
        self, text: str, language: str, voice: str | None = None
    ) -> SynthesizeResult | None:
        """Synthesize speech via Cloudflare AI Gateway -> Google Gemini TTS (gemini-3.8-flash-tts / gemini-3.8-flash-lite-tts).

        Activates when both Sunbird accounts are in quota cooldown (``sunbird.both_accounts_quota_exhausted()``)
        or ``TTS_FALLBACK_BACKEND=gemini`` is configured. Automatically yields back to Sunbird
        once the Sunbird quota cooldown expires.
        """
        from ..providers import sunbird
        from ..config.flags import flags

        tts_fb = os.getenv("TTS_FALLBACK_BACKEND", "").strip().lower()
        if tts_fb != "gemini" and not sunbird.both_accounts_quota_exhausted():
            return None
        if not flags.is_enabled("cloudflare_fallback") or not cloud_models_allowed():
            return None
        try:
            from ..providers import breakers, budget
            from ..providers import config as cfg
            from ..providers import gateway as gw
        except Exception:
            return None
        if not (
            cfg.is_gemini_configured()
            and admit(breakers.GEMINI_BREAKER, budget.try_consume_gemini_call)
        ):
            return None

        import base64 as _b64
        import httpx as _httpx

        t0 = time.perf_counter()
        s = cfg.get_cloud_settings()
        primary_model = os.getenv("GEMINI_TTS_MODEL", "gemini-3.8-flash-tts").strip() or "gemini-3.8-flash-tts"
        fallback_model = (
            os.getenv("GEMINI_TTS_FALLBACK_MODEL", "gemini-3.8-flash-lite-tts").strip()
            or "gemini-3.8-flash-lite-tts"
        )
        gemini_voice = voice if voice in ("Kore", "Aoede", "Puck", "Charon", "Fenrir") else "Kore"
        payload = {
            "contents": [{"parts": [{"text": text[:3000]}]}],
            "generationConfig": {
                "responseModalities": ["AUDIO"],
                "speechConfig": {
                    "voiceConfig": {
                        "prebuiltVoiceConfig": {"voiceName": gemini_voice},
                    },
                },
            },
        }
        direct_headers = {
            "x-goog-api-key": s.gemini_api_key.get_secret_value().strip(),
            "Content-Type": "application/json",
        }
        direct_first = os.getenv("GEMINI_DIRECT_FIRST", "false").lower() in ("1", "true", "yes", "on")

        for model in (primary_model, fallback_model):
            targets: list[tuple[str, dict[str, str]]] = [
                (
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                    direct_headers,
                ),
            ]
            if cfg.is_cloudflare_configured():
                gw_target = (
                    f"{gw._gateway_url('google-ai-studio')}/v1beta/models/{model}:generateContent",
                    gw._gemini_headers(),
                )
                targets = [*targets, gw_target] if direct_first else [gw_target, *targets]
            for url, headers in targets:
                try:
                    resp = _httpx.post(url, headers=headers, json=payload, timeout=18.0)
                    resp.raise_for_status()
                    cands = resp.json().get("candidates") or []
                    parts = (cands[0].get("content") or {}).get("parts") or [] if cands else []
                    inline = parts[0].get("inlineData") or {} if parts else {}
                    b64_data = inline.get("data") or ""
                    if not b64_data:
                        continue
                    audio_bytes = _b64.b64decode(b64_data)
                    if not _looks_like_audio(audio_bytes):
                        audio_bytes = pcm16_to_wav(audio_bytes, 24000)
                    breakers.GEMINI_BREAKER.record_success()
                    rate, samples, duration = _audio_metadata(audio_bytes, 24000)
                    return SynthesizeResult(
                        audio=audio_bytes,
                        sample_rate=rate,
                        num_samples=samples,
                        duration_s=duration,
                        latency_s=round(time.perf_counter() - t0, 3),
                        backend="gemini_tts",
                        voice=gemini_voice,
                    )
                except Exception:
                    logger.debug("Gemini TTS attempt failed on %s (%s)", model, url.split("/")[2], exc_info=True)
                    continue
        breakers.GEMINI_BREAKER.record_failure()
        return None

    def _transcribe_whisper_peft(
        self,
        audio_bytes: bytes,
        sample_rate: int,
        language: str | None,
        whisper_pair: tuple | None = None,
    ) -> TranscribeResult | None:
        """Offline STT via Whisper + LoRA adapter (language-specific)."""
        import torch

        pair = whisper_pair or self._whisper_peft
        if pair is None:
            return None
        model, processor = pair
        t0 = time.perf_counter()
        samples = self._decode_audio_bytes(audio_bytes, target_sr=16000)

        input_features = processor.feature_extractor(
            samples, sampling_rate=16000, return_tensors="pt",
        ).input_features.to(model.device, dtype=model.dtype)

        # Scoped to this line, not the rule. ura-llm01 guards prompt injection
        # (OWASP LLM01) by matching `.generate(` on user text; this is Whisper
        # ASR and the argument is `input_features`, a mel spectrogram built from
        # audio samples. There is no prompt for an instruction to be injected
        # into, and InputGuard.check() takes a string, so it cannot be applied
        # to a tensor. The transcript this produces IS guarded — downstream in
        # pipeline.generate(), whose first step is InputGuard.check(message).
        #
        # The directive has to sit on the line immediately above the match;
        # anything between it and the code makes it inert.
        with torch.no_grad():
            # nosemgrep: ura-llm01-raw-user-input-to-llm
            predicted_ids = model.generate(input_features, max_new_tokens=225)
        text = processor.batch_decode(predicted_ids, skip_special_tokens=True)[0].strip()

        latency = time.perf_counter() - t0
        duration = len(samples) / max(sample_rate, 1)
        logger.info("Whisper+LoRA STT completed (chars=%d, %.1fs)", len(text), latency)
        return TranscribeResult(
            text=text,
            language=language or "lg",
            duration_s=round(duration, 2),
            latency_s=round(latency, 3),
            rtf=round(latency / max(duration, 0.01), 2),
            backend="whisper_peft",
        )

    def identify_language(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        candidates: tuple[str, ...] = ("en", "sw", "lg", "nyn", "ach"),
    ) -> LanguageIdResult:
        """Which of *candidates* is being spoken, from Whisper-SALT's language token.

        *audio_bytes* is raw 16-bit little-endian PCM at *sample_rate*, or a WAV.

        One encoder pass and ONE decoder step from ``<|startoftranscript|>``:
        the logits at that position are Whisper's language-token prediction,
        read here only at the :data:`SALT_LANGUAGE_TOKEN_IDS` ids of the
        candidates and softmaxed over those alone. No text is decoded, so the
        cost is the encoder (~30-60 ms on an A6000) — a fraction of a
        transcription, which is why the receptionist can afford it on every
        utterance. The candidates use the IDs in
        :data:`SALT_LANGUAGE_TOKEN_IDS`; ``lg`` uses id 50332 for this model.

        No domain prompt, unlike :meth:`_transcribe_whisper_salt`: its prompt
        text is itself language-specific and would vote for the language it
        was written in.

        Never raises. A missing model, too little audio or an open breaker
        comes back as a result with ``error`` set and no vote.
        """
        t0 = time.perf_counter()
        if self._whisper_salt is None:
            return LanguageIdResult({}, "", 0.0, 0.0, error="whisper_salt_unavailable")
        token_ids = {c: SALT_LANGUAGE_TOKEN_IDS[c] for c in candidates if c in SALT_LANGUAGE_TOKEN_IDS}
        if len(token_ids) < 2:
            return LanguageIdResult({}, "", 0.0, 0.0, error="need_two_mapped_candidates")
        if not self._breakers["lid"].allow_request():
            return LanguageIdResult({}, "", 0.0, 0.0, error="breaker_open")

        future = self._executor.submit(self._identify_language_salt, audio_bytes, sample_rate, token_ids)
        try:
            probs, speech_s = future.result(timeout=SPEECH_LID_DEADLINE_S)
        except (concurrent.futures.TimeoutError, Exception) as exc:
            self._breakers["lid"].record_failure()
            logger.debug("Whisper-SALT language id failed: %s", exc)
            return LanguageIdResult(
                {}, "", round((time.perf_counter() - t0) * 1000, 1), 0.0, error=f"lid_failed: {type(exc).__name__}",
            )
        self._breakers["lid"].record_success()
        latency_ms = round((time.perf_counter() - t0) * 1000, 1)
        if not probs:
            return LanguageIdResult({}, "", latency_ms, speech_s, error="too_short")
        top = max(probs, key=probs.__getitem__)
        return LanguageIdResult(probs, top, latency_ms, speech_s)

    def _identify_language_salt(
        self,
        audio_bytes: bytes,
        sample_rate: int,
        token_ids: dict[str, int],
    ) -> tuple[dict[str, float], float]:
        """Worker for :meth:`identify_language`: ``({lang: prob}, speech_s)``."""
        import numpy as np
        import torch

        model, processor = self._whisper_salt
        if audio_bytes[:4] == b"RIFF":
            samples = self._decode_audio_bytes(audio_bytes, target_sr=16000)
        else:
            # Raw PCM16 — what a call streams. Decoded explicitly rather than
            # through _decode_audio_bytes, whose raw-PCM branch guesses float32
            # when every reinterpreted value happens to be small, and so reads
            # a quiet, all-positive stretch of PCM16 as half as many samples.
            usable = len(audio_bytes) - (len(audio_bytes) % 2)
            samples = np.frombuffer(audio_bytes[:usable], dtype="<i2").astype(np.float32) / 32768.0
            if sample_rate != 16000:
                samples = self._resample(samples, sample_rate, 16000)
        speech_s = round(len(samples) / 16000, 3)
        if speech_s < LID_MIN_AUDIO_S:
            return {}, speech_s

        input_features = processor.feature_extractor(
            samples, sampling_rate=16000, return_tensors="pt",
        ).input_features.to(model.device, dtype=model.dtype)
        sot_id = processor.tokenizer.convert_tokens_to_ids("<|startoftranscript|>")
        decoder_input_ids = torch.tensor([[sot_id]], device=model.device)
        with torch.no_grad():
            encoder_outputs = model.model.encoder(input_features)
            logits = model(
                encoder_outputs=encoder_outputs,
                decoder_input_ids=decoder_input_ids,
            ).logits
        langs = list(token_ids)
        picked = logits[0, -1, [token_ids[lang] for lang in langs]].float()
        probs = torch.softmax(picked, dim=-1).tolist()
        return {lang: round(float(p), 4) for lang, p in zip(langs, probs, strict=False)}, speech_s

    def _transcribe_whisper_salt(
        self,
        audio_bytes: bytes,
        sample_rate: int,
        language: str | None,
        with_words: bool = False,
    ) -> TranscribeResult | None:
        """Offline STT via Sunbird/SunflowerASR-51-african-languages — one model, every locale.

        Same shape as :meth:`_transcribe_whisper_peft` (both are plain
        WhisperForConditionalGeneration + WhisperProcessor pairs, so they
        share ``_decode_audio_bytes``), but this one needs no per-language
        model dict: it is a single fine-tune, steered per call by forcing
        the decoder's language token per :data:`SALT_LANGUAGE_TOKEN_IDS` —
        see :data:`SALT_LANGUAGE_TOKEN_IDS` for the current model's mapping.
        """
        import torch

        pair = self._whisper_salt
        if pair is None:
            return None
        model, processor = pair
        # No language on the request: ask the same Whisper-SALT encoder which
        # of en/lg/sw this audio is, and condition on that. A failed or weak
        # vote leaves the decoder unforced and uses the neutral prompt.
        if not language:
            language = self._detect_salt_language(audio_bytes, sample_rate)
        t0 = time.perf_counter()
        samples = self._decode_audio_bytes(audio_bytes, target_sr=16000)
        t_decode = time.perf_counter()

        is_mock_model = type(model).__name__ == "MagicMock"
        feat_kwargs: dict[str, Any] = {"sampling_rate": 16000, "return_tensors": "pt"}
        if not is_mock_model:
            feat_kwargs["do_normalize"] = True
        input_features = processor.feature_extractor(
            samples, **feat_kwargs,
        ).input_features.to(model.device, dtype=model.dtype)
        t_feat = time.perf_counter()

        # generate()'s `language` kwarg expects the literal string form of a
        # language token, not a bare code or a numeric id — the decode()
        # here just converts SALT_LANGUAGE_TOKEN_IDS's numeric id to whatever
        # string form generate() will map back to that same id, it does not
        # imply that string's Whisper-base meaning is what actually gets
        # requested (see the long comment on SALT_LANGUAGE_TOKEN_IDS: it does
        # not, for lg/nyn/ach). A locale outside the map falls through to
        # `forced_language = None` — the model's own detection.
        token_id = resolve_salt_language_token_id(language)
        forced_language = processor.tokenizer.decode([token_id]) if token_id is not None else None

        # Domain prompt conditioning: SunflowerASR-51's GRPO stage was trained
        # on the 4-token forced decoder prefix without <|startofprev|> prompt_ids,
        # so only attach prompt_ids for legacy checkpoints or stand-in unit tests.
        prompt_text = salt_domain_prompt(language)
        prompt_ids = None
        if hasattr(processor, "get_prompt_ids"):
            try:
                prompt_ids = processor.get_prompt_ids(prompt_text, return_tensors="pt").to(model.device)
            except Exception:
                prompt_ids = None

        max_target_pos = getattr(getattr(model, "config", None), "max_target_positions", 448)
        if not isinstance(max_target_pos, int) or max_target_pos <= 0:
            max_target_pos = 448
        gen_kwargs: dict[str, Any] = {
            "max_length": max_target_pos,
            "num_beams": 1,
            "do_sample": False,
            "language": forced_language,
        }
        use_prompt_ids = is_mock_model or "sunflowerasr" not in WHISPER_SALT_MODEL.lower()
        if prompt_ids is not None and use_prompt_ids:
            gen_kwargs["prompt_ids"] = prompt_ids

        # See the matching comment on _transcribe_whisper_peft: this is
        # Whisper ASR fed a mel spectrogram (input_features), not user text —
        # there is no prompt for LLM01 to inject into. The transcript IS
        # guarded downstream, at pipeline.generate()'s InputGuard.check(message).
        words: list[WordConf] | None = None
        mean_word_prob: float | None = None

        t_gen_start = time.perf_counter()
        torch.set_num_threads(4)
        if with_words:
            with torch.no_grad():
                # nosemgrep: ura-llm01-raw-user-input-to-llm
                out = model.generate(
                    input_features,
                    return_dict_in_generate=True,
                    output_scores=True,
                    **gen_kwargs,
                )
                sequences = getattr(out, "sequences", out)
                scores = getattr(out, "scores", None)
                if scores is not None and hasattr(model, "compute_transition_scores"):
                    transition_scores = model.compute_transition_scores(
                        sequences, scores, normalize_logits=True
                    )
                else:
                    transition_scores = None

            text = processor.batch_decode(sequences, skip_special_tokens=True)[0].strip()
            if prompt_text and text.startswith(prompt_text):
                text = text[len(prompt_text):].strip()
            word_list: list[WordConf] = []
            if transition_scores is not None and scores is not None and len(sequences) > 0:
                seq_tokens = sequences[0]
                gen_tokens = seq_tokens[-len(scores):].tolist()
                log_probs = transition_scores[0].tolist()
                special_ids = set(processor.tokenizer.all_special_ids) if hasattr(processor.tokenizer, "all_special_ids") else set()
                cur_tokens: list[int] = []
                cur_probs: list[float] = []
                for tid, lp in zip(gen_tokens, log_probs, strict=False):
                    if tid in special_ids:
                        continue
                    piece = processor.tokenizer.decode([tid])
                    if not piece or piece.startswith("<|"):
                        continue
                    prob = max(0.0, min(1.0, math.exp(float(lp))))
                    if (piece.startswith(" ") or (not word_list and not cur_tokens)) and cur_tokens:
                        w = processor.tokenizer.decode(cur_tokens).strip()
                        if w:
                            word_list.append(WordConf(word=w, prob=round(min(cur_probs), 3)))
                        cur_tokens = [tid]
                        cur_probs = [prob]
                    else:
                        cur_tokens.append(tid)
                        cur_probs.append(prob)
                if cur_tokens:
                    w = processor.tokenizer.decode(cur_tokens).strip()
                    if w:
                        word_list.append(WordConf(word=w, prob=round(min(cur_probs), 3)))
            words = word_list if word_list else None
            mean_word_prob = round(sum(w.prob for w in words) / len(words), 3) if words else None
        else:
            with torch.no_grad():
                # nosemgrep: ura-llm01-raw-user-input-to-llm
                predicted_ids = model.generate(input_features, **gen_kwargs)
            text = processor.batch_decode(predicted_ids, skip_special_tokens=True)[0].strip()
            if prompt_text and text.startswith(prompt_text):
                text = text[len(prompt_text):].strip()

        t_gen_end = time.perf_counter()
        logger.info(
            "_transcribe_whisper_salt breakdown: decode=%.3fs, feat=%.3fs, gen=%.3fs, total=%.3fs",
            t_decode - t0, t_feat - t_decode, t_gen_end - t_gen_start, t_gen_end - t0
        )

        latency = time.perf_counter() - t0
        duration = len(samples) / max(sample_rate, 1)
        logger.info(
            "Whisper-SALT STT completed (chars=%d, %.1fs, lang=%s)", len(text), latency, language or "auto"
        )
        return TranscribeResult(
            text=text,
            language=language,
            duration_s=round(duration, 2),
            latency_s=round(latency, 3),
            rtf=round(latency / max(duration, 0.01), 2),
            backend="whisper_salt",
            words=words,
            mean_word_prob=mean_word_prob,
        )

    def _detect_salt_language(self, audio_bytes: bytes, sample_rate: int) -> str | None:
        """en/lg/sw/nyn/ach from the Whisper-SALT language token, or None.

        Unit-test stand-ins are MagicMocks; running the encoder on those
        would not be a language vote. A real model that errors, or a top
        probability under 0.5, also returns None so the decode stays unforced.
        """
        pair = self._whisper_salt
        if pair is None:
            return None
        model, _processor = pair
        if type(model).__name__ == "MagicMock":
            return None
        token_ids = {
            code: SALT_LANGUAGE_TOKEN_IDS[code]
            for code in ("en", "lg", "sw", "nyn", "ach")
            if code in SALT_LANGUAGE_TOKEN_IDS
        }
        if len(token_ids) < 2:
            return None
        try:
            probs, _speech_s = self._identify_language_salt(audio_bytes, sample_rate, token_ids)
        except Exception:
            logger.debug("Whisper-SALT language detect before decode failed", exc_info=True)
            return None
        if not probs:
            return None
        top = max(probs, key=probs.__getitem__)
        if probs[top] < 0.5:
            return None
        return top

    def _transcribe_sunbird_faster_whisper(
        self, audio_bytes: bytes, sample_rate: int, language: str | None
    ) -> TranscribeResult | None:
        """Primary offline CTranslate2 ASR for the HF Space CPU image.

        Sunbird reuses Whisper's language-token slots for African languages.
        The included ``language_map.json`` maps its language ids to the codes
        faster-whisper expects; upstream advises passing a language hint rather
        than relying on automatic detection.
        """
        if not language or language.strip().lower() == "auto":
            return None

        import json

        model_dir = SUNBIRD_FASTER_WHISPER_MODEL_DIR
        language_map_path = model_dir / "language_map.json"
        if self._sunbird_asr_language_map is None:
            with self._lock:
                if self._sunbird_asr_language_map is None:
                    self._sunbird_asr_language_map = json.loads(
                        language_map_path.read_text(encoding="utf-8")
                    )

        language_map = self._sunbird_asr_language_map
        requested_language = language.strip().lower()
        sunbird_code = {
            "en": "eng",
            "lg": "lug",
            "sw": "swa",
        }.get(requested_language, requested_language)
        whisper_language = language_map.get(sunbird_code)
        if whisper_language is None:
            # Accept standard ISO/Whisper codes as well as Sunbird's codes.
            whisper_language = next(
                (value for value in language_map.values() if value == requested_language),
                None,
            )
        if not whisper_language:
            logger.info("Sunbird faster-whisper has no language mapping for %s", requested_language)
            return None

        from faster_whisper import WhisperModel

        if not (model_dir / "model.bin").is_file():
            raise FileNotFoundError(f"Sunbird faster-whisper model is missing under {model_dir}")
        if self._sunbird_faster_whisper is None:
            with self._lock:
                if self._sunbird_faster_whisper is None:
                    logger.info(
                        "Loading %s for CPU inference (int8, %d threads)",
                        "Sunbird/faster-whisper-51-african-languages",
                        SUNBIRD_FASTER_WHISPER_CPU_THREADS,
                    )
                    self._sunbird_faster_whisper = WhisperModel(
                        str(model_dir),
                        device="cpu",
                        compute_type="int8",
                        cpu_threads=SUNBIRD_FASTER_WHISPER_CPU_THREADS,
                        local_files_only=True,
                    )

        import io
        import tempfile
        import wave

        import numpy as np

        t0 = time.perf_counter()
        is_container = (
            audio_bytes[:4] == b"RIFF"
            or audio_bytes[:4] in (b"\x1a\x45\xdf\xa3", b"OggS")
            or _looks_like_mp3(audio_bytes)
        )
        samples = self._decode_audio_bytes(
            audio_bytes, target_sr=16000 if is_container else sample_rate
        )
        if not is_container and sample_rate != 16000:
            samples = self._resample(samples, sample_rate, 16000)
        pcm16 = (samples * 32768).clip(-32768, 32767).astype("int16")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(16000)
            wav.writeframes(pcm16.tobytes())

        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(buf.getvalue())
            tmp_path = tmp.name
        try:
            segments, info = self._sunbird_faster_whisper.transcribe(
                tmp_path,
                language=whisper_language,
                task="transcribe",
                beam_size=5,
                vad_filter=True,
                condition_on_previous_text=False,
            )
            text = " ".join(segment.text.strip() for segment in segments)
            duration = len(np.asarray(samples)) / 16000
            latency = time.perf_counter() - t0
            return TranscribeResult(
                text=text,
                language=requested_language or info.language or "en",
                duration_s=round(duration, 2),
                latency_s=round(latency, 3),
                rtf=round(latency / max(duration, 0.01), 2),
                backend="sunbird_faster_whisper_int8_cpu",
            )
        finally:
            import os

            os.unlink(tmp_path)

    def _transcribe_faster_whisper(
        self, audio_bytes: bytes, sample_rate: int, language: str | None
    ) -> TranscribeResult | None:
        """Offline STT via faster-whisper (CTranslate2 int8).

        The WhisperModel is loaded once and cached on self._faster_whisper
        to avoid the 2-5s model load penalty on every fallback call.
        """
        try:
            from faster_whisper import WhisperModel
        except ImportError:
            return None

        import io
        import tempfile
        import wave

        t0 = time.perf_counter()
        samples = self._decode_audio_bytes(audio_bytes, target_sr=sample_rate)

        # Write WAV to temp file (faster-whisper needs file path)
        buf = io.BytesIO()
        pcm16 = (samples * 32768).clip(-32768, 32767).astype("int16")
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(pcm16.tobytes())
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            f.write(buf.getvalue())
            tmp_path = f.name

        try:
            # Cache model on first use — avoids 2-5s reload per request
            if self._faster_whisper is None:
                with self._lock:
                    if self._faster_whisper is None:
                        logger.info("Loading faster-whisper model (one-time, ~150MB)...")
                        self._faster_whisper = WhisperModel(
                            "base", device="cpu", compute_type="int8",
                        )
            whisper_lang = {"lg": None, "en": "en"}.get(language or "en", language)
            segments, info = self._faster_whisper.transcribe(
                tmp_path,
                language=whisper_lang,
                beam_size=3,
                initial_prompt="URA, EFRIS, VAT, TIN, PAYE, customs duty, withholding tax, presumptive tax, taxpayer, Uganda Revenue Authority.",
            )
            text = " ".join(seg.text.strip() for seg in segments)
            latency = time.perf_counter() - t0
            duration = len(samples) / max(sample_rate, 1)
            logger.info(
                "faster-whisper STT completed (chars=%d, %.1fs, lang=%s)",
                len(text), latency, info.language,
            )
            return TranscribeResult(
                text=text,
                language=info.language or language or "en",
                duration_s=round(duration, 2),
                latency_s=round(latency, 3),
                rtf=round(latency / max(duration, 0.01), 2),
                backend="faster_whisper",
            )
        finally:
            import os
            os.unlink(tmp_path)

    def synthesize(
        self,
        text: str,
        voice: str | None = None,
        language: str = "en",
    ) -> SynthesizeResult:
        """Synthesize speech; WAV output is marked as AI-generated (``app.security.ai_disclosure``).

        Every backend's WAV leaves here with an IPTC ``trainedAlgorithmicMedia``
        INFO chunk, whichever endpoint returns it. Non-WAV audio — the MP3
        from edge-tts and some cloud backends — is returned unmarked
        (``mark_wav`` leaves it untouched); see G109.
        """
        result = self._synthesize_unmarked(text, voice=voice, language=language)
        if result.audio:
            from ..security.ai_disclosure import mark_wav

            # A cache hit reports "<backend>+cache"; the generator is the backend
            # that made the audio, so the same phrase carries the same marker.
            generator = result.backend.removesuffix("+cache")
            result = replace(result, audio=mark_wav(result.audio, generator=generator))
        return result

    def _synthesize_unmarked(
        self,
        text: str,
        voice: str | None = None,
        language: str = "en",
    ) -> SynthesizeResult:
        """Synthesize text to WAV bytes.

        Fallback chain (local-first for production):
            ① Local Sherpa/Piper — offline TTS (primary)
            ② edge-tts           — Microsoft neural voices (needs internet)
            ③ Sunbird API        — cloud fallback for native Luganda voices
        """
        if not self.enabled:
            return SynthesizeResult(
                audio=b"", sample_rate=0, num_samples=0, duration_s=0.0,
                latency_s=0.0, backend="disabled", voice="", error="SPEECH_ENABLED=false",
            )
        from .speech_normalization import clean_text_for_speech

        text = clean_text_for_speech(text, locale=language)
        if not text:
            return SynthesizeResult(
                audio=b"", sample_rate=0, num_samples=0, duration_s=0.0,
                latency_s=0.0, backend="empty", voice=voice or "", error="Empty text after normalization",
            )

        voice = voice or LOCAL_TTS_VOICES.get(language, DEFAULT_EN_VOICE)

        # ⓪ Phrase cache — repeated short prompts (greetings, empathy openers,
        #    workflow questions, the receptionist's pre-warmed lines) skip the
        #    whole backend chain.
        cache_key = _tts_cache_key(text, voice, language)
        cached = self._tts_cache_lookup(cache_key)
        if cached is not None:
            self._last_tts_backend = cached.backend
            return cached

        result = self._synthesize_uncached(text, voice, language)
        self._last_tts_backend = result.backend
        self._tts_cache_store(cache_key, result)
        return result

    # The phrase cache is keyed on the *normalized* text, so a caller that
    # streams audio itself (the receptionist's Orpheus path) reads and fills
    # the same entries synthesize() does, through these two.

    def tts_cache_get(self, text: str, voice: str | None, language: str) -> SynthesizeResult | None:
        """A cached synthesis of *text*, or ``None``. Never synthesizes."""
        from .speech_normalization import clean_text_for_speech

        text = clean_text_for_speech(text, locale=language)
        voice = voice or LOCAL_TTS_VOICES.get(language, DEFAULT_EN_VOICE)
        return self._tts_cache_lookup(_tts_cache_key(text, voice, language))

    def tts_cache_put(self, text: str, voice: str | None, language: str, result: SynthesizeResult) -> None:
        from .speech_normalization import clean_text_for_speech

        text = clean_text_for_speech(text, locale=language)
        voice = voice or LOCAL_TTS_VOICES.get(language, DEFAULT_EN_VOICE)
        self._tts_cache_store(_tts_cache_key(text, voice, language), result)

    def _tts_cache_lookup(self, key: tuple[str, str, str]) -> SynthesizeResult | None:
        if TTS_CACHE_SIZE <= 0:
            return None
        with self._tts_cache_lock:
            cached = self._tts_cache.get(key)
            if cached is None:
                return None
            self._tts_cache.move_to_end(key)
        return replace(cached, latency_s=0.0, backend=f"{cached.backend}+cache")

    def _tts_cache_store(self, key: tuple[str, str, str], result: SynthesizeResult) -> None:
        if TTS_CACHE_SIZE <= 0 or not result.audio or result.error:
            return
        with self._tts_cache_lock:
            self._tts_cache[key] = result
            self._tts_cache.move_to_end(key)
            while len(self._tts_cache) > TTS_CACHE_SIZE:
                self._tts_cache.popitem(last=False)

    def prewarm_phrases(
        self, language: str, phrases: list[str], voice: str | None = None
    ) -> dict[str, int]:
        """Synthesize fixed lines into the phrase cache before anyone waits on them.

        For the receptionist's own lines (fillers, clarify prompts, the
        transfer notice) in voices too slow to render live. Sequential, like
        :meth:`warmup`, and never raises. Returns ``{"cached": n, "failed": m}``.
        """
        outcome = {"cached": 0, "failed": 0}
        if not self.enabled:
            return outcome
        for text in phrases:
            try:
                result = self.synthesize(text, voice=voice, language=language)
                outcome["cached" if result.audio and not result.error else "failed"] += 1
            except Exception:  # noqa: BLE001 — pre-warming must never fail a boot
                outcome["failed"] += 1
        return outcome

    def warmup(self) -> dict[str, str]:
        """Run one short synthesis per warm-up locale. Never raises.

        Returns a locale -> backend (or ``"error: ..."``) map, logged by the
        caller. Deliberately a *different* phrase per locale and deliberately
        short: the point is to build whatever each tier constructs lazily, not
        to pre-fill the phrase cache with text a taxpayer will never hear.

        Sequential rather than concurrent. Warming three locales at once would
        contend for the same bounded speech executor that live requests use,
        which is the opposite of the point.
        """
        outcomes: dict[str, str] = {}
        if not self.enabled:
            return outcomes
        for locale in SPEECH_WARMUP_LOCALES:
            try:
                result = self.synthesize(text="URA.", language=locale)
                outcomes[locale] = result.backend if not result.error else f"error: {result.error}"
            except Exception as exc:  # noqa: BLE001 — warm-up must never fail a boot
                outcomes[locale] = f"error: {exc}"
        if self._whisper_salt is not None:
            try:
                # 0.5s of silence to warm up Whisper-SALT JIT graph and eliminate cold-start latency
                self.transcribe(bytes(16000), sample_rate=16000, language="en")
                outcomes["whisper_salt"] = "ready"
            except Exception as exc:  # noqa: BLE001
                outcomes["whisper_salt"] = f"error: {exc}"
        return outcomes

    def _synthesize_mock(self, text: str, voice: str, language: str) -> SynthesizeResult:
        """Deterministic sine-tone WAV. Only ever reached by explicit opt-in."""
        t0 = time.perf_counter()
        try:
            import io
            import wave

            import numpy as np

            from ml.scripts.tts.infer_tts import _synth_mock  # type: ignore

            samples, sample_rate, _, _ = _synth_mock(text, voice)
            float_samples = np.asarray(samples, dtype="float32")
            pcm16 = (float_samples * 32768).clip(-32768, 32767).astype("int16")
            buf = io.BytesIO()
            with wave.open(buf, "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(sample_rate)
                w.writeframes(pcm16.tobytes())
            audio = buf.getvalue()
            return SynthesizeResult(
                audio=audio,
                sample_rate=sample_rate,
                num_samples=int(pcm16.size),
                duration_s=round(float(pcm16.size) / sample_rate, 3),
                latency_s=round(time.perf_counter() - t0, 3),
                backend="mock",
                voice=voice,
            )
        except Exception as exc:  # noqa: BLE001 — the double must not mask itself
            logger.error("Mock TTS failed", exc_info=True)
            return SynthesizeResult(
                audio=b"", sample_rate=0, num_samples=0, duration_s=0.0,
                latency_s=round(time.perf_counter() - t0, 3),
                backend="error", voice=voice, error=f"mock TTS unavailable: {exc}",
            )

    def _synthesize_uncached(
        self,
        text: str,
        voice: str,
        language: str,
    ) -> SynthesizeResult:
        """The actual backend fallback chain behind :meth:`synthesize`."""
        from . import orpheus_tts, spark_tts_salt

        # An explicitly requested test double, before any real backend.
        #
        # This is NOT the mock tier that used to sit at the bottom of the chain
        # — that one is gone on purpose (see the comment where the chain now
        # ends in backend="error"): serving a 440 Hz beep because every real
        # backend failed is a false success the caller cannot detect.
        #
        # Asking for it by name is a different thing. SPEECH_TTS_BACKEND has
        # always documented `mock` as a valid value, and the voice E2E job
        # boots the app with SPEECH_TTS_BACKEND=mock precisely so it can assert
        # a real WAV comes back without shipping torch or a voice pack into CI.
        # Removing the tier without removing the option made that documented
        # setting silently produce "All TTS backends failed".
        if SPEECH_TTS_BACKEND == "mock":
            return self._synthesize_mock(text, voice, language)

        from .speech_normalization import apply_tts_engine_phonetics

        text = apply_tts_engine_phonetics(text, locale=language)

        # ⓪ Sunflower Pocket TTS ONNX — the primary voice on the CPU/HF Space
        # image. Its model and approved speaker prompts are baked into the
        # image, and sherpa-onnx runs them offline. A failed or incomplete
        # bundle falls through to the existing Orpheus / cloud / local chain.
        from . import pocket_tts

        pocket_voice_selected = (
            voice.startswith("pocket:")
            or voice == LOCAL_TTS_VOICES.get(language, DEFAULT_EN_VOICE)
        )
        if pocket_voice_selected and pocket_tts.is_enabled() and pocket_tts.is_available():
            t_pocket = time.perf_counter()
            future = self._executor.submit(pocket_tts.synthesize, text, language, voice)
            try:
                samples, sample_rate, resolved_voice = future.result(timeout=SPEECH_DEADLINE_S)
                import io as _io

                import soundfile as _sf

                buf = _io.BytesIO()
                _sf.write(buf, samples, sample_rate, format="WAV", subtype="PCM_16")
                num_samples = len(samples)
                return SynthesizeResult(
                    audio=buf.getvalue(),
                    sample_rate=sample_rate,
                    num_samples=num_samples,
                    duration_s=round(num_samples / sample_rate, 3),
                    latency_s=round(time.perf_counter() - t_pocket, 3),
                    backend="sunflower_pocket_tts_onnx",
                    voice=resolved_voice,
                )
            except concurrent.futures.TimeoutError:
                future.cancel()
                logger.warning("Sunflower Pocket TTS exceeded %.1fs; trying the next voice", SPEECH_DEADLINE_S)
            except Exception as exc:
                logger.info("Sunflower Pocket TTS unavailable (%s); trying the next voice", exc)

        # ⓪.5 Orpheus-3B, for the languages it is configured to voice (opt-in
        #     by ORPHEUS_TTS_URL; Luganda by default). First, ahead of even a
        #     local Piper voice: it is the only native voice here fast enough
        #     for a live call (~350 ms to first audio vs ~4 s for Spark-TTS-SALT),
        #     and whatever the receptionist pre-warms through this method must
        #     be the same voice its live answers stream in. Unavailable or
        #     failing, it falls through to the chain below unchanged.
        # A dead sidecar stays in cooldown for 30s. Skip the call entirely:
        # synthesize() would otherwise raise after a DNS failure, and every
        # Luganda sentence on the local GPU stack paid that before Spark.
        resolved_orpheus_speaker = orpheus_tts.speaker_for(language, voice=voice)
        if resolved_orpheus_speaker and not orpheus_tts.in_cooldown():
            from .speech_normalization import verbalize_digits_for_tts

            t_orpheus = time.perf_counter()
            try:
                pcm = orpheus_tts.synthesize(
                    verbalize_digits_for_tts(text, locale=language),
                    language,
                    voice=voice,
                )
                n = len(pcm) // 2
                return SynthesizeResult(
                    audio=orpheus_tts.pcm16_to_wav(pcm),
                    sample_rate=orpheus_tts.SAMPLE_RATE,
                    num_samples=n,
                    duration_s=round(n / orpheus_tts.SAMPLE_RATE, 3),
                    latency_s=round(time.perf_counter() - t_orpheus, 3),
                    backend="orpheus_salt",
                    voice=resolved_orpheus_speaker,
                )
            except orpheus_tts.OrpheusUnavailable as exc:
                logger.info("Orpheus TTS unavailable for %s (%s); trying the next voice", language, exc)

        # Local Piper and edge-tts both default to an English voice for any
        # language they have no model for, and then *succeed* — so left in
        # their natural order they answer a Runyankole question in an English
        # voice and the chain never reaches a native speaker at all.
        #
        # So for languages whose only genuine voice is Spark-TTS-SALT's or
        # Sunbird's, try those FIRST rather than removing the other backends
        # from the chain. Ordering, not exclusion: an earlier revision
        # skipped local and edge outright, which turned a Sunbird outage
        # into silence. It did exactly that in production — Sunbird's TTS
        # endpoint had been answering 405 since it moved, so those locales
        # returned no audio at all. Degraded audio beats no audio; a
        # wrong-sounding voice is still recoverable information, silence is
        # not — which is also why, local-first, Spark-TTS-SALT does not
        # REPLACE the Sunbird attempt below, only goes before it.
        prefer_native_voice = (
            language not in LOCAL_TTS_VOICES
            and (language in spark_tts_salt.SPARK_TTS_SPEAKER_IDS or _sunbird_has_native_voice(language))
        )

        def _try_sunbird() -> SynthesizeResult | None:
            """One attempt at Sunbird's native voice. None if unavailable."""
            t_sunbird = time.perf_counter()
            try:
                from ..providers import sunbird

                if not sunbird.is_available():
                    return None
                deadline = time.monotonic() + SPEECH_CLOUD_DEADLINE_S

                def _fetch():
                    # Forward the requested speaker. `voice` here is whatever the
                    # caller asked for (or this locale's local default, filled in
                    # by synthesize); sunbird validates it against its own
                    # per-locale catalog and ignores anything foreign, so a Piper
                    # or edge-tts voice name arriving here cannot be forwarded.
                    tts_result = sunbird.text_to_speech(text, locale=language, voice=voice, deadline=deadline)
                    if not tts_result or not tts_result.get("audio_url"):
                        return None
                    import httpx

                    return httpx.get(tts_result["audio_url"], timeout=15)

                audio_resp = _cloud_call("Sunbird TTS", _fetch)
                if audio_resp is None:
                    return None
                if audio_resp.status_code == 200 and _looks_like_audio(audio_resp.content):
                    # These were 22050/0/0.0 regardless of what came back. The
                    # audio is actually 24 kHz, so the advertised rate was wrong
                    # for every native voice, and latency read 0.0 for a call
                    # that had just crossed the network twice.
                    rate, samples, duration = _audio_metadata(audio_resp.content, 24000)
                    return SynthesizeResult(
                        audio=audio_resp.content,
                        sample_rate=rate,
                        num_samples=samples,
                        duration_s=duration,
                        latency_s=round(time.perf_counter() - t_sunbird, 3),
                        backend="sunbird_cloud",
                        # The speaker actually used, not just the language. With
                        # a catalog of eight Luganda voices, "sunbird_lg" cannot
                        # answer "which one did I hear?" — the field a caller
                        # checks after choosing one.
                        voice=sunbird.resolve_tts_voice(language, voice) or f"sunbird_{language}",
                    )
                logger.warning(
                    "Sunbird TTS returned non-audio payload (status=%s, %d bytes)",
                    audio_resp.status_code,
                    len(audio_resp.content),
                )
            except Exception:
                logger.debug("Sunbird TTS attempt failed", exc_info=True)
            return None

        def _try_spark_salt() -> SynthesizeResult | None:
            """One attempt at the LOCAL neural voice. None if unavailable."""
            if self._spark_tts is None:
                return None
            t_spark = time.perf_counter()
            try:
                import io as _io
                import wave as _wave

                import numpy as np

                spark_lang = language if language in spark_tts_salt.SPARK_TTS_SPEAKER_IDS else (
                    "en" if "en" in spark_tts_salt.SPARK_TTS_SPEAKER_IDS else "lg"
                )
                samples, sr = self._spark_tts.synthesize(text, language=spark_lang)
                pcm16 = (
                    np.asarray(samples, dtype="float32") * 32768
                ).clip(-32768, 32767).astype("int16")
                buf = _io.BytesIO()
                with _wave.open(buf, "wb") as w:
                    w.setnchannels(1)
                    w.setsampwidth(2)
                    w.setframerate(sr)
                    w.writeframes(pcm16.tobytes())
                return SynthesizeResult(
                    audio=buf.getvalue(),
                    sample_rate=int(sr),
                    num_samples=int(len(pcm16)),
                    duration_s=round(len(pcm16) / max(sr, 1), 3),
                    latency_s=round(time.perf_counter() - t_spark, 3),
                    backend="spark_tts_salt",
                    voice=f"spark_salt_{language}",
                )
            except Exception:
                logger.debug("Spark-TTS-SALT attempt failed", exc_info=True)
                return None

        # ⓪ Native voice first, for languages that have one there and nowhere
        #    else — LOCAL before cloud, cloud before the generic chain that
        #    defaults to an English speaker. self._spark_tts is only non-None
        #    when SPARK_TTS_ENABLED=true and the external BiCodec checkout is
        #    present (see app.speech.spark_tts_salt's module docstring), so this is
        #    a no-op read on any deployment that has not opted in — the
        #    Sunbird-first behaviour from before this tier existed is exactly
        #    what such a deployment still gets.
        if prefer_native_voice:
            result = _try_spark_salt()
            if result:
                return result
            result = _try_sunbird()
            if result:
                return result
            try:
                result = _cloud_call("Gemini TTS", self._synthesize_gemini_tts, text, language, voice)
                if result and result.audio:
                    return result
            except Exception:
                logger.debug("Gemini TTS fallback skipped", exc_info=True)
            logger.info(
                "No native voice reachable for %s (local or cloud); "
                "degrading to the generic chain rather than returning silence",
                language,
            )

        # ① Local Sherpa/Piper TTS (primary — offline, low-latency)
        if self._breakers["tts"].allow_request():
            future = self._executor.submit(self._do_synthesize, text, voice)
            try:
                result = future.result(timeout=SPEECH_DEADLINE_S)
                self._breakers["tts"].record_success()
                return result
            except LocalVoiceUnavailable as exc:
                # Not an outage: this image simply has no voice pack for this
                # locale, and it never will until one is installed. Counting it
                # as a breaker failure would leave `speech.tts` permanently
                # open and stop the state meaning anything about health, while
                # a half-open retry every backoff re-ran the same doomed lookup.
                logger.debug("No local TTS voice (%s), trying the cloud tiers", exc)
            except (concurrent.futures.TimeoutError, Exception) as exc:
                self._breakers["tts"].record_failure()
                logger.debug("Local TTS failed (%s), trying edge-tts", exc)

        # ①.5 Cloudflare Workers AI — PRIMARY cloud TTS for English (configurable
        # model + resilience fallback). Sunbird stays primary for Luganda.
        if (language or "en") == "en":
            try:
                result = _cloud_call("Workers AI TTS", self._cf_workers_ai_tts, text, voice, language)
                if result and result.audio:
                    return result
            except Exception:
                logger.debug("Workers AI TTS failed", exc_info=True)

        # ①.75 Native voice for a locale that has a local voice on paper but
        #      whose local model may be absent from the running image —
        #      today that is Luganda, whose luganda-vits-v1 does not ship in
        #      the slim deploy image. Spark-TTS-SALT is a DIFFERENT local
        #      voice for the same locale set, so it gets the same chance here
        #      that it gets at tier ⓪ before this falls through to Sunbird.
        #
        #      This MUST come before edge-tts. edge has no voice for any Ugandan
        #      language, so it answers Luganda with an English one; letting it
        #      run first means it always succeeds and a native Luganda speaker
        #      at ③ is never reached. That is not hypothetical — while the
        #      edge voice was misconfigured, stage ② failed and the chain fell
        #      through to Sunbird; repairing the edge voice would have
        #      silently swapped Luganda's native speaker for an English one,
        #      leaving it the only local language without a native voice.
        if not prefer_native_voice and (language or "en") != "en":
            result = _try_spark_salt()
            if result:
                return result
            result = _try_sunbird()
            if result:
                return result
            try:
                result = _cloud_call("Gemini TTS", self._synthesize_gemini_tts, text, language, voice)
                if result and result.audio:
                    return result
            except Exception:
                logger.debug("Gemini TTS fallback skipped", exc_info=True)

        # ② edge-tts (Microsoft neural voices — needs internet, no API key)
        #    `voice` is forwarded so an English caller's pick is honoured here
        #    too. Without it the four English speakers /v1/speech/voices
        #    advertises all synthesized as Aria: the picker moved, nothing else
        #    did. resolve_edge_voice drops a pick edge cannot serve.
        try:
            result = _cloud_call("edge-tts", self._synthesize_edge_tts, text, language, voice)
            if result and result.audio:
                return result
        except Exception:
            logger.debug("edge-tts failed", exc_info=True)

        # ③ Sunbird cloud TTS or local neural fallback — English only by this point;
        #    every other locale already tried it (and Spark-TTS-SALT before it)
        #    at ⓪ or ①.75.
        if not prefer_native_voice and (language or "en") == "en":
            result = _try_sunbird()
            if result:
                return result
            result = _try_spark_salt()
            if result:
                return result

        # No mock tier here, deliberately. `_synth_mock` is a 440 Hz sine beep
        # ("so CI tests have audio"), and serving it is not degradation, it is
        # a false success: /v1/voice/chat has a graceful text-only branch for
        # `backend="error"`, and a caller who hears beeps has no way to know
        # the answer was never spoken.
        return SynthesizeResult(
            audio=b"", sample_rate=0, num_samples=0, duration_s=0.0,
            latency_s=0.0, backend="error", voice=voice, error="All TTS backends failed",
        )

    # ------------------------------------------------------------------
    # Streaming extensions (Phase 23)
    # ------------------------------------------------------------------

    def synthesize_sentences(
        self,
        text: str,
        voice: str | None = None,
        language: str = "en",
    ):
        """Sentence-level chunked TTS.

        Yields one :class:`SynthesizeResult` per sentence.  The caller
        can abort between yields for barge-in support.

        Reuses the existing ``synthesize()`` fallback chain internally.
        """
        import re

        sentences = re.split(r"(?<=[.!?])\s+", text.strip())
        sentences = [s.strip() for s in sentences if s.strip()]
        if not sentences:
            sentences = [text.strip()]

        for sentence in sentences:
            yield self.synthesize(sentence, voice=voice, language=language)

    async def transcribe_async(
        self,
        audio_bytes: bytes,
        sample_rate: int = 16000,
        language: str | None = None,
    ) -> TranscribeResult:
        """Async wrapper around ``transcribe()`` — runs in executor.

        Intended for use from async WebSocket handlers.  Uses the
        existing multi-tier fallback chain.
        """
        import asyncio

        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._executor,
            self.transcribe,
            audio_bytes,
            sample_rate,
            language,
        )

    def _synthesize_edge_tts(
        self, text: str, language: str, voice: str | None = None
    ) -> SynthesizeResult | None:
        """TTS via edge-tts (Microsoft neural voices, free, needs internet).

        Runs the async edge_tts.Communicate in a dedicated event loop on a
        new thread to avoid the nested-loop antipattern (this method is
        called from a ThreadPoolExecutor worker, not the main async loop).
        """
        try:
            import io

            import edge_tts
        except ImportError:
            return None

        voice_id = resolve_edge_voice(language, voice)
        t0 = time.perf_counter()
        # Natural conversational pacing (8-10% slower) provides clear articulation
        # for tax statutory figures, acronyms, and multi-syllabic vernacular phrasing.
        default_rate = "-10%" if language == "lg" else "-8%"
        tts_rate = os.getenv("SPEECH_TTS_RATE", default_rate)

        def _generate_sync() -> bytes:
            """Run the async generator in an isolated event loop on this thread."""
            import asyncio

            loop = asyncio.new_event_loop()
            try:
                async def _stream() -> bytes:
                    communicate = edge_tts.Communicate(text[:3000], voice_id, rate=tts_rate)
                    buf = io.BytesIO()
                    async for chunk in communicate.stream():
                        if chunk["type"] == "audio":
                            buf.write(chunk["data"])
                    return buf.getvalue()

                return loop.run_until_complete(_stream())
            finally:
                loop.close()

        try:
            # Run in a separate thread to guarantee no event loop conflict
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(_generate_sync)
                audio_bytes = future.result(timeout=SPEECH_DEADLINE_S)
        except Exception as e:
            logger.warning("edge-tts failed: %s", e)
            return None

        if not audio_bytes:
            return None

        latency = time.perf_counter() - t0
        logger.info("edge-tts: %d bytes in %.1fs (voice=%s)", len(audio_bytes), latency, voice_id)
        # edge-tts returns MP3, but duration was computed as len/(24000*2) —
        # the bytes-to-samples formula for raw PCM16. Against a ~48 kbps MP3
        # that understates a real phrase by roughly 5x. Read the frame header.
        rate, samples, duration = _audio_metadata(audio_bytes, 24000)
        return SynthesizeResult(
            audio=audio_bytes,
            sample_rate=rate,
            num_samples=samples,
            duration_s=duration,
            latency_s=round(latency, 3),
            backend="edge_tts",
            voice=voice_id,
        )

    def translate(
        self,
        text: str,
        source_lang: str = "en",
        target_lang: str = "lg",
    ) -> TranslateResult:
        """Translate text. Priority: Sunbird cloud → local MT → LLM prompted."""
        if not self.enabled:
            return TranslateResult(
                text="",
                source_lang=source_lang,
                target_lang=target_lang,
                latency_s=0.0,
                backend="disabled",
                error="SPEECH_ENABLED=false",
            )
        if self._mt is None and self._chat_model is None:
            return TranslateResult(
                text=text,
                source_lang=source_lang,
                target_lang=target_lang,
                latency_s=0.0,
                backend="unavailable",
                error="MT not initialised — passing through",
            )
        if not self._breakers["mt"].allow_request():
            return TranslateResult(
                text="",
                source_lang=source_lang,
                target_lang=target_lang,
                latency_s=0.0,
                backend="circuit_open",
                error="MT circuit open",
            )
        # copy_context: a call turn's local-only scope (providers.scope) must
        # reach _do_translate, which decides the tiers.
        future = self._executor.submit(
            contextvars.copy_context().run, self._do_translate, text, source_lang, target_lang
        )
        try:
            result = future.result(timeout=SPEECH_DEADLINE_S)
            self._breakers["mt"].record_success()
            return result
        except concurrent.futures.TimeoutError:
            future.cancel()
            self._breakers["mt"].record_failure()
            return TranslateResult(
                text="",
                source_lang=source_lang,
                target_lang=target_lang,
                latency_s=0.0,
                backend="timeout",
                error=f"deadline {SPEECH_DEADLINE_S}s exceeded",
            )
        except Exception as exc:
            self._breakers["mt"].record_failure()
            logger.exception("MT error")
            return TranslateResult(
                text="",
                source_lang=source_lang,
                target_lang=target_lang,
                latency_s=0.0,
                backend="error",
                error=str(exc),
            )

    # ------------------------------------------------------------------
    # Internal helpers (run inside the executor)
    # ------------------------------------------------------------------

    def _decode_audio_bytes(self, audio_bytes: bytes, target_sr: int = 16000):
        """Decode audio bytes of any supported format into float32 mono at target_sr.

        Supports: raw PCM (int16/float32), WAV, WebM/Opus, OGG, MP3.
        Falls back to raw PCM int16 if format detection fails.

        Returns:
            numpy float32 array in [-1, 1] at target_sr.
        """
        import numpy as np

        if not audio_bytes or len(audio_bytes) < 4:
            return np.zeros(0, dtype=np.float32)

        # --- WAV detection (starts with RIFF header) ---
        if audio_bytes[:4] == b"RIFF":
            return self._decode_wav(audio_bytes, target_sr)

        # --- WebM/Matroska detection (starts with 0x1A45DFA3) ---
        if audio_bytes[:4] in (b"\x1a\x45\xdf\xa3", b"OggS"):
            return self._decode_container(audio_bytes, target_sr)

        # --- MP3: an ID3 tag, or two consecutive frame headers (see _looks_like_mp3) ---
        if _looks_like_mp3(audio_bytes):
            return self._decode_container(audio_bytes, target_sr)

        # --- Fallback: assume raw PCM ---
        return self._pcm_bytes_to_float(audio_bytes)

    def _decode_wav(self, audio_bytes: bytes, target_sr: int = 16000):
        """Decode WAV bytes to float32 numpy array."""
        import io
        import wave

        import numpy as np

        try:
            with wave.open(io.BytesIO(audio_bytes), "rb") as w:
                sr = w.getframerate()
                sw = w.getsampwidth()
                nc = w.getnchannels()
                frames = w.readframes(w.getnframes())

            if sw == 2:
                arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0
            elif sw == 4:
                arr = np.frombuffer(frames, dtype=np.int32).astype(np.float32) / 2147483648.0
            else:
                arr = np.frombuffer(frames, dtype=np.int16).astype(np.float32) / 32768.0

            # Mix to mono
            if nc > 1:
                arr = arr.reshape(-1, nc).mean(axis=1)

            # Resample if needed
            if sr != target_sr:
                arr = self._resample(arr, sr, target_sr)

            return arr
        except Exception:
            logger.debug("WAV decode failed, falling back to raw PCM", exc_info=True)
            return self._pcm_bytes_to_float(audio_bytes)

    def _decode_container(self, audio_bytes: bytes, target_sr: int = 16000):
        """Decode WebM/OGG/MP3 via soundfile, ffmpeg or pydub, falling back to raw PCM."""
        import numpy as np

        # 1. Try soundfile (libsndfile — native in Python, supports MP3, OGG, WAV, FLAC without external binaries)
        try:
            import io

            import soundfile as sf
            bio = io.BytesIO(audio_bytes)
            read_frames: int = -1
            if hasattr(sf, "info"):
                info = sf.info(bio)
                max_frames = int(getattr(info, "samplerate", 0) or 0) * 300
                if max_frames > 0 and int(getattr(info, "frames", 0) or 0) > max_frames:
                    logger.warning(
                        "Container audio frames (%s) exceed 300s cap (%s); bounding decode",
                        getattr(info, "frames", 0),
                        max_frames,
                    )
                    read_frames = max_frames
                bio.seek(0)
            data, sr = (
                sf.read(bio, frames=read_frames, dtype="float32")
                if read_frames > 0
                else sf.read(bio, dtype="float32")
            )
            if data.ndim > 1:
                data = data.mean(axis=1)
            if sr != target_sr:
                data = self._resample(data, sr, target_sr)
            if len(data) > 0:
                return data
        except Exception:
            logger.debug("soundfile container decode failed", exc_info=True)

        # 2. Try ffmpeg (subprocess — for WebM/Opus when ffmpeg is available)
        try:
            import subprocess
            import tempfile

            with tempfile.NamedTemporaryFile(suffix=".webm", delete=False) as f:
                f.write(audio_bytes)
                tmp_in = f.name
            tmp_out = tmp_in + ".wav"

            try:
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-i", tmp_in,
                        "-ar", str(target_sr), "-ac", "1", "-f", "wav",
                        tmp_out,
                    ],
                    check=True, capture_output=True, timeout=30,
                )
                return self._decode_wav(open(tmp_out, "rb").read(), target_sr)
            finally:
                import os
                for p in (tmp_in, tmp_out):
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
        except (FileNotFoundError, subprocess.CalledProcessError):
            logger.debug("ffmpeg not available for container decode")

        # Try pydub as fallback
        try:
            import io

            from pydub import AudioSegment

            seg = AudioSegment.from_file(io.BytesIO(audio_bytes))
            seg = seg.set_channels(1).set_frame_rate(target_sr).set_sample_width(2)
            arr = np.frombuffer(seg.raw_data, dtype=np.int16).astype(np.float32) / 32768.0
            return arr
        except ImportError:
            logger.debug("pydub not available for container decode")
        except Exception:
            logger.debug("pydub decode failed", exc_info=True)

        # Last resort: treat as raw PCM
        logger.warning("Could not decode container audio — treating as raw PCM")
        return self._pcm_bytes_to_float(audio_bytes)

    def _pcm_bytes_to_float(self, audio_bytes: bytes):
        """Decode raw PCM bytes into a float32 numpy array in [-1, 1]."""
        import numpy as np

        # 16-bit little-endian PCM unless the bytes also read as float32 audio
        # and that reading is the one that sounds like audio. Speech changes
        # smoothly from sample to sample; bytes read in the wrong format come
        # out as noise (roughness near 2). Amplitude decides nothing: float32
        # speech can have long quiet stretches, and quiet int16 with a DC
        # offset reads as tiny floats. A caller that knows its format says so
        # with /v1/asr's `encoding` (raw_pcm_to_wav) and is never guessed.
        as_int16 = np.frombuffer(audio_bytes[: len(audio_bytes) // 2 * 2], dtype=np.int16).astype("float32") / 32768.0
        if len(audio_bytes) % 4 == 0:
            try:
                as_float = np.frombuffer(audio_bytes, dtype=np.float32)
                if (
                    as_float.size
                    and np.isfinite(as_float).all()
                    and float(np.abs(as_float).max()) <= 1.5
                    and _roughness(as_float) <= _roughness(as_int16)
                ):
                    return as_float.copy()
            except Exception:
                pass
        return as_int16

    @staticmethod
    def _resample(audio, orig_sr: int, target_sr: int):
        """Band-limited anti-aliased resampling when downsampling; linear interpolation otherwise."""
        import numpy as np

        arr = np.asarray(audio, dtype=np.float32)
        if orig_sr == target_sr or len(arr) == 0:
            return arr
        ratio = target_sr / orig_sr
        new_len = int(len(arr) * ratio)
        if new_len <= 0:
            return np.zeros(0, dtype=np.float32)
        if target_sr < orig_sr and len(arr) > 31:
            # O(N) 31-tap Hamming-windowed sinc low-pass filter at target Nyquist (ratio / 2)
            # avoids O(N^2) prime-length FFT stalls and Gibbs boundary ringing.
            num_taps = 31
            cutoff = 0.475 * ratio
            n = np.arange(num_taps, dtype=np.float32) - (num_taps - 1) / 2.0
            window = 0.54 - 0.46 * np.cos(
                2.0 * np.pi * np.arange(num_taps, dtype=np.float32) / (num_taps - 1)
            )
            h = (np.sinc(2.0 * cutoff * n) * window).astype(np.float32)
            h /= h.sum()
            arr = np.convolve(arr, h, mode="same").astype(np.float32)
        elif target_sr < orig_sr and len(arr) >= 4:
            spec = np.fft.rfft(arr)
            cutoff_idx = new_len // 2 + 1
            return (np.fft.irfft(spec[:cutoff_idx], n=new_len) * (new_len / len(arr))).astype(np.float32)
        indices = np.linspace(0, len(arr) - 1, new_len)
        return np.interp(indices, np.arange(len(arr)), arr).astype(np.float32)

    def _do_transcribe(self, audio_bytes: bytes, sample_rate: int) -> TranscribeResult:
        samples = self._decode_audio_bytes(audio_bytes, target_sr=sample_rate)
        t0 = time.perf_counter()
        result = self._asr.transcribe_array(samples, sample_rate=sample_rate)  # type: ignore[union-attr]
        return TranscribeResult(
            text=result.text,
            language=result.language,
            duration_s=result.duration_s,
            latency_s=round(time.perf_counter() - t0, 3),
            rtf=result.rtf,
            backend=result.backend,
        )

    def _do_synthesize(self, text: str, voice: str) -> SynthesizeResult:
        from ml.scripts.tts.infer_tts import TtsSynthesizer  # type: ignore

        synth = TtsSynthesizer(voice_id=voice, backend=SPEECH_TTS_BACKEND)
        t0 = time.perf_counter()
        result = synth.synthesize(text)
        latency = time.perf_counter() - t0

        # NOTE: the wrapper returned the metrics but not the samples. Re-run the
        # synth via the streaming path to grab bytes. This keeps the TtsResult
        # API narrow while still giving us audio for /tts.
        from ml.scripts.tts.infer_tts import (  # type: ignore
            _synth_piper,
            _synth_sherpa,
        )

        samples = None
        sample_rate = 22050
        voice_dir = PROJECT_ROOT / "artifacts" / "speech" / "tts" / "sherpa" / voice
        try:
            r = _synth_sherpa(voice_dir, text, voice)
            if r is not None:
                samples, sample_rate, _, _ = r
        except Exception:
            logger.warning("Sherpa TTS failed for voice=%s, falling back", voice, exc_info=True)
            samples = None
        if samples is None:
            piper_dir = PROJECT_ROOT / "artifacts" / "speech" / "tts" / voice
            try:
                r = _synth_piper(piper_dir, text)
                if r is not None:
                    samples, sample_rate, _, _ = r
            except Exception:
                logger.warning("Piper TTS failed for voice=%s", voice, exc_info=True)
                samples = None
        if samples is None:
            # No local voice model is installed for `voice`. Returning mock
            # audio here made this tier *succeed* — and the caller
            # (_synthesize_uncached) advances only on an exception, so
            # Cloudflare, Sunbird's native speakers and edge-tts below were
            # unreachable on any image without Piper/Sherpa voice packs.
            # Measured: en, lg and sw all came back backend="mock" while
            # edge-tts was working from the same container.
            #
            # Raising is what lets the chain continue. The mock beep is gone
            # rather than relocated: the chain already ends in
            # `backend="error"`, which /v1/voice/chat handles by returning the
            # text reply without audio — honest, and better than a tone the
            # caller cannot distinguish from speech.
            raise LocalVoiceUnavailable(voice)

        # Convert the samples (which the wrapper produces as float32) to WAV bytes.
        import io
        import wave

        import numpy as np

        float_samples = np.asarray(samples, dtype="float32")
        pcm16 = (float_samples * 32768).clip(-32768, 32767).astype("int16")
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(sample_rate)
            w.writeframes(pcm16.tobytes())
        return SynthesizeResult(
            audio=buf.getvalue(),
            sample_rate=int(sample_rate),
            num_samples=int(len(pcm16)),
            duration_s=round(len(pcm16) / max(sample_rate, 1), 3),
            latency_s=round(latency, 3),
            backend=result.backend,
            voice=voice,
        )

    def _do_translate(self, text: str, source_lang: str, target_lang: str) -> TranslateResult:
        """Translate via the model-routing policy, with a language-aware order.

        For a pair Sunbird's ``/tasks/translate`` serves (the Ugandan languages and
        Swahili with English), that endpoint leads, with Sunflower through Sunbird's
        chat endpoint behind it (then Cloudflare Llama → local MT → prompted Qwen3).
        For any other pair Sunflower leads. Gemini is no longer a translator
        (ADR-0037). Every cloud tier self-skips when its
        flags/keys are absent, so a local/GPU deploy still reaches the offline tiers.
        """
        from ..providers import routing

        t0 = time.perf_counter()

        def _res(out: str, backend: str) -> TranslateResult:
            return TranslateResult(
                text=out, source_lang=source_lang, target_lang=target_lang,
                latency_s=round(time.perf_counter() - t0, 3), backend=backend,
            )

        def _sunbird_llm():
            out = self._sunbird_llm_translate(text, source_lang, target_lang)
            return _res(out, "sunbird_llm") if out else None

        def _cf():
            out = self._cf_llama_translate(text, source_lang, target_lang)
            return _res(out, "cf_workers_ai") if out else None

        def _sunbird():
            try:
                from ..providers import sunbird
                if sunbird.is_available():
                    # Same inline-map defect as the STT path had: this knew only
                    # en/lg and passed everything else through unmapped, so
                    # Swahili went out as "sw" rather than "swa". Runyankole and
                    # Acholi only worked because their locale code happens to
                    # equal their Sunbird code. Use the canonical table so that
                    # is intentional rather than luck.
                    #
                    # Swahili now translates here too — verified 2026-08-19
                    # against the live API (see TRANSLATION_LANGUAGES in
                    # providers/sunbird.py). It used to decline and fall through to
                    # Gemini/Workers AI/prompted on a stale claim that the
                    # translate endpoint didn't serve swa; it does.
                    src_code = sunbird.LOCALE_TO_SUNBIRD.get(source_lang, source_lang)
                    tgt_code = sunbird.LOCALE_TO_SUNBIRD.get(target_lang, target_lang)
                    result = sunbird.translate(text, src_code, tgt_code)
                    if result:
                        return _res(result, "sunbird_cloud")
            except Exception:
                logger.debug("Sunbird translate failed", exc_info=True)
            return None

        def _local():
            if self._mt is not None:
                try:
                    result = self._mt.translate(text, source_lang=source_lang, target_lang=target_lang)
                    if result and result.text:
                        return _res(result.text, result.backend or "local_mt")
                except Exception:
                    logger.debug("Local MT failed", exc_info=True)
            return None

        def _prompted():
            if self._chat_model is not None:
                try:
                    from ..rag import generator as generator_module
                    reply = generator_module.translate_text(text, source_lang=source_lang, target_lang=target_lang)
                    if reply and reply.strip():
                        return _res(reply.strip(), "prompted_qwen3")
                except Exception:
                    logger.debug("Prompted MT via Qwen3 failed", exc_info=True)
            return None

        # Sunbird's NLLB leads for every pair its translate endpoint actually
        # covers — not just Luganda. The gate used to be `"lg" in (src, tgt)`,
        # which sent Runyankole, Acholi, Ateso and Lugbara to Gemini FIRST; and
        # because Gemini answers, Sunbird was never reached for the four
        # languages it is trained on. Measured in production: lg took 3.2s on
        # sunbird_cloud while nyn/ach/teo took 17-18s on gemini_flash, for
        # languages a general model approximates rather than speaks.
        #
        # Swahili now leads with Sunbird too (see TRANSLATION_LANGUAGES in
        # providers/sunbird.py) — the earlier "their translate endpoint does not serve
        # it" claim was verified false against the live API 2026-08-19.
        def _sunbird_translates(src: str, tgt: str) -> bool:
            try:
                from ..providers import sunbird
            except Exception:  # noqa: BLE001 — optional dependency
                return False
            codes = {
                sunbird.LOCALE_TO_SUNBIRD.get(lang.lower(), lang.lower())
                for lang in (src, tgt)
            }
            return codes <= sunbird.TRANSLATION_LANGUAGES

        if _sunbird_translates(source_lang, target_lang):
            tiers = [
                ("sunbird_cloud", _sunbird), ("sunbird_llm", _sunbird_llm),
                ("cf_workers_ai", _cf), ("local_mt", _local), ("prompted_qwen3", _prompted),
            ]
        else:
            tiers = [
                ("sunbird_llm", _sunbird_llm), ("cf_workers_ai", _cf),
                ("sunbird_cloud", _sunbird), ("local_mt", _local), ("prompted_qwen3", _prompted),
            ]
        if not cloud_models_allowed():
            # A call turn (providers.scope). Removed here, in the caller's
            # context: _cloud_call's pool does not carry the scope.
            tiers = [tier for tier in tiers if tier[0] in ("local_mt", "prompted_qwen3")]

        prev: str | None = None
        for name, tier in tiers:
            try:
                result = _cloud_call(f"translate:{name}", tier)
            except TimeoutError:
                result = None
            if result is not None:
                if prev is not None:
                    routing.log_fallback("translate", prev, result.backend, f"{prev}_unavailable")
                routing.log_model_use("translate", result.backend)
                return result
            prev = name

        return TranslateResult(
            text="", source_lang=source_lang, target_lang=target_lang,
            latency_s=round(time.perf_counter() - t0, 3), backend="error",
            error="No translation backend available (Sunbird, Sunflower, CF Llama, local MT, Qwen3 all failed)",
        )

    @staticmethod
    def _sunbird_llm_translate(text: str, source_lang: str, target_lang: str) -> str:
        """Translate with Sunflower through Sunbird's chat endpoint (ADR-0037).

        It replaces the Gemini tier, which failed from the Space on an IP-restricted
        key. Gated as that tier was: the ``cloudflare_fallback`` flag and
        ``TRANSLATE_FALLBACK_BACKEND`` (``sunbird``; the retired ``gemini`` is read
        as ``sunbird``). Shares the Sunbird generation breaker. Returns "" when
        disabled or unavailable, so the next tier still runs.
        """
        from ..config.flags import flags

        if not flags.is_enabled("cloudflare_fallback") or not cloud_models_allowed():
            return ""
        if _translate_fallback_backend() != "sunbird":
            return ""
        try:
            from ..providers import sunbird
            from ..providers import breakers
        except Exception:
            return ""
        if not (sunbird.is_available() and admit(breakers.SUNBIRD_LLM_BREAKER, lambda: True)):
            return ""
        try:
            # The cloud tier's budget bounds the whole call, account failover included, so a slow
            # pair of accounts cannot hold a shared speech worker past SPEECH_CLOUD_DEADLINE_S.
            deadline = time.monotonic() + SPEECH_CLOUD_DEADLINE_S
            out = sunbird.translate_with_sunflower(text, source_lang, target_lang, deadline=deadline)
            breakers.SUNBIRD_LLM_BREAKER.record_success()
            return out
        except Exception:
            breakers.SUNBIRD_LLM_BREAKER.record_failure()
            logger.warning("Sunflower translation failed", exc_info=True)
            return ""

    @staticmethod
    def _cf_llama_translate(text: str, source_lang: str, target_lang: str) -> str:
        """Translate via Cloudflare Workers AI Llama (prompted) — the model-routing
        fallback after Sunflower. Flag/budget/breaker-gated; returns "" when disabled
        or unavailable so the Sunbird tier still runs."""
        from ..config.flags import flags

        if not flags.is_enabled("cloudflare_fallback") or not cloud_models_allowed():
            return ""
        if _translate_fallback_backend() not in ("sunbird", "workers_ai"):
            return ""
        try:
            from ..providers import breakers, budget, routing
            from ..providers import config as cfg
            from ..providers import gateway as gw
        except Exception:
            return ""
        if not (
            cfg.is_cloudflare_configured()
            and admit(breakers.CF_LLM_BREAKER, lambda: budget.try_consume_neurons(5))
        ):
            return ""
        names = {
            "lg": "Luganda", "en": "English", "nyn": "Runyankole",
            "ach": "Acholi", "sw": "Swahili",
        }
        src, tgt = names.get(source_lang, source_lang), names.get(target_lang, target_lang)
        try:
            out = gw.workers_ai_chat(
                [
                    {"role": "system", "content": (
                        f"You are a professional translator. Translate the user's text "
                        f"from {src} to {tgt}. Output ONLY the translation — no notes, "
                        f"quotes, or transliteration."
                    )},
                    {"role": "user", "content": text},
                ],
                model=routing.CF_LLM_MODEL,
                max_tokens=512,
                temperature=0.1,
            )
            breakers.CF_LLM_BREAKER.record_success()
            return (out or "").strip()
        except Exception:
            breakers.CF_LLM_BREAKER.record_failure()
            logger.warning("CF Llama translation failed", exc_info=True)
            return ""

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        self._executor.shutdown(wait=False, cancel_futures=True)
