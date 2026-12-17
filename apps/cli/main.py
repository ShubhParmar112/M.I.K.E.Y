"""M.I.K.E.Y CLI — the Gen 1 user surface.

`mikey chat` starts (or reuses) the local gateway and opens an interactive
session with live approval cards. `mikey trace` answers "why did you do that?".
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import typer
import uvicorn
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.table import Table
from rich.tree import Tree

from apps import surface as _surface
from apps.surface import (
    BASE,
    approval_body,
    TOO_LATE,
    answer_marks,
    send_approval,
    stream_mission,
    stream_turn,
)
from apps.surface import served_tag as _served_tag
from core.config import CONFIG
from core.cost.governor import LOCAL_PROVIDERS


app = typer.Typer(help="M.I.K.E.Y — personal AI cognitive operating system (Gen 1)")
console = Console()


def _server_running() -> bool:
    try:
        return _surface.rget(f"{BASE}/v1/health", timeout=2.0).status_code == 200
    except httpx.HTTPError:
        return False


def _warn_if_stale() -> None:
    """A reused gateway may be running older code than this CLI — say so loudly."""
    from core.gateway.app import build_id

    try:
        running = _surface.rget(f"{BASE}/v1/health", timeout=2.0).json().get("build", "?")
    except httpx.HTTPError:
        return
    local = build_id()
    if running != local:
        console.print(
            Panel(
                f"gateway is running build [bold]{running}[/bold] but your code is "
                f"[bold]{local}[/bold].\nQuit any open 'mikey chat' windows and rerun "
                "so the gateway restarts on current code.",
                title="STALE GATEWAY",
                border_style="red",
            )
        )


def _start_server_in_thread() -> None:
    from core.gateway.app import create_app

    server = uvicorn.Server(
        uvicorn.Config(create_app(), host=CONFIG.bind, port=CONFIG.port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(50):
        if _server_running():
            return
        time.sleep(0.2)
    raise RuntimeError("gateway failed to start")


def _ensure_server() -> None:
    if not _server_running():
        console.print("[dim]starting local gateway…[/dim]")
        _start_server_in_thread()
    else:
        _warn_if_stale()


def _get_ready() -> None:
    """A question is coming: what is slow to start can start now."""
    with contextlib.suppress(httpx.HTTPError), _surface.client(timeout=30) as client:
        client.post(f"{BASE}/v1/ready")


def _refresh_kept_gateway() -> None:
    """The gateway the keeper runs outlives this window, so restarting `mikey jarvis` has
    to restart it too, or changed code would never be picked up."""
    from apps import keeper

    if keeper.running() and keeper.code_is_newer():
        console.print("[dim]the code has changed: restarting the gateway…[/dim]")
        if not keeper.ask(keeper.RESTART, keeper.up):
            console.print(f"[red]the gateway did not come back[/red], see {keeper.LOG}")


@app.command()
def serve(
    bind: str = typer.Option(
        None,
        "--bind",
        help="Interface to listen on. 'lan' means every interface, so other "
        "devices on your network can reach it. Default: localhost only.",
    ),
) -> None:
    """Run the gateway in the foreground (for a separate terminal)."""
    from core.gateway.app import create_app
    from core.gateway.auth import reachable_host

    host = CONFIG.bind if bind is None else ("0.0.0.0" if bind == "lan" else bind)  # noqa: S104
    if host not in ("127.0.0.1", "localhost", "::1", "[::1]"):
        # Said plainly, once, at the point of exposure. Listening on the network
        # is the right thing to do for a phone and the wrong thing to do by
        # accident, and the difference is whether anyone said it out loud.
        console.print(
            Panel(
                f"listening on [bold]{host}:{CONFIG.port}[/bold] — reachable from your "
                f"network, not just this machine.\nEvery request needs the bearer "
                f"token; run [bold]mikey pair[/bold] to enrol a device.\n"
                f"[dim]reachable at http://{reachable_host(host)}:{CONFIG.port}[/dim]",
                title="EXPOSED TO THE NETWORK",
                border_style="yellow",
            )
        )
    uvicorn.run(create_app(), host=host, port=CONFIG.port)


def _devices() -> Any:
    from core.events.store import EventStore
    from core.gateway.devices import DeviceRegistry
    from core.storage.db import Database

    CONFIG.ensure_dirs()
    return DeviceRegistry(EventStore(Database(CONFIG.db_path)), CONFIG.device_id)


@app.command("devices")
def devices_cmd() -> None:
    """List the phones and other devices that can reach M.I.K.E.Y."""
    live = _devices().devices()
    if not live:
        console.print("[dim]no devices: add one with[/dim] mikey pair <name>")
    for d in live:
        console.print(f"[bold]{d.name}[/bold] · since {d.enrolled.astimezone():%d %b %Y %H:%M}")


@app.command("android")
def android_cmd(
    cable: bool = typer.Option(False, help="keep using the cable; do not switch to the network"),
    app_: bool = typer.Option(False, "--app", help='install the app that answers to "Hey Mikey" there'),
    brain: bool = typer.Option(False, help="with --app: also the small model it thinks with when this computer is off (1.2 GB)"),
) -> None:
    """Connect the Android phone Mikey uses by himself. Plug it in the first time, and
    again after the phone restarts."""
    from core.reach.android import Android, PhoneError

    phone = Android(CONFIG.home)
    if app_:
        _install_android_app(phone, brain)
        return
    try:
        console.print(f"[green]connected:[/green] {phone.about()}")
        if not cable:
            console.print(f"answers without the cable at {phone.unplug()}, until it restarts")
        console.print(phone.look().text(), markup=False)
    except PhoneError as exc:
        console.print(f"[red]{exc}[/red]", highlight=False)
        raise typer.Exit(1) from None


def _install_android_app(phone: Any, brain: bool) -> None:
    from apps.android.build import BRAIN, build, fetch
    from apps.android.install import APP, DEVICE, give_brain, install, tailnet_url
    from core.reach.android import PhoneError

    url = tailnet_url()
    if not url:
        console.print("[red]Tailscale is needed[/red], so that the phone can reach this computer from anywhere")
        raise typer.Exit(1)
    console.print("[dim]building the app…[/dim]")
    try:
        apk = build()
        console.print(f"[dim]installing it on {phone.about()}…[/dim]")
        left = install(phone, apk, url, _devices().enrol(DEVICE)[1])
        if brain:
            console.print("[dim]its own small model: 1.2 GB, which takes a while without a cable…[/dim]")
            give_brain(phone, fetch(BRAIN))
    except (PhoneError, SystemExit) as exc:
        console.print(f"[red]{exc}[/red]", highlight=False)
        raise typer.Exit(1) from None
    console.print(f'[green]installed.[/green] Say "Hey Mikey" to the phone. [dim]({APP}, connected to {url})[/dim]')
    for what in left:
        console.print(f"[yellow]to do on the phone:[/yellow] {what}")


@app.command("revoke")
def revoke_cmd(name: str = typer.Argument(..., help="the device to cut off")) -> None:
    """Cut a device off. Takes effect on its next request; no restart needed."""
    if not _devices().revoke(name):
        console.print(f"[red]no such device:[/red] {name}")
        raise typer.Exit(1)
    console.print(f"[green]revoked[/green] {name}")


def _open_web(view: str = "") -> None:
    import webbrowser

    from core.gateway.auth import pair_url

    _, token = _devices().enrol("browser")
    webbrowser.open(pair_url(BASE, token) + view)


@app.command("web")
def web_cmd() -> None:
    """Open the web client in your browser, already signed in."""
    ours = not _server_running()
    _ensure_server()
    _open_web()
    console.print(f"[green]opened[/green] {BASE}")
    if ours:  # the gateway is a thread of this process and dies with it
        console.print("[dim]keep this window open; ctrl+c stops Mikey[/dim]")
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass


@app.command("graph")
def graph_cmd(
    name: str = typer.Argument("", help="a person, place or thing; empty lists the most mentioned"),
) -> None:
    """Show what appears together in memory, and how often."""
    _ensure_server()
    resp = _surface.rget(f"{BASE}/v1/graph", params={"entity": name}, timeout=30.0)
    if resp.status_code == 404:
        console.print(f"[dim]nothing in memory mentions {name}[/dim]")
        return
    data = resp.json()
    if not name:
        for e in data["entities"]:
            console.print(f"{e['memories']:>4}  {e['entity']}", markup=False)
        return
    console.print(f"{data['entity']}: in {data['memories']} memories", markup=False)
    for r in data["related"]:
        mark = "" if r["trusted"] else "  (untrusted source)"
        console.print(f"{r['weight']:>4}  {r['entity']}{mark}", markup=False)


@app.command()
def pair(
    name: str = typer.Argument("phone", help="what to call this device"),
    url: str = typer.Option(
        "", "--url", help="the address the device will use, e.g. https://laptop.tailnet.ts.net"
    ),
) -> None:
    """Enrol another device (your phone): prints the URL and token to use.

    Each device gets its own token. Pairing a name again replaces its token.

    The token goes in the URL *fragment*, which browsers never send to a server —
    so pairing does not leave the credential in an access log, a proxy's history,
    or the Referer of anything the page later loads.
    """
    from core.gateway.auth import pair_url, reachable_host

    if url and not url.startswith(("http://", "https://")):
        console.print("[red]--url must start with http:// or https://[/red]")
        raise typer.Exit(1)
    try:
        name, token = _devices().enrol(name)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from None
    base = url or f"http://{reachable_host(CONFIG.bind)}:{CONFIG.port}"
    link = pair_url(base, token)

    if not url and not CONFIG.bound_wide:
        console.print(
            Panel(
                "The gateway is bound to [bold]localhost[/bold], so another device "
                "cannot reach it yet.\nStart it with [bold]mikey serve --bind lan[/bold] "
                "(or set MIKEY_BIND) first, or use Tailscale and pass its address with "
                "[bold]--url[/bold].",
                title="not reachable yet",
                border_style="yellow",
            )
        )

    try:  # optional: the URL below is enough on its own
        import qrcode

        qr = qrcode.QRCode(border=2)
        qr.add_data(link)
        # Drawn with coloured spaces rather than block characters, because
        # qrcode's own print_ascii() uses U+2580-range half-blocks and a cp1252
        # console raises mid-render trying to encode them — the same failure the
        # approval card's ASCII-only rule exists for. Spaces encode everywhere,
        # and two per module keeps the aspect ratio square enough to scan.
        from rich.text import Text

        for row in qr.get_matrix():
            # Built as Text rather than markup: rich trims whitespace-only markup
            # spans, which silently rendered the whole code blank.
            line = Text()
            for dark in row:
                # A dark module carries "##" *and* a black background, so it reads
                # as a solid cell in a colour terminal and still as a filled one
                # where colour is unavailable (a redirected or dumb console).
                line.append("##" if dark else "  ", style="on black" if dark else "on white")
            console.print(line)
    except ImportError:
        console.print("[dim](install `qrcode` for a scannable code: uv add qrcode)[/dim]")

    console.print(
        Panel(
            f"[bold]{link}[/bold]\n\n"
            "[dim]Shown once. Anything holding this link can approve actions, so treat it "
            f"like a password. `mikey revoke {name}` cuts this device off.[/dim]",
            title=f"pair {name}",
            border_style="green",
        )
    )


def _fallback_subtitle(ev: dict[str, Any], primary: str) -> str | None:
    """What to say when someone other than the primary answered.

    The distinction that matters is not *which* provider took over but whether it
    was another cloud model or the 3B local one — the first is a step sideways, the
    second is the point at which answers stop being trustworthy on anything
    multi-step. Saying "rate-limited" for either is what left a whole evening's bad
    answers looking like M.I.K.E.Y had simply got stupid.
    """
    served = ev.get("served_by")
    if not served or served == primary:
        return None
    local = served in LOCAL_PROVIDERS
    if ev.get("quota_exhausted"):
        if not local:
            return (
                f"[yellow]{primary} is out of quota for today — {served} is covering. "
                "Quality should be comparable.[/yellow]"
            )
        return (
            f"[red]{primary} is OUT OF QUOTA FOR TODAY and there is no other cloud "
            f"provider configured — answers now come from {served}, a much weaker "
            "local model. Expect mistakes on anything multi-step until the quota "
            "resets. `mikey providers` shows how to add another.[/red]"
        )
    if not local:
        return f"[dim]answered by {served} — {primary} was rate-limited/offline[/dim]"
    return (
        f"[yellow]on local model ({served}) — every cloud provider was "
        "rate-limited or offline[/yellow]"
    )


def _quota_line(health: dict[str, Any]) -> str | None:
    """A word about today's token allowance, when there is one worth saying.

    The free tier runs out of tokens per day long before it runs out of anything
    else, and the symptom is not an error — it is answers quietly getting worse
    because a 3B local model took over. Saying it at the top of the conversation
    is the difference between "M.I.K.E.Y is being stupid tonight" and "I have
    about four good exchanges left".
    """
    providers = (health.get("today") or {}).get("providers") or []
    at_risk = [p for p in providers if p.get("exhausted") or p.get("warning")]
    if not at_risk:
        return None
    p = max(at_risk, key=lambda p: p.get("fraction", 0.0))
    # Whether this matters depends entirely on what is behind it: a spent allowance
    # with another cloud provider in the chain is a non-event.
    backup = [
        name for name in _chain_providers(health)
        if name != p["provider"] and name not in LOCAL_PROVIDERS
    ]
    used = (
        f"{p['calls']:,}/{p['call_cap']:,} of today's requests"
        if p.get("metered_by") == "calls"
        else f"{p['tokens']:,}/{p['cap']:,} of today's tokens"
    )
    if p.get("exhausted"):
        if backup:
            return f"[dim]{p['provider']} has used {used} — {backup[0]} is covering[/dim]"
        return (
            f"[red]{p['provider']} has used {used} — answers today come from the "
            "local model, which is much weaker. `mikey providers` shows how to add "
            "another cloud provider[/red]"
        )
    left = p.get("calls_left")
    tail = f" — roughly {left} more calls" if left else ""
    color = "dim" if backup else "yellow"
    return f"[{color}]{p['provider']}: {used} used{tail}[/{color}]"


def _chain_providers(health: dict[str, Any]) -> list[str]:
    """Every provider that could serve a turn, primary first."""
    chain = [str(health.get("provider", ""))]
    chain += [f.strip() for f in str(health.get("fallback") or "").split(",") if f.strip()]
    return [c for c in chain if c]


_URGENCY_COLOR = {"high": "red", "normal": "yellow", "low": "dim"}


class _Sitting:
    """How much this session has already been interrupted.

    Lives in the surface rather than the gateway because only the surface knows
    whether anyone is actually sitting here — the same queue shown to a person who
    just opened a session and to one who has been talking for an hour deserves
    different restraint.
    """

    def __init__(self) -> None:
        self.said = 0
        self.delivered_at: list[Any] = []
        #: Held-back reasons already mentioned. Without this the same
        #: "(1 more held back — outside waking hours)" printed after EVERY turn
        #: for a whole evening, which is how a useful line becomes wallpaper.
        self.mentioned_holds: set[str] = set()


def _collect_nudges(
    sitting: _Sitting, mouth: Any | None = None, how: str = "chat"
) -> list[dict[str, Any]]:
    """Say anything M.I.K.E.Y noticed while nobody was looking — as much of it as
    is warranted right now — and mark what was said.

    Reading the queue does not close it; this does, and only after actually putting
    something in front of someone. A nudge consumed by a health check is a nudge
    that was never delivered. What the budget holds back stays pending for later.
    """
    from core.proactive.discipline import Attention, choose
    from core.proactive.nudge import Nudge

    try:
        body = _surface.rget(f"{BASE}/v1/nudges", timeout=5.0).json()
    except (httpx.HTTPError, ValueError):
        return []
    pending = body.get("nudges", [])
    if not pending:
        return []

    from datetime import datetime

    by_id = {n["id"]: n for n in pending}
    candidates = [
        Nudge(
            id=n["id"],
            kind=n.get("kind", ""),
            text=n.get("text", ""),
            detail=n.get("detail", ""),
            urgency=n.get("urgency", "normal"),
            created=datetime.fromisoformat(n["created"]),
        )
        for n in pending
    ]
    now_local = datetime.now().astimezone()
    speak, held = choose(
        candidates,
        Attention(
            at=now_local,
            said_this_session=sitting.said,
            recent_deliveries=list(sitting.delivered_at),
            dismissals_by_kind=body.get("dismissals", {}),
        ),
    )

    for nudge in speak:
        raw = by_id[nudge.id]
        color = _URGENCY_COLOR.get(nudge.urgency, "yellow")
        # Escaped: a meeting's title is written by whoever sent the invitation.
        console.print(f"[{color}]· {escape(nudge.text)}[/{color}]")
        if raw.get("detail"):
            console.print(f"  [dim]{raw['detail']}[/dim]")
        sitting.said += 1
        sitting.delivered_at.append(now_local)
        try:
            _surface.rpost(
                f"{BASE}/v1/nudges/{nudge.id}",
                json={"outcome": "shown", "how": how},
                timeout=5.0,
            )
        except httpx.HTTPError:
            pass

    if held and held[0][1] not in sitting.mentioned_holds:
        # Said once per reason, not once per turn. The reason a nudge is held —
        # quiet hours, the per-session ceiling — does not change between one turn
        # and the next, so repeating it is noise that trains you to skip the line.
        sitting.mentioned_holds.add(held[0][1])
        console.print(f"[dim]({len(held)} more held back — {held[0][1]})[/dim]")

    if mouth is not None:
        # Spoken: the urgent ones only. Hearing three notes read out before you have
        # said anything is the behaviour that gets a voice assistant muted.
        urgent = [n for n in speak if n.urgency == "high"]
        if urgent:
            # Your reminders and your calendar never go to a voice in the cloud.
            private = any(n.kind in ("reminder", "calendar") for n in urgent)
            _speak(mouth, " ".join(n.text for n in urgent), "T0" if private else "T1")
    return [by_id[n.id] for n in speak]


def _await_key(
    options: str, timeout_s: float, answered: Callable[[], bool] = lambda: False
) -> str | None:
    """One keypress from `options`, None if nobody pressed one in time, or "" once
    `answered` says it was settled somewhere else.

    Single-key, like the HUD's approvals, and with a deadline — because the voice
    loop cannot hear anything while it waits for the keyboard. An unanswered card
    stops M.I.K.E.Y listening entirely, which from across the room is
    indistinguishable from it having crashed. That is exactly how a working wake
    word read as "it stopped responding".
    """
    deadline = time.monotonic() + timeout_s
    try:
        import msvcrt  # Windows
    except ImportError:
        import select

        while time.monotonic() < deadline:
            if answered():
                return ""
            if select.select([sys.stdin], [], [], 0.2)[0]:
                char = sys.stdin.read(1).lower()
                if char in options:
                    return char
        return None
    while time.monotonic() < deadline:
        if msvcrt.kbhit():
            char = msvcrt.getwch().lower()
            if char in options:
                return char
        if answered():
            return ""
        time.sleep(0.05)
    return None


def _handle_approval(
    client: httpx.Client,
    ev: dict[str, Any],
    mouth: Any | None = None,
    timeout_s: float | None = None,
) -> None:
    """Show a card and send the decision.

    `timeout_s` is set by the voice loop only. At a keyboard, blocking forever is
    right: the card waits as long as you need. Hands-free it is wrong, so an
    unanswered card is denied out loud and listening resumes — a denial you can
    retry is far better than a session that has silently stopped hearing you.
    """
    preview = ev.get("preview") or {}
    body, border = approval_body(ev)
    console.print(
        Panel(body, title="approval required", border_style=border)
    )
    if mouth is not None:
        # Read the request out, then point at the keyboard. A spoken "yes" must
        # never authorise an action — a television, a housemate or a video call can
        # all say yes, and none of them are the person M.I.K.E.Y works for.
        from core.voice.session import approval_announcement

        _speak(
            mouth,
            approval_announcement(
                ev["tool"],
                str(ev.get("reason", "")),
                bool(preview.get("destructive")),
                timeout_s,
            ),
        )
    looked = time.monotonic()

    def answered() -> bool:
        """Whether the card was settled on another screen (the phone, the web page)."""
        nonlocal looked
        if time.monotonic() - looked < 0.5:
            return False
        looked = time.monotonic()
        return _surface.settled_elsewhere(ev["approval_id"])

    if timeout_s is None:
        # One key, polled, so a card answered on the phone stops waiting here too.
        console.print("[yellow]approve? \\[y]es / \\[n]o / \\[s]ession [dim](one key)[/dim][/yellow]")
        answer = _await_key("yns", float("inf"), answered)
    else:
        console.print(
            f"[yellow]approve? \\[y]es / \\[n]o / \\[s]ession "
            f"[dim](one key · denied in {timeout_s:.0f}s if nobody answers)[/dim][/yellow]"
        )
        _show_voice("thinking")
        answer = _await_key("yns", timeout_s, answered)
    if answer == "":
        console.print(_surface.ANSWERED_ELSEWHERE)
        return
    if answer is None:
        console.print("[dim]no answer — denied, and still listening[/dim]")
        _speak(mouth, "Nobody answered, so I've left it alone.")
        if send_approval(client, ev["approval_id"], False, "once") is False:
            console.print(TOO_LATE)
        return
    approved = answer in ("y", "s")
    scope = "session" if answer == "s" else "once"
    if send_approval(client, ev["approval_id"], approved, scope) is False:
        console.print(TOO_LATE)


def _new_session_id() -> str:
    """A readable, unique id for one sitting."""
    from core.events.schema import ulid

    return f"chat-{time.strftime('%Y%m%d')}-{ulid()[-6:].lower()}"


def _latest_session_id() -> str | None:
    """The session of the most recent conversation turn, for `--continue`."""
    try:
        events = _surface.rget(f"{BASE}/v1/events", params={"limit": 200}, timeout=5.0).json()
    except (httpx.HTTPError, ValueError):
        return None
    for ev in reversed(events.get("events", [])):  # newest last
        if str(ev.get("type", "")).startswith("conversation.message"):
            sid = ev.get("payload", {}).get("session_id")
            if sid:
                return str(sid)
    return None


@app.command()
def chat(
    session: str = typer.Option("", help="resume a named session (default: start a new one)"),
    resume: bool = typer.Option(
        False, "--continue", "-c", help="continue the most recent conversation"
    ),
) -> None:
    """Interactive chat with approval cards.

    Every run starts a NEW conversation unless you ask otherwise. It used to reuse
    one session id forever, so a fresh chat silently inherited the previous one's
    history — the reason an unrelated question could drag a half-finished problem
    into its reasoning. Long-term memory is unaffected: a new chat still recalls
    what you've told M.I.K.E.Y before, it just doesn't replay the last conversation.
    """
    _ensure_server()
    health = _surface.rget(f"{BASE}/v1/health", timeout=5.0).json()
    primary = health["provider"]
    fallback = health.get("fallback")
    model = health.get("model") or ""
    provider_line = f"provider: [bold]{health['provider']}[/bold]"
    if model:
        provider_line += f" [dim]({model})[/dim]"
    if health.get("keyless"):
        # Worth a word on the banner: it is the difference between "my assistant"
        # and "a rented one", and it is the reason nothing here can 404 on a model
        # someone else decided to retire.
        provider_line += " [green]· on-device, no API keys[/green]"
    if fallback:
        provider_line += f" [dim](+{fallback} fallback)[/dim]"
    local_brains = health.get("local_brains") or []
    if local_brains:
        provider_line += f" [green](local: {', '.join(local_brains)})[/green]"

    if session:
        continuing = True
    elif resume:
        session, continuing = _latest_session_id() or _new_session_id(), True
    else:
        session, continuing = _new_session_id(), False
    session_line = (
        f"[yellow]continuing[/yellow] {session}" if continuing
        else f"[green]new conversation[/green] {session}"
    )
    quota = _quota_line(health)
    console.print(
        Panel(
            f"{provider_line} · "
            f"build: {health.get('build', '?')} · "
            f"audit chain: {'[green]valid[/green]' if health['audit_chain_valid'] else '[red]BROKEN[/red]'} · "
            f"workspace: {CONFIG.workspace}\n"
            f"{session_line} [dim]· /new starts another · /quit to leave[/dim]"
            + (f"\n{quota}" if quota else ""),
            title="M.I.K.E.Y",
        )
    )
    sitting = _Sitting()
    _collect_nudges(sitting)
    last_turn: str | None = None
    with _surface.client(timeout=None, client_name="cli") as client:
        while True:
            try:
                user_input = console.input("[bold cyan]you>[/bold cyan] ").strip()
            except (KeyboardInterrupt, EOFError):
                console.print("\n[dim]bye[/dim]")
                return
            if not user_input:
                continue
            if user_input == "/new":
                session = _new_session_id()
                last_turn = None
                console.print(
                    f"[green]new conversation[/green] {session} "
                    "[dim]— previous turns are no longer in context (memory is)[/dim]"
                )
                continue
            if user_input in ("/quit", "/exit"):
                return
            if user_input == "/trace":
                if last_turn:
                    _print_trace(last_turn)
                else:
                    console.print("[dim]no turn yet[/dim]")
                continue

            last_turn = _run_turn(client, session, user_input, primary) or last_turn
            # Between turns, never during one: anything noticed while that ran can
            # be mentioned now that the person has what they asked for.
            _collect_nudges(sitting)


def _run_turn(
    client: httpx.Client,
    session: str,
    user_input: str,
    primary: str,
    mouth: Any | None = None,
    spoken_language: str = "",
    approval_timeout_s: float | None = None,
) -> str | None:
    """Stream one turn to the console — and, with a `mouth`, out loud. Returns the
    turn id, or None if the turn never got far enough to have one.

    `approval_timeout_s` is passed by the voice loop so an unanswered card is
    denied rather than stopping the session from listening. None means wait
    forever, which is what a keyboard session wants.

    Text chat and voice chat run the same loop deliberately: a spoken session shows
    the same approval cards, the same fallback warnings and the same traces. A
    second, simpler loop for voice is how a surface ends up quietly missing the
    safety furniture the other one has.
    """
    # A spinner so a slow turn (e.g. a cold local-model fallback) reads as
    # "working", not "frozen". Ctrl+C here cancels the turn — closing the
    # stream disconnects the client, which cancels the turn server-side —
    # and drops back to the prompt instead of killing the whole session.
    status = console.status("[dim]thinking…[/dim]", spinner="dots")
    turn_id: str | None = None
    tier = "T1"
    told_to_wait = False
    if approval_timeout_s is not None:  # a spoken turn
        _show_voice("thinking", heard=user_input)
    try:
        status.start()
        for ev in stream_turn(
            client, session, user_input, spoken_language=spoken_language
        ):
            kind = ev["kind"]
            status.stop()
            if kind == "status":
                turn_id = ev["turn_id"]
                # Surface when a non-default brain handled the turn, so
                # the routing (S1) is visible — e.g. a sign-off going to
                # the toolless conversation brain.
                if ev.get("brain") and ev["brain"] != "operator":
                    console.print(f"[dim]· {ev['brain']} brain[/dim]")
                # And flag a private turn kept on-device (S3).
                if ev.get("tier") == "T0":
                    tier = "T0"
                    console.print("[green]· private — kept on-device[/green]")
            elif kind == "action":
                args = json.dumps(ev["args"], ensure_ascii=False)[:120]
                console.print(f"[dim]→ {ev['tool']} {args}[/dim]{_served_tag(ev, primary)}")
                if approval_timeout_s is not None:
                    _show_voice("thinking", tool=ev["tool"])
                if not told_to_wait:
                    # Silence while a tool runs sounds like a crash.
                    told_to_wait = True
                    _speak(mouth, random.choice(("Working on it, sir.", "One moment, sir.",
                                                 "Looking into it.")), tier)
                    if mouth is not None:
                        _show_voice("thinking")
            elif kind == "approval_request":
                _handle_approval(client, ev, mouth, approval_timeout_s)
            elif kind == "action_result":
                mark = "[green]ok[/green]" if ev["ok"] else "[red]failed[/red]"
                console.print(f"[dim]← {ev['tool']} {mark}[/dim]")
                if approval_timeout_s is not None:
                    _show_voice("thinking", ok=bool(ev["ok"]))
            elif kind == "final":
                tier = ev.get("tier", tier)  # recalling something private raises it mid-turn
                if approval_timeout_s is not None:
                    _show_voice("thinking", said=ev["text"], answer={
                        k: ev[k] for k in ("turn_id", "tainted", "verified", "tier", "served_by")
                        if k in ev
                    })
                for mark in answer_marks(ev):
                    console.print(mark)
                console.print(Panel(
                    escape(ev["text"]), border_style="cyan", title="mikey",
                    subtitle=_fallback_subtitle(ev, primary),
                ))
                _speak_final(mouth, ev, tier)
            elif kind == "error":
                console.print(f"[red]error:[/red] {ev['message']}")
                _speak(mouth, "Something went wrong on that one.", tier)
            if kind not in ("final", "error"):
                status.start()  # resume the spinner while the turn continues
    except KeyboardInterrupt:
        console.print(
            "\n[dim](turn canceled — any in-flight action may still finish)[/dim]"
        )
        if mouth is not None:
            mouth.hush()
    except httpx.HTTPError as exc:
        console.print(
            f"[red]turn aborted:[/red] {type(exc).__name__}: {exc} — "
            "the gateway may have restarted; try again"
        )
    finally:
        status.stop()
    return turn_id


@app.command()
def hud(
    session: str = typer.Option("", help="resume a named session (default: start a new one)"),
    resume: bool = typer.Option(
        False, "--continue", "-c", help="continue the most recent conversation"
    ),
) -> None:
    """A full-screen dashboard you can leave open: chat on the left, state on the right.

    Same conversation, same approval cards, same nudges as `mikey chat` — the
    difference is that which model is answering, how much of today's allowance is
    left and whether the audit chain still verifies stay on screen instead of
    scrolling away in a banner.
    """
    try:
        from apps.tui.app import MikeyHud
    except ImportError:
        console.print(
            "[red]the HUD needs the `tui` extra:[/red] uv sync --extra tui\n"
            "[dim]everything it shows is also available from `mikey chat`, "
            "`mikey spend` and `mikey doctor`.[/dim]"
        )
        raise typer.Exit(1) from None

    _ensure_server()
    health = _surface.rget(f"{BASE}/v1/health", timeout=5.0).json()
    if not session:
        # Same rule as `mikey chat`: a fresh surface is a fresh conversation, so
        # an unrelated question cannot inherit the last one's history.
        session = (_latest_session_id() or _new_session_id()) if resume else _new_session_id()
    MikeyHud(session=session, primary=health["provider"]).run()


#: Session state for the downgrade notice below — said once, not every turn.
_voice_downgrade_said = False


#: Set when Stop is pressed on the voice screen.
_cut_off = threading.Event()


@contextlib.contextmanager
def _voice_screen(mic: Any, mouth: Any | None) -> Iterator[None]:
    """While this is open, the voice screen gets the sound level and what is pressed
    there comes back."""
    over = threading.Event()

    def link() -> None:
        with _surface.client(timeout=2.0) as client:
            while not over.is_set():
                level = (mouth.level if mouth is not None else 0.0) or mic.level
                reply: dict[str, Any] = {}
                with contextlib.suppress(httpx.HTTPError, ValueError):
                    reply = client.post(f"{BASE}/v1/voice/level", json={"level": level}).json()
                mic.browser = reply.get("ears", "off")
                for words in reply.get("words", []):
                    mic.words.put(words)
                if reply.get("press") == "stop":
                    _cut_off.set()
                elif reply.get("press") == "talk":
                    mic.called.set()
                over.wait(0.08 if reply.get("watched") else 1.0)

    thread = threading.Thread(target=link, daemon=True)
    thread.start()
    try:
        yield
    finally:
        over.set()
        thread.join(3.0)  # or a late report would say it is still here
        _show_voice("off")


def _show_voice(state: str, **details: Any) -> None:
    """Tell the voice screen what is going on. Never worth failing a turn over."""
    with contextlib.suppress(httpx.HTTPError):
        _surface.rpost(
            f"{BASE}/v1/voice",
            json={"state": state, **{
                k: v[:2000] if isinstance(v, str) else v for k, v in details.items()
            }},
            timeout=1.0,
        )


def _key_pressed() -> bool:
    """Whether a key was pressed in this terminal, taking it."""
    if sys.platform != "win32":
        return False
    import msvcrt

    pressed = False
    while msvcrt.kbhit():
        msvcrt.getwch()
        pressed = True
    return pressed


def _speak(mouth: Any | None, text: str, tier: str = "T1", language: str = "en") -> None:
    """Say something, and mention it once if the voice couldn't — or wasn't the
    one you asked for."""
    global _voice_downgrade_said
    if mouth is None:
        return
    from core.events.schema import Tier

    _cut_off.clear()
    _show_voice("speaking", said=text)
    said = mouth.say(
        text, Tier.T0 if tier == "T0" else Tier.T1, language=language, blocking=False
    )
    _key_pressed()  # forget keys from before it started
    try:
        while getattr(mouth, "speaking", False):
            if _key_pressed() or _cut_off.is_set():
                mouth.hush()
                break
            time.sleep(0.05)
    except KeyboardInterrupt:
        mouth.hush()
        raise
    if not said and mouth.last_error:
        console.print(f"[dim](voice: {mouth.last_error})[/dim]")
        mouth.last_error = None
        return
    # A neural voice that fails falls through to the local one, which SUCCEEDS —
    # so `said` is True, `last_error` is never shown, and you simply start hearing
    # a satnav without being told. That is the same silent downgrade the model
    # gateway refuses to make (`mikey spend`'s whole reason for existing), so it
    # gets the same treatment: say which voice actually spoke, once.
    if (
        not _voice_downgrade_said
        and said
        and tier != "T0"  # a private turn is MEANT to use the local voice
        and CONFIG.voice_synth != "local"
        and getattr(mouth, "last_used", None) == "local"
    ):
        _voice_downgrade_said = True
        console.print(
            f"[yellow](voice: you asked for '{CONFIG.voice_synth}' but it is "
            "unreachable, so this is the local voice. `mikey voices --try "
            "<id>` to test, `mikey doctor` for why.)[/yellow]"
        )


def _speak_final(mouth: Any | None, ev: dict[str, Any], tier: str) -> None:
    """Speak a finished answer — in the language it was asked in, when it can be.

    The screen has already shown the written (English) text; this decides what
    comes out of the speaker. Every fallback path ends in speaking the English,
    because a silent assistant reads as a broken one.
    """
    if mouth is None:
        return
    from core.voice.language import choose_spoken

    language = str(ev.get("spoken_language") or "")
    if not language:
        _speak(mouth, ev["text"], tier)
        return
    choice = choose_spoken(
        written=ev["text"],
        spoken=ev.get("spoken"),
        language=language,
        written_language=CONFIG.written_language,
        can_speak=mouth.speaks(language),
        private=tier == "T0",
    )
    if choice.note:
        console.print(f"[dim](spoken in English: {choice.note})[/dim]")
    _speak(mouth, choice.text, tier, language=choice.language)


@app.command()
def voice(
    session: str = typer.Option("", help="resume a named session (default: start a new one)"),
    resume: bool = typer.Option(
        False, "--continue", "-c", help="continue the most recent conversation"
    ),
    synth: str = typer.Option("", help="voice: local (private, offline) | edge (neural) | off"),
    listen_only: bool = typer.Option(
        False, "--mute", help="listen and transcribe, but reply in text only"
    ),
    wake: bool = typer.Option(
        None,
        "--wake/--no-wake",
        help="wait to be called by name ('hey mikey') before answering, so it can "
        "be left running in a room. Default: MIKEY_WAKE, off.",
    ),
    brief: bool = typer.Option(False, "--brief", help="open with a short briefing on the day"),
) -> None:
    """Talk to M.I.K.E.Y and hear it back.

    Speech recognition runs on this machine. While the voice screen is open, Chrome does
    it instead once M.I.K.E.Y is awake, which sends that sound to Google; "Keep it here"
    on that screen stops it.
    Approvals still go through the keyboard: voice widens what you can ask for, it
    does not widen what can be authorised. Press any key while it's talking to cut it
    off, say "goodbye" to end the session.

    With `--wake` it ignores the room until you say **"hey mikey"**, answers for a
    while, then goes back to ignoring it. That is the difference between a session
    you started and something you can leave on.
    """
    from core.voice.language import heard_language, language_name
    from core.voice.listen import Ears, Microphone, MicrophoneUnavailable, WhisperTranscriber
    from core.voice.mouth import Mouth
    from core.voice.session import Decision, interpret, wake_pattern, wake_prompt
    from core.voice.synth import make_synth

    _ensure_server()
    health = _surface.rget(f"{BASE}/v1/health", timeout=5.0).json()
    primary = health["provider"]

    kind = (synth or CONFIG.voice_synth).lower()
    if listen_only:
        kind = "off"
    tiered = make_synth(kind, CONFIG.voice_name)
    mouth = Mouth(tiered) if tiered is not None else None

    wake_mode = CONFIG.wake_word if wake is None else wake
    transcriber = WhisperTranscriber(
        CONFIG.stt_model, language=CONFIG.stt_language, written=CONFIG.written_language,
        prompt=wake_prompt(CONFIG.wake_phrase) if wake_mode else "",
    )
    mic = Microphone()
    ears = Ears(mic, transcriber)
    with console.status("[dim]loading the speech model…[/dim]", spinner="dots"):
        try:
            transcriber.load()
        except MicrophoneUnavailable as exc:
            console.print(f"[red]voice unavailable:[/red] {exc}")
            console.print("[dim]install the extra with: uv sync --extra voice[/dim]")
            raise typer.Exit(1) from exc

    if session:
        continuing = True
    elif resume:
        session, continuing = _latest_session_id() or _new_session_id(), True
    else:
        session, continuing = _new_session_id(), False

    voice_line = (
        f"voice: [bold]{kind}[/bold]" + (" [dim](on-device)[/dim]" if kind == "local" else "")
        if mouth is not None
        else "voice: [dim]muted — replies on screen only[/dim]"
    )
    waker = wake_pattern(CONFIG.wake_phrase)
    awake = not wake_mode  # without the gate it is always listening to you
    last_turn = time.monotonic()
    called_it = CONFIG.wake_phrase or "hey mikey"
    console.print(
        Panel(
            f"{voice_line} · hearing: [bold]{CONFIG.stt_model}[/bold] "
            f"[dim](on-device, {CONFIG.stt_language}; Chrome once awake, if the voice "
            f"screen is open)[/dim] · "
            f"provider: {primary}\n"
            + (f"[yellow]continuing[/yellow] {session}" if continuing
               else f"[green]new conversation[/green] {session}")
            + (
                f"\n[bold cyan]wake word on[/bold cyan] — say “{called_it}”. "
                f"Anything else in the room is ignored; it stops answering after "
                f"{CONFIG.wake_timeout_s:.0f}s of silence."
                if wake_mode
                else "\n[dim]no wake word: everything it hears is a turn "
                "(`--wake` to change that)[/dim]"
            )
            + "\n[dim]speak after the prompt · any key cuts it off · \"goodbye\" "
            + ("sleeps" if wake_mode else "ends")
            + " · Ctrl+C to quit · `mikey chat` to type[/dim]",
            title="M.I.K.E.Y — voice",
        )
    )

    quota = _quota_line(health)
    if quota:
        console.print(quota)
    sitting = _Sitting()
    _collect_nudges(sitting, mouth, how="voice")

    with _surface.client(timeout=None, client_name="cli") as client, _voice_screen(mic, mouth):
        if brief:
            # A conversation of its own: your calendar makes it private, and that would
            # keep everything after it on the small local model too.
            _run_turn(client, _new_session_id(), "brief me", primary, mouth)
        while True:
            try:
                # Checked between turns, so M.I.K.E.Y can speak first — but never
                # over the answer to something that was actually asked for.
                _collect_nudges(sitting, mouth, how="voice")
                if wake_mode and awake and time.monotonic() - last_turn > CONFIG.wake_timeout_s:
                    # Measured from the last thing SAID, not from waking: a run of
                    # follow-ups keeps it up, and a conversation that drifts off
                    # lets it go without anyone having to dismiss it.
                    awake = False
                    console.print(f"[dim](back to sleep — say “{called_it}”)[/dim]")
                if mic.called.is_set():  # Talk was pressed: no name needed
                    mic.called.clear()
                    awake, last_turn = True, time.monotonic()
                if awake:
                    console.print("[bold cyan]listening…[/bold cyan]")
                # Nothing printed while asleep. `ears.listen()` returns after ~20s
                # of silence and the loop goes round again, so a status line here
                # would be a hundred-odd lines an hour on something whose whole
                # purpose is to be left running. Entering sleep says so once, and
                # the "(ignored: …)" lines are the evidence it is still awake to
                # the room.
                if mouth is not None and mouth.spoke:
                    ears.forget()  # or it answers itself
                    mouth.spoke = False
                _show_voice("listening" if awake else "asleep")
                heard = ears.listen(on_sound=lambda: _show_voice("hearing"))
            except MicrophoneUnavailable as exc:
                console.print(f"[red]microphone stopped:[/red] {exc}")
                return
            except (KeyboardInterrupt, EOFError):
                console.print("\n[dim]bye[/dim]")
                return

            said = interpret(
                heard.text,
                speaking=mouth is not None and mouth.speaking,
                wake_mode=wake_mode,
                awake=awake,
                wake=waker,
            )
            if said.woke and not awake:
                awake = True
                last_turn = time.monotonic()
                threading.Thread(target=_get_ready, daemon=True).start()
            if said.decision is Decision.WAKE:
                # Called by name with nothing asked. Answering out loud matters:
                # otherwise there is no way to tell whether it heard you, and you
                # end up saying the name twice every time.
                console.print("[bold cyan]awake[/bold cyan]")
                _speak(mouth, "Yes, sir?")
                last_turn = time.monotonic()
                continue
            if said.decision is Decision.SLEEP:
                awake = False
                console.print(f"[dim](sleeping — say “{called_it}”)[/dim]")
                _speak(mouth, "Standing by.")
                continue
            if said.decision is Decision.IGNORE:
                if heard.text.strip():
                    # Printed even when asleep, and deliberately: an always-on
                    # microphone that shows nothing is indistinguishable from one
                    # that is recording you. This line is the evidence that what
                    # the room said was heard and dropped.
                    console.print(f"[dim](ignored: “{heard.text.strip()}”)[/dim]")
                continue
            if said.decision is Decision.END_SESSION:
                _speak(mouth, "Goodbye.")
                console.print("[dim]bye[/dim]")
                return
            if said.decision is Decision.STOP_TALKING:
                if mouth is not None:
                    mouth.hush()
                continue

            # What language this was spoken in, as far as it is worth acting on:
            # an unsupported or low-confidence detection stays with the written
            # language, so a noisy room cannot switch the conversation.
            spoken_language = heard_language(
                heard.language, heard.confidence, written=CONFIG.written_language
            )
            tag = ""
            if spoken_language != CONFIG.written_language:
                tag = f" [dim]({language_name(spoken_language)})[/dim]"
            console.print(f"[bold cyan]you>[/bold cyan] {said.text}{tag}")
            # Always declared, even when it is the written language: knowing a
            # turn was SPOKEN is what keeps the answer short enough to listen to.
            _run_turn(client, session, said.text, primary, mouth,
                      spoken_language=spoken_language,
                      approval_timeout_s=CONFIG.voice_approval_timeout_s)
            _show_voice("listening")  # that exchange is over
            # After the turn, not before: a 30-second answer must not eat the
            # window you have to ask a follow-up in.
            last_turn = time.monotonic()


@app.command()
def jarvis(
    synth: str = typer.Option("", help="voice: local (private, offline) | edge (neural) | off"),
    screen: bool = typer.Option(True, help="open the voice screen in your browser"),
) -> None:
    """Leave M.I.K.E.Y running: a briefing, then it listens for "hey mikey"."""
    _refresh_kept_gateway()
    if screen:
        _ensure_server()
        _open_web("&voice")
    voice(session="", resume=False, synth=synth, listen_only=False, wake=True, brief=True)


@app.command()
def brain(
    which: str = typer.Argument("", help="claude | local (nothing: say which it is)"),
) -> None:
    """Choose who does the thinking: the model on this computer, or your Claude login."""
    from core.models.claude_adapter import installed

    if which not in ("", "claude", "local"):
        console.print("[red]say claude or local[/red]")
        raise typer.Exit(1)
    if not which:
        console.print(f"[bold]{CONFIG.provider}[/bold] [dim](change it: mikey brain claude|local)[/dim]")
        return
    if which == "claude" and not installed():
        console.print(
            "[red]Claude Code is not on this computer.[/red] Install it, run "
            "[bold]claude[/bold] once to log in, then try again."
        )
        raise typer.Exit(1)
    provider = "claude" if which == "claude" else "ollama"
    if sys.platform != "win32":
        console.print(f"add this to your shell profile: export MIKEY_PROVIDER={provider}")
        return
    subprocess.run(["setx", "MIKEY_PROVIDER", provider], check=True, capture_output=True)
    if which == "claude":
        console.print(
            "[green]Claude, through the login on this computer.[/green] No API key.\n"
            "What you ask now goes to Anthropic and counts against your Claude plan's limits. "
            "Anything M.I.K.E.Y marks private stays on the local model, which also takes "
            "over when Claude can't be reached."
        )
    else:
        console.print("[green]The model on this computer.[/green] Nothing is sent anywhere.")
    console.print("[dim]Close this terminal and open a new one for it to take effect.[/dim]")


def _startup_file() -> Path:
    return (
        Path(os.environ["APPDATA"])
        / "Microsoft/Windows/Start Menu/Programs/Startup/mikey.cmd"
    )


@app.command()
def autostart(
    state: str = typer.Argument("", help="on | off (nothing: say which it is)"),
) -> None:
    """Always there: from the moment you log in to Windows, `mikey jarvis` listens and the
    gateway runs in the background, for your phones, even when its window is closed."""
    from apps import keeper

    if sys.platform != "win32":
        console.print("[red]autostart only works on Windows[/red]")
        raise typer.Exit(1)
    file = _startup_file()
    if state == "on":
        root = Path(__file__).resolve().parents[2]
        file.write_text(
            "@echo off\r\nchcp 65001 >nul\r\n"
            f'cd /d "{root}"\r\nstart "" ".venv\\Scripts\\pythonw.exe" -m apps.keeper\r\n'
            'start "M.I.K.E.Y" /min uv run --no-sync mikey jarvis\r\n',
            encoding="utf-8", newline="",
        )
        if not keeper.running():
            subprocess.Popen(
                [str(root / ".venv/Scripts/pythonw.exe"), "-m", "apps.keeper"], cwd=root,
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
    elif state == "off":
        file.unlink(missing_ok=True)
        if keeper.running():
            keeper.ask(keeper.STOP, lambda: not keeper.running())
    elif state:
        console.print("[red]say on or off[/red]")
        raise typer.Exit(1)
    console.print(
        f"[green]on[/green]: starts minimised at login [dim]({file})[/dim]"
        if file.exists() else "off: start it yourself with [bold]mikey jarvis[/bold]"
    )
    console.print(
        "the gateway is kept running in the background, so your phones can always reach it"
        if keeper.running() or state == "on" else "nothing keeps the gateway running"
    )


def _print_trace(turn_id: str) -> None:
    data = _surface.rget(f"{BASE}/v1/traces/{turn_id}", timeout=5.0).json()
    tree = Tree(f"[bold]turn {turn_id}[/bold]")
    nodes: dict[str, Tree] = {}
    for s in data["spans"]:
        label = f"[bold]{s['kind']}[/bold] [dim]{s['ts']}[/dim]\n{json.dumps(s['payload'], ensure_ascii=False)[:300]}"
        parent = nodes.get(s["parent_id"] or "", tree)
        nodes[s["span_id"]] = parent.add(label)
    console.print(tree)


@app.command()
def trace(turn_id: str = typer.Argument(None)) -> None:
    """Show the trace tree for a turn (defaults to the most recent)."""
    _ensure_server()
    if turn_id is None:
        turns = _surface.rget(f"{BASE}/v1/traces?limit=1", timeout=5.0).json()["turns"]
        if not turns:
            console.print("[dim]no turns recorded yet[/dim]")
            return
        turn_id = turns[0]
    _print_trace(turn_id)


@app.command()
def events(limit: int = 20) -> None:
    """Show recent events from the event log."""
    _ensure_server()
    data = _surface.rget(f"{BASE}/v1/events?limit={limit}", timeout=5.0).json()
    for ev in data["events"]:
        console.print(
            f"[dim]{ev['ts']}[/dim] [bold]{ev['type']}[/bold] "
            f"{json.dumps(ev['payload'], ensure_ascii=False)[:120]}"
        )


@app.command()
def ingest(path: str) -> None:
    """Ingest a text file or directory into memory."""
    _ensure_server()
    report = _surface.rpost(f"{BASE}/v1/ingest", json={"path": path}, timeout=300.0).json()
    if not report.get("ok"):
        console.print(f"[red]{report.get('error', 'ingest failed')}[/red]")
        return
    console.print(
        f"[green]ingested[/green] {report['files_ingested']} files, "
        f"{report['chunks']} chunks"
        + (f" · skipped: {', '.join(report['skipped'])}" if report["skipped"] else "")
    )


@app.command()
def recall(query: str, k: int = 6) -> None:
    """Search memory; results carry source, date, and trust level."""
    _ensure_server()
    data = _surface.rpost(f"{BASE}/v1/memory/query", json={"q": query, "k": k}, timeout=30.0).json()
    if "hits" not in data:
        console.print(f"[red]server error:[/red] {data} — is the gateway on an old build?")
        return
    hits = data["hits"]
    if not hits:
        console.print("[dim]no memories matched[/dim]")
        return
    from core.events.schema import now as _now
    from core.memory.provenance import humanize_age, is_stale, source_label

    now = _now()
    for h in hits:
        age = humanize_age(h["ts"], now)
        src = source_label(h["source"], h["trusted"])
        kind = h.get("kind", "memory")
        tier = f"[cyan]{kind}[/cyan] · " if kind in ("fact", "episode", "document") else ""
        stale = (
            " · [yellow]possibly outdated[/yellow]"
            if kind not in ("episode", "document") and is_stale(h["ts"], h["source"], now)
            else ""
        )
        console.print(
            Panel(
                h["text"][:500],
                title=f"{h['event_id']} · {tier}{age} · {src}{stale}",
                border_style="magenta",
            )
        )


@app.command()
def forget(event_id: str) -> None:
    """Tombstone a memory and verify it is gone from every projection."""
    _ensure_server()
    report = _surface.rpost(
        f"{BASE}/v1/memory/forget", json={"event_id": event_id}, timeout=30.0
    ).json()
    mark = "[green]verified forgotten[/green]" if report["verified"] else "[red]NOT VERIFIED[/red]"
    console.print(f"{report['event_id']}: {mark}")


@app.command()
def reindex() -> None:
    """Rebuild the memory index from the event log (projections are disposable)."""
    _ensure_server()
    report = _surface.rpost(f"{BASE}/v1/memory/reindex", timeout=300.0).json()
    console.print(f"[green]reprojected[/green] {report['reprojected']} events")


@app.command()
def backup() -> None:
    """Create a verified backup snapshot of the whole store (log + audit chain)."""
    from core.backup.store import create_backup
    from core.gateway.app import build_id
    from core.storage.db import Database

    path, m = create_backup(Database(CONFIG.db_path), CONFIG.home / "backups", build_id())
    console.print(
        Panel(
            f"[green]backup created[/green]\n{path}\n"
            f"events: [bold]{m.event_count}[/bold] · audit entries: [bold]{m.audit_count}[/bold] · "
            f"chain: {'[green]valid[/green]' if m.audit_valid else '[red]BROKEN[/red]'}\n"
            f"sha256: [dim]{m.sha256[:16]}…[/dim]",
            title="M.I.K.E.Y backup",
        )
    )


@app.command()
def restore(
    backup_path: str = typer.Argument(..., help="path to a mikey-*.db backup file"),
    yes: bool = typer.Option(False, "--yes", help="skip the confirmation prompt"),
) -> None:
    """Restore the store from a backup: verifies it, snapshots current state, then
    replaces the DB and rebuilds projections from the log."""
    from core.backup.store import create_backup, restore_backup, verify_backup
    from core.gateway.app import build_id
    from core.storage.db import Database

    if _server_running():
        console.print("[red]Stop the running gateway (close any 'mikey chat') before restoring.[/red]")
        raise typer.Exit(1)

    ok, issues = verify_backup(Path(backup_path))
    if not ok:
        console.print(f"[red]backup failed verification:[/red] {'; '.join(issues)}")
        raise typer.Exit(1)

    if not yes:
        ans = console.input(
            f"[yellow]This overwrites {CONFIG.db_path}. Proceed? \\[y/N]: [/yellow]"
        ).strip().lower()
        if ans not in ("y", "yes"):
            console.print("[dim]aborted[/dim]")
            return

    if CONFIG.db_path.exists():  # safety net: snapshot current state before overwriting
        pre, _ = create_backup(Database(CONFIG.db_path), CONFIG.home / "backups", build_id())
        console.print(f"[dim]current state saved to {pre} first[/dim]")

    report = restore_backup(Path(backup_path), CONFIG.db_path)
    if report.ok:
        console.print(
            Panel(
                f"[green]restored[/green] · events: [bold]{report.event_count}[/bold] · "
                f"reprojected: [bold]{report.reprojected}[/bold] · "
                f"chain: {'[green]valid[/green]' if report.audit_valid else '[red]BROKEN[/red]'}",
                title="M.I.K.E.Y restore",
            )
        )
    else:
        console.print(f"[red]restore failed:[/red] {'; '.join(report.issues)}")
        raise typer.Exit(1)


@app.command("eval")
def run_eval_cmd(
    update_baseline: bool = typer.Option(
        False, "--update-baseline", help="save current results as the regression baseline"
    ),
) -> None:
    """Measure retrieval quality against the golden set (Gen 2 exit criterion)."""
    from core.eval.retrieval import load_golden, run_eval, save_baseline

    report = run_eval(load_golden())
    console.print(
        Panel(
            f"hit@1 [bold]{report.hit_at[1]:.0%}[/bold] · "
            f"hit@3 [bold]{report.hit_at[3]:.0%}[/bold] · "
            f"hit@6 [bold]{report.hit_at[6]:.0%}[/bold] · "
            f"MRR [bold]{report.mrr:.2f}[/bold] · "
            f"false-positive [bold]{report.false_positive_rate:.0%}[/bold]\n"
            f"{report.n_positive} positive + {report.n_negative} negative cases",
            title=f"retrieval eval — {'[green]PASS[/green]' if report.passed else '[red]FAIL[/red]'}",
            border_style="green" if report.passed else "red",
        )
    )
    table = Table(show_header=True, header_style="bold")
    table.add_column("case")
    table.add_column("result")
    table.add_column("top hit")
    for c in report.results:
        result = "[dim]neg[/dim]" if c.negative else (
            f"rank {c.first_relevant_rank}" if c.first_relevant_rank else "[red]miss[/red]"
        )
        mark = "[green]ok[/green]" if c.passed else "[red]XX[/red]"
        table.add_row(f"{mark} {c.id}", result, (c.top_source or "-").replace("connector:file:", ""))
    console.print(table)
    if report.regressions:
        console.print("[red]regressions vs baseline:[/red]")
        for r in report.regressions:
            console.print(f"  {r}")
    if update_baseline:
        save_baseline(report)
        console.print("[dim]baseline updated[/dim]")


@app.command("export")
def export_cmd(
    out: str = typer.Option(None, help="output dir (default: <MIKEY_HOME>/datasets)"),
    include_t0: bool = typer.Option(
        False, "--include-t0", help="include Tier-0 (private) turns — for on-device training only"
    ),
) -> None:
    """Export the event log into per-brain training datasets (sovereignty S0).

    Read-only over the log; respects tombstones (forgotten memories never appear)
    and privacy tiers (Tier-0 excluded unless --include-t0)."""
    from core.events.store import EventStore
    from core.storage.db import Database
    from training.exporter import TrainingExporter

    CONFIG.ensure_dirs()  # so the store opens whether or not MIKEY_HOME exists yet
    out_dir = Path(out) if out else CONFIG.home / "datasets"
    db = Database(CONFIG.db_path)
    try:
        s = TrainingExporter(EventStore(db)).export(out_dir, include_t0=include_t0)
    finally:
        db.close()
    console.print(
        Panel(
            f"[green]exported[/green] to {s.out_dir}\n"
            f"conversation: [bold]{s.conversation}[/bold] · "
            f"tool-use: [bold]{s.tool_use}[/bold] · "
            f"memory: [bold]{s.memory}[/bold]  (from {s.turns_seen} turns)\n"
            f"[dim]skipped Tier-0: {s.skipped_t0_turns} turns, {s.skipped_t0_notes} notes[/dim]",
            title="M.I.K.E.Y training export",
        )
    )


@app.command("reasoning-eval")
def reasoning_eval_cmd(
    against: str = typer.Option(
        None, help="provider to shadow-compare against, e.g. ollama (cloud vs local)"
    ),
    pace: float = typer.Option(
        20.0,
        help="seconds between cases; keeps a free-tier key under its per-minute token "
        "limit (Groq free tier is 12k TPM and a case costs ~2.4k input + up to "
        "max_tokens reserved — about 3 cases/min, so the golden set takes ~5 min)",
    ),
    with_plugins: bool = typer.Option(
        False,
        "--with-plugins",
        help="run the set twice — native tools, then native + every resident plugin — "
        "and report what having the plugins available costs the model's judgement",
    ),
) -> None:
    """Score tool-use reasoning on the golden set; optionally shadow-compare a
    second provider (sovereignty S0). Promotes nothing — it only measures."""
    import asyncio

    from core.eval.reasoning import load_reasoning_golden, run_reasoning_eval, shadow_compare
    from core.gateway.app import _make_adapter

    cases = load_reasoning_golden()
    primary = _make_adapter(CONFIG)

    if with_plugins:
        _plugin_regression_eval(primary, cases, pace)
        return

    def _cats(report: Any) -> str:
        return " · ".join(f"{c} {r:.0%}" for c, r in sorted(report.by_category.items()))

    if against:
        rep = asyncio.run(
            shadow_compare(primary, _make_adapter(CONFIG, against), cases, pace_s=pace)
        )
        inc, cand = rep.incumbent, rep.candidate
        console.print(
            Panel(
                f"incumbent [bold]{inc.adapter}[/bold] {inc.pass_rate:.0%} "
                f"vs candidate [bold]{cand.adapter}[/bold] {cand.pass_rate:.0%}\n"
                f"agreement [bold]{rep.agreement:.0%}[/bold] · "
                f"regressions {rep.regressions or 'none'} · "
                f"improvements {rep.improvements or 'none'}\n"
                f"[dim]shadow only — nothing promoted[/dim]",
                title="reasoning shadow compare",
                border_style="cyan",
            )
        )
        def _mark(r: Any) -> str:
            return "[green]ok[/green]" if r and r.passed else "[red]XX[/red]"

        table = Table(show_header=True, header_style="bold")
        table.add_column("case")
        table.add_column(inc.adapter)
        table.add_column(cand.adapter)
        cand_by_id = {r.id: r for r in cand.results}
        for a in inc.results:
            b = cand_by_id.get(a.id)
            table.add_row(
                a.id,
                f"{_mark(a)} {','.join(a.tools_called) or '-'}",
                f"{_mark(b)} {','.join(b.tools_called) if b else '-'}",
            )
        console.print(table)
        return

    rep_one = asyncio.run(run_reasoning_eval(primary, cases, pace_s=pace))
    scored, errored = rep_one.scored, rep_one.errored
    passed = sum(r.passed for r in scored)
    # A rate limit must not be able to fake a score in EITHER direction. Excluding
    # unanswered cases from the rate stops it understating quality; refusing to
    # headline a rate with thin coverage stops it overstating — 14 of 15 cases
    # rate-limited once printed "pass 100%" off a single answered case.
    if not rep_one.conclusive:
        summary = (
            f"[bold yellow]INCONCLUSIVE[/bold yellow] — the provider answered only "
            f"{len(scored)}/{rep_one.n} cases; the rest came back rate-limited or "
            f"unavailable, so this run does not measure quality.\n"
            f"adapter [bold]{rep_one.adapter}[/bold] · of those answered, "
            f"{passed} passed\n"
            f"[dim]Check the reason column: a per-minute (TPM) limit is fixed by a "
            f"larger --pace; a per-day (TPD) limit means the key is spent until the "
            f"window rolls over, and no pacing will help.[/dim]"
        )
    else:
        summary = (
            f"pass [bold]{rep_one.pass_rate:.0%}[/bold] "
            f"({passed}/{len(scored)} answered) · "
            f"adapter [bold]{rep_one.adapter}[/bold]\n{_cats(rep_one)}"
        )
        if errored:
            summary += (
                f"\n[yellow]{len(errored)} case(s) unanswered by the provider "
                f"(rate limit / outage) — excluded from the rate.[/yellow]"
            )
    console.print(
        Panel(
            summary,
            title="reasoning eval",
            border_style=(
                "green" if rep_one.conclusive and rep_one.pass_rate >= 0.8 else "yellow"
            ),
        )
    )
    table = Table(show_header=True, header_style="bold")
    table.add_column("case")
    table.add_column("result")
    table.add_column("tools called")
    table.add_column("detail")
    for r in rep_one.results:
        if r.error:
            mark = "[yellow]--[/yellow]"  # unanswered, not wrong
        else:
            mark = "[green]ok[/green]" if r.passed else "[red]XX[/red]"
        detail = r.error or r.detail
        table.add_row(f"{mark} {r.id}", r.category, ",".join(r.tools_called) or "-", detail[:60])
    console.print(table)


@app.command("spend")
def spend_cmd() -> None:
    """This month's model spend against the budget (Gen 3 cost governor)."""
    from core.cost.governor import SUBSCRIPTION_PROVIDERS, CostGovernor
    from core.events.store import EventStore
    from core.storage.db import Database

    CONFIG.ensure_dirs()
    db = Database(CONFIG.db_path)
    try:
        governor = CostGovernor(
            EventStore(db), CONFIG.monthly_budget_usd, CONFIG.device_id, CONFIG.daily_token_cap
        )
        spend = governor.month_to_date()
        day = governor.today()
    finally:
        db.close()

    table = Table(show_header=True, header_style="bold", title=f"model spend · {spend.month}")
    table.add_column("provider")
    table.add_column("USD", justify="right")
    for provider, cost in sorted(spend.by_provider.items(), key=lambda kv: -kv[1]):
        label = provider
        if provider in SUBSCRIPTION_PROVIDERS:
            label += " [dim](part of your plan)[/dim]"
        elif cost == 0:
            label += " [dim](local — free)[/dim]"
        table.add_row(label, f"${cost:.4f}")
    if not spend.by_provider:
        table.add_row("[dim]no model calls yet this month[/dim]", "$0.0000")
    console.print(table)

    if not spend.enforced:
        console.print(
            f"[dim]{spend.calls} calls · ${spend.total_usd:.4f} · budget enforcement is off "
            "(MIKEY_MONTHLY_BUDGET_USD=0) — tracking only[/dim]"
        )
    else:
        pct = spend.fraction * 100
        line = (
            f"{spend.calls} calls · [bold]${spend.total_usd:.4f}[/bold] of "
            f"${spend.budget_usd:.2f} ({pct:.0f}%)"
        )
        if spend.over_budget:
            console.print(f"[red]{line} — budget spent[/red]")
            console.print(
                "[red]cloud calls are being refused; turns are served by the local model "
                "until the month rolls over.[/red] Raise MIKEY_MONTHLY_BUDGET_USD to lift it."
            )
        elif spend.warning:
            console.print(f"[yellow]{line} — ${spend.remaining_usd:.2f} left[/yellow]")
        else:
            console.print(f"[green]{line}[/green] · ${spend.remaining_usd:.2f} left")
    if spend.estimated:
        console.print(
            "[dim]note: some calls used a model with no entry in the price table and were "
            "charged at the conservative fallback rate — the real total is likely lower.[/dim]"
        )

    # The other budget. On a free tier this is the one that actually runs out, and
    # it runs out silently: the provider 429s and the weak local model takes over.
    console.print()
    today = Table(show_header=True, header_style="bold", title=f"tokens today · {day.day}")
    today.add_column("provider")
    today.add_column("calls", justify="right")
    today.add_column("tokens", justify="right")
    today.add_column("daily allowance", justify="right")
    if not day.providers:
        today.add_row("[dim]no model calls yet today[/dim]", "0", "0", "-")
    for p in day.providers:
        if not p.capped:
            allowance = (
                "[dim]local — free[/dim]" if p.total_tokens == 0 else "[dim]no known cap[/dim]"
            )
        else:
            limit = f"{p.call_cap:,} calls" if p.metered_by == "calls" else f"{p.cap:,}"
            share = f"{p.fraction * 100:.0f}% of {limit}"
            allowance = (
                f"[red]{share}[/red]" if p.exhausted
                else f"[yellow]{share}[/yellow]" if p.warning
                else f"[green]{share}[/green]"
            )
        today.add_row(p.provider, str(p.calls), f"{p.total_tokens:,}", allowance)
    console.print(today)

    hot = day.pressured
    if hot is not None and hot.exhausted:
        from core.config import available_cloud_providers

        others = [p for p in available_cloud_providers() if p != hot.provider]
        if others:
            console.print(
                f"[dim]{hot.provider}'s daily allowance is gone — {others[0]} is covering "
                "for the rest of the day.[/dim]"
            )
        else:
            console.print(
                f"[red]{hot.provider}'s daily allowance is gone[/red] — until it resets, "
                "answers come from the local model, which is much weaker. This is the usual "
                "cause of M.I.K.E.Y suddenly reasoning badly. `mikey providers` shows how to "
                "add a second free provider so this stops happening."
            )
    elif hot is not None:
        left = f"~{hot.calls_left} more calls" if hot.calls_left is not None else "little left"
        console.print(
            f"[yellow]{hot.provider} has {hot.remaining_tokens:,} tokens left today "
            f"({left} at today's average).[/yellow] After that, turns fall to the local model."
        )
    elif any(p.capped for p in day.providers):
        console.print("[dim]counts only calls M.I.K.E.Y made — a lower bound on the "
                      "provider's own tally.[/dim]")


# How to get a key for each provider, and what its free tier is actually worth.
# Approximate and dated (mid-2026) — free tiers move, and the point here is the
# order of magnitude, not the decimal.
PROVIDER_HELP: dict[str, tuple[str, str]] = {
    "anthropic": (
        "console.anthropic.com",
        "paid — the strongest model in the chain; ~$8/month at this usage",
    ),
    "groq": (
        "console.groq.com/keys",
        "free — fastest, but only ~100k tokens/day (about 8-12 exchanges)",
    ),
    "cerebras": (
        "cloud.cerebras.ai",
        "free — ~1M tokens/day, roughly 10x Groq's allowance",
    ),
    "gemini": (
        "aistudio.google.com/apikey",
        "free — metered in requests/day, so long documents cost nothing extra",
    ),
}


project_app = typer.Typer(help="Directories M.I.K.E.Y may reach outside its sandbox.")
app.add_typer(project_app, name="project")


def _registry() -> Any:
    from core.events.store import EventStore
    from core.reach.projects import ProjectRegistry
    from core.storage.db import Database

    CONFIG.ensure_dirs()
    return ProjectRegistry(EventStore(Database(CONFIG.db_path)), CONFIG.device_id)


@project_app.command("add")
def project_add(path: str = typer.Argument(..., help="the directory to open up")) -> None:
    """Let M.I.K.E.Y work in a directory outside its sandbox.

    This is a grant of authority, so keep it small: register the repository you're
    working on, not your home directory. Everything inside a registered project is
    readable, and git operations there become available — writes still go through
    an approval card with a preview.

    There is deliberately no tool for this. M.I.K.E.Y can use the reach you give it
    and cannot give itself more, so nothing it reads can talk it into widening the
    boundary.
    """
    try:
        project = _registry().register(path)
    except (NotADirectoryError, OSError) as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc
    kind = "git repository" if project.is_git_repo else "directory"
    console.print(f"[green]registered[/green] {project.name} [dim]({kind} at {project.path})[/dim]")
    if not project.is_git_repo:
        console.print("[dim]not a git repository — file reach works, git actions won't[/dim]")


@project_app.command("list")
def project_list() -> None:
    """Everything M.I.K.E.Y can reach outside its sandbox."""
    projects = _registry().projects()
    if not projects:
        console.print(
            "[dim]no projects registered — M.I.K.E.Y can only touch "
            f"{CONFIG.workspace}[/dim]\n"
            "[dim]`mikey project add <path>` opens one up[/dim]"
        )
        return
    table = Table(show_header=True, header_style="bold", title="reachable projects")
    table.add_column("name")
    table.add_column("path")
    table.add_column("git")
    for project in projects:
        table.add_row(
            project.name,
            str(project.path),
            "[green]yes[/green]" if project.is_git_repo else "[dim]no[/dim]",
        )
    console.print(table)


@project_app.command("remove")
def project_remove(path: str = typer.Argument(..., help="the directory to close again")) -> None:
    """Close a directory off again. Takes effect immediately."""
    registry = _registry()
    target = registry.get(path)
    if target is None or not registry.forget(target.path):
        console.print(f"[yellow]{path} isn't registered[/yellow]")
        raise typer.Exit(1)
    console.print(f"[green]closed[/green] {target.name} [dim]({target.path})[/dim]")


@app.command("brief")
def brief_cmd(
    hours: int = typer.Option(24, help="how far back to summarise"),
    speak: bool = typer.Option(False, "--speak", help="read it out"),
) -> None:
    """What happened, and anything worth knowing — composed from the log, not a model.

    No model call means it costs no quota and cannot invent anything, which matters
    most for the one thing nobody asked for.
    """
    _ensure_server()
    try:
        data = _surface.rget(f"{BASE}/v1/brief", params={"hours": hours}, timeout=30.0).json()
    except (httpx.HTTPError, ValueError) as exc:
        console.print(f"[red]could not reach the gateway:[/red] {exc}")
        raise typer.Exit(1) from exc

    lines = data.get("lines", [])
    console.print(
        Panel(
            "\n".join(f"· {line}" for line in lines) or "· Nothing outstanding.",
            title="brief",
            border_style="cyan" if not data.get("quiet") else "dim",
        )
    )
    if speak:
        from core.voice.mouth import Mouth
        from core.voice.synth import make_synth

        tiered = make_synth(CONFIG.voice_synth, CONFIG.voice_name)
        if tiered is None:
            console.print("[dim]voice is off (MIKEY_VOICE=off)[/dim]")
        else:
            _speak(Mouth(tiered), data.get("spoken", ""))


@app.command("nudges")
def nudges_cmd(
    dismiss: str = typer.Option("", help="dismiss one by id, or a kind (e.g. quota)"),
) -> None:
    """What M.I.K.E.Y is waiting to tell you, and what it has stopped mentioning.

    Dismissing is how you turn something off: a kind waved away enough times stops
    being raised at all, without anyone having to find a setting.
    """
    _ensure_server()
    body = _surface.rget(f"{BASE}/v1/nudges", timeout=5.0).json()
    pending = body.get("nudges", [])

    if dismiss:
        targets = [n for n in pending if n["id"] == dismiss or n.get("kind") == dismiss]
        if not targets:
            console.print(f"[yellow]nothing pending matches '{dismiss}'[/yellow]")
            raise typer.Exit(1)
        for n in targets:
            _surface.rpost(
                f"{BASE}/v1/nudges/{n['id']}",
                json={"outcome": "dismissed", "how": "cli"},
                timeout=5.0,
            )
        console.print(f"[green]dismissed {len(targets)}[/green]")
        return

    if not pending:
        console.print("[dim]nothing pending[/dim]")
    else:
        table = Table(show_header=True, header_style="bold", title="pending")
        table.add_column("urgency")
        table.add_column("kind")
        table.add_column("what")
        for n in pending:
            color = _URGENCY_COLOR.get(n.get("urgency", "normal"), "yellow")
            table.add_row(f"[{color}]{n.get('urgency')}[/{color}]", n.get("kind", ""), n["text"])
        console.print(table)

    muted = {k: c for k, c in (body.get("dismissals") or {}).items() if c >= 3}
    if muted:
        console.print(
            "[dim]muted (dismissed 3+ times): " + ", ".join(sorted(muted)) + "[/dim]"
        )


def _local_model_name() -> str:
    """The local model that would actually serve, with "auto" already resolved."""
    from core.models.ollama_adapter import resolve_model

    return resolve_model(CONFIG.ollama_base_url, CONFIG.ollama_model)


@app.command("providers")
def providers_cmd() -> None:
    """Which models can answer, in what order, and what is missing.

    One cloud key is a single point of failure with a quiet failure mode: the day's
    allowance runs out, every remaining answer comes from a 3B local model, and
    nothing says so except the answers getting worse. This is the page that makes
    that visible before it happens.
    """
    from core.config import CLOUD_PROVIDERS, available_cloud_providers

    have = available_cloud_providers()
    table = Table(show_header=True, header_style="bold", title="model providers")
    table.add_column("provider")
    table.add_column("role")
    table.add_column("key")
    table.add_column("free tier")

    for name, env in CLOUD_PROVIDERS:
        where, note = PROVIDER_HELP[name]
        if name == CONFIG.provider:
            role = "[bold green]primary[/bold green]"
        elif name in have:
            role = f"fallback #{have.index(name)}"
        else:
            role = "[dim]not configured[/dim]"
        key = "[green]set[/green]" if name in have else f"[dim]{env}[/dim]"
        table.add_row(name, role, key, note if name in have else f"{note} · {where}")

    local_role = "[bold green]primary[/bold green]" if CONFIG.provider == "ollama" else (
        "last resort" if CONFIG.local_fallback else "[dim]disabled[/dim]"
    )
    table.add_row(
        f"ollama [dim]({_local_model_name()})[/dim]",
        local_role,
        "[green]no key needed[/green]",
        "free, offline, private — the default, and the only one that cannot be "
        "retired out from under you"
        if CONFIG.provider == "ollama"
        else "free, offline, weaker — a safety net, not a plan",
    )
    console.print(table)

    clouds = len(have)
    if CONFIG.provider == "claude":
        console.print(
            f"[green]claude[/green] is primary ({CONFIG.claude_model}), through the Claude Code "
            "login on this computer. No API key. Private turns stay on the local model."
        )
    elif clouds == 0:
        from core.config import cloud_enabled

        if cloud_enabled():
            console.print(
                "[yellow]Cloud is allowed but no key is set[/yellow] — every answer comes from "
                "the local model. Set one of the keys above, or leave it as it is: on-device "
                "is the default for a reason."
            )
        else:
            console.print(
                "[green]Keyless.[/green] Every answer is produced on this machine by "
                f"[bold]{CONFIG.provider}[/bold]; nothing is sent anywhere, and no API key is "
                "read even if one is set in the environment. A bigger local model reasons "
                "better: [bold]ollama pull qwen3:8b[/bold] and M.I.K.E.Y picks it up on the "
                f"next start.\n"
                "[dim]To borrow a cloud model anyway: set MIKEY_ALLOW_CLOUD=1 with a key.[/dim]"
            )
    elif clouds == 1:
        missing = next(n for n, _ in CLOUD_PROVIDERS if n not in have and n != "anthropic")
        where, _note = PROVIDER_HELP[missing]
        console.print(
            f"[yellow]One cloud provider.[/yellow] When {have[0]}'s daily allowance runs out, "
            "the rest of the day is served by the local model. A second free key removes that "
            f"cliff entirely:\n"
            f"  1. get a key at [bold]{where}[/bold]\n"
            f"  2. [bold]setx {dict(CLOUD_PROVIDERS)[missing]} \"your-key\"[/bold]\n"
            "  3. open a new terminal and restart the gateway"
        )
    else:
        console.print(
            f"[green]{clouds} cloud providers configured[/green] — if one runs out of quota, "
            "the next one answers. The local model is only used if all of them are down."
        )


@app.command("plan")
def plan_cmd(
    goal: str = typer.Argument(..., help="the multi-step goal to plan"),
    run: bool = typer.Option(False, "--run", help="run the mission immediately after planning"),
) -> None:
    """Decompose a goal into a durable, executable mission plan (sovereignty S1)."""
    import asyncio

    from core.events.store import EventStore
    from core.gateway.app import _make_gateway
    from core.missions.store import MissionStore
    from core.orchestrator.planner import Planner
    from core.storage.db import Database

    CONFIG.ensure_dirs()
    db = Database(CONFIG.db_path)
    try:
        events = EventStore(db)
        # Billed to the same ledger as chat: planning is a real cloud call.
        result = asyncio.run(Planner(_make_gateway(CONFIG, events=events)).plan(goal))
        if not result.ok:
            console.print(f"[red]could not produce a plan:[/red] {result.notes}")
            raise typer.Exit(1)

        table = Table(show_header=True, header_style="bold", title=f"plan · {goal}")
        table.add_column("#")
        table.add_column("tool")
        table.add_column("args")
        for i, s in enumerate(result.steps):
            table.add_row(str(i), s.tool, json.dumps(s.args, ensure_ascii=False)[:70])
        console.print(table)
        if result.rejected:
            console.print(
                f"[yellow]dropped un-runnable steps:[/yellow] {', '.join(result.rejected)}"
            )
        mission = MissionStore(events, CONFIG.device_id).create(goal, result.steps)
    finally:
        db.close()
    console.print(f"[green]created mission[/green] {mission.id} · {len(result.steps)} steps")
    if run:
        _run_mission(mission.id)
    else:
        console.print(f"[dim]run it with:[/dim] mikey mission-run {mission.id}")


@app.command("missions")
def missions_cmd() -> None:
    """List unfinished (resumable) missions."""
    from core.events.store import EventStore
    from core.missions.store import MissionStore
    from core.storage.db import Database

    CONFIG.ensure_dirs()
    db = Database(CONFIG.db_path)
    try:
        active = MissionStore(EventStore(db), CONFIG.device_id).active()
    finally:
        db.close()
    if not active:
        console.print("[dim]no active missions[/dim]")
        return
    for m in active:
        console.print(
            f"[bold]{m.id}[/bold] · {m.status} · step {m.next_step}/{len(m.steps)} · {m.goal}"
        )


@app.command("mission-run")
def mission_run_cmd(mission_id: str = typer.Argument(..., help="mission id to run/resume")) -> None:
    """Run (or resume after a reboot) a durable mission, approving steps as they come."""
    _run_mission(mission_id)


def _run_mission(mission_id: str) -> None:
    """Runs in the gateway, not here, so a step can be approved from any device."""
    _ensure_server()
    with _surface.client() as client:
        try:
            for ev in stream_mission(client, mission_id):
                _render_mission_event(client, ev)
        except httpx.HTTPStatusError as exc:
            reason = {404: "no such mission", 409: "this mission is already running"}
            console.print(f"[red]{reason.get(exc.response.status_code, str(exc))}[/red]")
            raise typer.Exit(1) from None


def _render_mission_event(client: httpx.Client, ev: dict[str, Any]) -> None:
    kind = ev["kind"]
    if kind == "status":
        console.print(
            f"[dim]mission: {ev.get('goal', '')} · "
            f"resuming at {ev.get('resuming_at')}/{ev.get('total')}[/dim]"
        )
    elif kind == "action":
        args = json.dumps(ev.get("args", {}), ensure_ascii=False)[:80]
        console.print(f"[dim]→ step {ev['step']}: {ev['tool']} {args}[/dim]")
    elif kind == "approval_request":
        _handle_approval(client, ev)
    elif kind == "action_result":
        mark = "[green]ok[/green]" if ev["ok"] else "[red]failed[/red]"
        console.print(f"[dim]← step {ev['step']} {mark}[/dim]")
    elif kind == "final":
        console.print(f"[green]mission {ev.get('status', 'done')}[/green]")
    elif kind == "error":
        console.print(f"[red]{ev['message']}[/red]")


def _ollama_models(base_url: str) -> list[str] | None:
    """Names of models Ollama has pulled, or None if Ollama isn't reachable."""
    try:
        resp = httpx.get(f"{base_url.rstrip('/')}/api/tags", timeout=3.0)
        resp.raise_for_status()
        return [str(m["name"]) for m in resp.json().get("models", [])]
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


def _model_pulled(pulled: list[str], requested: str) -> bool:
    """True if `requested` (with or without a :tag) matches a pulled model."""
    base = requested.split(":")[0]
    return any(n == requested or n.split(":")[0] == base for n in pulled)


# Brains whose local quality holds up on a small CPU model vs those that need the
# cloud (or a real GPU) until a strong local model exists.
_LIGHT_BRAINS = {"conversation", "critic"}


@app.command()
def doctor() -> None:
    """Check M.I.K.E.Y's setup: cloud providers, the local model host, which brains
    run where, and store integrity. Reads config + Ollama + the DB directly — no
    running gateway needed."""
    from core.orchestrator.brains import BRAINS

    console.print(
        Panel(
            f"home: {CONFIG.home}\nworkspace: {CONFIG.workspace}\n"
            f"db: {CONFIG.db_path} "
            + ("[green]exists[/green]" if CONFIG.db_path.exists() else "[yellow]not created yet[/yellow]"),
            title="environment",
        )
    )

    from core.gateway.auth import read_token, reachable_host, token_is_private

    token = read_token(CONFIG)
    private = token_is_private(CONFIG.token_path)
    if token is None:
        token_line = "[yellow]none yet — minted when the gateway first starts[/yellow]"
    elif private is None:
        token_line = (
            f"[green]set[/green] {CONFIG.token_path} "
            "[dim](Windows: protected by your user profile's ACL, not POSIX mode bits)[/dim]"
        )
    elif private:
        token_line = f"[green]set, owner-only[/green] {CONFIG.token_path}"
    else:
        token_line = f"[red]set but readable by others[/red] {CONFIG.token_path}"
    if CONFIG.bound_wide:
        exposure = (
            f"[yellow]reachable from your network[/yellow] at "
            f"http://{reachable_host(CONFIG.bind)}:{CONFIG.port} — every request needs "
            "the token (`mikey pair`)"
        )
    else:
        exposure = "[green]this machine only[/green] — nothing on your network can reach it"
    console.print(
        Panel(
            f"bind: [bold]{CONFIG.bind}:{CONFIG.port}[/bold]\n"
            f"{exposure}\n"
            f"bearer token: {token_line}",
            title="gateway access",
            border_style="yellow" if CONFIG.bound_wide else "green",
        )
    )

    _doctor_voice()

    from core.config import available_cloud_providers, cloud_enabled
    from core.gateway.app import _make_fallbacks

    have = available_cloud_providers()
    chain = " -> ".join([CONFIG.provider, *(a.name for a in _make_fallbacks(CONFIG))])
    # One cloud provider is the setup that silently degrades: when its daily
    # allowance goes, so does every good answer for the rest of the day.
    if CONFIG.provider == "claude":
        depth = (
            "[green]no API key: uses the Claude Code login on this computer. Private "
            "turns stay on the local model[/green]"
        )
    elif len(have) == 0:
        depth = (
            "[green]keyless — every answer is produced on this machine; "
            "no API key is read[/green]"
        )
    elif len(have) == 1:
        depth = (
            f"[yellow]one cloud provider — when {have[0]} runs out of quota, the rest of "
            "the day falls to the local model. `mikey providers` shows how to add another"
            "[/yellow]"
        )
    else:
        depth = f"[green]{len(have)} cloud providers — one running out is covered[/green]"
    console.print(
        Panel(
            f"primary provider: [bold]{CONFIG.provider}[/bold]\n"
            f"answer chain: {chain}\n"
            f"keys set: {', '.join(have) or '[yellow]none[/yellow]'}\n"
            f"cloud->local fallback: {'on' if CONFIG.local_fallback else 'off'}\n"
            f"cloud allowed: {'yes (MIKEY_ALLOW_CLOUD=1)' if cloud_enabled() else 'no — any keys are ignored'}\n"
            f"{depth}",
            title="cloud models",
        )
    )

    pulled = _ollama_models(CONFIG.ollama_base_url)
    if pulled is None:
        console.print(
            Panel(
                "[red]not reachable[/red] — start Ollama to serve any local brain or embeddings",
                title=f"local host (ollama @ {CONFIG.ollama_base_url})",
                border_style="red",
            )
        )
    else:
        def mark(m: str) -> str:
            return (
                "[green]pulled[/green]" if _model_pulled(pulled, m)
                else f"[yellow]missing — run: ollama pull {m}[/yellow]"
            )

        console.print(
            Panel(
                f"reachable · {len(pulled)} model(s) pulled\n"
                f"local-brain model ({_local_model_name()}): {mark(_local_model_name())}\n"
                f"embedding model ({CONFIG.embed_model}): {mark(CONFIG.embed_model)}",
                title=f"local host (ollama @ {CONFIG.ollama_base_url})",
                border_style="green",
            )
        )

    table = Table(show_header=True, header_style="bold", title="brains")
    table.add_column("brain")
    table.add_column("capability")
    table.add_column("served by")
    table.add_column("note")
    for b in BRAINS.values():
        is_local = b.name in CONFIG.local_brains or CONFIG.provider == "ollama"
        served = (
            f"[green]local[/green] ({_local_model_name()})" if is_local
            else f"cloud ({CONFIG.provider})"
        )
        if is_local and pulled is not None and not _model_pulled(pulled, _local_model_name()):
            served += " [red](model missing)[/red]"
        # The advice differs depending on whether cloud is even on the table.
        # Telling a keyless install to "keep this on cloud" is advice it cannot
        # take; what it CAN do is pull a bigger local model.
        if b.name in _LIGHT_BRAINS:
            note = "light — fine on a small model"
        elif cloud_enabled():
            note = "reasoning — keep on cloud on a CPU box"
        else:
            note = "reasoning — wants an 8B+ local model"

        table.add_row(b.name, b.capability, served, note)
    table.add_row("router", "route", "[green]local[/green] (heuristic)", "no model — always local")
    console.print(table)
    if CONFIG.local_brains:
        console.print(f"[dim]MIKEY_LOCAL_BRAINS = {', '.join(CONFIG.local_brains)}[/dim]")
    console.print(
        "privacy tiers: "
        + ("[green]on[/green]" if CONFIG.tier_classify else "[yellow]off[/yellow]")
        + " - turns with private data (passwords, IDs, health, 'keep this private') "
        "are forced on-device"
    )

    if CONFIG.db_path.exists():
        from core.policy.engine import PolicyEngine
        from core.storage.db import Database

        db = Database(CONFIG.db_path)
        try:
            valid = PolicyEngine(db).verify_audit_chain()
        finally:
            db.close()
        console.print(
            f"audit chain: {'[green]valid[/green]' if valid else '[red]BROKEN[/red]'}"
        )


@app.command()
def consolidate(
    session: str = typer.Option("default", help="session id to consolidate"),
    force: bool = typer.Option(False, "--force", help="re-summarize even if already done"),
) -> None:
    """Summarize a chat session into an episodic memory — what happened, not just facts."""
    import asyncio

    from core.events.store import EventStore
    from core.gateway.app import _make_gateway
    from core.memory.consolidation import Consolidator
    from core.memory.store import MemoryStore
    from core.storage.db import Database

    CONFIG.ensure_dirs()
    db = Database(CONFIG.db_path)
    try:
        events = EventStore(db)
        memory = MemoryStore(db, events)
        summary = asyncio.run(
            Consolidator(_make_gateway(CONFIG, events=events)).consolidate_session(
                memory, session, force=force
            )
        )
    finally:
        db.close()
    if summary is None:
        console.print(
            "[dim]nothing to consolidate (too short, already done, or model unavailable). "
            "Use --force to redo.[/dim]"
        )
    else:
        console.print(
            Panel(summary, title=f"episode recorded · session {session}", border_style="green")
        )


def main() -> None:
    if os.environ.get("MIKEY_SANDBOXED") == "1":
        # Running inside M.I.K.E.Y's own executor sandbox: refuse recursion.
        print(
            "mikey cannot run inside mikey's sandbox. "
            "Run this command in your own terminal (the PS> prompt, not you>)."
        )
        sys.exit(1)
    app()


if __name__ == "__main__":
    main()


# --- MCP plugins (E1) --------------------------------------------------------

mcp_app = typer.Typer(help="Plugins (MCP servers) M.I.K.E.Y may use.")
app.add_typer(mcp_app, name="mcp")


def _mcp_registry() -> Any:
    from core.events.store import EventStore
    from core.mcp.registry import ServerRegistry
    from core.storage.db import Database

    CONFIG.ensure_dirs()
    return ServerRegistry(EventStore(Database(CONFIG.db_path)), CONFIG.device_id)


def _mcp_state(connect: bool = True) -> dict[str, Any]:
    """Live plugin state from the gateway, which is where the connections live."""
    _ensure_server()
    return _surface.get("/v1/mcp", timeout=180.0, connect=str(connect).lower())


def _print_mcp_budget(budget: dict[str, Any]) -> None:
    """The number ADR-002 exists to keep visible.

    Tool schemas are re-sent on every model call of every step of every turn, so
    what is resident is paid for continuously rather than once.
    """
    if not budget:
        return
    total = budget.get("total_tokens", 0)
    cap = budget.get("budget_tokens", 0)
    colour = "red" if cap and total > cap else "dim"
    console.print(
        f"[{colour}]tool schemas: {budget.get('native_tokens', 0)} native + "
        f"{budget.get('mcp_tokens', 0)} plugin = {total} of {cap} tokens, "
        f"re-sent every model call[/{colour}]"
    )


def _fetch_image(image: str) -> None:
    """Download a plugin's image now, in view, so that using it never has to."""
    import subprocess

    try:
        have = subprocess.run(["docker", "image", "inspect", image], capture_output=True)
        if have.returncode == 0:
            return
        console.print(f"[dim]downloading {image}...[/dim]")
        if subprocess.run(["docker", "pull", image]).returncode == 0:
            return
    except FileNotFoundError:
        pass
    raise ValueError(
        "Docker could not provide the image. Is Docker Desktop installed and running? "
        "(--no-sandbox runs the plugin as you instead)"
    )


@mcp_app.command("add")
def mcp_add(
    name: str = typer.Argument(..., help="short handle for the plugin"),
    command: list[str] = typer.Argument(..., help="the command that runs it"),
    untrusted: bool = typer.Option(
        False, "--untrusted", help="never let any of its actions auto-allow"
    ),
    env: list[str] = typer.Option(
        None, "--env", help="environment VARIABLE NAME to pass through (repeatable)"
    ),
    describe: str = typer.Option("", "--describe", help="what this plugin is for"),
    cwd: str = typer.Option("", "--cwd", help="directory to run it in (--no-sandbox only)"),
    image: str = typer.Option(
        "", "--image", help="Docker image to run it in (default: chosen from the command)"
    ),
    net: bool = typer.Option(False, "--net", help="let it use the network"),
    mount: list[str] = typer.Option(
        None, "--mount", help="share a folder, read-only; add :rw to let it write (repeatable)"
    ),
    no_sandbox: bool = typer.Option(
        False, "--no-sandbox", help="run it as you, with your files and network"
    ),
) -> None:
    """Install a plugin: third-party code, run in a Docker container.

    It gets no network and none of your files unless you say so here.

    There is deliberately no tool for this. M.I.K.E.Y can use the plugins you
    give it and cannot install, re-enable or widen one, so nothing it reads can
    talk it into reaching further.
    """
    from core.mcp import sandbox

    try:
        mounts: tuple[str, ...] = ()
        if no_sandbox:
            if image or net or mount:
                raise ValueError("--image, --net and --mount only apply to a sandboxed plugin")
        else:
            image = image or sandbox.IMAGES.get(command[0], "")
            if not image:
                raise ValueError(
                    f"no Docker image is known for '{command[0]}': name one with --image, "
                    "or run it unconfined with --no-sandbox"
                )
            sandbox.check_image(image)
            if cwd:
                raise ValueError("--cwd only applies with --no-sandbox; use --mount")
            if command[0] in sandbox.DOWNLOADERS and not net:
                raise ValueError(
                    f"{command[0]} downloads the plugin each time it starts, so it needs --net"
                )
            mounts = tuple(sandbox.clean_mount(m, CONFIG.home) for m in mount or ())
            _fetch_image(image)
        server = _mcp_registry().add(
            name,
            list(command),
            image=image,
            network=net,
            mounts=mounts,
            trust="untrusted" if untrusted else "default",
            env_passthrough=tuple(env or ()),
            cwd=cwd or None,
            description=describe,
        )
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(1) from exc

    env_line = (
        f"\nenv passed through: {', '.join(server.env_passthrough)}"
        if server.env_passthrough
        else ""
    )
    if server.image:
        folders = "\n".join(
            f"  {m.removesuffix(':rw')} as {sandbox.inside(m)} "
            f"({'can write' if m.endswith(':rw') else 'read-only'})"
            for m in server.mounts
        )
        limits = (
            f"[green]Sandboxed[/green] in {server.image}.\n"
            "network: " + (
                "[yellow]yes, including this computer's local network[/yellow]"
                if server.network else "none"
            ) + "\nyour files: " + (f"\n{folders}" if folders else "none") + "\n"
        )
    else:
        limits = (
            "[yellow]This plugin is third-party code. It runs as your user account, "
            "with your files and network, and it is NOT sandboxed.[/yellow]\n"
        )
    console.print(
        Panel(
            f"[bold]{server.name}[/bold] -> {' '.join(server.command)}\n"
            f"trust: {server.trust}{env_line}\n\n"
            f"{limits}Either way: every action goes through an approval card until "
            "you say otherwise, everything it returns is treated as untrusted data "
            "and can never authorize an action, and "
            f"[bold]mikey mcp disable {server.name}[/bold] cuts it off immediately.",
            title="plugin installed",
            border_style="green" if server.image else "yellow",
        )
    )

    state = _mcp_state()
    mine = next((s for s in state.get("servers", []) if s["name"] == server.name), None)
    if mine is None:
        return
    if mine.get("problem"):
        console.print(f"[red]it did not start:[/red] {mine['problem']}")
        console.print(
            "[dim]it stays installed; fix the command and it connects on the next turn[/dim]"
        )
        return
    console.print(
        f"[green]connected[/green] - {len(mine['actions'])} action(s), "
        f"{mine['tokens']} tokens resident ({mine['detail']} detail)"
    )
    _print_mcp_budget(state.get("budget", {}))


@mcp_app.command("list")
def mcp_list(
    connect: bool = typer.Option(
        True, "--connect/--no-connect", help="ask each plugin what it offers"
    ),
) -> None:
    """Installed plugins, whether they work, and what they cost."""
    state = _mcp_state(connect)
    servers = state.get("servers", [])
    if not servers:
        console.print("[dim]no plugins installed. `mikey mcp add NAME -- COMMAND`[/dim]")
        return
    table = Table(show_header=True, header_style="bold", title="plugins")
    table.add_column("plugin")
    table.add_column("state")
    table.add_column("actions", justify="right")
    table.add_column("tokens", justify="right")
    table.add_column("trust")
    table.add_column("runs")
    table.add_column("note")
    for s in servers:
        if not s["enabled"]:
            shown = "[yellow]disabled[/yellow]"
        elif "budget" in s.get("problem", ""):
            # It connected and works; there is simply no room for its schema.
            # Calling that "broken" would send someone debugging the plugin.
            shown = "[yellow]not loaded[/yellow]"
        elif s.get("problem"):
            shown = "[red]broken[/red]"
        elif s.get("actions"):
            shown = "[green]connected[/green]"
        else:
            shown = "[dim]not connected[/dim]"
        note = s.get("problem") or ""
        if not note and s.get("detail") in ("brief", "names"):
            note = f"schema shortened to fit the budget ({s['detail']})"
        table.add_row(
            s["name"],
            shown,
            str(len(s.get("actions", []))),
            str(s.get("tokens", 0)),
            "[yellow]untrusted[/yellow]" if s["trust"] == "untrusted" else s["trust"],
            "[yellow]as you[/yellow]" if not s.get("sandboxed")
            else "sandboxed, network" if s.get("network") else "[green]sandboxed[/green]",
            note,
        )
    console.print(table)
    _print_mcp_budget(state.get("budget", {}))


@mcp_app.command("tools")
def mcp_tools() -> None:
    """Every resident plugin action, what it costs, and whether it will ask."""
    state = _mcp_state()
    servers = [s for s in state.get("servers", []) if s.get("actions")]
    if not servers:
        console.print("[dim]no plugin is currently resident[/dim]")
        _print_mcp_budget(state.get("budget", {}))
        return
    for s in servers:
        rules = s.get("rules", {})
        lines = []
        for action in s["actions"]:
            verdict = rules.get(action)
            if s["trust"] == "untrusted":
                mark = "[yellow]asks (untrusted plugin)[/yellow]"
            elif verdict == "allow":
                mark = "[green]runs without asking[/green]"
            elif verdict == "deny":
                mark = "[red]refused[/red]"
            else:
                mark = "[dim]asks[/dim]"
            lines.append(f"  {action} - {mark}")
        console.print(
            Panel(
                "\n".join(lines),
                title=f"{s['name']} - {s['tokens']} tokens - {s['detail']} detail",
                border_style="yellow" if s["trust"] == "untrusted" else "blue",
            )
        )
    _print_mcp_budget(state.get("budget", {}))


@mcp_app.command("disable")
def mcp_disable(
    name: str = typer.Argument(...),
    reason: str = typer.Option("", "--reason"),
) -> None:
    """Cut a plugin off. Takes effect on the next turn; no restart needed."""
    if not _mcp_registry().disable(name, reason):
        console.print(f"[yellow]no enabled plugin called '{name}'[/yellow]")
        raise typer.Exit(1)
    console.print(f"[green]disabled[/green] {name} [dim](its process stops next turn)[/dim]")


@mcp_app.command("enable")
def mcp_enable(name: str = typer.Argument(...)) -> None:
    """Turn a disabled plugin back on."""
    if not _mcp_registry().enable(name):
        console.print(f"[yellow]no disabled plugin called '{name}'[/yellow]")
        raise typer.Exit(1)
    console.print(f"[green]enabled[/green] {name}")


@mcp_app.command("remove")
def mcp_remove(name: str = typer.Argument(...)) -> None:
    """Uninstall a plugin entirely."""
    if not _mcp_registry().remove(name):
        console.print(f"[yellow]no plugin called '{name}'[/yellow]")
        raise typer.Exit(1)
    console.print(f"[green]removed[/green] {name}")


@mcp_app.command("allow")
def mcp_allow(
    server: str = typer.Argument(..., help="the plugin"),
    action: str = typer.Argument(..., help="the action to stop asking about"),
) -> None:
    """Let one of a plugin's actions run without an approval card.

    Only you can do this. A plugin's own description may *claim* an action is
    read-only, and that claim is advisory - third-party input cannot authorize
    anything, including its own privileges. A plugin added --untrusted ignores
    this: it always asks.
    """
    from core.policy.engine import Decision

    registry = _mcp_registry()
    registry.set_rule(server, action, Decision.ALLOW)
    found = registry.get(server)
    if found is not None and found.is_untrusted:
        console.print(
            f"[yellow]recorded, but '{server}' is untrusted, so '{action}' will still "
            "ask every time.[/yellow] Re-add it without --untrusted to change that."
        )
        return
    console.print(f"[green]{server}:{action}[/green] runs without asking")


@mcp_app.command("ask")
def mcp_ask(
    server: str = typer.Argument(...),
    action: str = typer.Argument(...),
) -> None:
    """Go back to confirming one of a plugin's actions."""
    from core.policy.engine import Decision

    _mcp_registry().set_rule(server, action, Decision.ASK)
    console.print(f"[green]{server}:{action}[/green] asks again")


@mcp_app.command("deny")
def mcp_deny(
    server: str = typer.Argument(...),
    action: str = typer.Argument(...),
) -> None:
    """Refuse one of a plugin's actions outright, without a card."""
    from core.policy.engine import Decision

    _mcp_registry().set_rule(server, action, Decision.DENY)
    console.print(f"[green]{server}:{action}[/green] is refused")


def _plugin_regression_eval(adapter: Any, cases: list[Any], pace: float) -> None:
    """E1 exit criterion 6: what do resident plugins cost the model's judgement?

    Runs the golden set twice against the same model — native tools, then native
    plus every resident plugin — and reports both. ADR-002's gate is that this
    must not regress; if it does, the budget is too loose for the model serving.

    Read the **per-category** numbers, not the headline. A weak model handed more
    tools tends to stop calling tools at all, which makes the no-tool cases
    (chat, reason) score *better* while the cases that need a specific tool fail.
    That nets out to a flat total hiding a real collapse, which is exactly what
    happened on llama3.2: `tool` went 100% to 25% while the overall rate rose.
    """
    import asyncio

    from core.eval.reasoning import run_reasoning_eval
    from core.events.store import EventStore
    from core.mcp.manager import MCPManager
    from core.mcp.registry import ServerRegistry
    from core.orchestrator.tools import TOOLS
    from core.storage.db import Database

    async def go() -> None:
        CONFIG.ensure_dirs()
        registry = ServerRegistry(EventStore(Database(CONFIG.db_path)), CONFIG.device_id)
        manager = MCPManager(
            registry, token_budget=CONFIG.tool_schema_budget, native_tools=TOOLS
        )
        await manager.sync()
        resident = manager.resident()
        if not resident:
            console.print(
                "[yellow]no plugins are resident, so there is nothing to compare.[/yellow] "
                "`mikey mcp add ...` first."
            )
            return
        with_plugin_tools = [*TOOLS, *manager.schemas()]
        cost = manager.cost()
        actions = sum(len(c.actions) for c in resident)
        console.print(
            Panel(
                f"{len(resident)} plugin(s), {actions} action(s)\n"
                f"schemas the model sees: [bold]{len(TOOLS)}[/bold] native vs "
                f"[bold]{len(with_plugin_tools)}[/bold] with plugins\n"
                f"{cost['native_tokens']} native + {cost['mcp_tokens']} plugin = "
                f"[bold]{cost['total_tokens']}[/bold] of {cost['budget_tokens']} tokens",
                title="what is resident",
                border_style="blue",
            )
        )

        console.print("[dim]run 1/2 — native tools only…[/dim]")
        bare = await run_reasoning_eval(adapter, cases, tools=TOOLS, pace_s=pace)
        console.print("[dim]run 2/2 — native + plugins…[/dim]")
        loaded = await run_reasoning_eval(
            adapter, cases, tools=with_plugin_tools, pace_s=pace
        )
        await manager.close()

        if not (bare.conclusive and loaded.conclusive):
            console.print(
                Panel(
                    "[bold yellow]INCONCLUSIVE[/bold yellow] — too few cases were "
                    "answered to compare. A rate limit must not read as a quality "
                    "number in either direction.",
                    border_style="yellow",
                )
            )
            return

        delta = loaded.pass_rate - bare.pass_rate
        table = Table(show_header=True, header_style="bold", title="plugins resident vs not")
        table.add_column("")
        table.add_column("overall", justify="right")
        for category in sorted(bare.by_category):
            table.add_column(category, justify="right")
        for label, report in (("native only", bare), ("with plugins", loaded)):
            table.add_row(
                label,
                f"{report.pass_rate:.0%}",
                *[f"{report.by_category.get(c, 0.0):.0%}" for c in sorted(bare.by_category)],
            )
        console.print(table)

        failed_bare = {r.id for r in bare.results if not r.passed and not r.error}
        failed_loaded = {r.id for r in loaded.results if not r.passed and not r.error}
        regressed = sorted(failed_loaded - failed_bare)
        # The gate is per-category, not the headline: see this function's docstring.
        tool_bare = bare.by_category.get("tool", 0.0)
        tool_loaded = loaded.by_category.get("tool", 0.0)
        tool_lost = tool_loaded < tool_bare

        if tool_lost or delta < -0.05:
            verdict = (
                f"[bold red]REGRESSED[/bold red] — tool selection "
                f"{tool_bare:.0%} -> {tool_loaded:.0%}. "
                "The budget is too loose for this model: lower "
                "MIKEY_TOOL_SCHEMA_BUDGET, keep fewer plugins resident, or serve a "
                "stronger model."
            )
            border = "red"
        else:
            verdict = (
                "[bold green]HELD[/bold green] — having the plugins available did "
                "not cost this model its judgement."
            )
            border = "green"
        console.print(
            Panel(
                f"{verdict}\n"
                f"overall {bare.pass_rate:.0%} -> {loaded.pass_rate:.0%} ({delta:+.0%})\n"
                + (f"[dim]regressed: {', '.join(regressed)}[/dim]\n" if regressed else "")
                + f"[dim]{len(cases)} cases. A small set and a weak model make the "
                "overall figure noisy; the per-category row is the signal.[/dim]",
                title="criterion 6",
                border_style=border,
            )
        )

    asyncio.run(go())


@app.command()
def voices(
    lang: str = typer.Option(
        "", "--lang", help="only voices for this language code, e.g. en, hi, de"
    ),
    every: bool = typer.Option(
        False, "--all", help="every language (322 voices), not just the ones M.I.K.E.Y speaks"
    ),
    try_voice: str = typer.Option(
        "", "--try", help="speak a sample line through this voice so you can hear it"
    ),
    say: str = typer.Option("", "--say", help="what the sample should say"),
) -> None:
    """Which voices M.I.K.E.Y could speak with, and what each one sounds like.

    Two kinds. **Local** voices are the ones Windows already has: offline,
    private, and they sound like a satnav. **Neural** voices are Microsoft's,
    reached over the network with no account and no API key — they sound like a
    person, and using one means the text of every spoken reply is sent to
    Microsoft, which is why a Tier-0 turn always falls back to the local voice.

    Pick one by setting MIKEY_VOICE_NAME to its id, and MIKEY_VOICE to `local`
    or `edge` to say which kind you want.
    """
    from core.voice.synth import SynthUnavailable, edge_voices, local_voices

    if try_voice:
        _preview_voice(try_voice, say)
        return

    languages: tuple[str, ...] = ()
    if lang:
        languages = (lang.lower(),)
    elif not every:
        from core.voice.synth import EDGE_VOICES

        # The languages M.I.K.E.Y actually speaks, plus whatever you write in.
        languages = tuple({*EDGE_VOICES, CONFIG.written_language})

    current = CONFIG.voice_name
    console.print(
        Panel(
            f"MIKEY_VOICE: [bold]{CONFIG.voice_synth}[/bold]"
            + ("  [dim](offline, private, robotic)[/dim]" if CONFIG.voice_synth == "local" else "")
            + ("  [dim](neural — sends the spoken text to Microsoft)[/dim]" if CONFIG.voice_synth == "edge" else "")
            + ("  [dim](silent — text only)[/dim]" if CONFIG.voice_synth == "off" else "")
            + "\nMIKEY_VOICE_NAME: "
            + (f"[bold]{current}[/bold]" if current else "[dim]unset — using the default[/dim]")
            + "\n[dim]hear one: mikey voices --try <id>[/dim]",
            title="your voice now",
            border_style="cyan",
        )
    )

    # Asked for once: `local_voices()` shells out to PowerShell, so calling it
    # again just to report "but there are some" would double the command's cost.
    installed = local_voices()
    local = [v for v in installed if not languages or v.language in languages]
    if local:
        table = Table(show_header=True, header_style="bold", title="local voices (on this machine)")
        table.add_column("id")
        table.add_column("locale")
        table.add_column("gender")
        table.add_column("")
        for v in local:
            table.add_row(
                v.id, v.locale, v.gender, "[green]<- current[/green]" if v.id == current else ""
            )
        console.print(table)
    elif installed:
        # There are local voices, just none for what was asked for. Saying "none
        # on this machine" would send someone installing voices they already have.
        console.print(
            f"[dim]none of this machine's {len(installed)} local voice(s) speak "
            f"{lang or ', '.join(sorted(languages))}[/dim]"
        )
    else:
        console.print("[dim]no local speech voices found on this machine[/dim]")

    try:
        neural = edge_voices(languages)
    except SynthUnavailable as exc:
        # Not fatal and not an empty list: there are hundreds and we could not see
        # them, which is a different fact from there being none.
        console.print(f"[yellow]could not list neural voices:[/yellow] {exc}")
        return

    if not neural:
        console.print(f"[dim]no neural voices for '{lang or ', '.join(languages)}'[/dim]")
        return

    default = _default_voice_for(languages)
    table = Table(
        show_header=True,
        header_style="bold",
        title=f"neural voices ({len(neural)}) — free, no key, sends the text",
    )
    table.add_column("id")
    table.add_column("locale")
    table.add_column("gender")
    table.add_column("sounds")
    table.add_column("")
    for v in sorted(neural, key=lambda v: (v.locale, v.id)):
        mark = ""
        if v.id == current:
            mark = "[green]<- current[/green]"
        elif not current and v.id == default:
            mark = "[dim]<- default[/dim]"
        table.add_row(v.id, v.locale, v.gender, ", ".join(v.traits), mark)
    console.print(table)
    if not every and not lang:
        console.print(
            "[dim]showing the languages M.I.K.E.Y speaks. `--all` for every language, "
            "`--lang de` for one.[/dim]"
        )


def _edge_fault_hint(fault: str) -> str:
    """What to actually do about a neural-voice failure.

    A 403 is not flakiness and retrying will never fix it: Microsoft signs these
    requests with a `Sec-MS-GEC` token and now rejects version 1 outright, so any
    edge-tts below 7.3.0 gets a 403 on every render, forever, while looking
    perfectly configured. Telling someone to try again there sends them in a
    circle — which is exactly what happened here before the cause was found.
    """
    if "403" in fault:
        return (
            "A 403 means the signed token Microsoft wants is a version it no longer "
            "accepts — retrying will not help. Run `uv sync --extra voice` to pick "
            "up edge-tts 7.3.1 or newer."
        )
    return (
        "Microsoft's endpoint is intermittently unavailable, so this one is worth "
        "retrying. The local voice always works offline."
    )


def _short_fault(exc: Exception) -> str:
    """A voice failure, short enough to read.

    edge-tts puts the whole signed websocket URL in its exception message —
    three hundred characters of query string that tell the person nothing and
    bury the one part that matters (the status code).
    """
    text = " ".join(str(exc).split())
    cut = text.find(", url=")
    if cut != -1:
        text = text[:cut]
    return text[:200]


def _printable(text: str) -> str:
    """`text` if this console can encode it, otherwise "".

    M.I.K.E.Y's screen language is deliberately English even when it is speaking
    Hindi, and this is one of the reasons: a cp1252 console raises mid-render on
    Devanagari. Printing the Hindi sample killed `mikey voices --try
    hi-IN-MadhurNeural` with a UnicodeEncodeError, in the same way the approval
    card's ASCII-only rule exists to prevent.
    """
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(encoding)
    except (UnicodeEncodeError, LookupError):
        return ""
    return text


def _default_voice_for(languages: tuple[str, ...]) -> str:
    from core.voice.synth import DEFAULT_EDGE_VOICE, EDGE_VOICES

    if len(languages) == 1:
        return EDGE_VOICES.get(languages[0], DEFAULT_EDGE_VOICE)
    return DEFAULT_EDGE_VOICE


def _preview_voice(voice: str, say: str) -> None:
    """Speak one sample line through `voice`, so a choice can be heard not guessed."""
    from core.voice.play import AudioUnavailable, Player
    from core.voice.synth import (
        SAMPLES,
        SynthUnavailable,
        edge_voices,
        local_voices,
        preview_synth,
    )

    known = {v.id.lower(): v for v in local_voices()}
    catalogue_read = True
    if voice.lower() not in known:
        try:
            # Checked against the catalogue so a typo says "no such voice" rather
            # than failing later inside a render with a protocol error.
            known.update({v.id.lower(): v for v in edge_voices()})
        except SynthUnavailable as exc:
            # A catalogue we could not read is not evidence against the name. The
            # endpoint is flaky, and refusing a perfectly good voice because the
            # listing was down would be the wrong way round — so try it, and let
            # the render be the thing that fails if it is really wrong.
            catalogue_read = False
            console.print(
                f"[dim]couldn't check that name against the catalogue "
                f"({str(exc).split(':')[0]}); trying it anyway[/dim]"
            )
    option = known.get(voice.lower())
    if option is None and catalogue_read:
        console.print(
            f"[red]no voice called '{voice}'[/red] — `mikey voices` lists them "
            "(ids look like 'en-GB-RyanNeural' or 'Microsoft Zira Desktop')"
        )
        raise typer.Exit(1)

    synth, kind = preview_synth(option.id if option else voice)
    language = option.language if option else "en"
    text = say or (option.sample() if option else SAMPLES["en"])

    if kind == "edge":
        console.print(
            "[dim]sending this sample to Microsoft to render it — a neural voice "
            "works by sending the text. Nothing of yours is in it.[/dim]"
        )
    shown = _printable(text)
    console.print(
        f"[dim]{kind} voice[/dim] [bold]{option.id if option else voice}[/bold]: "
        + (f'"{shown}"' if shown else f"(a {language} sample)")
    )

    try:
        # Rendered as English on purpose: EdgeSynth pins whatever name it is given
        # to "en", so this speaks with exactly the requested voice regardless of
        # the language it is built for.
        audio = synth.render(text, "en" if kind == "edge" else language)
    except SynthUnavailable as exc:
        fault = _short_fault(exc)
        console.print(f"[red]that voice could not speak:[/red] {fault}")
        if kind == "edge":
            console.print(f"[dim]{_edge_fault_hint(fault)}[/dim]")
        raise typer.Exit(1) from exc

    try:
        Player().play(audio)
    except AudioUnavailable as exc:
        console.print(f"[yellow]rendered {len(audio)} bytes but could not play it:[/yellow] {exc}")
        raise typer.Exit(1) from exc

    console.print(
        f"[green]to keep it:[/green] $env:MIKEY_VOICE = \"{kind}\"; "
        f'$env:MIKEY_VOICE_NAME = "{option.id if option else voice}"'
    )


def _doctor_voice() -> None:
    """Whether the voice you configured can actually speak.

    It renders one short line rather than reporting the setting, because the
    setting was never the thing in doubt: a neural voice that 403s falls through
    to the local one and succeeds, so M.I.K.E.Y keeps talking in a different
    voice than you chose and nothing says so. Found exactly that way — a
    persistent 403 from Microsoft's endpoint with MIKEY_VOICE=edge set.
    """
    if CONFIG.voice_synth == "off":
        console.print(
            Panel(
                "MIKEY_VOICE is [bold]off[/bold] — replies are text only.\n"
                "[dim]`local` for the offline Windows voice, `edge` for a neural one.[/dim]",
                title="voice",
                border_style="blue",
            )
        )
        return

    try:
        from core.voice.synth import SynthUnavailable, make_synth
    except ImportError:
        console.print(
            Panel(
                "[yellow]the voice extra is not installed[/yellow] — "
                "`uv sync --extra voice`",
                title="voice",
                border_style="yellow",
            )
        )
        return

    name = CONFIG.voice_name or "[dim](default)[/dim]"
    tiered = make_synth(CONFIG.voice_synth, CONFIG.voice_name)
    if tiered is None:
        return

    lines = [
        f"MIKEY_VOICE: [bold]{CONFIG.voice_synth}[/bold]   "
        f"MIKEY_VOICE_NAME: [bold]{name}[/bold]",
    ]
    border = "green"
    works = True
    try:
        audio = tiered._preferred.render("Voice check.", "en")
        lines.append(f"[green]speaks[/green] [dim]({len(audio)} bytes rendered)[/dim]")
    except SynthUnavailable as exc:
        border, works = "yellow", False
        fault = _short_fault(exc)
        lines.append(f"[red]cannot speak:[/red] {fault}")
        if CONFIG.voice_synth == "edge":
            lines.append(
                "[yellow]Spoken replies will come out in the local Windows voice "
                "instead[/yellow] — M.I.K.E.Y keeps talking, it just stops sounding "
                "like what you chose."
            )
            lines.append(f"[dim]{_edge_fault_hint(fault)}[/dim]")
    except Exception as exc:  # noqa: BLE001 — a check that fails is not a verdict
        border, works = "yellow", False
        lines.append(f"[yellow]could not check:[/yellow] {_short_fault(exc)}")

    # Asked of whatever can actually speak, not of the voice table. Reporting
    # "Hindi: yes" off a configured-but-unreachable neural voice would be the
    # same silent-downgrade lie this panel exists to expose.
    hindi = tiered.speaks("hi", private=not works)
    if hindi:
        lines.append("[green]Hindi: yes[/green]")
    elif works:
        lines.append("[dim]Hindi: no[/dim] — needs a neural voice (MIKEY_VOICE=edge)")
    else:
        lines.append(
            "[yellow]Hindi: not while the neural voice is down[/yellow] — "
            "this machine's local voices are English only"
        )
    lines.append("[dim]see your options: mikey voices[/dim]")
    console.print(Panel("\n".join(lines), title="voice", border_style=border))
