"""Speaking one language while writing another.

The requirement is specific and worth stating plainly: if the conversation is
spoken in Hindi, M.I.K.E.Y should ANSWER in Hindi out loud, while the transcript
on screen stays in English. Two languages, one turn — the written record stays
uniform and searchable, the conversation stays natural.

Doing that with a second model call would double the cost of every bilingual
turn, and this machine's daily allowance already runs out mid-evening. So the
reply carries both: the model writes the English answer, then a marker line, then
the spoken rendering. This module owns the marker and the decisions around it,
with no I/O, so the rules can be tested without a microphone or a model.

The rule that matters most is the last one: **when the spoken language cannot be
produced or cannot be spoken safely, M.I.K.E.Y says the English text rather than
staying silent or reading Hindi words through an English voice.** A degraded
answer you can hear beats a correct one you cannot.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

#: Written on its own line by the model to separate the two renderings. ASCII and
#: deliberately ugly: it must never occur in ordinary prose, and if the split ever
#: fails it should be obvious on screen rather than subtle.
SPOKEN_MARKER = "[[SPOKEN]]"

_MARKER_LINE = re.compile(rf"^[ \t]*{re.escape(SPOKEN_MARKER)}[ \t]*$", re.MULTILINE)
#: Any stray occurrence, so a malformed one is scrubbed rather than displayed.
_MARKER_ANY = re.compile(re.escape(SPOKEN_MARKER))

#: Languages M.I.K.E.Y will speak. Whisper reports far more than this, and a
#: detection of, say, Welsh on a noisy English sentence should not send the reply
#: off into another language — an unlisted code falls back to the written one.
SPOKEN_LANGUAGES: dict[str, str] = {
    "en": "English",
    "hi": "Hindi",
}

#: Below this, a detected language is a guess rather than a finding. Whisper is
#: confidently right about clear speech (0.9+) and this only has to keep a noisy
#: room from switching the conversation into another language.
MIN_LANGUAGE_CONFIDENCE = 0.6


def language_name(code: str) -> str:
    return SPOKEN_LANGUAGES.get(code, code)


def heard_language(code: str, confidence: float, *, written: str = "en") -> str:
    """Which language the person is speaking, as far as we should act on it.

    Unsupported codes and low-confidence detections both resolve to the written
    language — the conservative direction, because answering in the language of
    the screen is never *wrong*, only less natural.
    """
    code = (code or "").lower()
    if code not in SPOKEN_LANGUAGES:
        return written
    if code != written and confidence < MIN_LANGUAGE_CONFIDENCE:
        return written
    return code


def split_reply(text: str) -> tuple[str, str | None]:
    """Separate the written answer from the spoken rendering.

    Returns (written, spoken-or-None). Anything that looks like a marker is
    removed from the written half either way: a model that emits a stray one
    should cost us a blank line, not put scaffolding on the user's screen.
    """
    if not text:
        return text, None
    match = _MARKER_LINE.search(text)
    if match is None:
        return (_MARKER_ANY.sub("", text).strip() if _MARKER_ANY.search(text) else text), None
    written = text[: match.start()]
    spoken = text[match.end() :]
    written = _MARKER_ANY.sub("", written).strip()
    spoken = _MARKER_ANY.sub("", spoken).strip()
    return written, (spoken or None)


#: Shown to the model as the shape of a bilingual reply. An example is here
#: rather than a prose description because the first version of this — a
#: carefully worded paragraph — was simply ignored: asked a Hindi question, the
#: model wrote the whole SCREEN answer in Hindi and emitted no marker at all. A
#: model's prior of "answer in the language you were asked in" beats a polite
#: instruction; it does not beat an output format with an example in it.
_EXAMPLE = {
    "hi": ("The answer is 96.", "जवाब छियानबे है।"),
}


def bilingual_instruction(spoken: str, written: str = "en") -> str:
    """What to append to the system prompt when the spoken and written languages
    differ — a format contract, not a request."""
    if spoken == written or spoken not in SPOKEN_LANGUAGES:
        return ""
    theirs, ours = language_name(written), language_name(spoken)
    example_written, example_spoken = _EXAMPLE.get(spoken, ("The answer is 96.", "..."))
    return (
        f"\n\n=== OUTPUT FORMAT FOR THIS TURN (overrides your normal reply layout) ===\n"
        f"This turn was SPOKEN to you in {ours}. Your reply must have exactly three "
        f"parts, in this order:\n"
        f"1. The complete answer in {theirs}. This is the only part shown on screen, "
        f"and it must be in {theirs} even though the question was in {ours}. Do not "
        f"write {ours} here and do not transliterate it into Latin letters.\n"
        f"2. A line containing only {SPOKEN_MARKER}\n"
        f"3. The same answer in {ours}, phrased the way you would actually say it out "
        f"loud — natural spoken {ours}, not a word-for-word translation, and no longer "
        f"than part 1.\n\n"
        f"Example of the shape:\n"
        f"{example_written}\n{SPOKEN_MARKER}\n{example_spoken}\n\n"
        f"Nothing after {SPOKEN_MARKER} is shown on screen, so put nothing there but "
        f"the spoken words. If you cannot write good {ours}, omit parts 2 and 3 and "
        f"answer in {theirs} only."
    )


def spoken_turn_instruction() -> str:
    """Added to any turn that was SPOKEN, in whatever language.

    Three things are wrong with a written-length answer read aloud, and they
    compound: it takes a minute to listen to, it costs output tokens now, and it
    becomes input tokens on every following call in the conversation. A measured
    voice turn on this machine was 475 output tokens of encyclopedia for a
    two-line question — and the free tier's per-minute ceiling is what turns that
    into a twenty-second wait for the NEXT answer.
    """
    return (
        "\n\nThis turn was spoken aloud, not typed, and your answer will be read "
        "out. Keep it to the two or three sentences a person would actually say "
        "in conversation — lead with the answer, leave out the background, and "
        "stop. If there is genuinely more worth having, say so in a clause and "
        "let them ask. Never read out a list, a table, or code."
    )


@dataclass(frozen=True)
class SpokenChoice:
    """What the voice should actually say, and why it isn't what was asked for."""

    text: str
    language: str
    note: str | None = None

    @property
    def degraded(self) -> bool:
        return self.note is not None


def choose_spoken(
    *,
    written: str,
    spoken: str | None,
    language: str,
    written_language: str = "en",
    can_speak: bool = True,
    private: bool = False,
) -> SpokenChoice:
    """Pick the words the voice says.

    `can_speak` is whether a voice for `language` is actually available — on this
    machine the two installed Windows voices are both en-US, so Hindi speech
    exists only through the neural (cloud) voice. `private` is a Tier-0 turn,
    which may never reach a cloud voice; the honest outcome there is the English
    text in the local voice, and saying so.
    """
    if language == written_language or not spoken:
        return SpokenChoice(written, written_language)
    if private:
        return SpokenChoice(
            written,
            written_language,
            f"private turn — kept on the on-device voice, which has no "
            f"{language_name(language)}",
        )
    if not can_speak:
        return SpokenChoice(
            written,
            written_language,
            f"no {language_name(language)} voice is installed — "
            "`--synth edge` has one",
        )
    return SpokenChoice(spoken, language)
