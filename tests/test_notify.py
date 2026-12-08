import base64
import json
import struct

import pandas as pd
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from forecast1x2 import notify as nt

NOW = pd.Timestamp("2026-11-21 10:00", tz="UTC")


def phone():
    """A fake phone subscription: its private key and the subscription JSON the browser would give."""
    k = ec.generate_private_key(ec.SECP256R1())
    pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    auth = b"0123456789abcdef"
    return k, auth, {"endpoint": "https://web.push.apple.com/abc", "keys": {"p256dh": nt.b64u(pub), "auth": nt.b64u(auth)}}


def decrypt(body: bytes, k, auth: bytes) -> bytes:
    """What the phone does (RFC 8291), written independently of encrypt()."""
    salt, rs, idlen = body[:16], *struct.unpack("!IB", body[16:21])
    as_pub, ct = body[21:21 + idlen], body[21 + idlen:]
    ua_pub = k.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    shared = k.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_pub))
    ikm = nt._hkdf(auth, shared, b"WebPush: info\x00" + ua_pub + as_pub, 32)
    cek = nt._hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = nt._hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, ct, None)
    assert rs == 4096 and plain.endswith(b"\x02")
    return plain[:-1]


def test_encrypt_roundtrip():
    k, auth, sub = phone()
    body = nt.encrypt(b'{"title":"x"}', sub["keys"]["p256dh"], sub["keys"]["auth"])
    assert decrypt(body, k, auth) == b'{"title":"x"}'


def test_vapid_header_signed_with_the_key():
    secret = nt.new_private_key()
    key = nt.load_private_key(secret)
    h = nt.vapid_header("https://web.push.apple.com/abc", key, now=1_000_000)
    t, k = h[len("vapid t="):].split(", k=")
    head, claims, sig = t.split(".")
    assert json.loads(nt.unb64u(claims)) == {"aud": "https://web.push.apple.com", "exp": 1_043_200, "sub": nt.SITE_URL}
    assert k == nt.public_key(secret)
    raw = nt.unb64u(sig)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    key.public_key().verify(der, f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))   # raises if wrong


def test_add_subscription_from_page_code(tmp_path):
    _, _, sub = phone()
    code = base64.urlsafe_b64encode(json.dumps({**sub, "expirationTime": None}).encode()).decode().rstrip("=")
    path = tmp_path / "subs.json"
    assert "iscritti: 1" in nt.add_subscription(code, path)
    assert "iscritti: 1" in nt.add_subscription(code, path)          # same phone twice: one entry
    assert json.loads(path.read_text()) == [sub]


class Resp:
    def __init__(self, code): self.status_code = code


def test_notify_once_per_download_and_drop_expired(tmp_path, monkeypatch):
    k, auth, sub = phone()
    gone = {**sub, "endpoint": "https://fcm.googleapis.com/gone"}
    subs, state, odds = tmp_path / "subs.json", tmp_path / "state.json", tmp_path / "odds.csv"
    subs.write_text(json.dumps([sub, gone]))
    pd.DataFrame({"league": "I1", "kickoff_utc": ["2026-11-21T14:00:00Z", "2026-11-21T14:00:00Z", "2026-11-20T14:00:00Z"],
                  "home": ["Como", "Como", "Old"], "away": ["Cagliari", "Cagliari", "Past"], "odds": 1.5,
                  "fetched_at": "2026-11-21T09:54:21+00:00"}).to_csv(odds, index=False)
    monkeypatch.setenv(nt.KEY_ENV, nt.new_private_key())
    sent = []

    def post(url, data, timeout, headers):
        sent.append((url, data, headers))
        return Resp(410 if "gone" in url else 201)

    out = nt.notify_new_odds(NOW, post, odds, subs, state)
    assert out.startswith("notifiche: inviate 1/2") and "tolta" in out
    msg = json.loads(decrypt(sent[0][1], k, auth))
    assert msg["title"] == "Quote aggiornate" and msg["body"] == "1 partite con quote nuove. Prima: Como – Cagliari, sab 15:00."
    assert sent[0][2]["Content-Encoding"] == "aes128gcm" and sent[0][2]["Authorization"].startswith("vapid t=")
    assert json.loads(subs.read_text()) == [sub]                         # expired subscription removed
    assert nt.notify_new_odds(NOW, post, odds, subs, state) == "notifiche: nessuno scarico nuovo"
    assert len(sent) == 2


def test_no_key_no_send(tmp_path, monkeypatch):
    monkeypatch.delenv(nt.KEY_ENV, raising=False)
    assert "manca la chiave" in nt.notify_new_odds(NOW, None, tmp_path / "x.csv", tmp_path / "s.json", tmp_path / "t.json")


def test_rfc8291_test_vector():
    """RFC 8291, appendix A: same keys and salt must give exactly the published message."""
    as_key = nt.load_private_key("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")
    body = nt.encrypt(b"When I grow up, I want to be a watermelon",
                      "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                      "BTBZMqHH6r4Tts7J_aSIgg", salt=nt.unb64u("DGv6ra1nlYgDCS1FRnbzlw"), server_key=as_key)
    expected = ("DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK"
                "6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")
    assert nt.b64u(body) == expected
