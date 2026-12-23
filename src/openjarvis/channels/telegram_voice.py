"""German voice messages for Telegram, fully offline.

* Speech-to-text: faster-whisper (CPU, int8), language fixed to German.
* Text-to-speech: Piper with a German voice (default
  ``de_DE-thorsten-medium``), encoded as OGG/Opus for Telegram's voice
  bubbles via PyAV.

Opt-in with ``OPENJARVIS_VOICE=1`` and the ``telegram-voice`` extra. Models
load lazily on first use and are cached under ``<config dir>/cache`` (not part
of the encrypted backup). Only voice messages the user sends are processed;
nothing listens to a microphone. Every failure falls back to text.

Sized for small hosts (Render Free: 512 MB RAM, a fraction of a CPU): the
``tiny`` Whisper model by default, one voice job at a time, short limits on
input length and reply length.
"""

from __future__ import annotations

import io
import logging
import os
import re
import threading
import wave
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

MAX_VOICE_SECONDS = 120
MAX_VOICE_BYTES = 2_000_000
MAX_SPOKEN_CHARS = 600
DEFAULT_STT_MODEL = "tiny"
DEFAULT_TTS_VOICE = "de_DE-thorsten-medium"
_VOICE_RE = re.compile(r"^[a-z]{2}_[A-Z]{2}-[a-z0-9_]+-(x_low|low|medium|high)$")
_PIPER_BASE = "https://huggingface.co/rhasspy/piper-voices/resolve/main"


def voice_enabled() -> bool:
    return os.environ.get("OPENJARVIS_VOICE", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


def spoken_text(text: str, limit: int = MAX_SPOKEN_CHARS) -> str:
    """Make a reply speakable: drop Markdown/links, cut at a sentence end."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"https?://\S+", "", text)
    text = re.sub(r"[*_`#>|]+", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return (cut[: end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0]) + " …"


def wav_to_ogg_opus(wav_bytes: bytes) -> bytes:
    """Encode WAV (PCM) as OGG/Opus, the format Telegram voice notes need."""
    import av  # telegram-voice extra

    src = av.open(io.BytesIO(wav_bytes), format="wav")
    out_buf = io.BytesIO()
    dst = av.open(out_buf, mode="w", format="ogg")
    stream = dst.add_stream("libopus", rate=48000)
    stream.bit_rate = 32000
    resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
    for frame in src.decode(audio=0):
        for out in resampler.resample(frame):
            for packet in stream.encode(out):
                dst.mux(packet)
    for out in resampler.resample(None):
        for packet in stream.encode(out):
            dst.mux(packet)
    for packet in stream.encode(None):
        dst.mux(packet)
    dst.close()
    src.close()
    return out_buf.getvalue()


class PiperTTS:
    """Piper voice, downloaded once into the cache directory."""

    def __init__(self, voice: str, cache_dir: Path) -> None:
        if not _VOICE_RE.match(voice):
            raise ValueError("invalid Piper voice name")
        self._voice_name = voice
        self._dir = Path(cache_dir) / "piper"
        self._voice: Any = None

    def _model_path(self) -> Path:
        lang, rest = self._voice_name.split("-", 1)
        speaker, quality = rest.rsplit("-", 1)
        model = self._dir / f"{self._voice_name}.onnx"
        if not model.exists():
            import httpx

            self._dir.mkdir(parents=True, exist_ok=True)
            base = f"{_PIPER_BASE}/{lang[:2]}/{lang}/{speaker}/{quality}"
            for suffix in (".onnx.json", ".onnx"):
                target = self._dir / f"{self._voice_name}{suffix}"
                tmp = target.with_suffix(target.suffix + ".part")
                with httpx.stream(
                    "GET",
                    f"{base}/{self._voice_name}{suffix}",
                    follow_redirects=True,
                    timeout=120,
                ) as resp:
                    resp.raise_for_status()
                    with open(tmp, "wb") as fh:
                        for chunk in resp.iter_bytes():
                            fh.write(chunk)
                tmp.replace(target)
        return model

    def synthesize_wav(self, text: str) -> bytes:
        if self._voice is None:
            from piper import PiperVoice  # telegram-voice extra

            self._voice = PiperVoice.load(str(self._model_path()))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wav:
            self._voice.synthesize_wav(text, wav)
        return buf.getvalue()


class TelegramVoice:
    """Transcribe incoming voice notes and speak replies; text on failure."""

    def __init__(
        self,
        *,
        transcribe: Optional[Callable[[bytes], str]] = None,
        synthesize_wav: Optional[Callable[[str], bytes]] = None,
        encode_ogg: Callable[[bytes], bytes] = wav_to_ogg_opus,
        max_seconds: int = MAX_VOICE_SECONDS,
        max_bytes: int = MAX_VOICE_BYTES,
    ) -> None:
        self._transcribe = transcribe
        self._synthesize_wav = synthesize_wav
        self._encode_ogg = encode_ogg
        self.max_seconds = max_seconds
        self.max_bytes = max_bytes
        # One voice job at a time keeps peak RAM/CPU predictable.
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, cache_dir: Path) -> Optional["TelegramVoice"]:
        """Build from environment, or ``None`` when voice is switched off."""
        if not voice_enabled():
            return None
        stt_model = os.environ.get("OPENJARVIS_STT_MODEL", DEFAULT_STT_MODEL)
        tts_voice = os.environ.get("OPENJARVIS_TTS_VOICE", DEFAULT_TTS_VOICE)
        stt: Any = None

        def transcribe(audio: bytes) -> str:
            nonlocal stt
            if stt is None:
                from openjarvis.speech.faster_whisper import FasterWhisperBackend

                stt = FasterWhisperBackend(
                    model_size=stt_model, device="cpu", compute_type="int8"
                )
            return stt.transcribe(audio, format="ogg", language="de").text

        try:
            tts = PiperTTS(tts_voice, Path(cache_dir) / "cache")
        except ValueError:
            logger.warning("OPENJARVIS_TTS_VOICE is invalid; voice replies are off")
            tts = None
        return cls(
            transcribe=transcribe,
            synthesize_wav=tts.synthesize_wav if tts is not None else None,
        )

    @property
    def can_speak(self) -> bool:
        return self._synthesize_wav is not None

    def accepts(self, duration: Optional[int], size: Optional[int]) -> bool:
        return (duration or 0) <= self.max_seconds and (size or 0) <= self.max_bytes

    def transcribe(self, ogg: bytes) -> Optional[str]:
        if self._transcribe is None or not ogg or len(ogg) > self.max_bytes:
            return None
        try:
            with self._lock:
                text = (self._transcribe(ogg) or "").strip()
            return text or None
        except Exception as exc:
            logger.warning("Voice transcription failed: %s", type(exc).__name__)
            return None

    def synthesize_ogg(self, text: str) -> Optional[bytes]:
        if self._synthesize_wav is None:
            return None
        speech = spoken_text(text)
        if not speech:
            return None
        try:
            with self._lock:
                return self._encode_ogg(self._synthesize_wav(speech))
        except Exception as exc:
            logger.warning("Voice synthesis failed: %s", type(exc).__name__)
            return None
