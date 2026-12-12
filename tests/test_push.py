"""Web Push: the RFC's own test vector, VAPID signing, and who gets told."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from fastapi.testclient import TestClient

from core.config import Config
from core.gateway.app import create_app
from core.gateway.auth import read_token
from core.gateway.devices import DeviceRegistry
from core.events.store import EventStore
from core.gateway.push import Push, b64u, encrypt, unb64u, vapid
from core.orchestrator.loop import ApprovalRegistry
from core.storage.db import Database

# RFC 8291 §5 and Appendix A.
UA_PUBLIC = "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4"
AUTH = "BTBZMqHH6r4Tts7J_aSIgg"
RFC_BODY = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"
    "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"
    "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"
)


def test_encryption_matches_the_rfc_example() -> None:
    sender = ec.derive_private_key(
        int.from_bytes(unb64u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
        ec.SECP256R1(),
    )
    body = encrypt(
        b"When I grow up, I want to be a watermelon",
        unb64u(UA_PUBLIC),
        unb64u(AUTH),
        sender=sender,
        salt=unb64u("DGv6ra1nlYgDCS1FRnbzlw"),
    )
    assert b64u(body) == RFC_BODY


def test_vapid_is_signed_by_the_key_it_names() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    header = vapid(key, "https://fcm.googleapis.com/fcm/send/abc", "mailto:push@example.com")
    token, k = header.removeprefix("vapid t=").split(", k=")
    head, claims, sig = token.split(".")
    assert json.loads(unb64u(claims))["aud"] == "https://fcm.googleapis.com"
    public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64u(k))
    raw = unb64u(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    try:
        public.verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:  # pragma: no cover
        pytest.fail("the VAPID signature does not verify")


def test_the_signing_key_survives_a_restart(tmp_path: Path) -> None:
    first = Push(tmp_path, "mailto:x@example.com").public_key()
    assert Push(tmp_path, "mailto:x@example.com").public_key() == first
    assert len(unb64u(first)) == 65  # what a browser's applicationServerKey expects


@pytest.mark.parametrize(
    ("endpoint", "p256dh", "auth"),
    [
        ("http://push.example/1", UA_PUBLIC, AUTH),  # not https
        ("https://push.example/1", b64u(b"\x04" + b"\x01" * 64), AUTH),  # off the curve
        ("https://push.example/1", UA_PUBLIC, b64u(b"short")),
    ],
)
def test_junk_subscriptions_are_refused(
    tmp_path: Path, endpoint: str, p256dh: str, auth: str
) -> None:
    with pytest.raises(ValueError):
        Push(tmp_path, "mailto:x@example.com").subscribe(endpoint, p256dh, auth, "web")
    assert Push(tmp_path, "mailto:x@example.com").subscriptions() == {}


def test_only_paired_phones_are_told_and_dead_ones_are_dropped(tmp_path: Path) -> None:
    hits: list[httpx.Request] = []

    def service(request: httpx.Request) -> httpx.Response:
        hits.append(request)
        return httpx.Response(410 if "gone" in request.url.path else 201)

    push = Push(tmp_path, "mailto:x@example.com", transport=httpx.MockTransport(service))
    for name in ("phone", "revoked", "gone"):
        push.subscribe(f"https://push.example/{name}", UA_PUBLIC, AUTH, f"device:{name}")

    sent = asyncio.run(push.notify(lambda client: client != "device:revoked"))

    assert sent == 1
    assert sorted(r.url.path for r in hits) == ["/gone", "/phone"]
    phone = next(r for r in hits if r.url.path == "/phone")
    assert phone.headers["Content-Encoding"] == "aes128gcm"
    assert phone.headers["Authorization"].startswith("vapid t=")
    assert b"approval" not in phone.content  # encrypted, not plain
    assert set(push.subscriptions()) == {"https://push.example/phone", "https://push.example/revoked"}


def test_a_new_card_announces_and_a_failure_cannot_lose_it() -> None:
    async def run() -> list[str]:
        registry = ApprovalRegistry()
        calls: list[str] = []
        registry.on_create = lambda: calls.append("told")
        registry.create("a1", {"approval_id": "a1"})

        def broken() -> None:
            raise RuntimeError("push service down")

        registry.on_create = broken
        registry.create("a2", {"approval_id": "a2"})
        assert [c["approval_id"] for c in registry.pending()] == ["a1", "a2"]
        return calls

    assert asyncio.run(run()) == ["told"]


def test_a_phone_subscribes_under_its_own_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MIKEY_WORKSPACE", raising=False)
    monkeypatch.setenv("MIKEY_HOME", str(tmp_path))
    monkeypatch.setenv("MIKEY_VECTORS", "0")
    monkeypatch.setenv("MIKEY_PROACTIVE", "0")
    config = Config()
    sub = {"endpoint": "https://push.example/1", "keys": {"p256dh": UA_PUBLIC, "auth": AUTH}}
    with TestClient(create_app(config)) as client:
        _, phone = DeviceRegistry(EventStore(Database(config.db_path))).enrol("phone")
        assert client.post("/v1/push/subscriptions", json=sub).status_code == 401
        as_phone = {"Authorization": f"Bearer {phone}"}
        key = client.get("/v1/push/key", headers=as_phone).json()["key"]
        assert len(unb64u(key)) == 65
        assert client.post("/v1/push/subscriptions", json=sub, headers=as_phone).json() == {"ok": True}
        bad = {**sub, "endpoint": "http://push.example/1"}
        assert client.post("/v1/push/subscriptions", json=bad, headers=as_phone).status_code == 422
        assert read_token(config)  # the local token still exists beside the push key
    stored = Push(tmp_path, config.push_subject).subscriptions()
    assert stored["https://push.example/1"]["client"] == "device:phone"
