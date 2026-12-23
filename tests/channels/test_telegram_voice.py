"""German voice notes for Telegram: transcription in, voice reply out.

Models are simulated (no download, no network); the OGG/Opus encoder runs
for real when PyAV is installed. Placeholder IDs only.
"""

from __future__ import annotations

import asyncio
import io
import math
import struct
import wave
from types import SimpleNamespace

import pytest

from openjarvis.channels.telegram import TelegramChannel
from openjarvis.channels.telegram_voice import (
    PiperTTS,
    TelegramVoice,
    spoken_text,
    voice_enabled,
)

ALLOWED = "5550001111"


def _wav(seconds=0.5, rate=22050) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(
            b"".join(
                struct.pack("<h", int(8000 * math.sin(2 * math.pi * 440 * i / rate)))
                for i in range(int(seconds * rate))
            )
        )
    return buf.getvalue()


class TestHelpers:
    def test_spoken_text_strips_markdown_and_cuts_at_sentence(self):
        text = "**Hallo Sebastian!** Siehe [Link](https://x.y). " + "Satz eins. " * 80
        out = spoken_text(text, limit=120)
        assert "**" not in out and "https" not in out and "Link" in out
        assert len(out) <= 122 and out.endswith("…")

    @pytest.mark.parametrize(
        ("value", "on"), [("1", True), ("on", True), ("", False), ("0", False)]
    )
    def test_opt_in(self, monkeypatch, value, on):
        monkeypatch.setenv("OPENJARVIS_VOICE", value)
        assert voice_enabled() is on

    def test_from_env_off_by_default(self, monkeypatch, tmp_path):
        monkeypatch.delenv("OPENJARVIS_VOICE", raising=False)
        assert TelegramVoice.from_env(tmp_path) is None

    def test_invalid_voice_name_rejected(self, tmp_path):
        with pytest.raises(ValueError):
            PiperTTS("../../etc/passwd", tmp_path)

    def test_wav_to_ogg_opus_real_encoder(self):
        av = pytest.importorskip("av")
        from openjarvis.channels.telegram_voice import wav_to_ogg_opus

        ogg = wav_to_ogg_opus(_wav())
        assert ogg[:4] == b"OggS"
        container = av.open(io.BytesIO(ogg))
        assert container.streams.audio[0].codec_context.name == "opus"
        assert 0.3 < float(container.duration) / 1_000_000 < 0.8


class TestTelegramVoice:
    def test_transcribe_and_limits(self):
        v = TelegramVoice(transcribe=lambda b: " Hallo Jarvis ", max_bytes=10)
        assert v.transcribe(b"ogg") == "Hallo Jarvis"
        assert v.transcribe(b"x" * 11) is None
        assert v.accepts(120, 10) and not v.accepts(121, 10) and not v.accepts(5, 11)

    def test_failures_return_none(self):
        def boom(_):
            raise RuntimeError("model")

        v = TelegramVoice(transcribe=boom, synthesize_wav=boom)
        assert v.transcribe(b"ogg") is None and v.synthesize_ogg("Hallo") is None
        assert TelegramVoice().synthesize_ogg("Hallo") is None

    def test_synthesis_uses_spoken_text(self):
        seen = []
        v = TelegramVoice(
            synthesize_wav=lambda t: seen.append(t) or b"wav",
            encode_ogg=lambda w: b"OggS" + w,
        )
        assert v.synthesize_ogg("**Guten Morgen, Sebastian!**") == b"OggSwav"
        assert seen == ["Guten Morgen, Sebastian!"]


def _channel(voice, monkeypatch):
    ch = TelegramChannel(bot_token="0:placeholder", allowed_chat_ids=ALLOWED)
    ch.set_voice(voice)
    posts = []

    class Resp:
        status_code = 200
        text = "{}"

        def json(self):
            return {"ok": True}

    def fake_post(url, **kw):
        posts.append((url.rsplit("/", 1)[-1], kw))
        return Resp()

    monkeypatch.setattr("httpx.post", fake_post)
    return ch, posts


class TestSend:
    def test_voice_reply_after_text(self, monkeypatch):
        voice = TelegramVoice(
            synthesize_wav=lambda t: b"w", encode_ogg=lambda w: b"OggS"
        )
        ch, posts = _channel(voice, monkeypatch)
        assert ch.send(ALLOWED, "Hallo Sebastian", metadata={"reply_as_voice": True})
        assert [p[0] for p in posts] == ["sendMessage", "sendVoice"]
        assert posts[1][1]["files"]["voice"][1] == b"OggS"

    def test_text_only_without_flag_or_voice(self, monkeypatch):
        ch, posts = _channel(None, monkeypatch)
        ch.send(ALLOWED, "Hallo", metadata={"reply_as_voice": True})
        voice = TelegramVoice(synthesize_wav=lambda t: b"w", encode_ogg=lambda w: b"O")
        ch.set_voice(voice)
        ch.send(ALLOWED, "Hallo")
        assert [p[0] for p in posts] == ["sendMessage", "sendMessage"]

    def test_failed_synthesis_keeps_text(self, monkeypatch):
        voice = TelegramVoice(synthesize_wav=lambda t: (_ for _ in ()).throw(OSError()))
        ch, posts = _channel(voice, monkeypatch)
        assert ch.send(ALLOWED, "Hallo", metadata={"reply_as_voice": True})
        assert [p[0] for p in posts] == ["sendMessage"]


class _File:
    def __init__(self, data):
        self.data = data

    async def download_as_bytearray(self):
        return bytearray(self.data)


def _voice_msg(duration=5, size=1000, chat=ALLOWED, data=b"ogg"):
    downloads = []

    async def get_file():
        downloads.append(1)
        return _File(data)

    media = SimpleNamespace(duration=duration, file_size=size, get_file=get_file)
    msg = SimpleNamespace(
        voice=media,
        audio=None,
        text=None,
        message_id=7,
        chat=SimpleNamespace(id=int(chat)),
        from_user=SimpleNamespace(id=1),
    )
    return msg, downloads


class TestIncoming:
    def test_voice_to_text(self):
        ch = TelegramChannel(bot_token="0:placeholder", allowed_chat_ids=ALLOWED)
        ch.set_voice(TelegramVoice(transcribe=lambda b: "Wie spät ist es?"))
        msg, downloads = _voice_msg()
        assert asyncio.run(ch._voice_to_text(msg)) == "Wie spät ist es?"
        assert downloads == [1]

    def test_too_long_or_no_voice_is_not_downloaded(self):
        ch = TelegramChannel(bot_token="0:placeholder", allowed_chat_ids=ALLOWED)
        msg, downloads = _voice_msg(duration=600)
        assert asyncio.run(ch._voice_to_text(msg)) is None  # no voice configured
        ch.set_voice(TelegramVoice(transcribe=lambda b: "x"))
        assert asyncio.run(ch._voice_to_text(msg)) is None  # too long
        assert downloads == []


def test_wire_channel_requests_voice_reply_for_voice_input(monkeypatch):
    from openjarvis.system import JarvisSystem

    sent, handlers = [], []
    bridge = SimpleNamespace(
        on_message=handlers.append, send=lambda *a, **k: sent.append((a, k))
    )
    system = JarvisSystem.__new__(JarvisSystem)
    system.session_store = SimpleNamespace(
        get_or_create=lambda *a, **k: SimpleNamespace(messages=[], session_id="s"),
        save_message=lambda *a, **k: None,
    )
    system.agent_name = "simple"
    monkeypatch.setattr(
        system, "ask", lambda *a, **k: {"content": "Antwort"}, raising=False
    )
    system.wire_channel(bridge)
    base = dict(channel="telegram", conversation_id=ALLOWED, sender="u", message_id="1")
    handlers[0](SimpleNamespace(content="Hallo", metadata={"voice": True}, **base))
    handlers[0](SimpleNamespace(content="Hallo", metadata={}, **base))
    assert sent[0][1]["metadata"] == {"reply_as_voice": True, "silent": True}
    assert sent[1][1]["metadata"] == {"silent": True}
