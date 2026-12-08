"""Notifiche del sito (Web Push) quando escono quote dei bookmaker nuove.

Il sito installato sulla schermata Home (PWA) si iscrive con la chiave pubblica VAPID e mostra un codice;
il codice va in data/push/subscriptions.json (`python -m forecast1x2 notifiche-aggiungi CODICE`).
Dopo ogni aggiornamento, `python -m forecast1x2 notifica-quote` confronta l'ora dell'ultimo scarico in
outputs/bookmaker_odds.csv con quella già notificata (data/push/state.json) e, se è nuovo, manda a ogni
telefono iscritto un messaggio breve (quante partite, la prima): nessuna quota nel testo.

Cifratura del messaggio: RFC 8291 (aes128gcm); firma del server: RFC 8292 (VAPID, ES256).
La chiave privata sta solo nel segreto VAPID_PRIVATE_KEY (base64url dei 32 byte), mai nel progetto.
Iscrizioni scadute (risposta 404 o 410) tolte dal file.
"""
import base64
import hashlib
import hmac
import json
import os
import struct
import time
from pathlib import Path
from urllib.parse import urlparse

import pandas as pd
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .data import ROOT, DataError, write_atomic

KEY_ENV = "VAPID_PRIVATE_KEY"
PUSH_DIR = ROOT / "data" / "push"
SUBSCRIPTIONS = PUSH_DIR / "subscriptions.json"
STATE = PUSH_DIR / "state.json"
SITE_URL = "https://francyrussotti.github.io/forecast1x2-code/"
TTL = 6 * 3600   # una notifica di quote più vecchia di 6 ore non serve più
RECORD_SIZE = 4096


def b64u(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _raw_public(key) -> bytes:
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def new_private_key() -> str:
    """A new VAPID private key, base64url of the 32-byte secret (for the VAPID_PRIVATE_KEY secret)."""
    k = ec.generate_private_key(ec.SECP256R1())
    return b64u(k.private_numbers().private_value.to_bytes(32, "big"))


def load_private_key(value: str = None):
    value = (value if value is not None else os.environ.get(KEY_ENV, "")).strip()
    if not value:
        return None
    return ec.derive_private_key(int.from_bytes(unb64u(value), "big"), ec.SECP256R1())


def public_key(value: str = None):
    """base64url of the public key the page subscribes with (None without the secret)."""
    k = load_private_key(value)
    return b64u(_raw_public(k)) if k is not None else None


# ------------------------------------------------------------------ RFC 8291 / 8292

def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(payload: bytes, p256dh: str, auth: str, salt: bytes = None, server_key=None) -> bytes:
    """aes128gcm body for one subscription (header + single record)."""
    ua_public = unb64u(p256dh)
    server_key = server_key or ec.generate_private_key(ec.SECP256R1())
    as_public = _raw_public(server_key)
    shared = server_key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public))
    ikm = _hkdf(unb64u(auth), shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    salt = salt or os.urandom(16)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public + body


def vapid_header(endpoint: str, key, now: float = None) -> str:
    u = urlparse(endpoint)
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": SITE_URL}
    head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode())
    body = b64u(json.dumps(claims, separators=(",", ":")).encode())
    r, s = decode_dss_signature(key.sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256())))
    sig = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={head}.{body}.{sig}, k={b64u(_raw_public(key))}"


def send(sub: dict, message: dict, key, post=requests.post) -> int:
    body = encrypt(json.dumps(message, ensure_ascii=False).encode(), sub["keys"]["p256dh"], sub["keys"]["auth"])
    r = post(sub["endpoint"], data=body, timeout=20, headers={
        "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream", "TTL": str(TTL),
        "Urgency": "normal", "Authorization": vapid_header(sub["endpoint"], key)})
    return r.status_code


# ------------------------------------------------------------------ iscrizioni

def _load(path: Path, default):
    return json.loads(path.read_text()) if path.exists() else default


def parse_code(code: str) -> dict:
    """The code shown by the page: base64url of the subscription JSON."""
    try:
        sub = json.loads(unb64u(code.strip()).decode())
        assert sub["endpoint"].startswith("https://") and sub["keys"]["p256dh"] and sub["keys"]["auth"]
    except Exception as e:   # noqa: BLE001
        raise DataError(f"codice di iscrizione non valido ({type(e).__name__})")
    return {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["keys"]["p256dh"], "auth": sub["keys"]["auth"]}}


def add_subscription(code: str, path: Path = SUBSCRIPTIONS) -> str:
    sub = parse_code(code)
    subs = [s for s in _load(path, []) if s["endpoint"] != sub["endpoint"]] + [sub]
    path.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(path, json.dumps(subs, indent=1))
    return f"iscrizione salvata ({urlparse(sub['endpoint']).netloc}); telefoni iscritti: {len(subs)}"


# ------------------------------------------------------------------ quote nuove

def odds_message(bk: pd.DataFrame, now: pd.Timestamp) -> dict:
    """Short text: how many upcoming matches have odds, and the first one (Italian time)."""
    up = bk[pd.to_datetime(bk.kickoff_utc, utc=True) > now].drop_duplicates(["league", "home", "away"])
    up = up.assign(k=pd.to_datetime(up.kickoff_utc, utc=True)).sort_values("k")
    if up.empty:
        return {}
    first = up.iloc[0]
    when = first.k.tz_convert("Europe/Rome")
    days = ["lun", "mar", "mer", "gio", "ven", "sab", "dom"]
    return {"title": "Quote aggiornate",
            "body": f"{len(up)} partite con quote nuove. Prima: {first.home} – {first.away}, "
                    f"{days[when.weekday()]} {when:%H:%M}.",
            "url": SITE_URL + "#matches", "tag": "quote"}


def notify_new_odds(now: pd.Timestamp = None, post=requests.post, odds_path: Path = None,
                    subs_path: Path = SUBSCRIPTIONS, state_path: Path = STATE) -> str:
    from .oddspapi import OUT
    now = now if now is not None else pd.Timestamp.now(tz="UTC")
    odds_path = odds_path or OUT
    key = load_private_key()
    subs = _load(subs_path, [])
    if key is None or not subs:
        return "notifiche: " + ("manca la chiave " + KEY_ENV if key is None else "nessun telefono iscritto")
    if not odds_path.exists():
        return "notifiche: nessun file di quote"
    bk = pd.read_csv(odds_path)
    if bk.empty or "fetched_at" not in bk:
        return "notifiche: nessuna quota"
    fetched = str(bk.fetched_at.max())
    state = _load(state_path, {})
    if state.get("last_fetch") == fetched:
        return "notifiche: nessuno scarico nuovo"
    msg = odds_message(bk, now)
    state["last_fetch"] = fetched
    state_path.parent.mkdir(parents=True, exist_ok=True)
    if not msg:
        write_atomic(state_path, json.dumps(state, indent=1))
        return "notifiche: scarico nuovo ma nessuna partita futura"
    keep, sent, errors = [], 0, []
    for sub in subs:
        try:
            code = send(sub, msg, key, post)
        except requests.RequestException as e:
            keep.append(sub); errors.append(type(e).__name__); continue
        if code in (404, 410):   # iscrizione scaduta o revocata dal telefono
            errors.append(f"iscrizione scaduta ({code}), tolta")
            continue
        keep.append(sub)
        if 200 <= code < 300:
            sent += 1
        else:
            errors.append(f"HTTP {code}")
    if len(keep) != len(subs):
        write_atomic(subs_path, json.dumps(keep, indent=1))
    state["last_sent"] = now.isoformat(timespec="seconds")
    write_atomic(state_path, json.dumps(state, indent=1))
    return f"notifiche: inviate {sent}/{len(subs)}" + (f" ({'; '.join(errors)})" if errors else "")
