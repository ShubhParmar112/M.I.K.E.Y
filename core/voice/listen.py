"""Hearing: microphone in, text out — entirely on this machine.

Speech recognition runs locally (faster-whisper on the CPU) rather than through a
cloud speech API, and not only for privacy: a microphone is the one input that
picks things up you did not mean to send. Whatever is said in this room stays in
it unless the turn itself goes to a cloud model, which the existing tier rules
already govern.

Recording stops on silence rather than on a keypress. Having to press a key to
stop talking is the difference between a conversation and a walkie-talkie.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Any, Protocol

from core.voice.language import SPOKEN_LANGUAGES

SAMPLE_RATE = 16_000  # what Whisper expects; resampling later would only lose fidelity
BLOCK_MS = 30

# Speech is roughly two orders of magnitude louder than room tone. This threshold
# is on RMS amplitude of float32 samples and is deliberately low: the cost of
# picking up a quiet sentence is nothing, the cost of missing one is repeating
# yourself.
SILENCE_RMS = 0.012
# How long a pause has to last before it counts as "finished talking". Shorter and
# it cuts you off mid-thought; longer and every exchange has a dead second in it.
SILENCE_HANG_S = 1.2
# Give up waiting for speech that never comes.
MAX_WAIT_S = 20.0
MAX_UTTERANCE_S = 60.0
# Anything shorter than this is a cough, a chair, or a door. Raised from 0.35
# after a live session: sub-second knocks and breaths were reaching Whisper,
# which never returns nothing — it returns "Thank you.", "¡Vuelo!", or a line of
# Gurmukhi. "Hey Mikey" takes about 0.8s, so this has room to spare.
MIN_SPEECH_S = 0.5


class MicrophoneUnavailable(RuntimeError):
    """No usable input device. The keyboard still works — never fatal."""


@dataclass(frozen=True)
class Transcript:
    text: str
    language: str = "en"
    #: Whisper's confidence in that language. 0.0 when the language was pinned
    #: rather than detected — there is no evidence in that case, only a setting.
    confidence: float = 0.0


class Transcriber(Protocol):
    def transcribe(self, audio: Any) -> Transcript: ...


@dataclass
class Heard:
    text: str
    seconds: float
    language: str = "en"
    confidence: float = 0.0

    @property
    def empty(self) -> bool:
        return not self.text.strip()


class WhisperTranscriber:
    """faster-whisper, loaded once and kept warm.

    `small` is the default despite being the slowest of the candidates, because the
    two cheaper ones cannot do the job. Measured on this CPU (i5-11300H, int8) over
    the same seven clips:

    | model   | per utterance | English                  | Hindi                |
    |---------|---------------|--------------------------|----------------------|
    | tiny.en | 0.35s         | mishears short questions | impossible (en-only) |
    | base    | 1.40s         | worse than tiny.en       | transcribes to Urdu  |
    | small   | 2.3s / 4.3s   | correct                  | correct Devanagari   |

    The two figures for `small` are with the language pinned and with it detected:
    detection is a separate pass over the audio and costs about two seconds. It is
    on by default anyway, because guessing wrong means transcribing Hindi as
    English gibberish, and a misheard sentence costs a whole turn to repair.

    More CPU threads make it *slower* here (8 threads measured 20% worse than
    letting ctranslate2 choose) — four physical cores, so the extra threads only
    contend. Do not "optimise" that without measuring again.
    """

    def __init__(
        self,
        model: str = "small",
        compute_type: str = "int8",
        language: str = "auto",
        written: str = "en",
    ) -> None:
        self._model_name = model
        self._compute_type = compute_type
        # An English-only model can only ever answer "en"; pinning anything else
        # would silently produce nonsense rather than an error.
        self._language = "en" if model.endswith(".en") else language.lower()
        # Where an undecidable detection lands. The written language, because
        # answering in the language of the screen is never *wrong*, only less
        # natural — the same conservative direction `heard_language` takes.
        self._default_language = written if written in SPOKEN_LANGUAGES else "en"
        self._model: Any = None
        self._lock = threading.Lock()

    @property
    def multilingual(self) -> bool:
        return not self._model_name.endswith(".en")

    def load(self) -> None:
        """Load the model now — the first load downloads it, which is not something
        to discover in the middle of the first sentence someone speaks."""
        with self._lock:
            if self._model is not None:
                return
            try:
                from faster_whisper import WhisperModel
            except ImportError as exc:
                raise MicrophoneUnavailable(
                    "faster-whisper is not installed (uv sync --extra voice)"
                ) from exc
            self._model = WhisperModel(
                self._model_name, device="cpu", compute_type=self._compute_type
            )

    def _choose_language(self, audio: Any) -> tuple[str, float]:
        """Which language to transcribe this clip as, and how sure we are.

        Whisper detects ninety-nine languages. M.I.K.E.Y speaks two. On a clip a
        second long the detector is close to guessing, and a wrong guess is not a
        slightly worse transcript — it is Tamil script for an English sentence,
        which no downstream step can recover from. Left to itself on this
        machine's microphone it produced "மாதானி", "¡Vuelo!", "오우" and
        "੊ੀ Kurz ੋੈ diseases" for ordinary English, and the person talking just
        saw a wake word that did not work.

        So the detector's own distribution is read and the best *supported*
        language is taken from it. The detection pass costs what it always cost —
        `transcribe(language=None)` runs one internally — and the result can no
        longer be a language we would have had to throw away anyway.
        """
        if self._language != "auto":
            return self._language, 0.0
        assert self._model is not None
        try:
            _, _, ranked = self._model.detect_language(audio.flatten())
        except Exception:  # noqa: BLE001 — a detector that fails is not a verdict
            return self._default_language, 0.0
        best, best_p = self._default_language, 0.0
        for code, probability in ranked or ():
            if str(code) in SPOKEN_LANGUAGES and float(probability) > best_p:
                best, best_p = str(code), float(probability)
        return best, best_p

    def transcribe(self, audio: Any) -> Transcript:
        self.load()
        assert self._model is not None
        language, confidence = self._choose_language(audio)
        options: dict[str, Any] = {
            "beam_size": 1,  # greedy: on a CPU this is most of the latency
            "condition_on_previous_text": False,  # each utterance stands alone
            "vad_filter": True,
            # Always pinned now, never left to auto: see `_choose_language`.
            "language": language,
        }
        try:
            segments, info = self._model.transcribe(audio.flatten(), **options)
            text = " ".join(segment.text.strip() for segment in segments).strip()
        except RuntimeError:
            # The VAD filter needs onnxruntime, which is optional and does not load
            # on every machine. It only trims silence Whisper would otherwise
            # hallucinate over — and the microphone above already cut this clip on
            # silence — so losing it degrades quality slightly rather than at all.
            options["vad_filter"] = False
            segments, info = self._model.transcribe(audio.flatten(), **options)
            text = " ".join(segment.text.strip() for segment in segments).strip()
        return Transcript(text=text, language=language, confidence=confidence)


class Microphone:
    """Records one utterance: waits for speech, then stops when it ends."""

    def __init__(
        self,
        samplerate: int = SAMPLE_RATE,
        silence_rms: float = SILENCE_RMS,
        hang_s: float = SILENCE_HANG_S,
    ) -> None:
        self._samplerate = samplerate
        self._silence = silence_rms
        self._hang = hang_s

    def record(self, max_wait_s: float = MAX_WAIT_S) -> Any:
        """Capture one utterance as a float32 array. Empty array if nothing was said."""
        try:
            import numpy as np
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise MicrophoneUnavailable(f"no microphone support: {exc}") from exc

        block = int(self._samplerate * BLOCK_MS / 1000)
        collected: list[Any] = []
        speaking = False
        silent_for = 0.0
        waited = 0.0
        step = BLOCK_MS / 1000

        try:
            with sd.InputStream(
                samplerate=self._samplerate, channels=1, dtype="float32", blocksize=block
            ) as stream:
                while True:
                    chunk, _overflowed = stream.read(block)
                    level = float(np.sqrt(np.mean(np.square(chunk))))
                    if level >= self._silence:
                        speaking = True
                        silent_for = 0.0
                        collected.append(chunk.copy())
                    elif speaking:
                        silent_for += step
                        collected.append(chunk.copy())  # keep the tail of the word
                        if silent_for >= self._hang:
                            break
                    else:
                        waited += step
                        if waited >= max_wait_s:
                            break
                    if len(collected) * step >= MAX_UTTERANCE_S:
                        break
        except Exception as exc:  # noqa: BLE001 — backend errors vary
            raise MicrophoneUnavailable(f"could not record: {exc}") from exc

        if not collected:
            return np.zeros((0, 1), dtype="float32")
        return np.concatenate(collected)


class Ears:
    """Microphone plus transcriber: `listen()` gives you what was said."""

    def __init__(self, mic: Microphone, transcriber: Transcriber) -> None:
        self._mic = mic
        self._transcriber = transcriber

    def listen(self, max_wait_s: float = MAX_WAIT_S) -> Heard:
        audio = self._mic.record(max_wait_s)
        seconds = len(audio) / SAMPLE_RATE
        if seconds < MIN_SPEECH_S:
            # Too short to be a sentence. Transcribing it produces confident
            # nonsense ("Thank you.", "you") that would then be sent as a turn.
            return Heard(text="", seconds=seconds)
        said = self._transcriber.transcribe(audio)
        return Heard(
            text=said.text,
            seconds=seconds,
            language=said.language,
            confidence=said.confidence,
        )
