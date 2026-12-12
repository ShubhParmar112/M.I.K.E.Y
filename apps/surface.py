"""The gateway client every surface shares.

There are three ways to talk to M.I.K.E.Y now — text chat, voice, and the HUD —
and the failure mode to design against is a surface that quietly grows its own
turn loop and, six months later, is missing the approval card or the "this came
from the local model" warning that the other two have. So the wire protocol lives
here exactly once, and a surface's only job is to render what it yields.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx

from core.config import CONFIG
from core.gateway.auth import CLIENT_HEADER, read_token

BASE = f"http://127.0.0.1:{CONFIG.port}"


def headers(client_name: str = "cli") -> dict[str, str]:
    """Credentials for a local surface (E0).

    The token is read per call rather than cached at import, so a surface that
    was running when the token was first minted — or rotated — picks it up
    without a restart. `client_name` reaches the audit chain on any approval this
    surface resolves, which is the whole point of sending it.
    """
    token = read_token(CONFIG)
    out = {CLIENT_HEADER: client_name}
    if token:
        out["Authorization"] = f"Bearer {token}"
    return out


def client(*, timeout: float | None = None, client_name: str = "cli") -> httpx.Client:
    """An authenticated client. Every surface goes through this, for the same
    reason the wire protocol lives here: a surface that builds its own client is
    a surface that will one day be the only unauthenticated thing in the tree."""
    return httpx.Client(timeout=timeout, headers=headers(client_name))


def rget(url: str, **kw: Any) -> httpx.Response:
    """A one-off authenticated GET against the gateway (`httpx.get` + credentials).

    Surfaces use this instead of `httpx.get` so that adding a request cannot
    accidentally add an *unauthenticated* request. It raises like `httpx.get`
    does; `get()` below is the variant that swallows failures for dashboards.
    """
    return httpx.get(url, headers=headers(), **kw)


def rpost(url: str, **kw: Any) -> httpx.Response:
    """A one-off authenticated POST against the gateway."""
    return httpx.post(url, headers=headers(), **kw)


def stream_turn(
    client: httpx.Client,
    session: str,
    user_input: str,
    *,
    spoken_language: str = "",
) -> Iterator[dict[str, Any]]:
    """Yield each event of one turn as the gateway emits it.

    Closing this generator early (a surface cancelling a turn) disconnects the
    stream, which cancels the turn server-side. That is the intended way to stop
    a turn — there is no separate cancel endpoint to forget to call.

    `spoken_language` says what language the person SPOKE, when a voice surface
    heard it; it asks for a spoken rendering alongside the written answer, and
    changes nothing about what gets written or logged.
    """
    body = {"session_id": session, "input": user_input}
    if spoken_language:
        body["spoken_language"] = spoken_language
    yield from _events(client, "/v1/turns", body)


def stream_mission(client: httpx.Client, mission_id: str) -> Iterator[dict[str, Any]]:
    """Run or resume a mission, yielding its events like a turn's."""
    yield from _events(client, f"/v1/missions/{mission_id}/run", {})


def _events(client: httpx.Client, path: str, body: dict[str, Any]) -> Iterator[dict[str, Any]]:
    with client.stream("POST", f"{BASE}{path}", json=body) as resp:
        resp.raise_for_status()
        for line in resp.iter_lines():
            if line.startswith("data: "):
                yield json.loads(line[6:])


def send_approval(
    client: httpx.Client, approval_id: str, approved: bool, scope: str = "once"
) -> bool:
    """Send a decision. False when it came too late: another surface answered the
    card first, or it expired, so this surface must not claim its answer counted."""
    resp = client.post(
        f"{BASE}/v1/approvals/{approval_id}",
        json={"approved": approved, "scope": scope},
    )
    return resp.status_code == 200


TOO_LATE = "[yellow]too late: already decided on another device, or expired[/yellow]"
ANSWERED_ELSEWHERE = "[dim]answered on another screen[/dim]"


def settled_elsewhere(approval_id: str) -> bool:
    """Whether the card is no longer open, because another surface answered it or it
    expired. An unreachable gateway is not an answer."""
    cards = get("/v1/approvals", timeout=1.0).get("approvals")
    return cards is not None and all(c["approval_id"] != approval_id for c in cards)


def get(path: str, *, timeout: float = 5.0, **params: Any) -> dict[str, Any]:
    """A read that never raises: a dashboard panel that cannot reach the gateway
    should go blank, not take the surface down with it."""
    try:
        return dict(
            httpx.get(
                f"{BASE}{path}", params=params, timeout=timeout, headers=headers()
            ).json()
        )
    except (httpx.HTTPError, ValueError):
        return {}


# --- shared rendering -------------------------------------------------------
# These produce rich markup, which both the console and the TUI render. They live
# beside the wire protocol for the same reason it does: the approval card and the
# "this did not come from the usual model" warning are safety furniture, and a
# surface that reimplements them is a surface that will one day render a weaker
# version of them.


def served_tag(ev: dict[str, Any], primary: str) -> str:
    """Mark an event that a non-primary (local fallback) model produced."""
    served = ev.get("served_by")
    return f" [yellow](via {served})[/yellow]" if served and served != primary else ""


def preview_block(preview: dict[str, Any] | None) -> tuple[str, str]:
    """Render an action's simulated effect for an approval card, plus the border
    color the card should use. Gen 3's rule is that nothing destructive is approved
    from its arguments alone — so when a preview says data will be lost, the card
    says so loudly and shows the diff/dry-run underneath."""
    from rich.markup import escape

    if not preview:
        return "", "yellow"
    detail = str(preview.get("detail", "")).rstrip()
    # ASCII only: a cp1252 console cannot encode U+26A0 and would raise mid-render,
    # and an approval card is the last place that may fail to print.
    if preview.get("destructive"):
        head = "[bold red]DESTRUCTIVE[/bold red]"
        if not preview.get("reversible"):
            head += " [red](cannot be undone)[/red]"
        color = "red"
    else:
        head = "[green]safe — nothing is overwritten[/green]"
        color = "yellow"
    if not preview.get("simulated"):
        head += " [yellow](not simulated — effect unknown)[/yellow]"
    block = f"\n{head}\n[bold]{preview.get('summary', '')}[/bold]"
    if detail:
        # escape() so a diff line starting with "[" is not eaten as rich markup
        block += f"\n[dim]{escape(detail)}[/dim]"
    return block, color


def answer_marks(ev: dict[str, Any]) -> list[str]:
    """What a person must know before believing a reply. "Could not be checked" is
    its own state: shown as a pass it would undo the reason for checking."""
    marks = []
    if ev.get("tainted"):
        marks.append("[yellow]used text from the web, files or mail[/yellow]")
    if "verified" in ev:
        marks.append(
            {
                True: "[green]checked independently[/green]",
                False: "[red]failed an independent check[/red]",
            }.get(ev["verified"], "[yellow]could not be checked[/yellow]")
        )
    return marks


def approval_body(ev: dict[str, Any]) -> tuple[str, str]:
    """The full text of an approval card, and its border colour."""
    args = json.dumps(ev.get("args", {}), ensure_ascii=False)
    body = f"[bold]{ev['tool']}[/bold]\n{args}\n[dim]{ev.get('reason', '')}[/dim]"
    if ev.get("tainted"):
        body += "\n[yellow]asked for after reading the web, a file or mail[/yellow]"
    # A second brain's read of the action, when present (S1 critic).
    note = ev.get("critic_note")
    if note:
        color = "green" if ev.get("critic_sound") else "red"
        label = "critic" if ev.get("critic_sound") else "CRITIC!"  # ASCII: see preview_block
        body += f"\n[{color}]{label}: {note}[/{color}]"
    block, border = preview_block(ev.get("preview"))
    return body + block, border
