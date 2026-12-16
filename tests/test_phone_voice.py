"""Voice on the phone: its recording is transcribed on this computer, not by Apple or Google."""

from __future__ import annotations

import io
import math
import struct
import wave
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from core.config import Config
from core.gateway.app import create_app
from core.gateway.auth import read_token
from core.voice import listen



def _whisper_loads() -> bool:
    try:
        import faster_whisper  # noqa: F401
    except ImportError:  # also when installed but its engine cannot load, as on CI's Linux
        return False
    return True


needs_whisper = pytest.mark.skipif(not _whisper_loads(), reason="faster-whisper cannot load here")


def _wav(seconds: float = 0.5, rate: int = 44_100) -> bytes:
    """A real recording at a rate the phone might use, so the resampling is exercised."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        n = int(seconds * rate)
        w.writeframes(b"".join(struct.pack("<h", int(8000 * math.sin(i / 20))) for i in range(n)))
    return out.getvalue()


class _Fake:
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.got: Any = None

    def transcribe(self, audio: Any) -> listen.Transcript:
        self.got = audio
        return listen.Transcript(text="what time is it", language="hi", confidence=0.99)


@needs_whisper
def test_a_recording_is_decoded_to_whisper_input() -> None:
    fake = _Fake()
    heard = listen.transcribe_recording(fake, _wav())
    assert heard.text == "what time is it"
    assert abs(len(fake.got) - listen.SAMPLE_RATE // 2) < 200  # resampled to 16 kHz


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):  # noqa: ANN201
    monkeypatch.delenv("MIKEY_WORKSPACE", raising=False)
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    monkeypatch.setenv("MIKEY_VECTORS", "0")
    monkeypatch.setenv("MIKEY_PROACTIVE", "0")
    monkeypatch.setattr(listen, "WhisperTranscriber", _Fake)
    config = Config()
    with TestClient(create_app(config)) as c:
        c.headers["Authorization"] = f"Bearer {read_token(config)}"
        yield c


@needs_whisper
def test_the_phone_gets_text_and_language(client: TestClient) -> None:
    resp = client.post("/v1/voice/hear", content=_wav(), headers={"Content-Type": "audio/wav"})
    assert resp.status_code == 200
    assert resp.json() == {"text": "what time is it", "language": "hi"}


@needs_whisper
def test_junk_and_empty_recordings_are_refused(client: TestClient) -> None:
    assert client.post("/v1/voice/hear", content=b"").status_code == 422
    assert client.post("/v1/voice/hear", content=b"not audio at all").status_code == 422


def test_hearing_needs_the_token(client: TestClient) -> None:
    del client.headers["Authorization"]
    assert client.post("/v1/voice/hear", content=_wav()).status_code == 401


class _Voice:
    """Stands in for the configured voice; records what it was asked to say."""

    def __init__(self) -> None:
        self.said: list[tuple[str, Any, str]] = []

    def speaks(self, language: str, *, private: bool = False) -> bool:
        return not private  # like the neural voice: no Hindi on the on-device one

    def render(self, text: str, tier: Any, language: str) -> bytes:
        self.said.append((text, tier, language))
        return b"ID3fake-mp3"


def test_the_phone_hears_the_computers_voice(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.events.schema import Tier
    from core.voice import synth

    voice = _Voice()
    monkeypatch.setattr(synth, "make_synth", lambda kind, name="": voice)
    hindi = {"text": "It is **six**.", "spoken": "छह बजे हैं।", "spoken_language": "hi", "tier": "T1"}
    resp = client.post("/v1/voice/say", json=hindi)
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "audio/mpeg"
    assert voice.said[-1] == ("छह बजे हैं।", Tier.T1, "hi")

    # A private answer never reaches a cloud voice: English, on-device tier.
    client.post("/v1/voice/say", json={**hindi, "tier": "T0"})
    text, tier, language = voice.said[-1]
    assert (tier, language) == (Tier.T0, "en") and "**" not in text


def test_voice_off_is_said_plainly(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from core.voice import synth

    monkeypatch.setattr(synth, "make_synth", lambda kind, name="": None)
    assert client.post("/v1/voice/say", json={"text": "hi"}).status_code == 503


def test_with_the_phone_app_paired_it_is_ready_to_hear_from_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from core.events.store import EventStore
    from core.gateway.devices import DeviceRegistry
    from core.storage.db import Database

    loaded = threading.Event()
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    monkeypatch.setenv("MIKEY_PROACTIVE", "0")
    monkeypatch.setattr(listen.WhisperTranscriber, "load", lambda self: loaded.set())
    config = Config()
    config.ensure_dirs()
    DeviceRegistry(EventStore(Database(config.db_path)), config.device_id).enrol("android-app")
    with TestClient(create_app(config)) as c:
        assert loaded.wait(5)
        c.headers["Authorization"] = f"Bearer {read_token(config)}"
        assert c.post("/v1/ready?voice=true").json() == {"ok": True}
