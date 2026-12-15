"""Sunflower Pocket TTS ONNX runtime used by the HF Space and Compose images.

The weights and the small set of licensed voice prompts are baked into the
image at build time. Runtime inference is offline through sherpa-onnx; this
module never fetches model files from Hugging Face.
"""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

MODEL_ID = "Sunbird/sunflower-pocket-tts-multilingual-onnx"
MODEL_DIR = Path(
    os.getenv("POCKET_TTS_MODEL_DIR", "/app/models/sunflower-pocket-tts-multilingual-onnx")
).expanduser()
ENABLED = os.getenv("POCKET_TTS_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}
NUM_THREADS = max(1, int(os.getenv("POCKET_TTS_NUM_THREADS", "2")))
MAX_FRAMES = max(32, int(os.getenv("POCKET_TTS_MAX_FRAMES", "375")))
VARIANT = os.getenv("POCKET_TTS_VARIANT", "int8").strip().lower()

# Keep one reviewed default prompt per UI locale in the image. The ids match
# the choices returned by /v1/speech/voices and never accept arbitrary paths.
_VOICES: dict[str, tuple[str, str]] = {
    "en": ("eng", "Grace"),
    "lg": ("lug", "Namuli"),
    "sw": ("swa", "Amina"),
    "nyn": ("nyn", "Grace"),
    "ach": ("ach", "Akello"),
}
_VOICE_IDS = {f"pocket:{locale}:{name}": (locale, language_dir, name)
              for locale, (language_dir, name) in _VOICES.items()}

_engine: Any | None = None
_engine_lock = threading.Lock()
_inference_lock = threading.Lock()
_voice_cache: dict[str, tuple[Any, int]] = {}


class PocketTtsUnavailable(RuntimeError):
    """The embedded Pocket TTS model is disabled, incomplete, or failed."""


def is_enabled() -> bool:
    return ENABLED


def is_available() -> bool:
    """Whether all inference graphs and the default voice prompts are baked in."""
    if not ENABLED:
        return False
    required = (
        MODEL_DIR / VARIANT / "flow_lm_flow.onnx",
        MODEL_DIR / VARIANT / "flow_lm_main.onnx",
        MODEL_DIR / VARIANT / "mimi_encoder.onnx",
        MODEL_DIR / VARIANT / "mimi_decoder.onnx",
        MODEL_DIR / VARIANT / "text_conditioner.onnx",
        MODEL_DIR / "vocab.json",
        MODEL_DIR / "token_scores.json",
    )
    return all(path.is_file() for path in required) and all(
        (MODEL_DIR / "voices" / folder / f"{name}.wav").is_file()
        for folder, name in _VOICES.values()
    )


def default_voice_id(locale: str) -> str | None:
    locale = (locale or "en").strip().lower()
    return f"pocket:{locale}:{_VOICES[locale][1]}" if locale in _VOICES else None


def catalog_entry(locale: str) -> dict[str, Any] | None:
    voice_id = default_voice_id(locale)
    if voice_id is None or not ENABLED:
        return None
    return {
        "id": voice_id,
        "provider": "sunflower_pocket_tts",
        "native": True,
        "default": True,
        "available": is_available(),
    }


def _selected_voice(locale: str, voice: str | None) -> tuple[str, str, str]:
    locale = (locale or "en").strip().lower()
    if voice and voice in _VOICE_IDS and _VOICE_IDS[voice][0] == locale:
        return _VOICE_IDS[voice]
    if locale not in _VOICES:
        locale = "en"
    language_dir, name = _VOICES[locale]
    return locale, language_dir, name


def _load_engine() -> Any:
    global _engine
    if _engine is not None:
        return _engine
    with _engine_lock:
        if _engine is not None:
            return _engine
        if not is_available():
            raise PocketTtsUnavailable(f"embedded model files are missing under {MODEL_DIR}")

        try:
            import sherpa_onnx
        except ImportError as exc:
            raise PocketTtsUnavailable("sherpa-onnx is not installed") from exc

        graph_dir = MODEL_DIR / VARIANT
        pocket = sherpa_onnx.OfflineTtsPocketModelConfig(
            lm_flow=str(graph_dir / "flow_lm_flow.onnx"),
            lm_main=str(graph_dir / "flow_lm_main.onnx"),
            encoder=str(graph_dir / "mimi_encoder.onnx"),
            decoder=str(graph_dir / "mimi_decoder.onnx"),
            text_conditioner=str(graph_dir / "text_conditioner.onnx"),
            vocab_json=str(MODEL_DIR / "vocab.json"),
            token_scores_json=str(MODEL_DIR / "token_scores.json"),
        )
        model = sherpa_onnx.OfflineTtsModelConfig(
            pocket=pocket,
            num_threads=NUM_THREADS,
            provider="cpu",
        )
        _engine = sherpa_onnx.OfflineTts(
            sherpa_onnx.OfflineTtsConfig(
                model=model,
                max_num_sentences=1,
                silence_scale=1.0,
            )
        )
        logger.info("Loaded %s from %s using %d CPU threads", MODEL_ID, MODEL_DIR, NUM_THREADS)
        return _engine


def synthesize(text: str, locale: str = "en", voice: str | None = None) -> tuple[Any, int, str]:
    """Return float32 mono samples, sample rate and the resolved voice id."""
    if not ENABLED:
        raise PocketTtsUnavailable("POCKET_TTS_ENABLED is false")
    if not text or not text.strip():
        raise PocketTtsUnavailable("text is empty")

    selected_locale, language_dir, name = _selected_voice(locale, voice)
    voice_id = f"pocket:{selected_locale}:{name}"
    voice_path = MODEL_DIR / "voices" / language_dir / f"{name}.wav"
    if not voice_path.is_file():
        raise PocketTtsUnavailable(f"embedded voice prompt is missing for {selected_locale}")

    try:
        import numpy as np
        import sherpa_onnx
        import soundfile as sf

        engine = _load_engine()
        if voice_id not in _voice_cache:
            samples, sample_rate = sf.read(voice_path, dtype="float32")
            _voice_cache[voice_id] = (np.asarray(samples, dtype="float32"), int(sample_rate))
        reference_audio, reference_sample_rate = _voice_cache[voice_id]

        generation = sherpa_onnx.GenerationConfig()
        generation.reference_audio = reference_audio.tolist()
        generation.reference_sample_rate = reference_sample_rate
        generation.num_steps = 1
        generation.extra = {
            "temperature": "0.3",
            "frames_after_eos": "3",
            "max_frames": str(MAX_FRAMES),
        }
        # The native handle owns reusable state; serialize calls within each
        # worker so concurrent requests cannot share that mutable state.
        with _inference_lock:
            audio = engine.generate(text.strip(), generation)
        result = np.asarray(audio.samples, dtype="float32")
        if result.size == 0 or audio.sample_rate <= 0:
            raise PocketTtsUnavailable("model returned empty audio")
        return result, int(audio.sample_rate), voice_id
    except PocketTtsUnavailable:
        raise
    except Exception as exc:
        raise PocketTtsUnavailable(f"sherpa-onnx inference failed: {exc}") from exc
