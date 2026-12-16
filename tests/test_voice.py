"""Voice: the decisions, not the audio.

None of this needs a microphone. What it pins is the part that decides whether
being spoken to is usable — what gets said aloud, what a stray noise is allowed to
do, and the rule that a spoken word never approves an action.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.events.schema import Tier
from core.voice.mouth import Mouth
from core.voice.session import Decision, approval_announcement, interpret
from core.voice.synth import LocalSynth, SynthUnavailable, TieredSynth, make_synth
from core.voice.text import speakable

# --- what actually gets said --------------------------------------------------


def test_a_plain_answer_is_spoken_as_written() -> None:
    assert speakable("The answer is 29 metres.") == "The answer is 29 metres."


def test_a_code_block_is_described_not_read_out() -> None:
    spoken = speakable("Here's the fix:\n\n```python\nfor i in range(10):\n    print(i)\n```\n")

    assert "range" not in spoken
    assert "code block on screen" in spoken


def test_a_url_becomes_a_link() -> None:
    spoken = speakable("I found it at https://example.com/a/very/long/path?q=1 — have a look.")

    assert "https" not in spoken
    assert "a link" in spoken


def test_markdown_is_flattened_rather_than_pronounced() -> None:
    spoken = speakable("## Findings\n\n- **first** point\n- second `value` here\n")

    assert "#" not in spoken
    assert "*" not in spoken
    assert "`" not in spoken
    assert "first point" in spoken


def test_arithmetic_is_verbalised() -> None:
    """This assistant does a lot of arithmetic, and symbols read aloud are noise."""
    spoken = speakable("So c = 180 × 190 / 200 = 171, and 200 - 171 = 29.")

    assert "equals" in spoken
    assert "times" in spoken
    assert "over" in spoken


def test_subtraction_is_verbalised_but_hyphens_are_left_alone() -> None:
    spoken = speakable("On 2026-07-27 the well-known result was 200 - 171 = 29.")

    assert "200 minus 171" in spoken
    assert "2026-07-27" in spoken, "a date is not a subtraction"
    assert "well-known" in spoken


def test_prose_punctuation_is_not_mistaken_for_arithmetic() -> None:
    """A narrow rule beats a clever one: 'and/or' must not become 'and over or'."""
    spoken = speakable("Bring a pen and/or a pencil — it's 5 minutes away.")

    assert "and/or" in spoken
    assert "over" not in spoken


def test_a_long_answer_stops_and_says_where_the_rest_is() -> None:
    long_answer = " ".join(f"This is sentence number {i}." for i in range(80))
    spoken = speakable(long_answer)

    assert len(spoken) < len(long_answer) / 2
    assert "the rest is on screen" in spoken
    assert spoken.count("sentence number") >= 1  # it still says something


def test_a_truncated_answer_is_cut_at_a_sentence() -> None:
    spoken = speakable(" ".join(f"Sentence {i} here." for i in range(200)), max_chars=100)
    body = spoken.split("(the rest")[0].strip()

    assert body.endswith(".")


def test_an_answer_that_is_only_code_still_says_something() -> None:
    """Silence would read as M.I.K.E.Y having ignored the question."""
    spoken = speakable("```\nnothing but code\n```")

    assert spoken.strip()
    assert "code block" in spoken.lower()


def test_empty_in_empty_out() -> None:
    assert speakable("") == ""
    assert speakable("   \n  ") == ""


# --- what a noise in the room is allowed to do --------------------------------


@pytest.mark.parametrize("phantom", ["Thank you.", "you", "Thanks for watching!", " Bye "])
def test_a_transcribed_room_noise_is_not_sent_as_a_turn(phantom: str) -> None:
    """A transcriber handed a cough or a closing door returns confident, plausible
    text. Sending it spends quota and puts words in the person's mouth."""
    said = interpret(phantom)

    assert not said.actionable


def test_a_real_question_is_sent() -> None:
    said = interpret("What's the compound interest on twelve thousand rupees?")

    assert said.decision is Decision.SPEAK_TO_MIKEY
    assert said.actionable


def test_stop_means_stop_only_while_it_is_talking() -> None:
    """Said over a reply it's "be quiet"; said into silence it's a strange request
    that should reach the assistant like anything else."""
    assert interpret("stop", speaking=True).decision is Decision.STOP_TALKING
    assert interpret("stop", speaking=False).decision is Decision.SPEAK_TO_MIKEY


def test_goodbye_ends_the_session() -> None:
    assert interpret("goodbye").decision is Decision.END_SESSION
    assert interpret("that's all for now").decision is Decision.END_SESSION


def test_a_long_sentence_starting_with_stop_is_still_a_request() -> None:
    said = interpret("stop the mission and tell me what it did", speaking=True)

    assert said.decision is Decision.STOP_TALKING, (
        "a leading 'stop' during speech is an interruption; the rest is said again"
    )


# --- the rule that a spoken word never approves anything ----------------------


def test_the_approval_announcement_points_at_the_keyboard() -> None:
    """It must not ask a yes/no question out loud: a television can say yes."""
    spoken = approval_announcement("fs_write", "writes notes.md", destructive=False)

    assert "press y or n" in spoken, "it points at the keyboard"
    assert "?" not in spoken, "and never invites a spoken answer"


def test_a_destructive_action_is_announced_as_destructive() -> None:
    spoken = approval_announcement("fs_write", "overwrites notes.md", destructive=True)

    assert "delete" in spoken or "change" in spoken


# --- privacy: a cloud voice never speaks a private turn -----------------------


class _FakeSynth:
    def __init__(
        self,
        name: str,
        local: bool,
        audio: bytes = b"audio",
        languages: tuple[str, ...] = ("en",),
    ) -> None:
        self.name = name
        self.local = local
        self._audio = audio
        self._languages = languages
        self.spoke: list[str] = []
        self.languages_asked: list[str] = []

    def speaks(self, language: str) -> bool:
        return language in self._languages

    def render(self, text: str, language: str = "en") -> bytes:
        self.spoke.append(text)
        self.languages_asked.append(language)
        return self._audio


def test_a_private_turn_is_never_sent_to_a_cloud_voice() -> None:
    """The gateway refuses to send T0 text to a cloud model. Speaking it through a
    cloud voice would leak it out the far end of the same turn."""
    cloud = _FakeSynth("edge", local=False)
    local = _FakeSynth("local", local=True)
    voice = TieredSynth(cloud, local)

    assert voice.render("my bank balance is 12", Tier.T0) == b"audio"
    assert cloud.spoke == [], "the cloud voice must never see private text"
    assert local.spoke == ["my bank balance is 12"]
    assert voice.last_used == "local"


def test_a_normal_turn_uses_the_preferred_voice() -> None:
    cloud = _FakeSynth("edge", local=False)
    local = _FakeSynth("local", local=True)
    voice = TieredSynth(cloud, local)

    voice.render("the answer is 29", Tier.T1)

    assert cloud.spoke == ["the answer is 29"]
    assert local.spoke == []


def test_a_failing_voice_falls_through_to_the_other_one() -> None:
    class _Broken(_FakeSynth):
        def render(self, text: str, language: str = "en") -> bytes:
            raise SynthUnavailable("no network")

    voice = TieredSynth(_Broken("edge", local=False), _FakeSynth("local", local=True))

    assert voice.render("hello") == b"audio"
    assert voice.last_used == "local"


def test_no_voice_at_all_is_silence_not_an_error() -> None:
    class _Broken(_FakeSynth):
        def render(self, text: str, language: str = "en") -> bytes:
            raise SynthUnavailable("nothing works")

    voice = TieredSynth(_Broken("local", local=True))

    assert voice.render("hello") is None
    assert voice.last_used is None


def test_voice_off_builds_nothing() -> None:
    assert make_synth("off") is None
    assert isinstance(make_synth("local"), TieredSynth)


# --- the mouth never costs a turn ---------------------------------------------


class _SilentPlayer:
    def __init__(self) -> None:
        self.played: list[bytes] = []
        self.stopped = False

    def play(self, audio: bytes, blocking: bool = True) -> None:
        self.played.append(audio)

    def stop(self) -> None:
        self.stopped = True


def test_the_mouth_speaks_the_shaped_text_not_the_raw_reply() -> None:
    synth = _FakeSynth("local", local=True)
    player = _SilentPlayer()
    mouth = Mouth(TieredSynth(synth), player)  # type: ignore[arg-type]

    assert mouth.say("Done — see ```code``` for details.")
    assert "```" not in synth.spoke[0]
    assert player.played == [b"audio"]


def test_a_voice_failure_is_reported_but_never_raised() -> None:
    class _Exploding(_FakeSynth):
        def render(self, text: str, language: str = "en") -> bytes:
            raise OSError("the sound card is on fire")

    mouth = Mouth(TieredSynth(_Exploding("local", local=True)), _SilentPlayer())  # type: ignore[arg-type]

    assert mouth.say("hello") is False
    assert mouth.last_error


def test_an_empty_reply_is_not_spoken() -> None:
    player = _SilentPlayer()
    mouth = Mouth(TieredSynth(_FakeSynth("local", local=True)), player)  # type: ignore[arg-type]

    assert mouth.say("   ") is False
    assert player.played == []


def test_a_quote_in_a_configured_value_cannot_end_the_powershell_literal() -> None:
    """The local voice is driven through PowerShell. What M.I.K.E.Y *says* never
    touches that command line at all — it is written to a file and read back,
    because model output can be steered by an ingested document. Configured values
    like a voice name do go inline, so they are escaped."""
    from core.voice.synth import _ps_quote

    assert _ps_quote("David's") == "David''s"
    assert _ps_quote("'; Remove-Item C:\\ -Recurse; '") == (
        "''; Remove-Item C:\\ -Recurse; ''"
    )
    assert isinstance(LocalSynth("David"), LocalSynth)


# --- choosing a voice (mikey voices) -----------------------------------------


def test_a_voice_option_knows_its_language_and_sample() -> None:
    from core.voice.synth import SAMPLES, VoiceOption

    english = VoiceOption(id="en-GB-RyanNeural", synth="edge", locale="en-GB")
    hindi = VoiceOption(id="hi-IN-MadhurNeural", synth="edge", locale="hi-IN")
    assert english.language == "en"
    assert hindi.language == "hi"
    assert english.sample() == SAMPLES["en"]
    assert hindi.sample() == SAMPLES["hi"]


def test_a_voice_for_an_unknown_language_still_has_something_to_say() -> None:
    """A preview with no sample line would render silence and look broken."""
    from core.voice.synth import SAMPLES, VoiceOption

    assert VoiceOption(id="x", synth="edge", locale="de-DE").sample() == SAMPLES["en"]


def test_the_local_voice_listing_asks_windows_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """`LocalSynth.speaks()` used to run its own PowerShell. Two code paths
    asking the same question is how they end up disagreeing about which voices
    exist, so the culture check now goes through `local_voices()`."""
    import core.voice.synth as synth_mod

    calls: list[int] = []

    def fake() -> list[synth_mod.VoiceOption]:
        calls.append(1)
        return [
            synth_mod.VoiceOption("Microsoft David Desktop", "local", "en-US", "Male"),
            synth_mod.VoiceOption("Microsoft Zira Desktop", "local", "en-US", "Female"),
        ]

    monkeypatch.setattr(synth_mod, "local_voices", fake)
    local = synth_mod.LocalSynth()
    assert local.speaks("hi") is False
    assert local.speaks("hi") is False  # cached
    assert len(calls) == 1


def test_local_voices_is_empty_rather_than_angry_without_powershell(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Someone is being shown their options; "none here" is one of the answers."""
    import core.voice.synth as synth_mod

    monkeypatch.setattr(synth_mod, "_powershell", lambda: None)
    assert synth_mod.local_voices() == []


def test_a_voice_name_is_resolved_by_lookup_not_by_its_shape(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Windows voice is "Microsoft David Desktop" and a neural one is
    "en-GB-RyanNeural". Guessing from the shape would tell someone their voice
    does not exist because we pattern-matched the wrong way."""
    import core.voice.synth as synth_mod

    monkeypatch.setattr(
        synth_mod,
        "local_voices",
        lambda: [synth_mod.VoiceOption("Microsoft Zira Desktop", "local", "en-US")],
    )
    synth, kind = synth_mod.preview_synth("microsoft zira desktop")  # case-insensitive
    assert kind == "local"
    assert isinstance(synth, synth_mod.LocalSynth)

    synth, kind = synth_mod.preview_synth("en-GB-ThomasNeural")
    assert kind == "edge"
    assert isinstance(synth, synth_mod.EdgeSynth)


def test_previewing_a_neural_voice_speaks_with_exactly_that_voice() -> None:
    """EdgeSynth pins whatever name it is given to English, so a preview renders
    as "en" and still uses the requested voice — including a Hindi one."""
    from core.voice.synth import EdgeSynth

    assert EdgeSynth("hi-IN-SwaraNeural").voice_for("en") == "hi-IN-SwaraNeural"


def test_an_unreachable_catalogue_is_not_an_empty_catalogue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """There are hundreds of neural voices. Returning [] when the lookup failed
    would say "there are none", which is a different and false claim."""
    import core.voice.synth as synth_mod

    class _Boom:
        @staticmethod
        async def list_voices() -> list[dict[str, str]]:
            raise OSError("no network")

    monkeypatch.setitem(__import__("sys").modules, "edge_tts", _Boom)
    with pytest.raises(synth_mod.SynthUnavailable):
        synth_mod.edge_voices()


def test_the_catalogue_can_be_filtered_by_language(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import core.voice.synth as synth_mod

    class _Fake:
        @staticmethod
        async def list_voices() -> list[dict[str, object]]:
            return [
                {"ShortName": "en-GB-RyanNeural", "Locale": "en-GB", "Gender": "Male",
                 "VoiceTag": {"VoicePersonalities": ["Friendly", "Positive"]}},
                {"ShortName": "hi-IN-MadhurNeural", "Locale": "hi-IN", "Gender": "Male"},
                {"ShortName": "de-DE-KatjaNeural", "Locale": "de-DE", "Gender": "Female"},
                {"ShortName": "", "Locale": "xx-XX"},  # malformed: dropped
            ]

    monkeypatch.setitem(__import__("sys").modules, "edge_tts", _Fake)
    everything = synth_mod.edge_voices()
    assert len(everything) == 3  # the nameless one is gone
    assert synth_mod.edge_voices(("hi",))[0].id == "hi-IN-MadhurNeural"
    assert [v.id for v in synth_mod.edge_voices(("en", "hi"))] == [
        "en-GB-RyanNeural",
        "hi-IN-MadhurNeural",
    ]
    assert everything[0].traits == ("Friendly", "Positive")


# --- the silent downgrade ----------------------------------------------------


def test_the_mouth_says_which_synth_actually_spoke() -> None:
    """A cloud voice that fails falls through to the local one and SUCCEEDS, so a
    caller checking only "did it speak?" cannot tell the voice changed."""
    from core.events.schema import Tier
    from core.voice.mouth import Mouth
    from core.voice.synth import TieredSynth

    class _Broken:
        name, local = "edge", False

        def speaks(self, language: str) -> bool:
            return True

        def render(self, text: str, language: str = "en") -> bytes:
            from core.voice.synth import SynthUnavailable

            raise SynthUnavailable("403")

    class _Works:
        name, local = "local", True

        def speaks(self, language: str) -> bool:
            return True

        def render(self, text: str, language: str = "en") -> bytes:
            return b"audio"

    class _Player:
        def play(self, audio: bytes, blocking: bool = True) -> None:
            return None

        def stop(self) -> None:
            return None

    mouth = Mouth(TieredSynth(_Broken(), _Works()), _Player())
    assert mouth.last_used is None
    assert mouth.say("hello", Tier.T1) is True  # it DID speak
    assert mouth.last_used == "local"  # ...but not with the voice you chose
    assert mouth.last_error is None  # and nothing was recorded as an error


# --- the wake word -----------------------------------------------------------
#
# What makes an always-on microphone tolerable is that everything not addressed
# to M.I.K.E.Y is dropped. These pin that, and the awkward cases around it.


def _asleep(text: str, **kw: object) -> object:
    from core.voice.session import interpret

    return interpret(text, wake_mode=True, awake=False, **kw)  # type: ignore[arg-type]


def _awake(text: str, **kw: object) -> object:
    from core.voice.session import interpret

    return interpret(text, wake_mode=True, awake=True, **kw)  # type: ignore[arg-type]


def test_the_room_is_ignored_until_it_is_called() -> None:
    """The whole point. Without this, leaving `mikey voice` running means every
    conversation in earshot becomes a turn."""
    for overheard in (
        "so then I told him it was fine",
        "what time does the shop shut",
        "can you pass me that",
    ):
        assert _asleep(overheard).decision is Decision.IGNORE


def test_being_called_by_name_wakes_it() -> None:
    said = _asleep("Hey Mikey")
    assert said.decision is Decision.WAKE
    assert said.woke is True


def test_calling_and_asking_in_one_breath_does_both() -> None:
    """"Hey Mikey, what's the time" is how people actually talk. Waking and then
    waiting for the question would lose the question."""
    said = _asleep("Hey Mikey, what's the time?")
    assert said.decision is Decision.SPEAK_TO_MIKEY
    assert said.woke is True
    assert said.text == "what's the time?", "the name must be stripped from the turn"


@pytest.mark.parametrize(
    "heard",
    [
        "Hey Mikey",
        "hey mikey",
        "Hi Mikey",
        "Hello Mikey",
        "OK Mikey",
        "Okay, Mikey!",
        "Mikey",
        # The spellings Whisper actually produces for the name. Matching only the
        # correct one would mean being ignored at random, which is worse than not
        # having a wake word at all — you cannot tell it from not being heard.
        "Hey Mickey",
        "hey micky",
        "Hey Mika",
        "Hey Mike",
        "hey miki",
    ],
)
def test_the_name_survives_the_transcriber_guessing_at_it(heard: str) -> None:
    assert _asleep(heard).woke is True


def test_in_a_long_sentence_the_name_has_to_be_near_the_front() -> None:
    """Otherwise mentioning M.I.K.E.Y to someone else in the room summons it."""
    assert _asleep("I was telling Mikey about it").decision is Decision.IGNORE
    assert _asleep("remind me to ask Mikey about that tomorrow").decision is Decision.IGNORE


def test_in_a_short_utterance_the_name_may_be_anywhere() -> None:
    """A deliberate trade, and the direction matters.

    Said aloud, "hey mikey" came back from Whisper as "I'm Mikey." — and the
    first version of this, which required the name to start the sentence after an
    optional greeting, ignored it. There is no list of filler words that covers
    what a transcriber puts in front of a half-heard name.

    So in a short utterance the name wakes it wherever it sits, which does mean
    "ask mikey later" said to someone else wakes it too. That costs one spoken
    "Yes?" and it sleeps again in 45 seconds. The other error costs the feature:
    a wake word that ignores you is indistinguishable from a broken one.
    """
    for heard in ("I'm Mikey.", "Uh, Mikey?", "ask mikey later", "so, Mikey"):
        assert _asleep(heard).woke is True, heard


def test_a_quit_phrase_said_while_asleep_does_nothing() -> None:
    """Said to someone else in the room. An always-on microphone that shuts
    itself down because somebody said "goodbye" on the phone is a bad one."""
    assert _asleep("goodbye").decision is Decision.IGNORE
    assert _asleep("that's all for now").decision is Decision.IGNORE
    assert _asleep("stop").decision is Decision.IGNORE


def test_room_noise_is_still_dropped_while_asleep() -> None:
    assert _asleep("Thank you.").decision is Decision.IGNORE


def test_once_awake_a_follow_up_needs_no_name() -> None:
    """Having to say the name every sentence is what makes a smart speaker
    tiring. The window is time-based and the surface closes it."""
    said = _awake("and what about tomorrow?")
    assert said.decision is Decision.SPEAK_TO_MIKEY
    assert said.text == "and what about tomorrow?"
    assert said.woke is False


def test_saying_the_name_again_while_awake_is_not_an_error() -> None:
    assert _awake("Hey Mikey").decision is Decision.WAKE
    said = _awake("Mikey, what's 2 plus 2")
    assert said.decision is Decision.SPEAK_TO_MIKEY
    assert said.text == "what's 2 plus 2"


def test_goodbye_sleeps_rather_than_quitting_when_there_is_a_wake_word() -> None:
    """With a name to call, "goodbye" means stop listening to me — not shut down.
    The session stays up for the next time you say it; Ctrl-C still ends it."""
    assert _awake("goodbye").decision is Decision.SLEEP
    assert _awake("that's all for now").decision is Decision.SLEEP
    assert interpret("goodbye").decision is Decision.END_SESSION, (
        "without a wake word there is nothing to go back to, so goodbye still ends it"
    )


def test_never_mind_withdraws_the_question() -> None:
    assert _awake("never mind").decision is Decision.SLEEP


def test_stop_still_interrupts_a_reply_in_wake_mode() -> None:
    assert _awake("stop", speaking=True).decision is Decision.STOP_TALKING


def test_without_wake_mode_nothing_changes() -> None:
    """`wake_mode` defaults off so a deliberate session reads exactly as before:
    no name needed, and goodbye ends it."""
    assert interpret("what's the time").decision is Decision.SPEAK_TO_MIKEY
    assert interpret("Hey Mikey, what's the time").text == "Hey Mikey, what's the time", (
        "with no gate there is no name to strip"
    )


def test_a_configured_phrase_replaces_the_name() -> None:
    from core.voice.session import interpret, wake_pattern

    friday = wake_pattern("hey friday")
    assert interpret(
        "hey friday, what's the time", wake_mode=True, awake=False, wake=friday
    ).text == "what's the time"
    assert interpret(
        "hey mikey, what's the time", wake_mode=True, awake=False, wake=friday
    ).decision is Decision.IGNORE


def test_a_configured_phrase_tolerates_punctuation_and_case() -> None:
    from core.voice.session import interpret, wake_pattern

    friday = wake_pattern("hey friday")
    for heard in ("Hey, Friday!", "hey   friday", "HEY FRIDAY -"):
        assert interpret(heard, wake_mode=True, awake=False, wake=friday).woke is True


def test_an_empty_configured_phrase_falls_back_to_the_built_in_family() -> None:
    from core.voice.session import DEFAULT_WAKE, wake_pattern

    assert wake_pattern("") is DEFAULT_WAKE
    assert wake_pattern("   ") is DEFAULT_WAKE


# --- an unanswered card must not deafen the session --------------------------


def test_the_prompt_tells_the_model_not_to_invent_actions() -> None:
    """The failure this guards against, verbatim from a live session: asked to
    "turn on Gmail on my phone" — a thing M.I.K.E.Y cannot do — llama3.2 proposed
    `uv settings add gmail`, which is not a real command, and spent an approval
    card on it. The prompt forbade inventing facts but said nothing about
    inventing actions."""
    from core.context.assembly import SYSTEM_PROMPT

    lowered = SYSTEM_PROMPT.lower()
    assert "never invent an action" in lowered
    # It must name the allowlist, or the model has no way to know what is real.
    assert "run_command" in SYSTEM_PROMPT
    for binary in ("git", "python", "uv", "pip"):
        assert binary in lowered


def test_a_keyboard_session_still_waits_forever() -> None:
    """At a keyboard, blocking is correct: the card waits as long as you need.
    Only the voice loop passes a timeout."""
    import inspect

    from apps.cli.main import _handle_approval, _run_turn

    assert inspect.signature(_handle_approval).parameters["timeout_s"].default is None
    assert inspect.signature(_run_turn).parameters["approval_timeout_s"].default is None


def test_an_unanswered_voice_approval_is_denied_not_left_hanging() -> None:
    """The whole point. A card nobody answers stops the voice loop hearing
    anything, which across the room is indistinguishable from a crash — so it is
    denied and listening resumes. A denial you can retry beats a dead session."""
    from apps.cli import main as cli

    sent: list[tuple[str, bool, str]] = []

    class _Client:
        pass

    cli_send = cli.send_approval
    cli_await = cli._await_key
    try:
        cli.send_approval = lambda client, aid, approved, scope: sent.append(  # type: ignore[assignment]
            (aid, approved, scope)
        )
        cli._await_key = lambda options, timeout_s, answered: None  # nobody pressed anything
        cli._handle_approval(
            _Client(),  # type: ignore[arg-type]
            {"approval_id": "a1", "tool": "run_command", "args": {}, "reason": "r"},
            None,
            timeout_s=0.1,
        )
    finally:
        cli.send_approval = cli_send  # type: ignore[assignment]
        cli._await_key = cli_await  # type: ignore[assignment]

    assert sent == [("a1", False, "once")], "an unanswered card must be denied"


def test_a_voice_approval_accepts_a_single_keypress() -> None:
    """Single-key, matching the HUD's existing convention — across the room you
    are not going to find Enter."""
    from apps.cli import main as cli

    sent: list[tuple[str, bool, str]] = []
    cli_send, cli_await = cli.send_approval, cli._await_key
    try:
        cli.send_approval = lambda client, aid, approved, scope: sent.append(  # type: ignore[assignment]
            (aid, approved, scope)
        )
        for key, expected in (("y", (True, "once")), ("n", (False, "once")),
                              ("s", (True, "session"))):
            sent.clear()
            cli._await_key = lambda options, timeout_s, answered, _k=key: _k  # type: ignore[assignment]
            cli._handle_approval(
                object(),  # type: ignore[arg-type]
                {"approval_id": "a1", "tool": "fs_write", "args": {}, "reason": "r"},
                None,
                timeout_s=5.0,
            )
            assert sent == [("a1", *expected)], f"key {key!r}"
    finally:
        cli.send_approval = cli_send  # type: ignore[assignment]
        cli._await_key = cli_await  # type: ignore[assignment]


def test_the_voice_approval_timeout_is_configurable_and_finite() -> None:
    from core.config import Config

    assert Config().voice_approval_timeout_s > 0


# --- from a real session ------------------------------------------------------
#
# Every string below was produced by Whisper from this machine's microphone
# during one `mikey voice --wake` session, and every one of them was mishandled.
# They are kept verbatim because invented test data would not have found any of
# this: no amount of reasoning about wake words produces "I'm Mikey."


@pytest.mark.parametrize(
    "heard",
    [
        "I'm Mikey.",  # <- this is "hey mikey", and it was ignored
        "I'm Mikey",
    ],
)
def test_the_transcription_that_actually_broke_it(heard: str) -> None:
    """The bug as reported: "mikey doesn't respond to hey mikey".

    It responded to nothing because Whisper heard "I'm Mikey." and the matcher
    wanted a greeting from a fixed list followed immediately by the name.
    """
    said = _asleep(heard)
    assert said.decision is Decision.WAKE
    assert said.woke is True


@pytest.mark.parametrize(
    "noise",
    [
        "மாதானி",
        "¡Vuelo!",
        "오우",
        "੊ੀ Kurz ੋੈ diseases",
        "ब्रोकर या अद मुद्सोग अपना",
        "and make one rocket at thousand users.",
        "Why don't we have the subject?",
        "using the new sheet.",
    ],
)
def test_the_room_stays_ignored_however_strangely_it_is_transcribed(noise: str) -> None:
    """All real, all from one session. Whatever the transcriber invents, nothing
    without the name may become a turn."""
    assert _asleep(noise).decision is Decision.IGNORE


def test_a_misheard_question_still_works_once_awake() -> None:
    """"what's 17 times 32" came back as "watch 17 times 32". Mishearing is the
    model's problem to answer around; it must still be delivered as a turn."""
    said = _awake("watch 17 times 32")
    assert said.decision is Decision.SPEAK_TO_MIKEY
    assert said.text == "watch 17 times 32"


# --- transcribing only in languages M.I.K.E.Y speaks --------------------------


class _FakeModel:
    """A Whisper stand-in that reports a language distribution."""

    def __init__(self, ranked: list[tuple[str, float]]) -> None:
        self._ranked = ranked
        self.asked_for: str | None = None

    def detect_language(self, audio: object) -> tuple[str, float, list[tuple[str, float]]]:
        best = max(self._ranked, key=lambda p: p[1])
        return best[0], best[1], self._ranked

    def transcribe(self, audio: object, **options: object) -> tuple[list[object], object]:
        self.asked_for = str(options.get("language"))
        return [], object()


def _transcriber(ranked: list[tuple[str, float]], written: str = "en"):  # noqa: ANN202
    from core.voice.listen import WhisperTranscriber

    t = WhisperTranscriber("small", language="auto", written=written)
    t._model = _FakeModel(ranked)
    t.load = lambda: None  # type: ignore[method-assign]
    return t


def test_an_unsupported_detection_is_not_acted_on() -> None:
    """Whisper detects 99 languages; M.I.K.E.Y speaks two. Letting it pick Tamil
    for English speech does not give a worse transcript, it gives Tamil script —
    which is what produced "மாதானி" for an ordinary English sentence."""
    t = _transcriber([("ta", 0.71), ("en", 0.22), ("hi", 0.03)])
    t.transcribe(_Audio())
    assert t._model.asked_for == "en", "a language we cannot act on must not be used"


def test_the_best_supported_language_wins_not_the_best_overall() -> None:
    t = _transcriber([("ko", 0.55), ("hi", 0.30), ("en", 0.08)])
    t.transcribe(_Audio())
    assert t._model.asked_for == "hi"


def test_a_clear_detection_is_still_respected() -> None:
    t = _transcriber([("hi", 0.95), ("en", 0.02)])
    t.transcribe(_Audio())
    assert t._model.asked_for == "hi"


def test_the_fallback_is_the_written_language() -> None:
    """Answering in the language of the screen is never wrong, only less natural."""
    t = _transcriber([("ta", 0.9), ("ko", 0.1)], written="hi")
    t.transcribe(_Audio())
    assert t._model.asked_for == "hi"


def test_a_detector_that_fails_does_not_fail_the_utterance() -> None:
    from core.voice.listen import WhisperTranscriber

    class _Broken(_FakeModel):
        def detect_language(self, audio: object):  # noqa: ANN202
            raise RuntimeError("no onnxruntime")

    t = WhisperTranscriber("small", language="auto")
    t._model = _Broken([])
    t.load = lambda: None  # type: ignore[method-assign]
    t.transcribe(_Audio())
    assert t._model.asked_for == "en"


def test_a_pinned_language_skips_detection_entirely() -> None:
    """MIKEY_STT_LANG=en is a setting, not a guess — and it buys back the ~2s
    the detection pass costs."""
    from core.voice.listen import WhisperTranscriber

    class _NoDetect(_FakeModel):
        def detect_language(self, audio: object):  # noqa: ANN202
            raise AssertionError("must not detect when the language is pinned")

    t = WhisperTranscriber("small", language="en")
    t._model = _NoDetect([])
    t.load = lambda: None  # type: ignore[method-assign]
    t.transcribe(_Audio())
    assert t._model.asked_for == "en"


def test_a_cough_is_too_short_to_transcribe() -> None:
    """Whisper never returns nothing — handed a knock it returns "Thank you." or
    a line of Gurmukhi. The floor is what keeps those out."""
    from core.voice.listen import MIN_SPEECH_S

    assert MIN_SPEECH_S >= 0.5
    assert MIN_SPEECH_S < 0.8, "'hey mikey' is about 0.8s and must get through"


class _Audio:
    def __len__(self) -> int:
        return 16_000 * 3

    def flatten(self) -> object:
        return self


def test_hearing_is_pinned_to_english_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    """Changed from "auto" on evidence: detection across 99 languages produced
    Tamil, Korean and Gurmukhi for ordinary English on a live microphone, and
    cost a second pass over the audio to do it."""
    from core.config import Config

    monkeypatch.delenv("MIKEY_STT_LANG", raising=False)
    assert Config().stt_language == "en"


def test_hindi_is_one_variable_away(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bilingual path is deferred, not deleted."""
    from core.config import Config

    monkeypatch.setenv("MIKEY_STT_LANG", "hi")
    assert Config().stt_language == "hi"
    monkeypatch.setenv("MIKEY_STT_LANG", "auto")
    assert Config().stt_language == "auto"


def test_the_english_default_skips_detection_entirely() -> None:
    """Which is where the ~2s comes back: a pinned language needs no pass over
    the audio to work out what it is."""
    from core.config import Config
    from core.voice.listen import WhisperTranscriber

    class _NoDetect:
        asked_for: str | None = None

        def detect_language(self, audio: object):  # noqa: ANN202
            raise AssertionError("the default must not run a detection pass")

        def transcribe(self, audio: object, **options: object):  # noqa: ANN202
            self.asked_for = str(options.get("language"))
            return [], object()

    t = WhisperTranscriber("small", language=Config().stt_language)
    t._model = _NoDetect()
    t.load = lambda: None  # type: ignore[method-assign]
    t.transcribe(_Audio())
    assert t._model.asked_for == "en"


def test_the_spoken_approval_says_where_and_what_silence_means() -> None:
    """"It's on screen" was the original wording, and the user's reply to it was
    "it says that but I can't see anything on the screen" — the screen being a
    terminal tab they were not looking at. Being told an invisible thing is
    waiting for you is worse than being told nothing."""
    spoken = approval_announcement("run_command", "rule for 'run_command'", timeout_s=60)

    assert "terminal" in spoken, "it has to say where"
    assert "y or n" in spoken, "and that one key settles it"
    assert "60 seconds" in spoken, "and what ignoring it does"
    assert "on screen" not in spoken


def test_a_destructive_action_still_leads_with_the_danger() -> None:
    spoken = approval_announcement("memory_forget", destructive=True, timeout_s=60)
    assert spoken.startswith("This one would change or delete something")


def test_without_a_timeout_it_promises_nothing_about_silence() -> None:
    """A keyboard session waits forever, so promising to give up would be a lie."""
    spoken = approval_announcement("fs_write", "rule")
    assert "terminal" in spoken
    assert "seconds" not in spoken


@pytest.mark.parametrize("said", [
    "bye bye Mikey", "alright by key bye-bye", "alright, bye-bye, my key.", "sleep", "Go to sleep, Mikey",
    "good night", "okay thanks goodbye",
])
def test_every_way_of_saying_goodbye_puts_it_to_sleep(said: str) -> None:
    assert _awake(said).decision is Decision.SLEEP
    assert _asleep(said).decision is Decision.IGNORE  # and it stays asleep


def test_names_the_recogniser_does_not_know_are_put_right() -> None:
    assert _asleep("hey my key").decision is Decision.WAKE
    assert _awake("open charge GPT").text == "open ChatGPT"
    for said in ("sleep tips for exams", "where is my key", "my key is lost"):
        heard = _awake(said)
        assert (heard.decision, heard.text) == (Decision.SPEAK_TO_MIKEY, said)


def test_a_keyboard_card_answered_on_the_phone_stops_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`mikey chat` used to block on input() after the phone had answered."""
    from apps.cli import main as cli

    sent: list[Any] = []
    seen: dict[str, Any] = {}

    def fake_await(options: str, timeout_s: float, answered: Any) -> str:
        seen["timeout"] = timeout_s
        cli.time.sleep(0.6)  # past the poll's rate limit
        seen["answered"] = answered()
        return ""

    monkeypatch.setattr(cli, "send_approval", lambda *a: sent.append(a))
    monkeypatch.setattr(cli, "_await_key", fake_await)
    monkeypatch.setattr(cli._surface, "settled_elsewhere", lambda approval_id: True)
    cli._handle_approval(
        object(),  # type: ignore[arg-type]
        {"approval_id": "a1", "tool": "fs_write", "args": {}, "reason": "r"},
    )
    assert seen == {"timeout": float("inf"), "answered": True}  # waits forever, but polls
    assert sent == [], "an answer from another screen must not be sent again"
