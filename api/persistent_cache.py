"""Firestore-backed second tier behind places._TTLCache.

The in-process caches in places.py only live as long as one Cloud Run
instance. Cloud Run scales this service to zero between visits and every
deploy replaces every instance, so for a closed pilot with bursty traffic
most results views land on a cold instance with an empty cache and re-pay
every Places call (Text Search Enterprise for each venue, plus Photo Media
for each image) from scratch. Persisting the same answers in Firestore,
which this app already uses, lets every instance, cold start, and redeploy
share them. A Firestore read costs a tiny fraction of a Places call.

Only real answers are stored (the caller never hands over a failure), each
with an expiry no longer than the in-memory TTL it backs. Expired documents
are ignored on read and removed by a Firestore TTL policy on `expires_at`
(see deploy.sh).

Every function is best-effort: with AUTH_ENABLED unset (no Firestore), or
on any Firestore error, a lookup is simply a miss and a store is skipped,
so callers behave exactly as they did before this existed.
"""

import asyncio
import datetime as dt
import hashlib
import json
import logging

log = logging.getLogger("persistent_cache")

COLLECTION = "places_cache"
# Firestore's document limit is 1 MiB; leave headroom for the other fields.
MAX_BLOB_BYTES = 900_000

MISS = object()


def enabled() -> bool:
    import auth  # local import: auth pulls in firebase_admin, keep places.py importable without it

    return auth.configured()


def _client():
    import auth

    return auth.firestore_client()


def doc_id(namespace: str, key) -> str:
    raw = json.dumps(key, sort_keys=True, default=str, ensure_ascii=False)
    return f"{namespace}-{hashlib.sha256(raw.encode()).hexdigest()[:40]}"


def _now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _encode(value) -> dict:
    """bytes-bearing photo tuples are stored as a Firestore blob; everything
    else (dicts, lists, strings) as a JSON string, which round-trips exactly
    and sidesteps Firestore's restrictions on nested arrays and key names.
    """
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], (bytes, bytearray)):
        return {"blob": bytes(value[0]), "content_type": value[1]}
    return {"json": json.dumps(value, ensure_ascii=False)}


def _decode(data: dict):
    if "blob" in data:
        return bytes(data["blob"]), data.get("content_type") or "image/jpeg"
    return json.loads(data["json"])


async def get(namespace: str, key):
    """(value, seconds_left) for a fresh stored answer, or MISS."""
    if not enabled():
        return MISS
    try:
        snap = await asyncio.to_thread(
            lambda: _client().collection(COLLECTION).document(doc_id(namespace, key)).get()
        )
    except Exception as exc:
        log.warning("cache read failed for %s: %s", namespace, exc)
        return MISS
    if not snap.exists:
        return MISS
    data = snap.to_dict() or {}
    expires_at = data.get("expires_at")
    if expires_at is None:
        return MISS
    seconds_left = (expires_at - _now()).total_seconds()
    if seconds_left <= 0:
        return MISS
    try:
        return _decode(data), seconds_left
    except (ValueError, KeyError, TypeError) as exc:
        log.warning("cache entry for %s unreadable: %s", namespace, exc)
        return MISS


async def put(namespace: str, key, value, ttl: float) -> None:
    if not enabled():
        return
    payload = _encode(value)
    if len(payload.get("blob", b"")) > MAX_BLOB_BYTES:
        return
    payload["expires_at"] = _now() + dt.timedelta(seconds=ttl)
    payload["namespace"] = namespace
    try:
        await asyncio.to_thread(
            lambda: _client().collection(COLLECTION).document(doc_id(namespace, key)).set(payload)
        )
    except Exception as exc:
        log.warning("cache write failed for %s: %s", namespace, exc)
