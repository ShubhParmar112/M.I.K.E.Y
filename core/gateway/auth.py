"""Who may talk to the gateway.

Until now the gateway's entire security model was the interface it bound to:
`127.0.0.1`, hardcoded in two places, so nothing but local processes could reach
it and no endpoint needed a credential. That was fine, and it stops being fine
the moment a phone is involved — a phone cannot reach `127.0.0.1`.

The exposure is not theoretical. `POST /v1/approvals/{id}` takes
`{"approved": true, "scope": "session"}` and took no credential at all. Bound to
the network, anything on the same WiFi — a guest, a compromised smart device, a
browser tab running hostile JS against `http://192.168.x.x:43110` — could approve
a pending `git push`, a `run_command`, or a `memory_forget`. The audit chain would
have recorded that the action was approved and been entirely unable to say by
whom (docs/06 §2.3).

So: one bearer token, a client label that reaches the audit chain, and every
failure written to the event log — because something probing the gateway on your
network is exactly the kind of thing the log should already know about.

Everything here is pure and takes its inputs as arguments; the FastAPI wiring
lives in `app.py`, which is where the request objects are.
"""

from __future__ import annotations

import ipaddress
import os
import secrets
import socket
import stat
from pathlib import Path
from urllib.parse import urlsplit

from core.config import Config

TOKEN_BYTES = 32
CLIENT_HEADER = "x-mikey-client"
MAX_LABEL_CHARS = 32
#: Paths served without a token. `/v1/health` stays open so the CLI can answer
#: "is a gateway already running?" and "is it running my code?" without one — but
#: it answers an unauthenticated caller with almost nothing (see `redact_health`).
#: "/" is the web client's page. It carries no data: every call it makes needs a token.
#: The icons are asked for by every browser on its own (and answered 404): recorded as
#: failures, opening the page would raise the "someone is probing the gateway" warning.
PUBLIC_PATHS = frozenset(
    {"/v1/health", "/", "/favicon.ico", "/apple-touch-icon.png", "/apple-touch-icon-precomposed.png"}
)
PUBLIC_PREFIX = "/app/"  # the web client's scripts and styles


# --- the token ---------------------------------------------------------------


def read_token(config: Config) -> str | None:
    """The token on disk, or None if there isn't one or it cannot be read."""
    try:
        token = config.token_path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return token or None


def ensure_token(config: Config) -> tuple[str, bool]:
    """The gateway's bearer token, minting one on first use.

    Returns `(token, created)`. `created` is True only when this call wrote a new
    one, so the caller can log it: a token appearing — or being replaced after
    someone deleted the file — is a security event and belongs in the event log,
    not only on disk.
    """
    existing = read_token(config)
    if existing is not None:
        return existing, False
    config.home.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(TOKEN_BYTES)
    # Created with the mode already set rather than chmod'ed afterwards: a token
    # that was briefly world-readable has been world-readable.
    fd = os.open(config.token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    return token, True


def token_is_private(path: Path) -> bool | None:
    """Whether the token file is readable only by its owner.

    `None` on Windows, where POSIX mode bits are not the mechanism — the file
    inherits the user profile's ACL instead. That is the honest answer rather
    than a reassuring one, and `mikey doctor` prints the distinction instead of
    claiming a 0600 it did not enforce.
    """
    if os.name == "nt":
        return None
    try:
        mode = path.stat().st_mode
    except OSError:
        return None
    return not bool(mode & (stat.S_IRWXG | stat.S_IRWXO))


# --- presenting it -----------------------------------------------------------


def parse_bearer(header: str | None) -> str | None:
    """The token out of an `Authorization` header, or None."""
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    return value.strip() or None


def token_ok(presented: str | None, expected: str | None) -> bool:
    """Constant-time comparison.

    A missing token on *either* side is a failure, never a free pass: an
    unreadable or deleted token file must lock the gateway, not open it.
    """
    if not presented or not expected:
        return False
    return secrets.compare_digest(presented, expected)


def client_label(raw: str | None) -> str:
    """A short, safe name for whichever surface is calling ("cli", "hud", "phone").

    This reaches the audit chain's `actor` column, so it is clamped and stripped
    of anything a caller could use to forge structure there.
    """
    if not raw:
        return "unknown"
    keep = [c for c in raw.strip() if c.isalnum() or c in "-_."]
    return "".join(keep)[:MAX_LABEL_CHARS] or "unknown"


# --- browser origins ---------------------------------------------------------


def default_origins(port: int) -> tuple[str, ...]:
    """Loopback origins, which is every browser client there is until E2."""
    return tuple(
        f"{scheme}://{host}:{port}"
        for scheme in ("http", "https")
        for host in ("localhost", "127.0.0.1", "[::1]")
    )


def origin_allowed(origin: str | None, allowed: tuple[str, ...]) -> bool:
    """A browser always sends `Origin`; a native client never does.

    So *absent* means "not a browser", which the bearer token already governs,
    and *present* means "a page is calling" — which must be a page we know
    about, even if it somehow holds the token. `null` (a sandboxed iframe, a
    `file://` page) is a page, and not one of ours.
    """
    if origin is None:
        return True
    if origin == "null":
        return False
    return origin.rstrip("/").lower() in {a.rstrip("/").lower() for a in allowed}


def same_origin(origin: str | None, host: str | None) -> bool:
    """Whether the calling page was served by this gateway, at the address it used.

    Only for an IP address or a Tailscale name. Any other name can be pointed at
    this machine by whoever owns it (DNS rebinding), and would then match itself.
    """
    if not origin or not host:
        return False
    page = urlsplit(origin)
    if page.scheme not in ("http", "https") or page.netloc.lower() != host.lower():
        return False
    name = (page.hostname or "").rstrip(".")
    if name.endswith(".ts.net"):
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


# --- what an unauthenticated caller is told ----------------------------------


def redact_health(full: dict[str, object], build: str) -> dict[str, object]:
    """`/v1/health` for a caller with no token.

    The endpoint stays open because the CLI uses it to find an already-running
    gateway and to warn about a stale one, and both of those have to work before
    anything is authenticated. Everything else it reports — which provider is
    primary, which model is serving, what has been spent, which providers are
    sidelined, whether the audit chain verifies — is a description of the
    person's setup and is not an anonymous caller's business.
    """
    return {"ok": True, "build": build, "authenticated": False}


# --- not drowning the log ----------------------------------------------------


class FailureThrottle:
    """How often an auth failure may be written to the event log.

    The failures are recorded because a probe on your network should be visible
    in `mikey events`. But the log is the source of truth and append-only, so a
    tight loop of bad requests must not be able to fill it. One event per peer
    per window, carrying the number of attempts it stands for — so a flood reads
    as "47 attempts" rather than as 47 events, and nothing is lost.
    """

    def __init__(self, window_s: float = 10.0) -> None:
        self._window = window_s
        self._last: dict[str, float] = {}
        self._suppressed: dict[str, int] = {}

    def record(self, peer: str, at: float) -> int | None:
        """Attempts to report now, or None to stay quiet this time."""
        last = self._last.get(peer)
        if last is not None and at - last < self._window:
            self._suppressed[peer] = self._suppressed.get(peer, 0) + 1
            return None
        self._last[peer] = at
        return 1 + self._suppressed.pop(peer, 0)


# --- pairing -----------------------------------------------------------------


def reachable_host(bind: str) -> str:
    """An address another device could actually use to reach a gateway bound here.

    `0.0.0.0` means "every interface", which is not something you can type into a
    phone, so it resolves to this machine's address on the route out. The UDP
    socket sends no packets; connecting a datagram socket only asks the routing
    table which local address would be used.
    """
    if bind not in ("0.0.0.0", "::", ""):
        return bind
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("10.255.255.255", 1))
        return str(sock.getsockname()[0])
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def pair_url(base: str, token: str) -> str:
    """The URL to hand another device.

    The token rides in the **fragment**, which browsers never send to the server:
    so it stays out of access logs, out of any proxy's history, and out of the
    `Referer` of anything the page later loads. A query string would be in all
    three. The web surface (E2) reads it from the fragment once and stores it.
    """
    return f"{base.rstrip('/')}/#t={token}"
