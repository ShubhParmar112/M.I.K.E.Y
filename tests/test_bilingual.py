"""Speaking Hindi while writing English.

The requirement: a turn spoken in Hindi is ANSWERED in Hindi out loud, and the
transcript on screen stays English. What is tested here is the seam — the split
between the two renderings, what happens when the model doesn't produce one, and
the fallbacks, because every one of those ends in speaking English rather than
in silence or in Hindi words read by an English voice.
"""

from __future__ import annotations

import pytest

from core.events.schema import Tier
from core.voice.language import (
    SPOKEN_MARKER,
    bilingual_instruction,
    choose_spoken,
    heard_language,
    split_reply,
)
from core.voice.synth import EdgeSynth, LocalSynth, TieredSynth
from core.voice.text import speakable

HINDI = "नमस्ते, मैं ठीक हूँ।"


# --- hearing which language was spoken ----------------------------------------


def test_a_confident_hindi_detection_is_acted_on() -> None:
    assert heard_language("hi", 0.96) == "hi"


def test_an_unsure_detection_stays_with_the_written_language() -> None:
    """A noisy room must not be able to switch the conversation into another
    language. Answering in English is never wrong, only less natural."""
    assert heard_language("hi", 0.31) == "en"


def test_a_language_mikey_cannot_speak_is_ignored() -> None:
    """Whisper reports dozens of languages; being confidently told a mumbled
    English sentence is Welsh must not send the reply off into Welsh."""
    assert heard_language("cy", 0.99) == "en"


def test_english_at_low_confidence_is_still_english() -> None:
    assert heard_language("en", 0.2) == "en"


def test_the_ears_carry_the_detected_language_through() -> None:
    """`Ears` used to return text alone; if it drops the language here, every
    Hindi turn silently becomes an English one at the surface."""
    import numpy as np

    from core.voice.listen import Ears, Microphone, Transcript

    class _Mic(Microphone):
        def record(self, max_wait_s: float = 20.0) -> object:
            return np.zeros((16_000, 1), dtype="float32")  # 1s, long enough to keep

    class _Transcriber:
        def transcribe(self, audio: object) -> Transcript:
            return Transcript(text=HINDI, language="hi", confidence=0.97)

    heard = Ears(_Mic(), _Transcriber()).listen()  # type: ignore[arg-type]

    assert heard.text == HINDI
    assert heard.language == "hi" and heard.confidence == pytest.approx(0.97)


def test_an_english_only_model_can_never_claim_another_language() -> None:
    """Pinning `hi` on a `.en` model would produce confident nonsense rather than
    an error, so the model name wins over the setting."""
    from core.voice.listen import WhisperTranscriber

    assert WhisperTranscriber("tiny.en", language="hi")._language == "en"  # noqa: SLF001
    assert not WhisperTranscriber("tiny.en").multilingual
    assert WhisperTranscriber("small").multilingual


# --- splitting the reply ------------------------------------------------------


def test_a_bilingual_reply_splits_into_screen_and_speech() -> None:
    written, spoken = split_reply(f"The answer is 96.\n{SPOKEN_MARKER}\n{HINDI}")

    assert written == "The answer is 96."
    assert spoken == HINDI


def test_an_ordinary_reply_is_left_exactly_alone() -> None:
    text = "The answer is 96.\n\nWorking: 12 x 8."
    assert split_reply(text) == (text, None)


def test_a_stray_marker_never_reaches_the_screen() -> None:
    """If the model emits a malformed marker, the cost is a lost line — not
    scaffolding printed to the user as if it were part of the answer."""
    written, spoken = split_reply(f"The answer {SPOKEN_MARKER} is 96.")

    assert SPOKEN_MARKER not in written
    assert spoken is None


def test_a_marker_with_nothing_after_it_is_not_a_spoken_reply() -> None:
    written, spoken = split_reply(f"The answer is 96.\n{SPOKEN_MARKER}\n   ")

    assert written == "The answer is 96."
    assert spoken is None


def test_no_instruction_is_added_when_both_languages_match() -> None:
    """A typed English turn must not pay a single extra token for this feature."""
    assert bilingual_instruction("en", "en") == ""


def test_the_instruction_names_both_languages_and_the_marker() -> None:
    instruction = bilingual_instruction("hi", "en")

    assert "Hindi" in instruction and "English" in instruction
    assert SPOKEN_MARKER in instruction


# --- choosing what the voice actually says ------------------------------------


def test_hindi_is_spoken_when_there_is_a_voice_for_it() -> None:
    choice = choose_spoken(written="The answer is 96.", spoken=HINDI, language="hi")

    assert choice.text == HINDI
    assert choice.language == "hi"
    assert not choice.degraded


def test_without_a_hindi_rendering_it_speaks_the_english() -> None:
    """The model was asked for one and didn't produce it. Silence would read as
    M.I.K.E.Y having ignored the question."""
    choice = choose_spoken(written="The answer is 96.", spoken=None, language="hi")

    assert choice.text == "The answer is 96."
    assert choice.language == "en"


def test_a_private_turn_is_answered_aloud_in_english() -> None:
    """T0 may not reach the cloud voice, and the on-device voices on this machine
    are both en-US — so a private Hindi turn is spoken in English, and says so."""
    choice = choose_spoken(
        written="Your balance is 12.", spoken=HINDI, language="hi", private=True
    )

    assert choice.text == "Your balance is 12."
    assert choice.language == "en"
    assert choice.degraded and "private" in (choice.note or "")


def test_no_hindi_voice_installed_falls_back_and_explains() -> None:
    choice = choose_spoken(
        written="The answer is 96.", spoken=HINDI, language="hi", can_speak=False
    )

    assert choice.text == "The answer is 96."
    assert choice.degraded and "edge" in (choice.note or "")


# --- shaping non-English speech ----------------------------------------------


def test_hindi_speech_is_not_given_english_arithmetic_words() -> None:
    """`speakable` verbalises "12 / 8" as "12 over 8". Splicing English words into
    a Hindi sentence sounds like a fault, not a feature."""
    spoken = speakable("उत्तर 12 / 8 है।", language="hi")

    assert "over" not in spoken


def test_english_speech_still_gets_them() -> None:
    assert "over" in speakable("The answer is 12 / 8.")


def test_a_long_hindi_reply_is_cut_at_a_danda_not_mid_word() -> None:
    """Devanagari ends a sentence with १ danda, not a full stop — without it the
    truncator sees one enormous sentence and cuts a word in half."""
    sentence = "यह एक लंबा वाक्य है। "
    spoken = speakable(sentence * 12, max_chars=60, language="hi")

    assert spoken.endswith("।")


def test_a_hindi_reply_is_not_told_the_rest_is_on_screen_in_english() -> None:
    spoken = speakable("यह एक लंबा वाक्य है। " * 12, max_chars=60, language="hi")

    assert "on screen" not in spoken


# --- the voice that actually has the languages --------------------------------


def test_the_local_windows_voice_is_not_offered_hindi() -> None:
    """Measured on this machine: the installed voices are David and Zira, both
    en-US. Handing Devanagari to them produces confident nonsense."""
    local = LocalSynth()

    assert local.speaks("en")
    assert not local.speaks("hi")


def test_the_neural_voice_uses_a_hindi_voice_for_hindi() -> None:
    edge = EdgeSynth()

    assert edge.speaks("hi")
    assert edge.voice_for("hi").startswith("hi-")
    assert edge.voice_for("en").startswith("en-")


def test_a_configured_voice_name_pins_english_only() -> None:
    """Someone who picked a British narrator should not get it reading Hindi."""
    edge = EdgeSynth("en-US-AriaNeural")

    assert edge.voice_for("en") == "en-US-AriaNeural"
    assert edge.voice_for("hi").startswith("hi-")


def test_a_tiered_voice_reports_what_it_can_say_privately() -> None:
    """Asked BEFORE the model is told to produce a rendering nothing can speak."""
    voice = TieredSynth(EdgeSynth(), LocalSynth())

    assert voice.speaks("hi")
    assert not voice.speaks("hi", private=True), "T0 cannot use the cloud voice"
    assert voice.speaks("en", private=True)


def test_hindi_is_never_rendered_by_a_voice_that_cannot_say_it() -> None:
    class _EnglishOnly:
        name = "local"
        local = True

        def __init__(self) -> None:
            self.spoke: list[str] = []

        def speaks(self, language: str) -> bool:
            return language == "en"

        def render(self, text: str, language: str = "en") -> bytes:
            self.spoke.append(text)
            return b"audio"

    only_english = _EnglishOnly()
    voice = TieredSynth(only_english)  # type: ignore[arg-type]

    assert voice.render(HINDI, Tier.T1, "hi") is None
    assert only_english.spoke == []


# --- the surface glue ---------------------------------------------------------


class _StubMouth:
    def __init__(self, languages: tuple[str, ...] = ("en", "hi")) -> None:
        self._languages = languages
        self.said: list[tuple[str, str]] = []
        self.last_error: str | None = None

    def speaks(self, language: str, *, private: bool = False) -> bool:
        return language in self._languages

    def say(self, text: str, tier: object, language: str = "en", **_: object) -> bool:
        self.said.append((text, language))
        return True


def test_the_cli_speaks_the_hindi_half_and_shows_the_english() -> None:
    from apps.cli.main import _speak_final

    mouth = _StubMouth()
    _speak_final(mouth, {"text": "The answer is 96.", "spoken": HINDI,
                         "spoken_language": "hi"}, "T1")

    assert mouth.said == [(HINDI, "hi")]


def test_the_cli_speaks_english_when_the_model_gave_no_rendering() -> None:
    from apps.cli.main import _speak_final

    mouth = _StubMouth()
    _speak_final(mouth, {"text": "The answer is 96.", "spoken": None,
                         "spoken_language": "hi"}, "T1")

    assert mouth.said == [("The answer is 96.", "en")]


def test_the_cli_keeps_a_private_hindi_turn_on_the_english_voice() -> None:
    from apps.cli.main import _speak_final

    mouth = _StubMouth()
    _speak_final(mouth, {"text": "Your balance is 12.", "spoken": HINDI,
                         "spoken_language": "hi"}, "T0")

    assert mouth.said == [("Your balance is 12.", "en")]


def test_a_spoken_english_turn_needs_no_special_handling() -> None:
    from apps.cli.main import _speak_final

    mouth = _StubMouth()
    _speak_final(mouth, {"text": "96.", "spoken": None, "spoken_language": "en"}, "T1")

    assert mouth.said == [("96.", "en")]


# --- end to end through the orchestrator's split ------------------------------


def _orchestrator(config, db, script):  # noqa: ANN001, ANN202
    from core.events.store import EventStore
    from core.executor_client import ExecutorClient
    from core.memory.store import MemoryStore
    from core.models.fake_adapter import FakeAdapter
    from core.models.gateway import ModelGateway
    from core.orchestrator.loop import ApprovalRegistry, Orchestrator
    from core.policy.engine import PolicyEngine
    from core.trace.store import TraceStore

    memory = MemoryStore(db, EventStore(db))
    orch = Orchestrator(
        config, memory, TraceStore(db), PolicyEngine(db),
        ModelGateway(FakeAdapter(script)), ExecutorClient(config.workspace),
        ApprovalRegistry(),
    )
    return orch, memory.events


async def test_only_the_english_half_is_written_to_the_log(  # noqa: ANN001
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the Hindi went into the log it would come back as history on the next
    turn, so every following call would pay for the translation again — and the
    screen's record of the conversation would stop being one language."""
    monkeypatch.delenv("MIKEY_WORKSPACE", raising=False)
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))

    from core.config import Config
    from core.events.schema import EventType
    from core.models.gateway import ModelResponse
    from core.storage.db import Database

    config = Config(home=tmp_path)
    config.ensure_dirs()
    db = Database(config.db_path)
    reply = f"The answer is 96.\n{SPOKEN_MARKER}\n{HINDI}"
    orch, events = _orchestrator(config, db, [ModelResponse(text=reply, tool_calls=[])])

    final = None
    async for ev in orch.run_turn("s1", "बानवे और चार कितना होता है", spoken_language="hi"):
        if ev.kind == "final":
            final = ev.data
    assert final is not None

    assert final["text"] == "The answer is 96."
    assert final["spoken"] == HINDI
    assert final["spoken_language"] == "hi"

    logged = [
        e.payload["text"]
        for e in events.recent(types=[EventType.ASSISTANT_MESSAGE.value], limit=10)
    ]
    assert logged == ["The answer is 96."]


async def test_a_typed_turn_carries_no_bilingual_instruction(  # noqa: ANN001
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The feature must be free for everyone not using it — the system prompt is
    re-sent on every model call, and input tokens are the whole daily budget."""
    monkeypatch.delenv("MIKEY_WORKSPACE", raising=False)
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))

    from core.config import Config
    from core.models.gateway import ModelResponse
    from core.storage.db import Database

    config = Config(home=tmp_path)
    config.ensure_dirs()
    db = Database(config.db_path)
    orch, _events = _orchestrator(config, db, [ModelResponse(text="Hello.", tool_calls=[])])

    final = None
    async for ev in orch.run_turn("s1", "hello"):
        if ev.kind == "final":
            final = ev.data
    assert final is not None

    assert final["spoken"] is None
    assert final["spoken_language"] == ""


async def test_a_spoken_english_turn_is_told_to_keep_it_short(  # noqa: ANN001
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Brevity applies to every SPOKEN turn, not only bilingual ones — a measured
    voice turn returned 475 output tokens of encyclopedia for a two-line
    question, and that answer becomes input tokens on every following call."""
    monkeypatch.delenv("MIKEY_WORKSPACE", raising=False)
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))

    from core.config import Config
    from core.models.fake_adapter import FakeAdapter
    from core.models.gateway import ModelResponse
    from core.storage.db import Database

    config = Config(home=tmp_path)
    config.ensure_dirs()
    db = Database(config.db_path)
    orch, _events = _orchestrator(config, db, [ModelResponse(text="96.", tool_calls=[])])

    async for _ev in orch.run_turn("s1", "what is twelve times eight", spoken_language="en"):
        pass

    adapter = orch._gateway._adapter  # noqa: SLF001 — asserting on what was sent
    assert isinstance(adapter, FakeAdapter)
    system = adapter.systems[-1]
    assert "spoken aloud" in system
    # ...but an English spoken turn must NOT pay for the bilingual contract.
    assert SPOKEN_MARKER not in system


async def test_the_bilingual_contract_only_appears_when_languages_differ(  # noqa: ANN001
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MIKEY_WORKSPACE", raising=False)
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))

    from core.config import Config
    from core.models.gateway import ModelResponse
    from core.storage.db import Database

    config = Config(home=tmp_path)
    config.ensure_dirs()
    db = Database(config.db_path)
    orch, _events = _orchestrator(config, db, [ModelResponse(text="96.", tool_calls=[])])

    async for _ev in orch.run_turn("s1", "बारह गुणा आठ", spoken_language="hi"):
        pass

    system = orch._gateway._adapter.systems[-1]  # noqa: SLF001
    assert SPOKEN_MARKER in system
    assert "Hindi" in system
