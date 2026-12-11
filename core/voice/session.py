"""The voice loop's decisions, separated from its plumbing.

Everything here is about *what should happen* when M.I.K.E.Y is being spoken to —
which is testable with a fake microphone and a fake mouth, and is where the rules
that matter live. The CLI supplies the real audio.

Two rules are worth stating plainly, because they are safety properties rather
than preferences:

1. **A spoken word never approves an action.** A voice in the room is not proof of
   who is in the room: a television, a housemate, or a video call can all say
   "yes". So when an action needs approval, M.I.K.E.Y says out loud what it wants
   to do and then waits for the keyboard. Voice widens what you can ask for; it
   does not widen what can be authorised.
2. **Silence is not a question.** A transcriber handed a cough or a closing door
   returns confident, plausible text ("Thank you." is Whisper's favourite). Sending
   that as a turn spends quota and puts words in the person's mouth. Anything not
   clearly speech is dropped, and said to be dropped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

# Whisper's stock hallucinations on near-silence. Matched whole, case- and
# punctuation-insensitively: a real turn is never exactly one of these, and a
# person who genuinely says only "thank you" gets a reply from the next thing
# they say rather than a wrong answer to a door closing.
_PHANTOMS = frozenset(
    {
        "thank you", "thanks", "you", "bye", "okay", "ok", "yeah", "uh", "um",
        "thank you for watching", "thanks for watching", "please subscribe",
        "subscribe", "the end", "music", "applause", "silence", "beep",
    }
)
_STRIP = re.compile(r"[\s.,!?\-–—\"'()\[\]]+")


class Decision(Enum):
    """What to do with something that was heard."""

    SPEAK_TO_MIKEY = "turn"  # send it as a turn
    IGNORE = "ignore"  # not speech, or not meant for us
    STOP_TALKING = "barge_in"  # cut the current reply off
    END_SESSION = "quit"
    WAKE = "wake"  # called by name, with nothing asked yet
    SLEEP = "sleep"  # stop listening to the room, but stay running


@dataclass(frozen=True)
class Utterance:
    text: str
    decision: Decision
    #: Whether this utterance named M.I.K.E.Y. Separate from the decision because
    #: "hey mikey, what's the time" both wakes it *and* asks something — the
    #: surface has to flip state and send a turn from one sentence.
    woke: bool = False

    @property
    def actionable(self) -> bool:
        return self.decision is Decision.SPEAK_TO_MIKEY


# Being called by name.
#
# The spellings are enumerated because a wake word is only as good as the
# transcriber's worst guess at it, and Whisper's guesses at a proper noun are
# various: "Mikey" comes back as Mickey, Micky, Mika, Miki and plain Mike.
#
# Crucially this is NOT anchored to the start of the sentence, and the first
# version was. Said aloud, "hey mikey" came back from Whisper as **"I'm Mikey."**
# — and an anchored pattern with a list of permitted greetings (hey/hi/hello/ok)
# rejected it, so M.I.K.E.Y sat there ignoring someone calling its name. There is
# no list of filler words that covers what a transcriber will put in front of a
# name; position is the thing to reason about instead, which `called()` does.
DEFAULT_WAKE = re.compile(
    r"\b(?:mikey|mikee|mikie|miki|myki|mickey|micky|mika|mike|mykey)\b",
    re.IGNORECASE,
)

#: At or under this many words, the whole utterance is essentially the name, so
#: where the name sits in it carries no information. "I'm Mikey", "Uh, Mikey?",
#: "OK Mikey" are all someone calling it.
WAKE_SHORT_WORDS = 4
#: In a longer sentence the name has to be near the front, or "I was telling
#: Mikey about it" — said to someone else in the room — would summon it.
WAKE_LEAD_WORDS = 2


def wake_pattern(phrase: str = "") -> re.Pattern[str]:
    """The pattern that counts as being addressed.

    An empty phrase keeps the built-in family above, misspellings included. A
    configured phrase is matched literally (case- and punctuation-insensitively)
    and gets no spelling tolerance, because there is no way to guess how a
    transcriber will mangle a name nobody has heard yet.
    """
    if not phrase.strip():
        return DEFAULT_WAKE
    words = r"\W+".join(re.escape(w) for w in phrase.split())
    return re.compile(rf"\b{words}\b", re.IGNORECASE)


def wake_prompt(phrase: str = "") -> str:
    """What to tell the transcriber to expect, so the name survives it."""
    return f"{phrase.strip().title() or 'Hey Mikey'}, what time is it?"


def called(text: str, pattern: re.Pattern[str] | None = None) -> tuple[bool, str]:
    """Whether this utterance names M.I.K.E.Y, and what is left after the name.

    The position rule is the whole design. Anchoring to the start of the sentence
    looks right and fails in practice, because a transcriber puts whatever it
    likes in front of a name it half-heard. Allowing the name anywhere also fails,
    for the obvious reason. So: in a short utterance the name may be anywhere,
    because there is nothing else in it; in a long one it has to be at the front,
    where someone addressing it would put it.
    """
    found = (pattern or DEFAULT_WAKE).search(text)
    if found is None:
        return False, text
    words = text.split()
    if len(words) > WAKE_SHORT_WORDS and len(text[: found.start()].split()) > WAKE_LEAD_WORDS:
        return False, text
    return True, text[found.end():].lstrip(" ,.!?-–—:;'\"").strip()


# Matched against the punctuation-stripped form, so "that's" arrives as "that s".
# The whole utterance, because "sleep" also starts a question about sleeping.
_QUIT = re.compile(
    r"^(?:(?:al+ ?right|ok|okay|so|and|well|now|then|thanks|thank you|hey|you can|"
    + DEFAULT_WAKE.pattern
    + r") )*(?:good ?bye|bye(?: ?bye)*|good ?night|(?:go to |now )?sleep|stop listening|exit|quit|"
    r"that ?'?s all|go offline|power down)"
    r"(?: (?:for now|now|then|thanks|thank you|sir|see you(?: later)?|bye|"
    + DEFAULT_WAKE.pattern
    + r"))*$",
    re.IGNORECASE,
)
#: What Chrome writes for the name. "My key" is also something people say, so only
#: straight after a greeting, or on its own.
_NAME_MISHEARD = re.compile(
    r"^((?:(?:hey|hi|hello|ok|okay|al+ ?right|thanks|thank you|stop|good ?night|bye)[\s,-]+)*"
    r"(?:it's\s+)?)(?:my key|by key|bhai ki|my ki|mai ki)\b",
    re.IGNORECASE,
)
_CHATGPT_MISHEARD = re.compile(r"\b(?:charge|chart|chat|chad|church)[\s-]*g\s*p\s*t\b", re.IGNORECASE)


def respell(text: str) -> str:
    """Put right the names a speech recogniser does not know."""
    text = _CHATGPT_MISHEARD.sub("ChatGPT", text)
    found = _NAME_MISHEARD.match(text)
    if found and (found[1].strip() or found.end() == len(text.rstrip(" .!?,"))):
        text = f"{found[1]}Mikey{text[found.end():]}"
    return text
_HUSH = re.compile(r"^(stop|shush|quiet|be quiet|shut up|enough|never ?mind)\b", re.IGNORECASE)


def _bare(text: str) -> str:
    return _STRIP.sub(" ", text).strip().lower()


def interpret(
    heard: str,
    *,
    speaking: bool = False,
    wake_mode: bool = False,
    awake: bool = True,
    wake: re.Pattern[str] | None = None,
) -> Utterance:
    """Decide what a transcription means.

    `speaking` says whether M.I.K.E.Y is talking right now — which changes the
    reading of a short interjection entirely. "Stop" said into silence is a strange
    request; "stop" said over a reply is someone asking it to shut up, and it has
    to work immediately or the voice is unbearable.

    `wake_mode` is what makes it safe to leave running in a room. Without it every
    sentence picked up becomes a turn, which is fine for a deliberate session and
    useless if you want it listening all day. With it, M.I.K.E.Y ignores the room
    until called by name, answers while `awake`, and goes back to ignoring it.

    `wake_mode` defaults off, so this reads exactly as it did before for a caller
    that does not ask for the gate.
    """
    text = respell(heard.strip())
    bare = _bare(text)
    if not bare:
        return Utterance(text, Decision.IGNORE)
    if bare in _PHANTOMS and len(bare.split()) <= 3:
        return Utterance(text, Decision.IGNORE)

    if not wake_mode:
        if _QUIT.match(bare):
            return Utterance(text, Decision.END_SESSION)
        if speaking and _HUSH.match(bare):
            return Utterance(text, Decision.STOP_TALKING)
        return Utterance(text, Decision.SPEAK_TO_MIKEY)

    named, rest = called(text, wake)

    if not awake:
        # Asleep, the ONLY thing that matters is the name. A quit phrase, a "stop",
        # a whole conversation — none of it is addressed to M.I.K.E.Y, and acting
        # on any of it is the behaviour that makes an always-on microphone
        # intolerable.
        if not named or _QUIT.match(bare):
            return Utterance(text, Decision.IGNORE)
        return (
            Utterance("", Decision.WAKE, woke=True)
            if not rest
            else Utterance(rest, Decision.SPEAK_TO_MIKEY, woke=True)
        )

    if _QUIT.match(bare):
        # "Goodbye" with a wake word available means "stop listening to me", not
        # "shut down" — the session is meant to stay running for the next time you
        # say the name. `/quit` and Ctrl-C still end it.
        return Utterance(text, Decision.SLEEP)
    if speaking and _HUSH.match(bare):
        return Utterance(text, Decision.STOP_TALKING)
    if _HUSH.match(bare):
        # "Never mind" into silence is someone withdrawing the question.
        return Utterance(text, Decision.SLEEP)
    if named and not rest:
        return Utterance("", Decision.WAKE, woke=True)
    return Utterance(rest, Decision.SPEAK_TO_MIKEY, woke=named)


def approval_announcement(
    tool: str,
    reason: str = "",
    destructive: bool = False,
    timeout_s: float | None = None,
) -> str:
    """What M.I.K.E.Y says aloud when an action needs approving.

    It reads the request out and then points at the keyboard. Saying "shall I?"
    would invite a spoken yes, which is exactly the thing that must not authorise
    it — see rule 1 above.

    "It's on screen" was the original wording and it is close to useless: the
    screen is a terminal the person is very often not looking at, and being told
    an invisible thing is waiting for you is worse than being told nothing. So it
    names *where*, says it takes one key, and — the part that actually settles
    it — says what happens if you ignore it. Then walking away is a decision
    rather than a cliffhanger.
    """
    what = tool.replace("_", " ")
    lead = "This one would change or delete something" if destructive else "I need your approval"
    tail = f" — {reason.rstrip('.')}." if reason else "."
    where = " It's on the voice screen, or press y or n in the terminal."
    if timeout_s:
        where += f" I'll leave it alone if nobody answers in {round(timeout_s)} seconds."
    return f"{lead}: {what}{tail}{where}"
