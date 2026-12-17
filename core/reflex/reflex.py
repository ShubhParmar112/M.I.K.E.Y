"""Things M.I.K.E.Y does at once, without a model.

    "volume to 30"   "open spotify"   "remind me to call mum at 5"   "good morning"

A 3B local model is slow at these and often wrong, and they need no thought. So
`Reflex.hear()` matches the person's own words against a fixed list of requests,
and `Reflex.do()` carries one out. Anything not matched whole goes to a model as
before: a miss costs a second, and a false match does the wrong thing.

Nothing here is offered to a model as a tool. Only what a person said can set one
off, which is why these need no approval card, and why nothing destructive may
ever be added to the list.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import httpx

from core.config import Config
from core.events.schema import now
from core.events.store import EventStore
from core.proactive.agenda import Meeting, has_calendar, meetings
from core.proactive.reminders import Reminders
from core.reach import computer, files
from core.reach.desktop import open_url
from core.reflex import when

#: The name these go by in the policy table and the audit trail.
TOOL = "computer"


@dataclass(frozen=True)
class Request:
    action: str
    args: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Reply:
    text: str
    ok: bool = True
    #: Came out of the calendar, so it stays on this computer...
    private: bool = False
    #: ...and may be in words somebody else wrote.
    tainted: bool = False


SITES = {
    "youtube": "https://www.youtube.com", "gmail": "https://mail.google.com",
    "google": "https://www.google.com", "github": "https://github.com",
    "google maps": "https://www.google.com/maps", "maps": "https://www.google.com/maps",
    "whatsapp": "https://web.whatsapp.com", "google drive": "https://drive.google.com",
    "google calendar": "https://calendar.google.com", "wikipedia": "https://www.wikipedia.org",
    "netflix": "https://www.netflix.com", "chatgpt": "https://chatgpt.com",
    "linkedin": "https://www.linkedin.com", "reddit": "https://www.reddit.com",
    "claude": "https://claude.ai", "gemini": "https://gemini.google.com",
    "perplexity": "https://www.perplexity.ai", "google docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com", "google slides": "https://slides.google.com",
    "google meet": "https://meet.google.com", "google photos": "https://photos.google.com",
    "google classroom": "https://classroom.google.com", "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com", "twitter": "https://x.com", "x": "https://x.com",
    "spotify": "https://open.spotify.com", "discord": "https://discord.com/app",
    "telegram": "https://web.telegram.org", "notion": "https://www.notion.so",
    "canva": "https://www.canva.com", "figma": "https://www.figma.com",
    "stack overflow": "https://stackoverflow.com", "kaggle": "https://www.kaggle.com",
    "leetcode": "https://leetcode.com", "hugging face": "https://huggingface.co",
    "amazon": "https://www.amazon.in", "flipkart": "https://www.flipkart.com",
    "prime video": "https://www.primevideo.com", "hotstar": "https://www.hotstar.com",
}
#: What tells "w3schools.com" from "notes.txt".
_ADDRESS = re.compile(
    r"(?:https?://)?(?:[a-z0-9-]+\.)+(?:com|org|net|in|io|ai|dev|app|edu|gov|co|uk|us|me|tv|info|xyz|so|gg)"
    r"(?:/[^\s]*)?", re.I,
)

_LEAD = re.compile(
    r"^(?:(?:hey|hi|ok|okay|hello|yo|alright|all right|right|now|so|well|and)\b[\s,.!]*)*"
    r"(?:(?:mikey|jarvis)\b[\s,.!]*)?(?:(?:alright|now|so)\b[\s,]*)*"
    r"(?:(?:please|can you|could you|would you|will you|i (?:want(?:ed)?|need|would like) you to|i'd like you to|let'?s|let us"
    r"|go ahead and|just|quickly)\s+)*",
    re.I,
)
_TAIL = re.compile(r"[\s,]*(?:\b(?:please|mikey|jarvis|sir|for me|thanks|thank you)\b[\s.!?]*)*[\s.!?]*$", re.I)

_IS = r"(?:'?s| is)"
_WHEN = r"(?P<day>today|tomorrow|this week)"

#: (action, pattern). Every pattern must match the whole request.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (action, re.compile(pattern, re.I))
    for action, pattern in [
        ("time", rf"what time is it(?: now)?|what{_IS} the time(?: now)?|(?:tell me )?the time|time"),
        ("date", rf"what{_IS} (?:the |today'?s )?(?:date|day)(?: today| is it)?|what day is (?:it|today)(?: today)?"),
        ("status", rf"(?:run |give me )?(?:a |the |your )?(?:(?:system|systems|computer) )?(?:status|diagnostics?)(?: report| check)?"
                   rf"|(?:how{_IS}|what{_IS}) (?:the|my) battery(?: level| doing)?|battery(?: level| status)?"
                   rf"|how much battery(?: is left| do i have)?"),
        ("mute", r"(?:un)?mute(?: (?:the )?(?:sound|volume|audio|computer|pc))?"),
        ("volume", r"(?:(?:sets?|turn|put) )?(?:the )?volume (?:up |down )?(?:to |at )?(?P<level>\d{1,3})(?: ?%| percent)?"),
        ("volume_up", r"(?:turn (?:the )?(?:volume|sound) up|turn up (?:the )?(?:volume|sound)|volume up|louder|turn it up)"),
        ("volume_down", r"(?:turn (?:the )?(?:volume|sound) down|turn down (?:the )?(?:volume|sound)|volume down|quieter|turn it down)"),
        ("play_pause", r"(?:play|pause|resume)(?: (?:the |my )?(?:music|song|track|video|playback))?|stop the (?:music|song|video)"),
        ("next_track", r"(?:(?:play |skip to )?(?:the )?next (?:song|track)|skip(?: this)?(?: song| track)?)"),
        ("previous_track", r"(?:play |go back to )?(?:the )?(?:previous|last) (?:song|track)"),
        ("lock", r"lock (?:the |my )?(?:computer|pc|screen|laptop)"),
        ("youtube", r"(?:play|search(?: for)?|find) (?P<q>.+) on youtube|search youtube for (?P<q2>.+)"),
        ("web_search", r"(?:search (?:the )?(?:web|internet|google|online) for|google) (?P<q>.+)|search for (?P<q2>.+) (?:online|on (?:google|the (?:web|internet)))"),
        ("weather", rf"(?:(?:what{_IS}|how{_IS}|tell me) )?(?:the )?(?:weather|temperature|forecast)(?: like)?"
                    rf"(?: {_WHEN}| outside| right now| now)?(?: (?:in|for|at) (?P<place>[^?]+?))?(?: {_WHEN.replace('day', 'day2')}| right now| now)?"
                    rf"|(?:will it|is it going to) rain(?: (?P<day3>today|tomorrow))?(?: in (?P<place2>.+?))?(?: (?P<day4>today|tomorrow))?"),
        ("agenda", rf"(?:(?:what{_IS}|show me|read(?: me)?) )?(?:on )?(?:my |the )?(?:schedule|calendar|agenda)(?: (?:for|on|look like))?(?: {_WHEN})?"
                   rf"|(?:what )?do i have (?:any |anything )?(?:meetings?|events?|classes|on|planned|scheduled|on my calendar)?(?: ?{_WHEN.replace('day', 'day2')})"
                   rf"|what{_IS} on (?P<day3>today|tomorrow)"),
        ("brief", r"good morning|(?:give me |read me )?(?:my |the |a )?(?:morning |daily )?brief(?:ing)?|brief me"),
        ("reminders", r"(?:(?:what are|show(?: me)?|list|read(?: me)?|do i have any) )?(?:my |the |all )?(?:my )?(?:reminders|timers|alarms)"),
        ("cancel_reminder", r"(?:cancel|delete|remove|stop|clear) (?P<all>all )?(?:of )?(?:the |my )?(?P<last>last )?(?P<kind>reminder|timer|alarm)(?P<many>s)?(?: (?:to|about|for) (?P<what>.+))?"),
    ]
]
_REMIND = re.compile(r"(?:set (?:a |an )?)?(?:remind me|reminder)\b[\s,:]*(?P<rest>.*)", re.I | re.S)
_TIMER = re.compile(
    r"(?:set|start|create)\s+(?:an?\s+|the\s+)?(?P<before>.*?)\s*\b(?:timer|alarm)\b(?P<after>.*)"
    r"|(?:wake me(?: up)?)\b(?P<wake>.*)",
    re.I | re.S,
)
_OPEN = re.compile(
    r"(?P<verb>open|launch|start|run|access|visit|go to|take me to|bring up|pull up|show me|put)(?: up)?"
    r" (?P<what>.+?)(?: up)?", re.I
)
_INTO = re.compile(r"(?:go|jump|get|move|head|dive|step) (?:in|into|inside|in to) (?P<what>.+)", re.I)
_BROWSER = r"(?:(?:the|this|my|a) )?(?:(?:web )?browser|google chrome|chrome)"
#: "open a new tab in this browser and ...", "open chrome and ..."
_TAB = re.compile(
    rf"(?:open|launch|start)(?: up)? (?:(?:(?:a|another|the) )?(?:new )?(?:tab|window)(?: (?:in|on) {_BROWSER})?|{_BROWSER})"
    r"(?:,? (?:and|then|and then|to) (?P<then>.+))?", re.I,
)
_SEARCH = re.compile(r"(?:search(?: (?:the web|google|online))?(?: for)?|look up|google|find) (?P<q>.+)", re.I)
_IN_BROWSER = re.compile(rf" (?:in|on) (?:(?:a|another) new tab(?: (?:in|on) {_BROWSER})?|{_BROWSER})$", re.I)
_WEB = re.compile(r"(?:'s)? (?:web ?site|site|web ?page|account|inbox)$|^(?:the )?(?:web ?site|site) (?:of |for |called )?", re.I)


class Reflex:
    def __init__(
        self,
        config: Config,
        events: EventStore,
        *,
        apps: Callable[[], dict[str, str]] = computer.installed_apps,
        find_file: Callable[[files.Wanted], Path | None] = files.find,
        clock: Callable[[], datetime] = now,
    ) -> None:
        self._config = config
        self._events = events
        self._apps = apps
        self._find_file = find_file
        self._clock = clock
        self.reminders = Reminders(events, config.device_id)

    # --- what was asked ------------------------------------------------------

    def hear(self, said: str, *, here: bool = True) -> Request | None:
        """The request in `said`, or None when it needs a model. Not `here`: nothing is to be opened
        on this computer, so its apps and files are not searched, which takes seconds."""
        text = _TAIL.sub("", _LEAD.sub("", said.strip()))
        if not text or len(text) > 200:
            return None
        for action, pattern in _PATTERNS:
            if m := pattern.fullmatch(text):
                found = {k.rstrip("234"): v for k, v in m.groupdict().items() if v}
                if action == "mute" and text.lower().startswith("un"):
                    action = "unmute"
                return Request(action, found)
        m = _REMIND.fullmatch(text)
        if m and not re.match(r"(?:what|when|where|who|why|how|which|of|if)\b", m["rest"], re.I):
            return Request("remind", {"text": m["rest"]})
        if m := _TIMER.fullmatch(text):
            spoken = m["wake"] if m["wake"] is not None else f"{m['before']} {m['after']}"
            return Request("timer", {"text": spoken.strip(), "wake": m["wake"] is not None})
        if not here:
            return None
        if (m := _TAB.fullmatch(text)) and (m["then"] or re.search(r"\b(?:tab|window|browser)\b", text, re.I)):
            if not m["then"]:
                return Request("open_site", {"name": "a new tab", "url": SITES["google"]})
            if q := _SEARCH.fullmatch(m["then"]):
                return self.hear(m["then"]) or Request("web_search", {"q": q["q"]})
            then = _OPEN.fullmatch(m["then"])
            return self.opening(then["what"], web=True) if then else None
        if m := _INTO.fullmatch(text):
            wanted = replace(files.understand(m["what"]), folder=True)
            # "Let's go into detail" is not about a folder, unless one is called that here.
            named = re.search(r"\b(?:folder|directory)\b", m["what"], re.I)
            path = self._find_file(wanted) if named else files.near(wanted)
            return Request("open_file", {"path": str(path)}) if path else None
        if m := _OPEN.fullmatch(text):
            anywhere = m["verb"].lower() in ("open", "access", "bring up", "pull up")
            return self._several(m["what"]) or self.opening(m["what"], anywhere=anywhere)
        return None

    def _several(self, what: str) -> Request | None:
        """"gmail, github and spotify", when every one of them is known."""
        names = [n for n in re.split(r",\s*(?:and\s+)?|\s+and\s+(?:open )?", what) if n]
        if not 1 < len(names) < 7:
            return None
        each = [self.opening(n, anywhere=False) for n in names]
        if None in each:
            return None
        return Request("open_all", {"each": [{"action": r.action, "args": r.args} for r in each if r]})

    def opening(self, what: str, *, web: bool = False, anywhere: bool = True) -> Request | None:
        """The app, website, folder or file called `what`. `web`: only a website.
        `anywhere`: look through the files even if nothing says it is one."""
        what = re.sub(r" dot (?=\w+$)", ".", what.strip(" .!?"), flags=re.I)
        trimmed = _WEB.sub("", _IN_BROWSER.sub("", what)).strip()
        web = web or trimmed != what
        trimmed = re.sub(r"^(?:the|my)\s+", "", trimmed, flags=re.I)
        site = re.sub(r"\.com$", "", trimmed.lower())
        if not web:
            wanted = files.understand(what)
            folder = " ".join(wanted.words).title()
            if folder in files.FOLDERS and not wanted.place:
                return Request("open_file", {"path": str(Path.home() / folder)})
            if wanted.plainly_a_file and not _ADDRESS.fullmatch(trimmed) and (
                path := self._find_file(wanted)
            ):
                # "The latest download" does not name a program, so it does not start one.
                return Request("open_file", {"path": str(path), "run": not wanted.newest})
            # WhatsApp the app wins over WhatsApp the website, but "github" is not
            # GitHub Desktop and "google" is not Chrome.
            apps = self._apps()
            if name := computer.find_app(what, apps, exact=True):
                return Request("open_app", {"name": name, "id": apps[name]})
        if site in SITES:
            return Request("open_site", {"name": site, "url": SITES[site]})
        if _ADDRESS.fullmatch(trimmed):
            url = trimmed if "://" in trimmed else f"https://{trimmed.lower()}"
            return Request("open_site", {"name": trimmed, "url": url})
        if web:
            return Request("web_search", {"q": trimmed}) if trimmed else None
        if name := computer.find_app(re.sub(r" app(?:lication)?$", "", what, flags=re.I), apps):
            return Request("open_app", {"name": name, "id": apps[name]})
        if anywhere and (path := self._find_file(wanted)):
            return Request("open_file", {"path": str(path)})
        return None

    # --- doing it ------------------------------------------------------------

    def do(self, request: Request) -> Reply:
        try:
            reply: Reply = getattr(self, f"_{request.action}")(**request.args)
        except when.Past:
            return Reply("That time has already passed, sir.", ok=False)
        except computer.Unsupported as exc:
            return Reply(f"{exc}, sir.", ok=False)
        except httpx.HTTPError:
            return Reply("I can't reach the weather service at the moment, sir.", ok=False)
        except OSError as exc:
            return Reply(f"That didn't work, sir: {exc}", ok=False)
        return reply

    def _local(self) -> datetime:
        return self._clock().astimezone()

    def _time(self) -> Reply:
        return Reply(f"It's {when.clock(self._local())}, sir.")

    def _date(self) -> Reply:
        at = self._local()
        return Reply(f"It's {at:%A}, {at.day} {at:%B %Y}, sir.")

    def _status(self) -> Reply:
        parts = []
        if power := computer.battery():
            parts.append(f"battery at {power[0]} percent{', charging' if power[1] else ''}")
        parts.append(f"memory {computer.memory_used()} percent used")
        parts.append(f"{computer.disk_free_gb()} gigabytes free on disk")
        return Reply(f"All systems up, sir: {', '.join(parts)}.")

    def _mute(self) -> Reply:
        # shortcut: the key is a toggle and the current state is not read; read it
        # through Core Audio if "mute" ever unmutes somebody.
        computer.press(computer.MUTE)
        return Reply("Muted, sir.")

    def _unmute(self) -> Reply:
        # Unlike the mute key, a volume key always unmutes.
        computer.press(computer.VOLUME_UP)
        return Reply("Sound's back, sir.")

    def _volume(self, level: str) -> Reply:
        percent = min(100, int(level))
        computer.set_volume(percent)
        return Reply(f"Volume at {percent}, sir.")

    def _volume_up(self) -> Reply:
        computer.press(computer.VOLUME_UP, 5)
        return Reply("Louder, sir.")

    def _volume_down(self) -> Reply:
        computer.press(computer.VOLUME_DOWN, 5)
        return Reply("Quieter, sir.")

    def _play_pause(self) -> Reply:
        computer.press(computer.PLAY_PAUSE)
        return Reply("Done, sir.")

    def _next_track(self) -> Reply:
        computer.press(computer.NEXT_TRACK)
        return Reply("Next one, sir.")

    def _previous_track(self) -> Reply:
        # Once restarts the current track in most players; twice goes back.
        computer.press(computer.PREVIOUS_TRACK, 2)
        return Reply("Going back, sir.")

    def _lock(self) -> Reply:
        computer.lock()
        return Reply("Locked, sir.")

    def _open_app(self, name: str, id: str) -> Reply:  # noqa: A002
        computer.launch(id)
        return Reply(f"Opening {name}, sir.")

    def _open_all(self, each: list[dict[str, Any]]) -> Reply:
        replies = [self.do(Request(**r)) for r in each]
        opened = [r.text.removeprefix("Opening ").removesuffix(", sir.") for r in replies if r.ok]
        failed = [r.text for r in replies if not r.ok]
        said = [f"Opening {' and '.join(opened)}, sir."] if opened else []
        return Reply(" ".join(said + failed), ok=not failed, private=any(r.private for r in replies))

    def _open_file(self, path: str, run: bool = True) -> Reply:
        opened = files.open_file(Path(path), run=run)
        return Reply(f"{opened.output}, sir.", ok=opened.ok)

    def _open_site(self, name: str, url: str) -> Reply:
        opened = open_url(url)
        return Reply(f"Opening {name}, sir." if opened.ok else opened.output, ok=opened.ok)

    def _youtube(self, q: str) -> Reply:
        return self._open_site(
            f"YouTube for {q}", f"https://www.youtube.com/results?search_query={quote_plus(q)}"
        )

    def _web_search(self, q: str) -> Reply:
        return self._open_site(
            f"a search for {q}", f"https://www.google.com/search?q={quote_plus(q)}"
        )

    # --- reminders -----------------------------------------------------------

    def _remind(self, text: str) -> Reply:
        at = self._local()
        found = when.find(text, at)
        what = re.sub(r"^(?:to|about|that|me to)\s+", "", found[1] if found else text, flags=re.I)
        if not found:
            example = what.strip(" .") or "call home"
            return Reply(f"When, sir? For example: “remind me to {example} at 5”.", ok=False)
        if not what:
            return Reply("Of what, sir? For example: “remind me to call home at 5”.", ok=False)
        self.reminders.set(what, found[0])
        return Reply(f"I'll remind you {when.say(found[0], at)}, sir: {what}.")

    def _timer(self, text: str, wake: bool) -> Reply:
        at = self._local()
        found = when.find(text, at, bare=True)
        if not found:
            return Reply("For how long, sir, or for when?", ok=False)
        label = re.sub(r"^(?:for|called|to)\b\s*|\s*\bfor$", "", found[1], flags=re.I).strip()
        self.reminders.set("time to wake up" if wake else label, found[0])
        return Reply(f"Set, sir. I'll call you {when.say(found[0], at)}.")

    def _reminders(self) -> Reply:
        waiting = self.reminders.pending()
        if not waiting:
            return Reply("Nothing is set, sir.")
        at = self._local()
        return Reply(
            "\n".join(f"{r.text or 'Timer'}, {when.say(r.due, at)}." for r in waiting),
            private=True,
        )

    def _cancel_reminder(
        self, kind: str, all: str = "", last: str = "", many: str = "", what: str = ""  # noqa: A002
    ) -> Reply:
        waiting = self.reminders.pending()
        if what:
            waiting = [r for r in waiting if what.lower().strip() in r.text.lower()]
        elif kind.lower() == "timer":
            waiting = [r for r in waiting if not r.text] or waiting
        if not waiting:
            return Reply("I have nothing like that set, sir.", ok=False)
        if last:
            waiting = [max(waiting, key=lambda r: r.id)]  # ids are made in time order
        elif len(waiting) > 1 and not (all or many):
            at = self._local()
            listed = "; ".join(f"{r.text or 'timer'} {when.say(r.due, at)}" for r in waiting)
            return Reply(f"Which one, sir? {listed}.", ok=False, private=True)
        for r in waiting:
            self.reminders.close(r.id, "cancelled")
        return Reply(
            "Cancelled, sir." if len(waiting) == 1 else f"Cancelled all {len(waiting)}, sir."
        )

    # --- the day -------------------------------------------------------------

    def _agenda(self, day: str = "today") -> Reply:
        if not has_calendar(self._events):
            return Reply(
                "I don't have your calendar yet, sir. Export it as an .ics file and run "
                "`mikey ingest` on it.", ok=False,
            )
        at = self._local()
        start = at.replace(hour=0, minute=0, second=0, microsecond=0)
        day = day.lower()
        if day == "tomorrow":
            start += timedelta(days=1)
        found = meetings(self._events, start, start + timedelta(days=7 if day == "this week" else 1))
        if not found:
            return Reply(f"Nothing in the calendar {day}, sir.", private=True)
        return Reply(
            "\n".join(_spoken(m, at, dated=day == "this week") for m in found),
            private=True, tainted=True,
        )

    def _brief(self) -> Reply:
        at = self._local()
        hello = "morning" if at.hour < 12 else "afternoon" if at.hour < 18 else "evening"
        lines = [f"Good {hello}, sir. It's {when.clock(at)} on {at:%A}, {at.day} {at:%B}."]
        if self._config.place:
            try:
                lines.append(self._forecast(self._config.place, "today"))
            except httpx.HTTPError:
                pass  # a brief without the weather is still a brief
        end = at.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
        today = [m for m in meetings(self._events, at, end) if not m.all_day]
        if today:
            lines.append("In your calendar: " + " ".join(_spoken(m, at) for m in today))
        elif has_calendar(self._events):
            lines.append("Nothing more in the calendar today.")
        due = [r for r in self.reminders.pending() if r.due < end and r.text]
        if due:
            lines.append(
                "To remember: " + "; ".join(f"{r.text}, {when.say(r.due, at)}" for r in due) + "."
            )
        return Reply("\n".join(lines), private=bool(today or due), tainted=bool(today))

    # --- the weather ---------------------------------------------------------

    def _weather(self, place: str = "", day: str = "today") -> Reply:
        if m := re.search(r"\s*\b(today|tomorrow|right now|now)$", place, re.I):
            place, day = place[: m.start()], m[1]
        place = place.strip() or self._config.place
        if not place:
            return Reply(
                "Where, sir? Ask “weather in Mumbai”, or set MIKEY_PLACE once.", ok=False
            )
        return Reply(self._forecast(place, "tomorrow" if day.lower() == "tomorrow" else "today"))

    def _forecast(self, place: str, day: str) -> str:
        """From Open-Meteo: no account and no key. It is told the place, nothing else."""
        with httpx.Client(timeout=6.0) as http:
            found = http.get(
                "https://geocoding-api.open-meteo.com/v1/search", params={"name": place, "count": 1}
            ).raise_for_status().json().get("results")
            if not found:
                return f"I don't know where {place} is, sir."
            data = http.get(
                "https://api.open-meteo.com/v1/forecast",
                params={
                    "latitude": found[0]["latitude"], "longitude": found[0]["longitude"],
                    "current": "temperature_2m,weather_code", "timezone": "auto", "forecast_days": 2,
                    "daily": "weather_code,temperature_2m_max,temperature_2m_min,"
                             "precipitation_probability_max",
                },
            ).raise_for_status().json()
        i = 1 if day == "tomorrow" else 0
        daily = data["daily"]
        high, low = round(daily["temperature_2m_max"][i]), round(daily["temperature_2m_min"][i])
        rain = daily["precipitation_probability_max"][i]
        chance = f" Chance of rain {rain} percent." if rain else ""
        name = found[0]["name"]
        if i:
            return f"{name} tomorrow: {_sky(daily['weather_code'][i])}, {low} to {high} degrees.{chance}"
        current = data["current"]
        return (
            f"{name}: {round(current['temperature_2m'])} degrees and "
            f"{_sky(current['weather_code'])}, {low} to {high} today.{chance}"
        )


def _spoken(m: Meeting, at: datetime, dated: bool = False) -> str:
    time = "All day" if m.all_day else when.clock(m.start) + (f" {m.zone} time" if m.zone else "")
    day = f"{m.start:%A}, " if dated and m.start.date() != at.date() else ""
    return f"{day}{time}: {m.title}{f', {m.where}' if m.where else ''}."


def _sky(code: int) -> str:
    """A WMO weather code in words."""
    for limit, words in (
        (0, "clear"), (2, "partly cloudy"), (3, "overcast"), (48, "foggy"), (57, "drizzling"),
        (67, "raining"), (77, "snowing"), (82, "showery"), (86, "snow showers"),
    ):
        if code <= limit:
            return words
    return "stormy"
