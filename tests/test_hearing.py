"""Finding the edges of what was said, in a quiet room and a loud one."""

from __future__ import annotations

import pytest

np = pytest.importorskip("numpy")

from core.voice.listen import BLOCK_MS, SAMPLE_RATE, Ears, Microphone, Transcript  # noqa: E402
from core.voice.session import called, wake_prompt  # noqa: E402
from core.voice.text import speakable  # noqa: E402

BLOCK = SAMPLE_RATE * BLOCK_MS // 1000


def _sound(*parts: tuple[float, float]):  # noqa: ANN202
    """(seconds, loudness) pairs as microphone blocks."""
    rng = np.random.default_rng(1)
    for seconds, level in parts:
        for _ in range(round(seconds * 1000 / BLOCK_MS)):
            yield rng.normal(0, level, (BLOCK, 1)).astype("float32")


def _seconds(audio: object) -> float:
    return len(audio) / SAMPLE_RATE  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("room", "voice"), [(0.0005, 0.006), (0.003, 0.08), (0.02, 0.15)],
    ids=["quiet microphone", "ordinary", "next to a fan"],
)
def test_a_sentence_is_found_whole_with_its_soft_start(room: float, voice: float) -> None:
    said = Microphone().utterance(_sound((2, room), (1, voice), (3, room)))
    # The second itself, the half second before it, and the pause that ended it.
    assert 2.2 < _seconds(said) < 2.6


def test_a_fan_alone_is_not_speech_and_a_knock_is_not_a_sentence() -> None:
    assert _seconds(Microphone().utterance(_sound((8, 0.02)), max_wait_s=6)) == 0
    knock = _sound((2, 0.002), (0.12, 0.3), (6, 0.002))
    assert _seconds(Microphone().utterance(knock, max_wait_s=6)) == 0


class _Mic(Microphone):
    def record(self, max_wait_s: float) -> object:
        return np.zeros((SAMPLE_RATE, 1), dtype="float32")


class _Says:
    def __init__(self, *texts: str) -> None:
        self._texts = list(texts)

    def transcribe(self, audio: object) -> Transcript:
        return Transcript(self._texts.pop(0))


@pytest.mark.parametrize(
    ("parts", "whole"),
    [
        (["what's the weather in", "London?", "x"], "what's the weather in London?"),
        (["what's the time?", "x"], "what's the time?"),
        (["remind me to", ""], "remind me to"),
    ],
)
def test_a_pause_for_thought_does_not_end_the_question(parts: list[str], whole: str) -> None:
    assert Ears(_Mic(), _Says(*parts)).listen().text == whole  # type: ignore[arg-type]


def test_what_chrome_heard_wins_and_silence_from_it_falls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("core.voice.listen.BROWSER_S", 0.1)
    monkeypatch.setattr("core.voice.listen.SETTLE_S", 0.1)

    class Heard(_Mic):
        def record(self, max_wait_s: float) -> object:
            for text in arriving:
                self.words.put(text)
            return super().record(max_wait_s)

    mic = Heard()
    mic.browser = "on"
    mic.words.put("left over from before")
    arriving = ["I failed at", "an interview"]  # one sentence, in two pieces
    assert Ears(mic, _Says()).listen().text == "I failed at an interview"
    arriving = []
    assert Ears(mic, _Says("what this computer made of it")).listen().text == (
        "what this computer made of it"
    )
    # With Chrome's words in, the microphone stops waiting for a sound of its own.
    mic.words.put("hello")
    assert len(Microphone.utterance(mic, _sound((2, 0.002)))) == 0


def test_the_transcriber_is_told_the_name_to_expect() -> None:
    assert called(wake_prompt())[0]
    assert wake_prompt("hey friday").startswith("Hey Friday,")


def test_links_under_an_answer_are_not_read_out() -> None:
    assert speakable("He won.\n\nSources: [F1](https://f1.com/a), [Sky](https://sky.com)") == (
        "He won."
    )
