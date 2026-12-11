"""Speech synthesis: text in, audio bytes out.

Two synthesizers, and the choice between them is a privacy decision rather than a
taste one:

- **LocalSynth** uses the speech voices Windows already has. Nothing leaves the
  machine, it works offline, and it sounds like a 2010 satnav.
- **EdgeSynth** uses Microsoft's neural voices over the network. It sounds like a
  person — and it means the text of every spoken reply is sent to Microsoft.

That second point is why this module knows about privacy tiers at all. A Tier-0
turn is one the gateway refuses to send to any cloud model; speaking its answer
through a cloud voice would leak out the far end of the same turn. So a cloud
synth REFUSES T0 text and the local voice takes it — degraded, not disclosed.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from core.events.schema import Tier

# A dry, measured English voice reads better for an assistant than the bright
# customer-service default. Override with MIKEY_VOICE_NAME.
DEFAULT_EDGE_VOICE = "en-GB-RyanNeural"
DEFAULT_LOCAL_VOICE = ""  # empty = whatever Windows considers its default

# One neural voice per language M.I.K.E.Y speaks. There is no local equivalent
# table: the Windows voices installed on this machine are both en-US, so Hindi
# speech exists only through the neural voice — which is why `speaks()` below is
# asked rather than assumed.
EDGE_VOICES: dict[str, str] = {
    "en": DEFAULT_EDGE_VOICE,
    "hi": "hi-IN-MadhurNeural",
}


#: A sample line per language for previewing a voice. Chosen to have numbers and
#: a clause break in it, because that is where voices differ audibly — a "hello"
#: sounds much the same in all 322 of them.
SAMPLES: dict[str, str] = {
    "en": (
        "Good evening. The local model is handling this one, "
        "and your four o'clock moved to half past."
    ),
    "hi": "नमस्ते। आज तीन काम बाकी हैं, और आपकी मीटिंग साढ़े चार बजे है।",
}


def _ps_quote(value: str) -> str:
    """Escape a value for a PowerShell single-quoted literal."""
    return value.replace("'", "''")


@dataclass(frozen=True)
class VoiceOption:
    """A voice you could choose, as `mikey voices` lists it."""

    id: str  # exactly what MIKEY_VOICE_NAME takes
    synth: str  # "local" | "edge"
    locale: str
    gender: str = ""
    #: Microsoft's own personality tags ("Reliable, Authority"). Neural only;
    #: Windows voices describe themselves with nothing but a name.
    traits: tuple[str, ...] = ()

    @property
    def language(self) -> str:
        return self.locale.split("-")[0].lower()

    def sample(self) -> str:
        return SAMPLES.get(self.language, SAMPLES["en"])


def _powershell() -> str | None:
    return shutil.which("powershell") or shutil.which("pwsh")


def local_voices() -> list[VoiceOption]:
    """The speech voices Windows has installed, by asking Windows.

    Empty on a machine with no PowerShell or no speech support, which is a
    listing of no voices rather than an error — the caller is showing someone
    their options, and "none here" is one of the answers.
    """
    powershell = _powershell()
    if powershell is None:
        return []
    script = (
        "Add-Type -AssemblyName System.Speech;"
        "(New-Object System.Speech.Synthesis.SpeechSynthesizer).GetInstalledVoices()"
        " | ForEach-Object { $_.VoiceInfo }"
        ' | ForEach-Object { "$($_.Name)|$($_.Culture.Name)|$($_.Gender)" }'
    )
    try:
        done = subprocess.run(
            [powershell, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if done.returncode != 0:
        return []
    out: list[VoiceOption] = []
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not parts[0]:
            continue
        out.append(
            VoiceOption(id=parts[0], synth="local", locale=parts[1], gender=parts[2])
        )
    return out


def edge_voices(languages: tuple[str, ...] = ()) -> list[VoiceOption]:
    """Microsoft's neural voices.

    Needs the network — it is a catalogue lookup, not speech, so nothing of
    yours is sent. Raises `SynthUnavailable` when it cannot be reached, because
    unlike the local listing an empty result here would be a lie: there are
    hundreds and we simply could not see them.
    """
    try:
        import edge_tts
    except ImportError as exc:  # pragma: no cover - depends on the extra
        raise SynthUnavailable("edge-tts is not installed (uv sync --extra voice)") from exc
    try:
        listed = asyncio.run(edge_tts.list_voices())
    except Exception as exc:  # noqa: BLE001 — any network/protocol failure is the same
        raise SynthUnavailable(f"could not reach the neural voice catalogue: {exc}") from exc
    wanted = {lang.lower() for lang in languages}
    out: list[VoiceOption] = []
    for raw in listed:
        locale = str(raw.get("Locale", ""))
        if wanted and locale.split("-")[0].lower() not in wanted:
            continue
        tag = raw.get("VoiceTag") or {}
        traits = tag.get("VoicePersonalities") or []
        out.append(
            VoiceOption(
                id=str(raw.get("ShortName", "")),
                synth="edge",
                locale=locale,
                gender=str(raw.get("Gender", "")),
                traits=tuple(str(t) for t in traits),
            )
        )
    return [v for v in out if v.id]


def preview_synth(voice: str) -> tuple[Synth, str]:
    """A synth that will speak with exactly `voice`, and which kind it is.

    Resolved by looking the name up rather than guessing from its shape: a
    Windows voice is "Microsoft David Desktop" and a neural one is
    "en-GB-RyanNeural", and telling someone their voice does not exist because we
    pattern-matched the wrong way would be worse than a slow lookup.
    """
    for option in local_voices():
        if option.id.lower() == voice.lower():
            return LocalSynth(option.id), "local"
    # Not a Windows voice, so it is a neural one — EdgeSynth pins whatever name it
    # is given to English, so rendering with language "en" uses exactly that voice
    # whatever language it actually speaks.
    return EdgeSynth(voice), "edge"


class SynthUnavailable(RuntimeError):
    """This synthesizer cannot speak right now — offline, missing voice, no
    speech support on the platform. The caller falls back or stays silent; it is
    never a reason to fail the turn."""


class Synth(Protocol):
    name: str
    local: bool

    def render(self, text: str, language: str = "en") -> bytes:
        """Audio for `text`, in a container `soundfile` can decode."""
        ...

    def speaks(self, language: str) -> bool:
        """Whether this synth has a voice for `language`."""
        ...


class LocalSynth:
    """Windows' built-in speech, rendered to a WAV.

    Driven through PowerShell's System.Speech rather than a Python TTS binding on
    purpose: no extra dependency, no COM lifetime quirks, and rendering to a file
    (instead of speaking directly) means playback is ours to interrupt — which is
    what makes talking over M.I.K.E.Y possible.
    """

    name = "local"
    local = True

    def __init__(self, voice: str = DEFAULT_LOCAL_VOICE, rate: int = 1) -> None:
        self._voice = voice
        # System.Speech rate is -10..10; slightly above neutral reads as attentive
        # rather than sleepy, and shortens every reply a little.
        self._rate = max(-10, min(10, rate))
        self._cultures: frozenset[str] | None = None

    def speaks(self, language: str) -> bool:
        """Whether Windows has a voice for this language, asked once and cached.

        Not assumed: this box has David and Zira, both en-US, so a Hindi reply
        handed to the local voice would be read as English letters — worse than
        not speaking it at all, because it sounds like M.I.K.E.Y malfunctioning
        rather than like a missing voice.
        """
        if language == "en":
            return True  # the default voice on a Windows install is always English
        if self._cultures is None:
            self._cultures = self._installed_cultures()
        return any(c.split("-")[0] == language for c in self._cultures)

    @staticmethod
    def _installed_cultures() -> frozenset[str]:
        # Asks Windows through `local_voices()` rather than running its own
        # PowerShell: two code paths asking the same question is how they end up
        # disagreeing about which voices exist.
        return frozenset(voice.locale for voice in local_voices() if voice.locale)

    def render(self, text: str, language: str = "en") -> bytes:
        powershell = shutil.which("powershell") or shutil.which("pwsh")
        if powershell is None:
            raise SynthUnavailable("no PowerShell available to reach Windows speech")

        work = Path(tempfile.mkdtemp(prefix="mikey-voice-"))
        out = work / "say.wav"
        said = work / "say.txt"
        # The text is written to a file and read back by the script rather than
        # embedded in it. What M.I.K.E.Y says is model output, and model output can
        # be steered by an ingested document — any quoting scheme that puts it
        # inside a command line is one crafted sentence away from being a command.
        said.write_text(text, encoding="utf-8")
        select_voice = f"$s.SelectVoice('{_ps_quote(self._voice)}');" if self._voice else ""
        script = (
            "Add-Type -AssemblyName System.Speech;"
            "$s = New-Object System.Speech.Synthesis.SpeechSynthesizer;"
            f"{select_voice}"
            f"$s.Rate = {self._rate};"
            f"$s.SetOutputToWaveFile('{_ps_quote(str(out))}');"
            f"$t = [IO.File]::ReadAllText('{_ps_quote(str(said))}', [Text.Encoding]::UTF8);"
            "$s.Speak($t);"
            "$s.Dispose();"
        )
        try:
            done = subprocess.run(
                [powershell, "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                timeout=120,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise SynthUnavailable(f"windows speech failed: {exc}") from exc
        try:
            if done.returncode != 0 or not out.exists():
                detail = done.stderr.decode("utf-8", "replace").strip()[:200]
                raise SynthUnavailable(f"windows speech failed: {detail or 'no audio produced'}")
            return out.read_bytes()
        finally:
            shutil.rmtree(work, ignore_errors=True)


class EdgeSynth:
    """Microsoft's neural voices. Sounds real; needs the network; sends the text.

    Refuses Tier-0 text by construction — see the module docstring.
    """

    name = "edge"
    local = False

    def __init__(self, voice: str = DEFAULT_EDGE_VOICE, voices: dict[str, str] | None = None) -> None:
        self._voice = voice
        # A configured MIKEY_VOICE_NAME pins the English voice only; the others
        # still come from the table, or someone who chose a British narrator would
        # get it reading Hindi.
        self._voices = dict(voices if voices is not None else EDGE_VOICES)
        self._voices["en"] = voice

    def speaks(self, language: str) -> bool:
        return language in self._voices

    def voice_for(self, language: str) -> str:
        return self._voices.get(language, self._voice)

    def render(self, text: str, language: str = "en") -> bytes:
        try:
            import edge_tts
        except ImportError as exc:  # pragma: no cover - depends on the extra
            raise SynthUnavailable("edge-tts is not installed (uv sync --extra voice)") from exc

        async def _render() -> bytes:
            audio = bytearray()
            communicate = edge_tts.Communicate(text, self.voice_for(language))
            async for chunk in communicate.stream():
                if chunk["type"] == "audio":
                    audio.extend(chunk["data"])
            return bytes(audio)

        try:
            audio = asyncio.run(_render())
        except Exception:  # noqa: BLE001 — any network/protocol failure is the same to us
            # Once more: a dropped connection should not change the voice mid-conversation.
            try:
                audio = asyncio.run(_render())
            except Exception as exc:  # noqa: BLE001
                raise SynthUnavailable(f"neural voice unreachable: {exc}") from exc
        if not audio:
            raise SynthUnavailable("neural voice returned no audio")
        return audio


class TieredSynth:
    """The voice as the rest of the system sees it: `say(text, tier)`.

    Holds a preferred synth and the local one, and enforces the two rules that
    must not depend on remembering them at the call site — private text never
    reaches a cloud voice, and a voice that fails is silent rather than fatal.
    """

    def __init__(self, preferred: Synth, local: Synth | None = None) -> None:
        self._preferred = preferred
        self._local = local if local is not None else (preferred if preferred.local else LocalSynth())
        self.last_used: str | None = None

    def speaks(self, language: str, *, private: bool = False) -> bool:
        """Whether anything here can say something in `language`.

        `private` narrows it to the on-device voice, because a Tier-0 turn may not
        use the cloud one — the caller needs to know that BEFORE asking the model
        for a rendering nothing can speak.
        """
        for synth in self._chain():
            if private and not synth.local:
                continue
            if synth.speaks(language):
                return True
        return False

    def _chain(self) -> list[Synth]:
        chain: list[Synth] = [self._preferred]
        if self._preferred is not self._local:
            chain.append(self._local)
        return chain

    def render(self, text: str, tier: Tier = Tier.T1, language: str = "en") -> bytes | None:
        """Audio for `text`, or None if nothing could speak it."""
        if not text.strip():
            return None
        for synth in self._chain():
            if tier is Tier.T0 and not synth.local:
                # The same rule the model gateway enforces, at the other end of the
                # turn: private stays on the device, in every direction.
                continue
            if not synth.speaks(language):
                # Reading Hindi words through an en-US voice produces confident
                # nonsense. Skipping to the next synth (or staying silent) is the
                # honest outcome; the caller has already been told to fall back to
                # the written English text.
                continue
            try:
                audio = synth.render(text, language)
            except SynthUnavailable:
                continue
            self.last_used = synth.name
            return audio
        self.last_used = None
        return None


def make_synth(kind: str, voice: str = "") -> TieredSynth | None:
    """Build the configured voice. `kind` is "local" | "edge" | "off"."""
    if kind == "off":
        return None
    local = LocalSynth(voice if kind == "local" else DEFAULT_LOCAL_VOICE)
    if kind == "edge":
        return TieredSynth(EdgeSynth(voice or DEFAULT_EDGE_VOICE), local)
    return TieredSynth(local, local)
