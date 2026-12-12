"""Web Push: tell a paired phone that a card is waiting, and nothing more.

The message travels through the browser maker's push service (Google, Apple,
Mozilla), so it says only that an approval is waiting; which action, and why,
stays on this machine. It is encrypted to the phone anyway (RFC 8291), and
signed with a key generated here (VAPID, RFC 8292): no account, no API key.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import struct
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

RECORD_SIZE = 4096
TTL_S = 300  # a card nobody sees within five minutes is better found on the page
WAITING = json.dumps({"kind": "approval"}).encode()


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _point(key: ec.EllipticCurvePublicKey) -> bytes:
    return key.public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(hashes.SHA256(), length, salt, info).derive(ikm)


def encrypt(
    plaintext: bytes,
    ua_public: bytes,
    auth_secret: bytes,
    *,
    sender: ec.EllipticCurvePrivateKey | None = None,
    salt: bytes | None = None,
) -> bytes:
    """An RFC 8291 `aes128gcm` body in one record. `sender` and `salt` are for the
    RFC's test vector only; real messages use fresh ones."""
    sender = sender or ec.generate_private_key(ec.SECP256R1())
    salt = salt or os.urandom(16)
    # from_encoded_point refuses a point off the curve, which RFC 8291 §7 requires.
    receiver = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    as_public = _point(sender.public_key())
    ecdh = sender.exchange(ec.ECDH(), receiver)
    ikm = _hkdf(auth_secret, ecdh, b"WebPush: info\0" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\0", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\0", 12)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public
    return header + AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)


def vapid(key: ec.EllipticCurvePrivateKey, endpoint: str, subject: str) -> str:
    """The Authorization header that proves these pushes come from this gateway."""
    parts = urlsplit(endpoint)
    claims = {
        "aud": f"{parts.scheme}://{parts.netloc}",
        "exp": int(time.time()) + 12 * 3600,
        "sub": subject,
    }
    signing_input = ".".join(
        b64u(json.dumps(part, separators=(",", ":")).encode())
        for part in ({"typ": "JWT", "alg": "ES256"}, claims)
    )
    r, s = decode_dss_signature(key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256())))
    signature = r.to_bytes(32, "big") + s.to_bytes(32, "big")
    return f"vapid t={signing_input}.{b64u(signature)}, k={b64u(_point(key.public_key()))}"


class Push:
    """The gateway's signing key and the phones that asked to be told."""

    def __init__(
        self, home: Path, subject: str, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self._key_path = home / "push_vapid.pem"
        self._subs_path = home / "push_subscriptions.json"
        self._subject = subject
        self._transport = transport  # injectable for tests
        self._key: ec.EllipticCurvePrivateKey | None = None
        self._tasks: set[asyncio.Task[int]] = set()

    def _signing_key(self) -> ec.EllipticCurvePrivateKey:
        if self._key is None:
            try:
                loaded = serialization.load_pem_private_key(self._key_path.read_bytes(), None)
                assert isinstance(loaded, ec.EllipticCurvePrivateKey)
                self._key = loaded
            except FileNotFoundError:
                self._key = ec.generate_private_key(ec.SECP256R1())
                self._key_path.parent.mkdir(parents=True, exist_ok=True)
                # Mode set at creation, like the gateway token: a key that was briefly
                # world-readable has been world-readable.
                fd = os.open(self._key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as fh:
                    fh.write(
                        self._key.private_bytes(
                            serialization.Encoding.PEM,
                            serialization.PrivateFormat.PKCS8,
                            serialization.NoEncryption(),
                        )
                    )
        return self._key

    def public_key(self) -> str:
        return b64u(_point(self._signing_key().public_key()))

    def subscriptions(self) -> dict[str, dict[str, str]]:
        try:
            return dict(json.loads(self._subs_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {}

    def _save(self, subs: dict[str, dict[str, str]]) -> None:
        tmp = self._subs_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(subs, indent=1), encoding="utf-8")
        tmp.replace(self._subs_path)

    def subscribe(self, endpoint: str, p256dh: str, auth: str, client: str) -> None:
        """Remember a phone. Raises ValueError for anything that is not a usable
        subscription, so the gateway can answer 422 instead of storing junk."""
        if urlsplit(endpoint).scheme != "https":
            raise ValueError("a push endpoint must be https")
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(p256dh))
        if len(unb64u(auth)) != 16:
            raise ValueError("the auth secret must be 16 bytes")
        subs = self.subscriptions()
        subs[endpoint] = {"p256dh": p256dh, "auth": auth, "client": client}
        self._save(subs)

    def announce(self, allowed: Callable[[str], bool]) -> None:
        """Send "an approval is waiting" in the background; a card never waits on it."""
        if not self.subscriptions():
            return
        task = asyncio.get_running_loop().create_task(self.notify(allowed))
        self._tasks.add(task)  # held, or the loop may drop it half-sent
        task.add_done_callback(self._tasks.discard)

    async def notify(self, allowed: Callable[[str], bool]) -> int:
        """Push to every phone whose device is still paired. Returns how many took it."""
        subs = self.subscriptions()
        gone: list[str] = []
        sent = 0
        async with httpx.AsyncClient(timeout=10.0, transport=self._transport) as client:
            for endpoint, sub in subs.items():
                if not allowed(sub.get("client", "")):
                    continue  # its device was revoked
                try:
                    body = encrypt(WAITING, unb64u(sub["p256dh"]), unb64u(sub["auth"]))
                    resp = await client.post(
                        endpoint,
                        content=body,
                        headers={
                            "Authorization": vapid(self._signing_key(), endpoint, self._subject),
                            "Content-Encoding": "aes128gcm",
                            "Content-Type": "application/octet-stream",
                            "TTL": str(TTL_S),
                            "Urgency": "high",
                        },
                    )
                except (httpx.HTTPError, ValueError, KeyError):
                    continue  # one unreachable phone must not stop the others
                if resp.status_code in (404, 410):
                    gone.append(endpoint)  # the browser unsubscribed or was reset
                elif resp.is_success:
                    sent += 1
        if gone:
            self._save({e: s for e, s in self.subscriptions().items() if e not in gone})
        return sent
