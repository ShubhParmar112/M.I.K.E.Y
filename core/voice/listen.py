"""Hearing: microphone in, text out.

Speech recognition here runs locally (faster-whisper on the CPU), because a
microphone is the one input that picks things up you did not mean to send.

The voice screen can hear too, through Chrome's own recognition, which is far more
accurate and sends the sound to Google. That is the person's choice, made on that
screen, and it only runs while M.I.K.E.Y is awake: waiting for its name is always done
here. What it hears arrives as `Microphone.words`, and when nothing arrives the sound
recorded here is transcribed as before.

Recording stops on silence rather than on a keypress. Having to press a key to
stop talking is the difference between a conversation and a walkie-talkie.
"""

from __future__ import annotations

import contextlib
import io
import queue
import re
import threading
import time
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any, Protocol

from core.voice import gpu
from core.voice.language import SPOKEN_LANGUAGES

SAMPLE_RATE = 16_000  # what Whisper expects; resampling later would only lose fidelity
BLOCK_MS = 30

# Speech is this many times louder than the room, within sane limits. These are RMS
# amplitudes of float32 samples.
OVER_ROOM = 2.6
QUIETEST_RMS, LOUDEST_RMS = 0.004, 0.05
RELEASE = 0.6
# How long it has to stay loud to be a word starting rather than a click, how much
# from before that is kept, and how much has to be loud in all.
START_S = 0.09
PRE_ROLL_S = 0.5
MIN_VOICED_S = 0.24
# How long a pause has to last before it counts as "finished talking". Shorter and
# it cuts you off mid-thought; longer and every exchange has a dead second in it.
SILENCE_HANG_S = 0.9
# Give up waiting for speech that never comes.
MAX_WAIT_S = 20.0
MAX_UTTERANCE_S = 60.0
# Anything shorter than this is a cough, a chair, or a door. Raised from 0.35
# after a live session: sub-second knocks and breaths were reaching Whisper,
# which never returns nothing — it returns "Thank you.", "¡Vuelo!", or a line of
# Gurmukhi. "Hey Mikey" takes about 0.8s, so this has room to spare.
MIN_SPEECH_S = 0.5
# How long to give the browser to say what it heard before working it out here, and how
# long after its last words another piece of the same sentence may follow.
BROWSER_S = 2.5
SETTLE_S = 0.5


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
        prompt: str = "",
    ) -> None:
        self._model_name = model
        # What to expect, in Whisper's own style. Without it "Hey Mikey" in an Indian
        # accent came back as "my teeth" and "in my key": measured over four voices and
        # 32 clips, the name was heard 22 times without this and 32 times with it.
        self._prompt = prompt
        self._compute_type = compute_type
        # An English-only model can only ever answer "en"; pinning anything else
        # would silently produce nonsense rather than an error.
        self._language = "en" if model.endswith(".en") else language.lower()
        # Where an undecidable detection lands. The written language, because
        # answering in the language of the screen is never *wrong*, only less
        # natural — the same conservative direction `heard_language` takes.
        self._default_language = written if written in SPOKEN_LANGUAGES else "en"
        self._model: Any = None
        self._on_card = False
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
            if gpu.ready():
                try:
                    # Not half precision: on small NVIDIA cards (MX450) it hears nothing at all.
                    self._model = WhisperModel(self._model_name, device="cuda", compute_type="int8_float32")
                    self._on_card = True
                    return
                except (RuntimeError, ValueError):
                    pass  # its memory is taken, by the local model perhaps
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
        try:
            return self._transcribe(audio)
        except RuntimeError:
            if not self._on_card:
                raise
            # The card gave out, which a full one does halfway. The processor does not.
            with self._lock:
                from faster_whisper import WhisperModel

                self._model = WhisperModel(self._model_name, device="cpu", compute_type=self._compute_type)
                self._on_card = False
            return self._transcribe(audio)

    def _transcribe(self, audio: Any) -> Transcript:
        self.load()
        assert self._model is not None
        language, confidence = self._choose_language(audio)
        options: dict[str, Any] = {
            "beam_size": 1,  # greedy: on a CPU this is most of the latency
            "condition_on_previous_text": False,  # each utterance stands alone
            "vad_filter": True,
            # Always pinned now, never left to auto: see `_choose_language`.
            "language": language,
            "initial_prompt": self._prompt or None,
            # Whisper always works through thirty seconds. Given only what there is, the
            # words were the same on six clips and came in half the time.
            "chunk_length": min(30, len(audio.flatten()) // SAMPLE_RATE + 2),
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


def transcribe_recording(transcriber: Transcriber, data: bytes) -> Transcript:
    """A clip recorded on another device (the phone), in whatever container its
    browser chose: mp4 on an iPhone, webm on Android. Decoded here, so the sound
    never leaves this computer either."""
    try:
        from faster_whisper import decode_audio
    except ImportError as exc:
        raise MicrophoneUnavailable(
            "faster-whisper is not installed (uv sync --extra voice)"
        ) from exc
    return transcriber.transcribe(decode_audio(io.BytesIO(data), sampling_rate=SAMPLE_RATE))


class Loudness:
    """Whether a block of sound is louder than this room usually is.

    Relative rather than fixed: a set level is deaf to a quiet microphone, and next
    to a fan it never hears the end of a sentence. The quietest tenth of the last
    few seconds is the room, because even fast speech has gaps in it.
    """

    def __init__(self) -> None:
        self._recent: deque[float] = deque(maxlen=int(6000 / BLOCK_MS))
        self.threshold = LOUDEST_RMS

    def loud(self, level: float, speaking: bool) -> bool:
        self._recent.append(level)
        if len(self._recent) < 10:
            return False  # the first third of a second, once: learning the room
        room = sorted(self._recent)[len(self._recent) // 10]
        self.threshold = min(max(room * OVER_ROOM, QUIETEST_RMS), LOUDEST_RMS)
        # Ending takes a clearer drop than starting, so a soft syllable does not.
        return level >= self.threshold * (RELEASE if speaking else 1.0)


class Microphone:
    """Records one utterance: waits for speech, then stops when it ends.

    The microphone stays open between utterances. Working out what was said takes a
    couple of seconds, and a name called during them used to be lost.
    """

    def __init__(self, samplerate: int = SAMPLE_RATE, hang_s: float = SILENCE_HANG_S) -> None:
        self._samplerate = samplerate
        self._hang = hang_s
        self._loudness = Loudness()
        self._stream: Any = None
        #: How loud the room is now, 0 to 1. A fifth is where a sound counts as speech.
        self.level = 0.0
        #: Set from another thread to stop waiting for somebody to speak.
        self.called = threading.Event()
        #: What the voice screen is hearing with: "off", "on", or "busy" mid-sentence.
        self.browser = "off"
        #: What it heard, from another thread.
        self.words: queue.Queue[str] = queue.Queue()
        # Bounded: after a long answer only the last half minute is worth hearing.
        self._blocks: queue.Queue[Any] = queue.Queue(maxsize=int(30_000 / BLOCK_MS))

    def _open(self) -> None:
        if self._stream is not None:
            return
        try:
            import sounddevice as sd
        except (ImportError, OSError) as exc:
            raise MicrophoneUnavailable(f"no microphone support: {exc}") from exc

        def keep(chunk: Any, *_: Any) -> None:
            if self._blocks.full():
                with contextlib.suppress(queue.Empty):
                    self._blocks.get_nowait()
            self._blocks.put_nowait(chunk.copy())

        try:
            self._stream = sd.InputStream(
                samplerate=self._samplerate, channels=1, dtype="float32",
                blocksize=int(self._samplerate * BLOCK_MS / 1000), callback=keep,
            )
            self._stream.start()
        except Exception as exc:  # noqa: BLE001 — backend errors vary
            self._stream = None
            raise MicrophoneUnavailable(f"could not record: {exc}") from exc

    def forget(self) -> None:
        """Drop what was heard while nobody was listening, such as our own voice."""
        with contextlib.suppress(queue.Empty):
            while True:
                self._blocks.get_nowait()

    def told(self) -> str:
        """What the browser heard, once it has finished. Empty when it heard nothing."""
        parts: list[str] = []
        start = time.monotonic()
        ends = start + (BROWSER_S if self.browser != "off" else 0.0)
        while not self.words.empty() or time.monotonic() < ends:
            try:
                parts.append(self.words.get(timeout=0.05))
                ends = time.monotonic() + SETTLE_S
            except queue.Empty:
                if self.browser == "busy" and time.monotonic() - start < MAX_UTTERANCE_S:
                    ends = max(ends, time.monotonic() + SETTLE_S)
        return " ".join(parts).strip()

    def record(self, max_wait_s: float = MAX_WAIT_S) -> Any:
        """Capture one utterance as a float32 array. Empty array if nothing was said."""
        self._open()

        def blocks() -> Iterator[Any]:
            while True:
                try:
                    yield self._blocks.get(timeout=3.0)
                except queue.Empty as exc:
                    self._stream = None  # unplugged; the next call opens it afresh
                    raise MicrophoneUnavailable("the microphone stopped sending sound") from exc

        try:
            return self.utterance(blocks(), max_wait_s)
        finally:
            self.level = 0.0

    def utterance(self, blocks: Iterator[Any], max_wait_s: float = MAX_WAIT_S) -> Any:
        """The first thing said in `blocks`, from just before it starts."""
        import numpy as np

        step = BLOCK_MS / 1000
        # The start of a word is quieter than its middle. "Hey Mikey" without its
        # "Hey" is "my teeth", so the moment before it got loud is kept too.
        before: deque[Any] = deque(maxlen=int(PRE_ROLL_S / step))
        said: list[Any] = []
        run = voiced = silent = waited = 0.0
        for chunk in blocks:
            if not self.words.empty():
                break  # the browser already has it
            level = float(np.sqrt(np.mean(np.square(chunk))))
            loud = self._loudness.loud(level, bool(said))
            self.level = min(1.0, level / (self._loudness.threshold * 5))
            if not said:
                if self.called.is_set():
                    break
                before.append(chunk)
                run = run + step if loud else 0.0
                waited += step
                if run >= START_S:
                    said, voiced, silent = list(before), run, 0.0
                elif waited >= max_wait_s:
                    break
                continue
            said.append(chunk)
            voiced += step if loud else 0.0
            silent = 0.0 if loud else silent + step
            if silent >= self._hang or len(said) * step >= MAX_UTTERANCE_S:
                if voiced >= MIN_VOICED_S:
                    return np.concatenate(said)
                said, run = [], 0.0  # a knock or a click: keep waiting
                before.clear()
        return np.zeros((0, 1), dtype="float32")


#: A sentence that stops on one of these is not finished, however long the pause.
_UNFINISHED = re.compile(
    r"(?:[,;:-]|\b(?:and|or|but|so|because|if|when|while|that|which|to|of|in|on|at|by|for|"
    r"with|from|about|into|the|a|an|my|your|his|her|our|their|is|are|was|were))$",
    re.IGNORECASE,
)


class Ears:
    """Microphone plus transcriber: `listen()` gives you what was said."""

    def __init__(self, mic: Microphone, transcriber: Transcriber) -> None:
        self._mic = mic
        self._transcriber = transcriber

    def forget(self) -> None:
        self._mic.forget()

    def listen(
        self, max_wait_s: float = MAX_WAIT_S, on_sound: Callable[[], None] = lambda: None
    ) -> Heard:
        """The next thing said. `on_sound` is called once there is something to work
        out, which is the slow part."""
        with contextlib.suppress(queue.Empty):
            while True:
                self._mic.words.get_nowait()  # about something already dealt with
        heard = self._listen(max_wait_s, on_sound)
        # "What's the weather in..." (thinks) "...London" is one question.
        for _ in range(2):
            if not _UNFINISHED.search(heard.text.strip()):
                break
            more = self._listen(2.0, on_sound)
            if more.empty:
                break
            heard.text = f"{heard.text.strip()} {more.text.strip()}"
            heard.seconds += more.seconds
        return heard

    def _listen(self, max_wait_s: float, on_sound: Callable[[], None]) -> Heard:
        audio = self._mic.record(max_wait_s)
        seconds = len(audio) / SAMPLE_RATE
        if (len(audio) or not self._mic.words.empty()) and (words := self._mic.told()):
            self._mic.forget()  # the same words, as sound
            on_sound()
            return Heard(text=words, seconds=seconds)
        if seconds < MIN_SPEECH_S:
            # Too short to be a sentence. Transcribing it produces confident
            # nonsense ("Thank you.", "you") that would then be sent as a turn.
            return Heard(text="", seconds=seconds)
        on_sound()
        said = self._transcriber.transcribe(audio)
        return Heard(
            text=said.text,
            seconds=seconds,
            language=said.language,
            confidence=said.confidence,
        )
