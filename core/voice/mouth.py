"""Saying something: shape it, synthesize it, play it — and never fail a turn."""

from __future__ import annotations

import threading

from core.events.schema import Tier
from core.voice.play import AudioUnavailable, Player
from core.voice.synth import TieredSynth
from core.voice.text import speakable


class Mouth:
    """The voice, as the CLI uses it.

    Speaking is always best-effort. A missing audio device, a voice that won't
    load, a network hiccup on the neural voice — none of them are reasons to lose
    the answer, which is on screen regardless. Failures are recorded in
    `last_error` for a surface that wants to mention it once.
    """

    def __init__(self, synth: TieredSynth, player: Player | None = None) -> None:
        self._synth = synth
        self._player = player or Player()
        self._thread: threading.Thread | None = None
        self.last_error: str | None = None
        #: Set whenever something is said, so the listener can drop the echo of it.
        self.spoke = False

    @property
    def speaking(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    @property
    def level(self) -> float:
        """How loud it is speaking now, 0 to 1."""
        return self._player.level if self.speaking else 0.0

    @property
    def last_used(self) -> str | None:
        """Which synth actually spoke last ("local" | "edge"), or None.

        Exposed because a cloud voice that fails falls through to the local one
        and *succeeds*, so a caller checking only whether speech happened cannot
        tell that it is now hearing a different voice than it configured.
        """
        return self._synth.last_used

    def speaks(self, language: str, *, private: bool = False) -> bool:
        """Whether there is a voice for this language — asked before the model is
        told to produce a rendering in it, not after."""
        return self._synth.speaks(language, private=private)

    def say(
        self,
        text: str,
        tier: Tier = Tier.T1,
        blocking: bool = True,
        language: str = "en",
    ) -> bool:
        """Speak a written reply. Returns whether anything was actually said."""
        spoken = speakable(text, language=language)
        if not spoken:
            return False
        try:
            audio = self._synth.render(spoken, tier, language)
        except Exception as exc:  # noqa: BLE001 — a voice failure must never end a turn
            self.last_error = str(exc)
            return False
        if audio is None:
            self.last_error = (
                "no voice available for this turn"
                if tier is not Tier.T0
                else "private turn — the neural voice is not allowed to speak it"
            )
            return False

        self.spoke = True

        def _play() -> None:
            try:
                self._player.play(audio)
            except AudioUnavailable as exc:
                self.last_error = str(exc)

        if blocking:
            _play()
            return True
        self._thread = threading.Thread(target=_play, daemon=True)
        self._thread.start()
        return True

    def hush(self) -> None:
        """Stop mid-sentence."""
        self._player.stop()
