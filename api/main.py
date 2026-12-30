import asyncio
import copy
import json
import logging
import math
import os
import random
import secrets
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urlencode

from dotenv import load_dotenv

load_dotenv()  # picks up api/.env for local dev — see .env.example

from fastapi import Cookie, Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import RedirectResponse, Response
from firebase_admin import firestore
from pydantic import BaseModel

import auth
import curated_food
import google_oauth
import places
import spotify
from data import CITIES, CUISINES, MUSIC_GENRES, RESULTS

log = logging.getLogger("main")

app = FastAPI(title="TravelDiscovery API (dev)")

# Below this many real food items, top up with curated_food's Gemini
# suggestions (see _grounded_items) — a city with exactly one chef-matched
# pick is still too thin to feel like "matched to your taste", not just a
# city with literally zero.
MIN_FOOD_ITEMS = 8

# Same idea as MIN_FOOD_ITEMS, for bars — below this many real bar items
# (ingested, or from places.find_bars_venues' raw category search), top up
# with curated_food.suggest_bars' named, insider-feeling picks instead of
# leaving the list as whatever a generic Places "bar" category search
# returned.
MIN_BAR_ITEMS = 5

# Same idea, for music — below this many real music items (from
# places.find_music_venues' raw category search; there's no ingest content
# pipeline for this category at all), top up with curated_food.
# suggest_music_venues' named, insider-feeling picks.
MIN_MUSIC_ITEMS = 5

# Same idea, for wineries/wine bars and breweries/taprooms — neither has an
# ingest content pipeline either, so each gets the same two-layer treatment
# (raw Places category search, then a curated_food top-up below this count).
MIN_WINERY_ITEMS = 5
MIN_BREWERY_ITEMS = 5

# Serve-time backstop for an ingested item's place_verified=True, which
# ingest/pipeline.py otherwise only re-checks when the ingest job itself
# runs again (see its own GROUNDING_REFRESH_DAYS, 30 days by default). If
# that scheduled job was never deployed (see deploy.sh's DEPLOY_INGEST_JOB)
# or stops running, place_verified=True would otherwise mean "verified
# once, served forever" for this process's lifetime — a closed/defunct
# venue never actually gets dropped. Deliberately longer than
# GROUNDING_REFRESH_DAYS (this only has to fire if that mechanism didn't),
# so the ordinary case still pays zero extra Places calls at serve time.
_SERVE_TIME_REGROUND_DAYS = 60


def _merge_ingested_items(items: list, city_lookup: dict) -> None:
    """Shared by both loaders below: merges a flat list of ingested venue
    dicts into RESULTS, grouped by city slug, deduped against whatever's
    already there (curated data or an earlier video covering the same
    venue).
    """
    for i, item in enumerate(items):
        city = item.get("city") or city_lookup.get(item.get("source_video_id"))
        if not city:
            log.warning("skipping ingested item with no attributable city: %r", item.get("name"))
            continue
        slug = places._slugify(city)
        existing = RESULTS.setdefault(slug, [])
        if any(e["name"].lower() == item["name"].lower() for e in existing):
            continue
        entry = {
            "id": f"ingest-{slug}-{i}",
            "type": item["type"],
            "name": item["name"],
            "meta": item["meta"],
            "addr": item["addr"],
            "why": item["why"],
            # Already went through Places grounding once during ingest —
            # _grounded_items skips re-verifying anything with this set,
            # so it isn't re-searched (and potentially dropped by a
            # different fuzzy-match result) on every single request.
            "place_verified": True,
        }
        if item.get("rating") is not None:
            entry["rating"] = item["rating"]
        if item.get("photo_ref"):
            entry["photo_ref"] = item["photo_ref"]
        if item.get("cuisine"):
            entry["cuisine"] = item["cuisine"]
        if item.get("credential"):
            entry["credential"] = item["credential"]
        if item.get("lat") is not None and item.get("lng") is not None:
            entry["lat"] = item["lat"]
            entry["lng"] = item["lng"]
        # Carried through so _grounded_items' serve-time staleness backstop
        # (_SERVE_TIME_REGROUND_DAYS) can tell how old this grounding
        # actually is — without it, every ingested item looked equally
        # "fresh" (place_verified=True, with no way to tell since when),
        # so a city whose scheduled re-ingest job silently stopped running
        # would keep serving the same grounding (closed/moved venues
        # included) indefinitely, not just until the next ingest run.
        if item.get("grounded_at") is not None:
            entry["grounded_at"] = item["grounded_at"]
        # Where this venue was actually sourced from — ResultsFeed.jsx
        # links the meta line to it. Was already written into Firestore/
        # output.json by every ingest path (ingest/pipeline.py) but never
        # survived this allowlist-based merge into RESULTS, so the link
        # had no data to point at regardless of what the frontend did.
        if item.get("source_url"):
            entry["source_url"] = item["source_url"]
        if item.get("source_video_id"):
            entry["source_video_id"] = item["source_video_id"]
        existing.append(entry)


# True only after a genuine Firestore read error (network blip, transient
# permission issue, etc.) — never after a legitimately empty collection,
# which is a real, stable state with nothing worth retrying. Cloud Run can
# run several container instances at once, each loading this exactly once
# at cold start; without tracking this and retrying, one instance hitting
# a transient error at startup used to stay silently empty for every city,
# for its entire lifetime, while other instances worked fine — confirmed
# live: identical requests for the same city intermittently came back
# with zero picks depending on which instance handled them.
_ingested_load_failed = False


def _load_ingested_results_from_firestore() -> bool:
    """Reads every venues/{slug} doc (written by `python -m ingest.run`
    once AUTH_ENABLED/Firestore is set up) and merges its items into
    RESULTS. Returns False (so the caller falls back to the local file) on
    any failure, AND when the collection is simply empty — turning
    AUTH_ENABLED on doesn't retroactively migrate anything already sitting
    in a local output.json; without this, a real deploy hit exactly that:
    Firestore reachable but never written to yet, silently serving zero
    ingested venues for every city instead of falling back.
    """
    global _ingested_load_failed
    try:
        docs = list(auth.firestore_client().collection("venues").stream())
        if not docs:
            _ingested_load_failed = False
            return False
        flat = []
        for doc in docs:
            data = doc.to_dict() or {}
            for item in data.get("items", []):
                flat.append({**item, "city": item.get("city") or data.get("city")})
        _merge_ingested_items(flat, {})
        _ingested_load_failed = False
        return True
    except Exception as exc:
        log.warning("Firestore venue load failed, falling back to local output.json: %s", exc)
        _ingested_load_failed = True
        return False


def _load_ingested_results_from_file() -> None:
    """Merges ingest/output.json (written by `python -m ingest.run` before
    Firestore storage existed, or still today when AUTH_ENABLED isn't set)
    into RESULTS. A missing file is a no-op — the curated Lisbon set keeps
    working either way.
    """
    output_path = Path(__file__).resolve().parent / "ingest" / "output.json"
    if not output_path.exists():
        return
    try:
        items = json.loads(output_path.read_text())
    except (OSError, ValueError) as exc:
        log.warning("couldn't read %s: %s", output_path, exc)
        return

    # Runs from before pipeline.py tagged each item with "city" only carry
    # source_video_id — reconstruct the city from ingest/run.py's VIDEOS
    # list so an already-generated output.json still loads without a rerun.
    try:
        from ingest.run import VIDEOS
        video_city = {v["video_id"]: v["city"] for v in VIDEOS}
    except ImportError:
        video_city = {}

    _merge_ingested_items(items, video_city)


def _load_ingested_results() -> None:
    if not (auth.configured() and _load_ingested_results_from_firestore()):
        _load_ingested_results_from_file()


# The curated RESULTS as data.py defines them, before any ingested venue is
# merged in, so a reload can start from a clean copy (see
# _reload_if_ingest_changed).
_CURATED_RESULTS = copy.deepcopy(RESULTS)

# ingest/run.py stamps this doc every time it writes venues. RESULTS used to
# load once per API instance at cold start, so venues from an ingest that
# finished after the instance started never showed until the next deploy or
# cold start — confirmed live 2026-12-22: the Rio guide's restaurants were
# in Firestore but not in the app. Each instance checks the stamp at most
# once a minute (one doc read) and reloads when it moved.
INGEST_STAMP = ("ingest_meta", "last_write")
_INGEST_STAMP_CHECK_SECONDS = 60
_ingest_stamp_seen = None
_ingest_stamp_checked_at = 0.0


def _read_ingest_stamp():
    try:
        doc = auth.firestore_client().collection(INGEST_STAMP[0]).document(INGEST_STAMP[1]).get()
        return (doc.to_dict() or {}).get("at") if doc.exists else None
    except Exception as exc:
        log.warning("couldn't read the ingest stamp: %s", exc)
        return None


def _reload_if_ingest_changed() -> None:
    global _ingest_stamp_seen, _ingest_stamp_checked_at
    now = time.monotonic()
    if now - _ingest_stamp_checked_at < _INGEST_STAMP_CHECK_SECONDS:
        return
    _ingest_stamp_checked_at = now
    stamp = _read_ingest_stamp()
    if stamp is None or stamp == _ingest_stamp_seen:
        return
    _ingest_stamp_seen = stamp
    RESULTS.clear()
    RESULTS.update(copy.deepcopy(_CURATED_RESULTS))
    _load_ingested_results()
    _results_cache.clear()  # don't keep serving pre-ingest lists for up to a day
    log.info("ingest stamp changed, reloaded ingested venues")


def _ensure_ingested_results_loaded() -> None:
    """Called at the top of every request that needs RESULTS — a one-shot
    load at cold start (below) has no way to recover from a transient
    Firestore error on its own. Retries at most once per request, and only
    when the last attempt actually errored (see _ingested_load_failed) —
    a real empty collection isn't retried, there's nothing to find there.
    Also picks up a newer ingest (see _reload_if_ingest_changed).
    """
    if not auth.configured():
        return
    if _ingested_load_failed:
        _load_ingested_results_from_firestore()
    _reload_if_ingest_changed()


# Read before the load, so an ingest that writes during it still triggers a
# reload on a later request.
if auth.configured():
    _ingest_stamp_seen = _read_ingest_stamp()
_load_ingested_results()

# "*" (the default, dev-friendly) or a comma-separated allowlist, e.g.
# ALLOWED_ORIGINS=https://travel-web-xyz.a.run.app — set once the web
# service's URL is known, to stop any origin from calling this API.
_allowed = os.environ.get("ALLOWED_ORIGINS", "*").strip()
# The iOS Capacitor shell (web/capacitor.config.ts) serves the app from a
# fixed native-webview origin, not WEB_URL — always allowed in addition to
# whatever ALLOWED_ORIGINS locks the browser app down to, otherwise
# deploy.sh's own CORS-hardening step (ALLOWED_ORIGINS=$WEB_URL) locks the
# bundled native app out of its own API on every deploy.
_NATIVE_APP_ORIGINS = ["capacitor://localhost", "https://localhost", "http://localhost"]
_origins = ["*"] if _allowed == "*" else [
    o.strip() for o in _allowed.split(",") if o.strip()
] + _NATIVE_APP_ORIGINS

class _GZipExceptPhotos(GZipMiddleware):
    """gzip for JSON responses (a results payload is tens of KB of
    repetitive keys/text and compresses ~5-8x, which matters on a phone
    connection), skipping /api/photo — JPEGs are already compressed, so
    re-compressing them only burns CPU.
    """

    async def __call__(self, scope, receive, send):
        if scope.get("type") == "http" and scope.get("path", "").startswith("/api/photo"):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


app.add_middleware(_GZipExceptPhotos, minimum_size=1000)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Where to send the browser back to once Spotify OAuth finishes. Defaults to
# localhost for local dev; set to the deployed web service's URL in prod.
WEB_URL = os.environ.get("WEB_URL", "http://localhost:5173").rstrip("/")

# Custom URL scheme the native iOS shell registers (see web/ios/App/App/
# Info.plist's CFBundleURLTypes) to receive the Spotify OAuth result —
# Apple's review guidelines require third-party OAuth to run in the system
# browser, not an embedded WKWebView, so unlike the web popup flow there's
# no same-origin tab inside the app to hand a result to via localStorage.
NATIVE_APP_SCHEME = os.environ.get("NATIVE_APP_SCHEME", "traveldiscovery").strip()

# Only send Set-Cookie's Secure flag over an actual https deployment — a
# Secure cookie is silently dropped by the browser over plain http, which
# is exactly how WEB_URL's own default (http://localhost:5173) runs.
_COOKIE_SECURE = WEB_URL.startswith("https://")
_OAUTH_NONCE_COOKIE_MAX_AGE = 600  # generous for "approve on Spotify/Google's own page", tight enough to not linger


def _oauth_state_matches(state: str, cookie_nonce: str) -> bool:
    """Binds an OAuth `state` to the browser that started the flow, via a
    short-lived HttpOnly cookie set at /auth/*/login and compared back
    here — closes the login-CSRF gap both *_login docstrings used to
    flag as "acceptable for now... worth revisiting once real user
    accounts exist": this PR is exactly the one that adds those real,
    persistent accounts (see auth.py), so the gap stopped being
    acceptable. Without this, an attacker could start their own OAuth
    flow, capture the resulting callback URL (which completes sign-in as
    *them*), and get a victim's browser to load it — signing the victim
    into the attacker's account (Google) or adopting the attacker's
    Spotify taste as the victim's own (Spotify). A plain state==state
    check wouldn't help: the attacker's captured URL already carries a
    valid, matching state value. Binding it to a cookie set during the
    victim's *own* login step is what breaks the attack, since the
    attacker has no way to plant their nonce into the victim's cookie jar.
    """
    nonce = state.split(":", 1)[1] if ":" in state else ""
    return bool(nonce) and bool(cookie_nonce) and secrets.compare_digest(nonce, cookie_nonce)


@app.get("/auth/spotify/login")
def spotify_login(popup: bool = Query(default=False), native: bool = Query(default=False)):
    """Kicks off the OAuth flow: a full browser redirect to Spotify's
    consent screen, not a fetch — Spotify won't authorize inside an XHR.

    `popup=1` marks this as opened in a popup window rather than navigating
    the main app tab — see App.jsx's connectSpotify. `native=1` marks this
    as opened in the native iOS shell's system browser (Browser.open, via
    connectSpotifyNative) rather than either of the web paths — see
    nativeLinks.js. Both distinctions ride along in `state` (echoed back
    verbatim by Spotify). The nonce half of `state` is also set as a
    short-lived HttpOnly cookie here and checked against in
    spotify_callback (see _oauth_state_matches) — binding the callback to
    this same browser, not just checking the state string round-trips.
    """
    if not spotify.configured():
        return RedirectResponse(f"{WEB_URL}/?spotify_error=not_configured")
    nonce = secrets.token_urlsafe(16)
    state = f"native:{nonce}" if native else f"popup:{nonce}" if popup else f"redirect:{nonce}"
    resp = RedirectResponse(spotify.authorize_url(state))
    resp.set_cookie(
        "spotify_oauth_nonce", nonce, max_age=_OAUTH_NONCE_COOKIE_MAX_AGE,
        httponly=True, secure=_COOKIE_SECURE, samesite="lax", path="/auth/spotify/callback",
    )
    return resp


@app.get("/auth/spotify/callback")
async def spotify_callback(code: str = "", error: str = "", state: str = "", spotify_oauth_nonce: str = Cookie(default="")):
    """Spotify redirects here after the user approves/denies. Exchanges the
    code, reads top artists, infers a best-effort genre match against this
    app's fixed vocabulary, and hands the result back to the web app —
    redirected to a tiny static handoff page (spotify-popup-done.html,
    served by the web app itself) if this came from a popup (see
    spotify_login), else the original full-redirect-with-query-string
    handoff, for callers that predate the popup flow or whose popup got
    blocked. There's no session to store the result in yet, so it's passed
    through directly either way.

    Popup mode used to render an inline page here that called
    window.opener.postMessage() directly from the API's own origin —
    confirmed live: on iOS Safari, window.open() often produces a plain new
    tab rather than a true child popup window, and window.opener on that
    tab wasn't reliable for messaging back (the app tab just sat frozen,
    never advancing past "Connect Spotify"). Redirecting to a page on the
    web app's own origin instead lets that page use localStorage + the
    'storage' event to hand the result to the app tab — same-origin
    browser tabs can always see each other's storage, with no dependency on
    the opener relationship surviving the popup's multi-hop navigation
    (our domain -> spotify.com -> our domain again).

    Artist names, not a genre bucket, as the *display* signal: Spotify's
    Web API returns an empty `genres` field on essentially every artist in
    practice, so there's no genre data to map onto our fixed vocabulary
    directly from Spotify. curated_food.infer_music_genres asks Gemini to
    do that mapping instead, from the artist names themselves — without
    this step, a Spotify-connected account's taste never actually reached
    find_music_venues/_personal_why (both keyed on music_genre), so every
    Spotify user got the same unpersonalized music results a no-taste-
    entered user would.
    """
    is_popup = state.startswith("popup:")
    is_native = state.startswith("native:")

    def _finish(*, artists: Optional[list] = None, genres: Optional[list] = None, error_code: str = ""):
        if error_code:
            query = {"error": error_code}
        elif is_native or is_popup:
            query = {"artists": json.dumps(artists), "genres": json.dumps(genres or [])}
        else:
            query = {"spotify_artists": json.dumps(artists), "spotify_genres": json.dumps(genres or [])}
        if is_native:
            resp = RedirectResponse(f"{NATIVE_APP_SCHEME}://spotify-callback?{urlencode(query)}")
        elif is_popup:
            resp = RedirectResponse(f"{WEB_URL}/spotify-popup-done.html?{urlencode(query)}")
        elif error_code:
            resp = RedirectResponse(f"{WEB_URL}/?spotify_error={error_code}")
        else:
            resp = RedirectResponse(f"{WEB_URL}/?{urlencode(query)}")
        resp.delete_cookie("spotify_oauth_nonce", path="/auth/spotify/callback")
        return resp

    if not _oauth_state_matches(state, spotify_oauth_nonce):
        log.warning("Spotify callback state/cookie mismatch — rejecting (possible CSRF replay)")
        return _finish(error_code="invalid_state")

    if error or not code:
        return _finish(error_code="denied")

    token = await spotify.exchange_code(code)
    if not token:
        return _finish(error_code="token_exchange_failed")

    artists = await spotify.top_artists(token)
    if not artists:
        log.warning("Spotify auth succeeded but no top artists were returned")
        return _finish(error_code="no_artists_found")

    genres = await asyncio.to_thread(curated_food.infer_music_genres, artists)
    return _finish(artists=artists, genres=genres)


@app.get("/auth/google/login")
def google_login(native: bool = Query(default=False)):
    """Kicks off server-side Google sign-in — see google_oauth.py for why
    this exists instead of firebase.js's old signInWithPopup. Always a
    full top-level redirect, never a popup: that choreography is exactly
    what this is built to avoid. `native=1` marks this as opened in the
    native iOS shell's system browser (Browser.open, via
    connectGoogleNative) rather than the web flow — see nativeLinks.js.
    This distinction isn't optional the way Spotify's popup-vs-redirect
    choice was: Google's own OAuth policy actively detects and refuses
    sign-in attempted inside an embedded WebView
    (`disallowed_useragent`), so without a native-safe path, "Sign in
    with Google" inside the Capacitor shell would just fail outright,
    not merely look worse.

    Same cookie-bound `state` nonce as spotify_login — see
    _oauth_state_matches. More load-bearing here than for Spotify: a
    successful Google callback mints a real, persistent Firebase account
    sign-in (see google_callback), so an unbound state would let an
    attacker sign a victim into the attacker's own account outright, not
    just poison a taste profile.
    """
    if not google_oauth.configured():
        return RedirectResponse(f"{WEB_URL}/?auth_error=not_configured")
    nonce = secrets.token_urlsafe(16)
    state = f"native:{nonce}" if native else f"redirect:{nonce}"
    resp = RedirectResponse(google_oauth.authorize_url(state))
    resp.set_cookie(
        "google_oauth_nonce", nonce, max_age=_OAUTH_NONCE_COOKIE_MAX_AGE,
        httponly=True, secure=_COOKIE_SECURE, samesite="lax", path="/auth/google/callback",
    )
    return resp


@app.get("/auth/google/callback")
async def google_callback(code: str = "", error: str = "", state: str = "", google_oauth_nonce: str = Cookie(default="")):
    """Google redirects here after the user approves/denies. Exchanges the
    code, confirms a verified email, mints a Firebase custom token for it
    (see auth.custom_token_for_email), and hands the browser back to the
    web app with that token — firebase.js's completeSignInFromUrl (web)
    or connectGoogleNative (native) picks it up from there and exchanges
    it for a real session via signInWithCustomToken, then strips/discards
    it immediately either way.

    The token sits in a redirect URL only briefly (this response plus one
    page load, or one deep-link dispatch on native) before being consumed
    and stripped — same handoff-via-query-string shape this file already
    uses for Spotify's artist names above, just a more sensitive payload,
    which is why it's consumed and removed immediately on the other end
    rather than left sitting around.
    """
    is_native = state.startswith("native:")

    def _finish(*, token: str = "", error_code: str = ""):
        query = {"error": error_code} if error_code else {"authToken": token}
        if is_native:
            resp = RedirectResponse(f"{NATIVE_APP_SCHEME}://google-callback?{urlencode(query)}")
        elif error_code:
            resp = RedirectResponse(f"{WEB_URL}/?auth_error={error_code}")
        else:
            resp = RedirectResponse(f"{WEB_URL}/?{urlencode({'authToken': token})}")
        resp.delete_cookie("google_oauth_nonce", path="/auth/google/callback")
        return resp

    if not _oauth_state_matches(state, google_oauth_nonce):
        log.warning("Google callback state/cookie mismatch — rejecting (possible CSRF replay)")
        return _finish(error_code="invalid_state")

    if error or not code:
        return _finish(error_code="denied")

    access_token = await google_oauth.exchange_code(code)
    if not access_token:
        return _finish(error_code="token_exchange_failed")

    email = await google_oauth.get_verified_email(access_token)
    if not email:
        return _finish(error_code="unverified_email")

    try:
        custom_token = await asyncio.to_thread(auth.custom_token_for_email, email)
    except Exception as exc:
        log.warning("minting a custom token for %r failed: %s", email, exc)
        return _finish(error_code="sign_in_failed")

    return _finish(token=custom_token)

_CITY_BY_ID = {c["id"]: c for c in CITIES}


def _split(param: Optional[str]) -> set:
    return {v for v in (param or "").split(",") if v}


def _city_display_name(city_id: str) -> str:
    city = _CITY_BY_ID.get(city_id)
    return city["name"] if city else city_id.replace("-", " ").title()


# city_id -> country, for a city searched ad hoc (not in the curated CITIES
# list) and therefore not in _CITY_BY_ID — resolved once via Places
# Autocomplete and kept for the process lifetime (a city's country never
# changes). Confirmed live: searching Chennai (not in CITIES) surfaced a UK
# venue — _city_country returned "" for it, which _in_target_country's own
# docstring says disables the country check entirely rather than guessing,
# so there was no safety net at all for any ad-hoc-searched city, not just
# this one.
_resolved_country_cache: dict = {}


async def _city_country(city_id: str) -> str:
    city = _CITY_BY_ID.get(city_id)
    if city:
        return city["country"]
    if city_id in _resolved_country_cache:
        return _resolved_country_cache[city_id]
    country = ""
    if places.configured():
        suggestions = await places.autocomplete_cities(_city_display_name(city_id))
        if suggestions:
            country = suggestions[0].get("country", "")
    _resolved_country_cache[city_id] = country
    return country


# Gemini's top-up suggestions (curated_food.suggest_*) come back as a
# different list of names on nearly every call, so each time the 15-minute
# results cache below expired (or an instance cold-started) the next
# request grounded a fresh batch of names, none of which places.py's
# grounding cache had seen — up to ~36 billed Text Search calls per city
# just for top-ups. Keeping the suggestion list itself for a week, in
# memory and in Firestore, makes those names repeat, so their grounding is
# a cache hit. It also saves the Gemini calls and keeps a city's picks
# steady between visits instead of reshuffling every quarter hour. An
# empty list (curated_food's failure value) is never cached.
_SUGGESTION_TTL = 7 * 24 * 3600
_suggestion_cache = places._TTLCache(_SUGGESTION_TTL, max_entries=2000, namespace="suggestions")


async def _cached_suggestions(kind: str, fn, *args) -> list:
    async def _fetch():
        # curated_food makes a blocking Gemini SDK call; keep it off the event loop.
        out = await asyncio.to_thread(fn, *args)
        return out or None

    key = (kind, *[tuple(a) if isinstance(a, list) else a for a in args])
    return await _suggestion_cache.get_or_fetch(key, _fetch) or []


# Thin wrappers so _llm_top_up can take one callable per type. Same keys
# _grounded_items used to pass _cached_suggestions directly, so stored
# Firestore entries stay valid.
async def _cached_suggest_venues(city_name: str, cuisines: tuple, limit: int) -> list:
    return await _cached_suggestions("food", curated_food.suggest_venues, city_name, sorted(cuisines), limit)


async def _cached_suggest_bars(city_name: str, limit: int) -> list:
    return await _cached_suggestions("bars", curated_food.suggest_bars, city_name, limit)


async def _cached_suggest_music_venues(city_name: str, genre: str, limit: int) -> list:
    return await _cached_suggestions("music", curated_food.suggest_music_venues, city_name, genre, limit)


async def _cached_suggest_wineries(city_name: str, limit: int) -> list:
    return await _cached_suggestions("wineries", curated_food.suggest_wineries, city_name, limit)


async def _cached_suggest_breweries(city_name: str, limit: int) -> list:
    return await _cached_suggestions("breweries", curated_food.suggest_breweries, city_name, limit)


async def _noop():
    return []


async def _llm_top_up(kind: str, city_id: str, city_name: str, country: str, suggest, *suggest_args) -> list:
    """Gemini suggestions of one type, ground-truthed against Places. A
    suggestion that doesn't resolve to a real place is dropped like any
    other candidate (see the design doc). Returns new items only; the
    caller dedupes them by name against what it already has.
    """
    suggestions = await suggest(*suggest_args)
    grounded = await asyncio.gather(
        *(places.find_place(s["name"], city_name, country, s.get("area", "")) for s in suggestions)
    )
    out = []
    for i, (s, ground) in enumerate(zip(suggestions, grounded)):
        if not ground:
            continue
        item = {
            "id": ground["place_id"] or f"llm-{kind}-{city_id}-{i}",
            "type": kind,
            "name": s["name"],
            "meta": "Suggested pick",
            "addr": ground["addr"],
            "why": s["why"],
            "place_verified": True,
        }
        if kind == "food":
            item["cuisine"] = s.get("cuisine", "")
        if kind == "music":
            item["genre"] = s["genre"]
        if ground.get("rating") is not None:
            item["rating"] = ground["rating"]
        if ground.get("photo_ref"):
            item["photo_ref"] = ground["photo_ref"]
        if ground.get("lat") is not None and ground.get("lng") is not None:
            item["lat"], item["lng"] = ground["lat"], ground["lng"]
        out.append(item)
    return out


async def _grounded_items(
    city_id: str, music_genre: str = "", chefs: Optional[list] = None, cuisines: Optional[list] = None
) -> list:
    """The RESULTS mock list for a city, ground-truthed against Google Places
    when a key is configured. A candidate that doesn't resolve to a real
    place (or resolves to one marked permanently closed) is dropped rather
    than shown — see docs/2026-08-20-taste-matched-discovery-design.md.

    Falls back to the raw mock data untouched when no API key is set, so the
    scaffold keeps working for anyone who hasn't configured Places yet.

    Music picks only exist at all for Lisbon (hand-written) — no city has a
    music-venue content pipeline, ingested or otherwise. So for any city
    with zero music items after the above, this supplements with real
    live-music venues straight from Places (see places.find_music_venues) —
    these are the venues themselves, not candidates needing grounding.
    `music_genre`, when it's one of the fixed vocabulary values (only
    meaningful for the manual taste-entry path — Spotify's artist-name
    signal has no genre to key off), biases which kind of venue gets found.

    A city with fewer than MIN_MUSIC_ITEMS real music picks after that raw
    Places search gets topped up the same way bars do — curated_food.
    suggest_music_venues' named, insider-feeling picks, ground-truthed
    against Places same as any other candidate. This only *adds*, never
    replaces — the raw Places results above are always kept as-is.

    `chefs`, when given (manually typed, see FavoriteChefs.jsx), supplements
    the food list with any real restaurant Places finds for that chef/foodie
    account's name in this city — see places.find_chef_venues.

    A city with fewer than MIN_FOOD_ITEMS real food picks after everything
    above (curated/ingested content plus any chef matches — could be zero,
    could be a single thin chef match) gets topped up from curated_food.
    suggest_venues — Gemini's own restaurant suggestions, ground-truthed
    against Places the same as every other candidate in this app (an
    ungrounded suggestion is dropped like any other, and a suggestion that
    duplicates an existing pick by name is skipped). `cuisines` (the
    onboarding quick-pick) biases what it suggests. This only *adds*, never
    replaces — real curated/ingested picks are always kept as-is.

    `cuisines`, when given, also actually filters the final food list down
    to items tagged with one of those cuisines (every extraction path
    tags cuisine at ingestion time — see ingest/extract.py, curated_food.py)
    — confirmed live: before this filter existed, picking "Indian" still
    showed non-Indian restaurants, since the quick-pick only ever biased
    suggestions rather than filtering anything. A favorite-chef match
    (`chef_match`) is exempt from this filter: an explicit favorite is a
    stronger signal than the cuisine quick-pick and shouldn't be hidden by
    it. Music items are never affected either way.
    """
    _ensure_ingested_results_loaded()

    items = RESULTS.get(city_id, [])
    _stale_cutoff = time.time() - _SERVE_TIME_REGROUND_DAYS * 86400
    to_verify, already_verified = [], []
    for i in items:
        due_for_reverify = i.get("grounded_at") is not None and i["grounded_at"] < _stale_cutoff
        (to_verify if not i.get("place_verified") or due_for_reverify else already_verified).append(i)

    if to_verify and places.configured():
        city_name = _city_display_name(city_id)
        country = await _city_country(city_id)
        grounded = await asyncio.gather(*(places.find_place(i["name"], city_name, country) for i in to_verify))

        out = []
        for item, ground in zip(to_verify, grounded):
            if not ground:
                continue  # didn't resolve to a real place — drop it
            merged = {**item, "addr": ground["addr"], "place_verified": True, "grounded_at": time.time()}
            if item["type"] == "food" and ground.get("rating") is not None:
                merged["rating"] = ground["rating"]
            if ground.get("photo_ref"):
                merged["photo_ref"] = ground["photo_ref"]
            # This item reached to_verify because _SERVE_TIME_REGROUND_DAYS
            # caught it stale (not a brand-new curated item being grounded
            # for the first time, which never has place_verified set) —
            # persist the refreshed grounded_at onto the same dict object
            # RESULTS holds, so the next cache-cold call sees it's fresh
            # again instead of re-grounding this venue on every single
            # cache-cold request from here on.
            if item.get("place_verified"):
                item.update(merged)
            out.append(merged)
        to_verify = out

    items = already_verified + to_verify

    # Music/bar/chef top-up are three independent Places lookups — none
    # reads another's result, only each checks the post-grounding `items`
    # above for whether it's needed at all. They used to run as three
    # sequential awaits; confirmed live as a chunk of "performance is still
    # a big issue" reports on top of the _cached_grounded_items TTL cache
    # below, since every cache-cold request (first hit per city/filter combo
    # per Cloud Run instance, or any cold start) still paid for all three
    # round trips back to back. Running them concurrently cuts that to
    # roughly the slowest single one instead of the sum of all three.
    city_name = _city_display_name(city_id)
    country = await _city_country(city_id)
    want_music = places.configured() and not any(i["type"] == "music" for i in items)
    want_bars = places.configured() and not any(i["type"] == "bar" for i in items)
    want_wineries = places.configured() and not any(i["type"] == "winery" for i in items)
    want_breweries = places.configured() and not any(i["type"] == "brewery" for i in items)
    want_chefs = places.configured() and bool(chefs)

    music_venues, bars, wineries, breweries, chef_venues = await asyncio.gather(
        places.find_music_venues(city_name, music_genre, country=country) if want_music else _noop(),
        places.find_bars_venues(city_name, country=country) if want_bars else _noop(),
        places.find_winery_venues(city_name, country=country) if want_wineries else _noop(),
        places.find_brewery_venues(city_name, country=country) if want_breweries else _noop(),
        places.find_chef_venues(city_name, chefs, country=country) if want_chefs else _noop(),
    )

    if music_venues:
        items = items + [
            {
                "id": v["place_id"] or f"places-music-{city_id}-{i}",
                "type": "music",
                "name": v["name"],
                "meta": v["genre"],
                "genre": v["genre"],
                "addr": v["addr"],
                "rating": v["rating"],
                "why": (
                    f"A real, Google-verified {v['genre'].lower()} spot in {city_name}"
                    if music_genre
                    else f"A real, Google-verified live-music spot in {city_name}"
                ),
                "place_verified": True,
                **({"photo_ref": v["photo_ref"]} if v.get("photo_ref") else {}),
            }
            for i, v in enumerate(music_venues)
        ]

    # Bars/speakeasies — same live-Places top-up as music above, since
    # there's no ingest content pipeline for this category either.
    if bars:
        items = items + [
            {
                "id": b["place_id"] or f"places-bar-{city_id}-{i}",
                "type": "bar",
                "name": b["name"],
                "meta": "Bar",
                "addr": b["addr"],
                "rating": b["rating"],
                "why": f"A real, Google-verified bar/speakeasy pick in {city_name}",
                "place_verified": True,
                **({"photo_ref": b["photo_ref"]} if b.get("photo_ref") else {}),
                **({"lat": b["lat"], "lng": b["lng"]} if b.get("lat") is not None and b.get("lng") is not None else {}),
            }
            for i, b in enumerate(bars)
        ]

    # Wineries/wine bars — same live-Places top-up as bars above.
    if wineries:
        items = items + [
            {
                "id": w["place_id"] or f"places-winery-{city_id}-{i}",
                "type": "winery",
                "name": w["name"],
                "meta": "Winery",
                "addr": w["addr"],
                "rating": w["rating"],
                "why": f"A real, Google-verified winery/wine bar pick in {city_name}",
                "place_verified": True,
                **({"photo_ref": w["photo_ref"]} if w.get("photo_ref") else {}),
                **({"lat": w["lat"], "lng": w["lng"]} if w.get("lat") is not None and w.get("lng") is not None else {}),
            }
            for i, w in enumerate(wineries)
        ]

    # Breweries/taprooms — same live-Places top-up as bars/wineries above.
    if breweries:
        items = items + [
            {
                "id": b["place_id"] or f"places-brewery-{city_id}-{i}",
                "type": "brewery",
                "name": b["name"],
                "meta": "Brewery",
                "addr": b["addr"],
                "rating": b["rating"],
                "why": f"A real, Google-verified brewery/taproom pick in {city_name}",
                "place_verified": True,
                **({"photo_ref": b["photo_ref"]} if b.get("photo_ref") else {}),
                **({"lat": b["lat"], "lng": b["lng"]} if b.get("lat") is not None and b.get("lng") is not None else {}),
            }
            for i, b in enumerate(breweries)
        ]

    if chef_venues:
        existing_names = {i["name"].lower() for i in items}

        def _chef_meta_why(v: dict) -> tuple:
            if v["match_type"] == "own_restaurant":
                return f"{v['chef']}'s restaurant", f"This is {v['chef']}'s own restaurant in {city_name}."
            # similar_style: no restaurant of the original typed entry here,
            # so say so honestly rather than implying an endorsement that
            # doesn't exist. `chef` was resolved from `original_input` (e.g.
            # a restaurant name resolves to its head chef) — name both when
            # they differ so it's clear why an unrelated-looking result
            # showed up for what was typed.
            original = v.get("original_input", v["chef"])
            if not v["chef"]:
                # Gemini didn't recognize the original entry as a specific
                # real chef/restaurant — only inferred a plausible cuisine
                # style from its name (see chef_style.resolve_chef_style),
                # so don't invent a chef identity that was never actually
                # found; a small/local place like this is the common case,
                # not the exception.
                return (
                    f"In the style of {original}",
                    f"We don't have a specific match for \"{original}\" in {city_name}, but "
                    f"this looks like a similar {v['style']} spot.",
                )
            if original.lower() == v["chef"].lower():
                return (
                    f"In the style of {v['chef']}",
                    f"{v['chef']} doesn't have a restaurant in {city_name}, but this matches their "
                    f"{v['style']} style.",
                )
            return (
                f"In the style of {original}",
                f"{original} doesn't have a location in {city_name}, but this matches "
                f"{v['chef']}'s {v['style']} style.",
            )

        items = items + [
            {
                "id": v["place_id"] or f"places-chef-{city_id}-{i}",
                "type": "food",
                "name": v["name"],
                "meta": _chef_meta_why(v)[0],
                "addr": v["addr"],
                "why": _chef_meta_why(v)[1],
                "place_verified": True,
                # Exempts this from the cuisine filter below — an explicit
                # favorite (a named chef/restaurant) is a stronger signal
                # than the cuisine quick-pick, so it shouldn't get hidden
                # just because it happens to be a different cuisine than
                # what was picked.
                "chef_match": True,
                **({"rating": v["rating"]} if v.get("rating") is not None else {}),
                **({"photo_ref": v["photo_ref"]} if v.get("photo_ref") else {}),
            }
            for i, v in enumerate(chef_venues)
            if v["name"].lower() not in existing_names
        ]

    # Counts only what would actually survive the cuisine filter below (a
    # chef_match always would; anything else needs a matching cuisine tag),
    # not the city's total food count — confirmed live: New York had ~9
    # total food items, well above MIN_FOOD_ITEMS, so this top-up never
    # fired even though only 1 of those 9 happened to be tagged Indian and
    # the user had picked only Indian. Same wanted-set logic as the filter
    # itself, so a suggestion generated here (already biased toward the
    # selected cuisines) reliably passes it afterward.
    if cuisines:
        wanted_cuisines = {c.strip().lower() for c in cuisines}
        food_count = sum(
            1 for i in items
            if i["type"] == "food"
            and (i.get("chef_match") or (i.get("cuisine") or "").strip().lower() in wanted_cuisines)
        )
    else:
        food_count = sum(1 for i in items if i["type"] == "food")

    # Food, bar and music top-ups are independent: each one only reads the
    # post-Places `items` above to decide whether it's needed, and only adds
    # items of its own type. They used to run back to back, so a thin city
    # paid for up to three blocking Gemini calls (each several seconds) plus
    # their grounding in sequence on every cache-cold request. Running them
    # concurrently cuts that to roughly the slowest single one. Name dedupe
    # still happens below, in the same food -> bar -> music order as before.
    bar_count = sum(1 for i in items if i["type"] == "bar")
    music_count = sum(1 for i in items if i["type"] == "music")
    winery_count = sum(1 for i in items if i["type"] == "winery")
    brewery_count = sum(1 for i in items if i["type"] == "brewery")
    can_top_up = places.configured() and curated_food.configured()
    # Ask for more than MIN_FOOD_ITEMS when a cuisine filter is active: the
    # filter below only keeps suggestions genuinely tagged with a wanted
    # cuisine, and grounding drops some outright — asking for only
    # MIN_FOOD_ITEMS-worth here reliably left the final count well under it
    # once both of those losses were accounted for.
    suggestion_limit = 16 if cuisines else 10
    food_new, bar_new, music_new, winery_new, brewery_new = await asyncio.gather(
        _llm_top_up(
            "food", city_id, city_name, country, _cached_suggest_venues, city_name, tuple(cuisines or []), suggestion_limit
        ) if can_top_up and food_count < MIN_FOOD_ITEMS else _noop(),
        _llm_top_up(
            "bar", city_id, city_name, country, _cached_suggest_bars, city_name, 10
        ) if can_top_up and bar_count < MIN_BAR_ITEMS else _noop(),
        _llm_top_up(
            "music", city_id, city_name, country, _cached_suggest_music_venues, city_name, music_genre, 10
        ) if can_top_up and music_count < MIN_MUSIC_ITEMS else _noop(),
        _llm_top_up(
            "winery", city_id, city_name, country, _cached_suggest_wineries, city_name, 10
        ) if can_top_up and winery_count < MIN_WINERY_ITEMS else _noop(),
        _llm_top_up(
            "brewery", city_id, city_name, country, _cached_suggest_breweries, city_name, 10
        ) if can_top_up and brewery_count < MIN_BREWERY_ITEMS else _noop(),
    )
    for new_items in (food_new, bar_new, music_new, winery_new, brewery_new):
        existing_names = {i["name"].lower() for i in items}
        items = items + [i for i in new_items if i["name"].lower() not in existing_names]

    if cuisines:
        # Only food items are subject to this — music is untouched, and a
        # chef_match (an explicit favorite) is exempt (see where it's set,
        # above) since it's a stronger signal than this quick-pick. Any
        # food item with no cuisine tag at all (a venue ingested before
        # this field existed and not yet backfilled) is treated the same
        # as "Other" — excluded once a specific cuisine is selected, same
        # as anything else that doesn't match.
        wanted_cuisines = {c.strip().lower() for c in cuisines}
        items = [
            i for i in items
            if i["type"] != "food" or i.get("chef_match") or (i.get("cuisine") or "").strip().lower() in wanted_cuisines
        ]

    return items


# _grounded_items does several sequential network round trips per call
# (Places grounding, a live-music search, a chef search, and — often, since
# MIN_FOOD_ITEMS was raised — a Gemini top-up call plus grounding for each
# of its suggestions), and none of that changes between one request for a
# city/filter combo and the next one moments later — content only changes
# when `python -m ingest.run` runs, at most a few times a day. Confirmed
# live: this was the main driver behind "performance is still a big issue"
# reports, since every single page load re-did all of it from scratch, per
# instance, with nothing to show for the repeat work. A short in-memory TTL
# turns every request after the first (per Cloud Run instance) into a
# straight dict lookup instead. Per-instance and lost on redeploy/restart is
# fine here — it's a speed optimization, not a source of truth.
_RESULTS_CACHE_TTL = 900  # seconds
_results_cache: dict = {}
_city_photo_cache: dict = {}


# Past the TTL, a cached entry is still served (up to _RESULTS_STALE_MAX
# old) while a background refresh replaces it — stale-while-revalidate. A
# venue list that's 20 minutes old is just as good to a user as a fresh one,
# but making them wait 10+ seconds for the recompute every 15 minutes isn't.
# Only a city/filter combo nobody has asked for in the last day (or a fresh
# instance) pays the full cold cost. Concurrent cold requests for the same
# combo share one computation instead of each running their own.
_RESULTS_STALE_MAX = 24 * 3600  # seconds
_results_inflight: dict = {}


def _refresh_grounded_items(key: tuple, city_id: str, music_genre: str, chefs, cuisines) -> asyncio.Future:
    task = _results_inflight.get(key)
    if task is not None:
        return task

    async def _run():
        items = await _grounded_items(city_id, music_genre, chefs, cuisines)
        _results_cache[key] = (time.monotonic(), items)
        return items

    task = asyncio.ensure_future(_run())
    _results_inflight[key] = task

    def _done(t):
        _results_inflight.pop(key, None)
        if not t.cancelled() and t.exception() is not None:
            log.warning("results refresh failed for %s: %s", key, t.exception())

    task.add_done_callback(_done)
    return task


async def _cached_grounded_items(
    city_id: str, music_genre: str = "", chefs: Optional[list] = None, cuisines: Optional[list] = None
) -> list:
    key = (city_id, music_genre, tuple(sorted(chefs or [])), tuple(sorted(cuisines or [])))
    now = time.monotonic()
    cached = _results_cache.get(key)
    if cached:
        age = now - cached[0]
        if age < _RESULTS_CACHE_TTL:
            return cached[1]
        if age < _RESULTS_STALE_MAX:
            _refresh_grounded_items(key, city_id, music_genre, chefs, cuisines)
            return cached[1]
    return await asyncio.shield(_refresh_grounded_items(key, city_id, music_genre, chefs, cuisines))


async def _cached_city_photo(city_id: str) -> Optional[str]:
    now = time.monotonic()
    cached = _city_photo_cache.get(city_id)
    if cached and now - cached[0] < _RESULTS_CACHE_TTL:
        return cached[1]
    ref = await places.find_city_photo(_city_display_name(city_id), await _city_country(city_id))
    _city_photo_cache[city_id] = (now, ref)
    return ref


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    r = 6371.0
    dlat = math.radians(lat2 - lat1)
    dlng = math.radians(lng2 - lng1)
    a = math.sin(dlat / 2) ** 2 + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(dlng / 2) ** 2
    return r * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


_DISTANCE_RANKED_TYPES = {"food", "bar", "winery", "brewery"}


async def _rank_by_trip_distance(items: list, trip_id: str, uid: str) -> list:
    """Orders food and bar picks by distance from whichever of the trip's
    two reference points — the base address (hotel) or a grounded anchor
    event — each pick is actually closer to; "a restaurant itinerary
    around where the hotel booking is" plus "pre-show picks walkable to
    the anchor," not two separate ranking passes. Bars get the same
    treatment as food (confirmed live: bars were passing through
    unranked, a second-class citizen next to food). Picks missing lat/lng
    (chef-venue matches never carry it, and an ingested food venue only
    gets it once re-grounded after this field was added — see
    pipeline.py's GROUNDING_REFRESH_DAYS) sort after every measured pick
    rather than being dropped — an unmeasured distance isn't evidence
    it's far away. Music items and an unknown/base-address-less trip are
    left untouched.
    """
    ref = _trips_collection(uid).document(trip_id)
    doc = await asyncio.to_thread(ref.get)
    if not doc.exists:
        return items
    trip = doc.to_dict()
    base_lat, base_lng = trip.get("base_lat"), trip.get("base_lng")
    if base_lat is None or base_lng is None:
        # A trip created before base-address geocoding existed (see
        # _geocoded_trip_data) never got base_lat/base_lng written at all —
        # confirmed live: an existing trip with no distances on any pick,
        # because nothing re-geocodes a trip after it's created. Best-effort
        # catch-up here instead of leaving it broken until the user edits
        # the trip: geocode now and persist it, so this only costs an extra
        # lookup once per such trip rather than on every /api/results call.
        #
        # A prior failed attempt is remembered (geocode_failed_at) and only
        # retried after a day — without this, an address Places genuinely
        # can't resolve (confirmed live: a messy "1st Floor, P.b.no 9992, ..."
        # address) would re-spend a billed Text Search call on every single
        # /api/results request for that trip, forever, for no new result.
        retry_cutoff = time.time() - 86400
        if trip.get("geocode_failed_at", 0) > retry_cutoff:
            return items
        if not places.configured():
            return items
        geo = await places.geocode_address(
            trip.get("base_address", ""), _city_display_name(trip.get("city", "")), await _city_country(trip.get("city", ""))
        )
        if not geo:
            log.warning(
                "couldn't geocode trip %s's base_address %r — distance ranking stays off for it",
                trip_id, trip.get("base_address", ""),
            )
            await asyncio.to_thread(ref.update, {"geocode_failed_at": time.time()})
            return items
        base_lat, base_lng = geo["lat"], geo["lng"]
        await asyncio.to_thread(ref.update, {"base_lat": base_lat, "base_lng": base_lng})

    # The "pre-show picks are walkable to Disney Hall" half of the
    # distance/slot-aware ranking story — an anchor event is where the trip
    # actually converges for part of the day, so a pick a short walk from
    # it is just as relevant as one near the hotel, not just a worse-ranked
    # also-ran behind every hotel-adjacent pick. Rather than building full
    # per-venue slot assignment (a separate, UI-shaped story — see
    # _trip_time_slots' own docstring), each pick is ranked by whichever
    # reference point it's actually closer to; distance_from says which,
    # so the UI can say "from hotel" or "from <anchor>" honestly instead of
    # always claiming "from hotel" when the number is really anchor-measured.
    anchor = trip.get("anchor") or {}
    anchor_lat, anchor_lng = anchor.get("lat"), anchor.get("lng")
    has_anchor = anchor_lat is not None and anchor_lng is not None

    other = [i for i in items if i["type"] not in _DISTANCE_RANKED_TYPES]
    measured, unmeasured = [], []
    for i in items:
        if i["type"] not in _DISTANCE_RANKED_TYPES:
            continue
        if i.get("lat") is None or i.get("lng") is None:
            unmeasured.append(i)
            continue
        hotel_km = _haversine_km(base_lat, base_lng, i["lat"], i["lng"])
        if has_anchor:
            anchor_km = _haversine_km(anchor_lat, anchor_lng, i["lat"], i["lng"])
            if anchor_km < hotel_km:
                measured.append((anchor_km, i, anchor.get("venue_name", "the anchor event")))
                continue
        measured.append((hotel_km, i, "hotel"))
    measured.sort(key=lambda triple: triple[0])

    ranked = [{**i, "distance_km": round(d, 2), "distance_from": src} for d, i, src in measured] + unmeasured
    return ranked + other


@app.get("/api/me")
async def get_me(authorization: str = Header(default="")):
    """Reports auth/approval status without raising — unlike the
    auth.current_user dependency used on the data endpoints below, this
    always returns 200 so the frontend can render the right screen (no
    login needed, please sign in, or waiting on approval) instead of
    treating every non-approved state as an error to recover from.
    """
    if not auth.configured():
        return {"auth_enabled": False, "signed_in": True, "approved": True}

    if not authorization.startswith("Bearer "):
        return {"auth_enabled": True, "signed_in": False}

    user = await auth.verify_token(authorization.removeprefix("Bearer ").strip())
    if not user:
        return {"auth_enabled": True, "signed_in": False}

    approved = await asyncio.to_thread(auth.is_approved, user["uid"], user["email"])
    if approved:
        # A lightweight usage signal — AuthGate.jsx calls /api/me once per
        # sign-in/session, so this is roughly "last time this person opened
        # the app." See approve_users.py for a way to check it.
        auth.touch_last_active(user["uid"])
        auth.log_event(user["uid"], user["email"], "sign_in")

    return {
        "auth_enabled": True,
        "signed_in": True,
        "uid": user["uid"],
        "email": user["email"],
        "approved": approved,
    }


@app.post("/api/tokens")
async def create_token(user: dict = Depends(auth.current_user)):
    """Mints a personal access token for the MCP server (see
    mcp_server.py) to authenticate as this already-approved user. Shown
    once in the response — there's no way to retrieve it again, only mint
    a new one. Requires AUTH_ENABLED (the current_user dependency 403s
    otherwise-anonymous callers aren't "approved").
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    return {"token": await asyncio.to_thread(auth.mint_token, user["uid"])}


@app.delete("/api/account")
async def delete_my_account(authorization: str = Header(default="")):
    """Deletes the signed-in account and all its data (see
    auth.delete_account). Verifies the Firebase ID token directly instead
    of using auth.current_user, so someone still waiting on approval can
    delete the account they created too. Deliberately refuses personal
    access tokens: an MCP client shouldn't be able to delete the account.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    user = await auth.verify_token(authorization.removeprefix("Bearer ").strip())
    if not user:
        raise HTTPException(status_code=401, detail="invalid or expired token")
    return await asyncio.to_thread(auth.delete_account, user["uid"], user["email"])


# --- Admin approval page (see web/src/screens/Admin.jsx, reachable at
# /admin — see main.jsx) — a browser front end for the same manual,
# per-person approval decision approve_users.py's CLI already makes.
# Gated by auth.require_admin (ADMIN_EMAILS), not auth.current_user:
# every endpoint below calls the same auth.py functions that CLI uses,
# so the two can't drift apart on what "approve"/"revoke" actually does.

class AdminEmailBody(BaseModel):
    email: str


@app.get("/api/admin/users")
async def admin_list_users(_admin: dict = Depends(auth.require_admin)):
    """Everything the admin page needs in one call: signed-in-but-
    unapproved, approved (with last-active), and preapproved-but-not-
    yet-signed-in — see approve_users.py's `list`/`status` commands,
    which this mirrors.
    """
    pending, approved, preapproved = await asyncio.gather(
        asyncio.to_thread(auth.list_pending_users),
        asyncio.to_thread(auth.list_approved_users),
        asyncio.to_thread(auth.list_preapproved_emails),
    )
    return {"pending": pending, "approved": approved, "preapproved": preapproved}


@app.get("/api/admin/usage")
async def admin_usage(email: str = "", _admin: dict = Depends(auth.require_admin)):
    """Per-approved-user activity (sign-ins, cities browsed, saves,
    booking clicks) — see approve_users.py's `usage` command.
    """
    return {"rows": await asyncio.to_thread(auth.usage_summary, email)}


@app.post("/api/admin/approve")
async def admin_approve(body: AdminEmailBody, _admin: dict = Depends(auth.require_admin)):
    try:
        return await asyncio.to_thread(auth.approve_email, body.email)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.post("/api/admin/preapprove")
async def admin_preapprove(body: AdminEmailBody, _admin: dict = Depends(auth.require_admin)):
    return await asyncio.to_thread(auth.preapprove_email, body.email)


@app.post("/api/admin/revoke")
async def admin_revoke(body: AdminEmailBody, _admin: dict = Depends(auth.require_admin)):
    return await asyncio.to_thread(auth.revoke_email, body.email)


class PrefsBody(BaseModel):
    prefs: dict


@app.get("/api/prefs")
def get_prefs(user: dict = Depends(auth.current_user)):
    """Cross-device sync for onboarding preferences (taste method, cuisines,
    favorite chefs, visited cities, ...) — keyed by the signed-in Firebase
    uid, so a device with no localStorage of its own (or one that's been
    cleared) still picks up where the account left off, instead of these
    being stuck in a single browser. Requires AUTH_ENABLED — same reasoning
    as /api/tokens: with no real uid to key on, there's no meaningful way
    to scope this per-account.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    doc = auth.firestore_client().collection("user_prefs").document(user["uid"]).get()
    return {"prefs": doc.to_dict() if doc.exists else None}


@app.post("/api/prefs")
def save_prefs(body: PrefsBody, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    auth.firestore_client().collection("user_prefs").document(user["uid"]).set(body.prefs)
    auth.log_taste_edit(user["uid"], body.prefs)
    return {"ok": True}


class SavedItemBody(BaseModel):
    item: dict


@app.get("/api/saved")
def get_saved(user: dict = Depends(auth.current_user)):
    """Cross-device/session persistence for saved picks — a browsable
    history across cities and trips, not the in-page-only toggle that
    used to vanish the moment the tab closed (see ResultsFeed.jsx). Same
    auth-required reasoning as /api/prefs: with no real uid to key on,
    there's no meaningful way to scope this per-account.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    doc = auth.firestore_client().collection("saved_picks").document(user["uid"]).get()
    return {"items": doc.to_dict().get("items", {}) if doc.exists else {}}


@app.put("/api/saved/{item_id}")
def save_item(item_id: str, body: SavedItemBody, user: dict = Depends(auth.current_user)):
    """Upserts one saved item, keyed by its own id within the user's single
    saved_picks doc — merge=True so this never touches any other saved
    item, only ever adding/replacing this one key.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = auth.firestore_client().collection("saved_picks").document(user["uid"])
    ref.set({"items": {item_id: body.item}}, merge=True)
    auth.log_event(user["uid"], user["email"], "save", detail=body.item.get("name", item_id))
    return {"ok": True}


@app.delete("/api/saved/{item_id}")
def unsave_item(item_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = auth.firestore_client().collection("saved_picks").document(user["uid"])
    try:
        ref.update({f"items.{item_id}": firestore.DELETE_FIELD})
    except Exception:
        pass  # nothing to delete (no doc yet) — same end state either way
    return {"ok": True}


class DiaryEntryBody(BaseModel):
    entry: dict


@app.get("/api/diary")
def get_diary(user: dict = Depends(auth.current_user)):
    """A log of places this account has actually been to — distinct from
    saved_picks (planning/wishlist) and dismissed_picks (not interested).
    Same single-doc-with-a-map shape as saved_picks, but keyed by an
    auto-generated entry_id rather than the venue's own item_id: unlike a
    save (one state per venue), a diary needs to support revisiting the
    same place more than once, each visit its own entry. `entry` itself is
    a loose dict (name/city/addr/type/visited_at/rating/notes/photo_ref,
    plus an optional `purchases` list of {name, price, quantity} for
    something like a winery tasting or wine-club order) — same
    intentionally-unvalidated shape as SavedItemBody's `item`, since this
    is account-owned data the backend only stores and returns, never
    reasons about. `place_id`, when present (a "check in nearby" entry
    has one; a manually-typed entry doesn't), is the one exception — see
    _diary_affinity, which does reason about it, to connect a visit back
    to the same venue in the Results catalog.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    doc = auth.firestore_client().collection("diary_entries").document(user["uid"]).get()
    return {"items": doc.to_dict().get("items", {}) if doc.exists else {}}


@app.post("/api/diary")
def add_diary_entry(body: DiaryEntryBody, user: dict = Depends(auth.current_user)):
    """Adds one new diary entry with a fresh entry_id — never overwrites an
    existing one (that's what PUT /api/diary/{entry_id} is for), so logging
    a second visit to the same place is just another entry, not a
    collision.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    entry_id = secrets.token_urlsafe(8)
    ref = auth.firestore_client().collection("diary_entries").document(user["uid"])
    ref.set({"items": {entry_id: body.entry}}, merge=True)
    auth.log_event(user["uid"], user["email"], "diary_add", detail=body.entry.get("name", entry_id))
    return {"ok": True, "entry_id": entry_id}


@app.put("/api/diary/{entry_id}")
def edit_diary_entry(entry_id: str, body: DiaryEntryBody, user: dict = Depends(auth.current_user)):
    """Replaces one existing entry in place (editing a rating/notes/
    purchases after the fact) — same merge=True upsert shape as
    /api/saved/{item_id}, scoped to this one key.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = auth.firestore_client().collection("diary_entries").document(user["uid"])
    ref.set({"items": {entry_id: body.entry}}, merge=True)
    return {"ok": True}


@app.delete("/api/diary/{entry_id}")
def delete_diary_entry(entry_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = auth.firestore_client().collection("diary_entries").document(user["uid"])
    try:
        ref.update({f"items.{entry_id}": firestore.DELETE_FIELD})
    except Exception:
        pass  # nothing to delete (no doc yet) — same end state either way
    return {"ok": True}


@app.get("/api/nearby")
async def get_nearby(lat: float = Query(...), lng: float = Query(...), user: dict = Depends(auth.current_user)):
    """Real, Places-sourced venues near the caller's current GPS position —
    backs the diary's "check in nearby" flow (places.find_nearby_places),
    tap-to-confirm instead of typing a name and city by hand. Behind the
    same closed-pilot auth gate as every other authenticated endpoint,
    since it's a real (if small) Places API cost per tap, not a free
    lookup.
    """
    return {"places": await places.find_nearby_places(lat, lng)}


@app.post("/api/diary/{entry_id}/photo")
async def add_diary_photo(entry_id: str, file: UploadFile = File(...), user: dict = Depends(auth.current_user)):
    """Uploads one photo (what you ordered, the place itself, ...) to this
    diary entry — appended to its `photos` list, not replacing one, since
    an entry can carry several. Stored in Cloud Storage rather than
    Firestore directly (a 1MB-per-document limit there would cap how many
    and how large), under this account's uid so one user's photos are
    never listable from another's. Public, unguessable object names
    (uid/entry_id/token) are this app's access model for these, same
    tradeoff saved_picks' own photo_ref already makes for Places photos —
    there's no per-object auth check on read, only on the write above.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    bucket = auth.diary_photos_bucket()
    if bucket is None:
        raise HTTPException(status_code=404, detail="photo storage not configured")
    ext = Path(file.filename or "").suffix.lower() if file.filename else ""
    if ext not in (".jpg", ".jpeg", ".png", ".heic", ".webp"):
        ext = ".jpg"
    blob_name = f"{user['uid']}/{entry_id}/{secrets.token_urlsafe(12)}{ext}"
    blob = bucket.blob(blob_name)
    blob.upload_from_file(file.file, content_type=file.content_type or "image/jpeg")
    # No blob.make_public() — the bucket has uniform bucket-level access
    # (see deploy.sh), which disables per-object ACLs entirely; calling it
    # raises (400: "Cannot use ACL API when uniform bucket-level access is
    # enabled"), after the upload above had already succeeded. That silent,
    # swallowed-by-the-caller failure (confirmed live: an entry saved fine,
    # a photo genuinely uploaded, but never appeared anywhere) is exactly
    # why this never reached the line below. Public read here instead comes
    # from a bucket-level IAM binding (allUsers: objectViewer, granted once
    # in deploy.sh) — blob.public_url below is just a URL string, unrelated
    # to ACLs, so it's still correct without the call that used to precede it.
    ref = auth.firestore_client().collection("diary_entries").document(user["uid"])
    ref.update({f"items.{entry_id}.photos": firestore.ArrayUnion([blob.public_url])})
    return {"ok": True, "url": blob.public_url}


def _dismissed_ids(uid: str) -> set:
    doc = auth.firestore_client().collection("dismissed_picks").document(uid).get()
    return set(doc.to_dict().get("ids", {}).keys()) if doc.exists else set()


@app.get("/api/dismissed")
def get_dismissed(user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    return {"ids": list(_dismissed_ids(user["uid"]))}


@app.put("/api/dismissed/{item_id}")
def dismiss_item(item_id: str, user: dict = Depends(auth.current_user)):
    """Marks one venue as not wanted — permanently filtered out of this
    account's results everywhere, not just hidden for the current page
    load (see get_results' filter against this same collection). Same
    merge=True upsert shape as /api/saved/{item_id}; a dismissal and a
    save aren't mutually exclusive at this layer (the frontend decides
    whether to allow both at once), since nothing here needs to know.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = auth.firestore_client().collection("dismissed_picks").document(user["uid"])
    ref.set({"ids": {item_id: True}}, merge=True)
    auth.log_event(user["uid"], user["email"], "dismiss", detail=item_id)
    return {"ok": True}


@app.delete("/api/dismissed/{item_id}")
def undismiss_item(item_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = auth.firestore_client().collection("dismissed_picks").document(user["uid"])
    try:
        ref.update({f"ids.{item_id}": firestore.DELETE_FIELD})
    except Exception:
        pass  # nothing to delete (no doc yet) — same end state either way
    return {"ok": True}


class BookingClickBody(BaseModel):
    item_name: str
    provider: str


@app.post("/api/log/booking_click")
async def log_booking_click(body: BookingClickBody, user: dict = Depends(auth.current_user)):
    """Usage-event logging only, no booking actually happens here — the
    provider link itself is a plain client-side deep-link (see
    ResultsFeed.jsx's bookingUrl), so this is the only way to know a pilot
    user actually followed one. See approve_users.py's `usage` command.
    """
    if auth.configured():
        auth.log_event(user["uid"], user["email"], "booking_click", detail=f"{body.provider}:{body.item_name}")
    return {"ok": True}


class TripBody(BaseModel):
    city: str
    start_date: str  # "YYYY-MM-DD" — plain date, no time/timezone needed for a trip
    end_date: str
    base_address: str
    party_size: int = 1


def _trips_collection(uid: str):
    return auth.firestore_client().collection("users").document(uid).collection("trips")


@app.get("/api/trips")
def list_trips(user: dict = Depends(auth.current_user)):
    """A user's saved trips — trip planning's foundational story (see the
    Product Backlog artifact's "Trips" epic). Stored under
    users/{uid}/trips, the target per-user subcollection shape (see
    CLAUDE.md's Current scope section), not bolted onto the flat
    user_prefs doc the onboarding quick-picks use — a trip needs its own
    id to hang anchor events, time slots, and scores off of later.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    docs = _trips_collection(user["uid"]).order_by("start_date").stream()
    return {"trips": [{"id": d.id, **d.to_dict()} for d in docs]}


async def _geocoded_trip_data(body: TripBody) -> dict:
    """body's fields plus base_lat/base_lng when the base address resolves
    — the distance-ranking story (_rank_by_trip_distance) needs real
    coordinates for the hotel, not just the free-text address the user
    typed. Best-effort: an address that doesn't geocode just means
    distance ranking falls back to showing everything unranked, same as
    a Places-not-configured dev setup.
    """
    data = body.model_dump()
    if places.configured():
        geo = await places.geocode_address(body.base_address, _city_display_name(body.city), await _city_country(body.city))
        if geo:
            data["base_lat"] = geo["lat"]
            data["base_lng"] = geo["lng"]
    return data


@app.post("/api/trips")
async def create_trip(body: TripBody, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    data = await _geocoded_trip_data(body)
    ref = _trips_collection(user["uid"]).document()
    await asyncio.to_thread(ref.set, data)
    return {"id": ref.id, **data}


@app.get("/api/trips/{trip_id}")
def get_trip(trip_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    doc = _trips_collection(user["uid"]).document(trip_id).get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="trip not found")
    return {"id": doc.id, **doc.to_dict()}


@app.put("/api/trips/{trip_id}")
async def update_trip(trip_id: str, body: TripBody, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = _trips_collection(user["uid"]).document(trip_id)
    if not (await asyncio.to_thread(ref.get)).exists:
        raise HTTPException(status_code=404, detail="trip not found")
    data = await _geocoded_trip_data(body)
    await asyncio.to_thread(ref.set, data)
    return {"id": trip_id, **data}


@app.delete("/api/trips/{trip_id}")
def delete_trip(trip_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = _trips_collection(user["uid"]).document(trip_id)
    if not ref.get().exists:
        raise HTTPException(status_code=404, detail="trip not found")
    ref.delete()
    return {"ok": True}


class AnchorEventBody(BaseModel):
    venue_name: str
    start_time: str  # ISO datetime (e.g. "2026-11-03T19:30") — a specific moment, not just a date


@app.put("/api/trips/{trip_id}/anchor")
async def set_anchor_event(trip_id: str, body: AnchorEventBody, user: dict = Depends(auth.current_user)):
    """The trip's anchor — a concert, show, or reservation the rest of the
    trip gets planned around (see the Product Backlog's "Anchor event"
    story; "Done when: the concert shows on the LA trip"). Grounded
    against Places when possible, same mechanism as every other venue in
    this app, so the next story (distance/slot-aware ranking) has a real
    address to compute walking distance from without needing to touch
    this again. Not subject to CLAUDE.md's drop-if-ungrounded rule,
    though — that rule is about venues *we* recommend; an anchor is the
    user's own plan, so it's saved either way, just without a resolved
    address if grounding doesn't find a match.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = _trips_collection(user["uid"]).document(trip_id)
    doc = await asyncio.to_thread(ref.get)
    if not doc.exists:
        raise HTTPException(status_code=404, detail="trip not found")
    trip = doc.to_dict()

    ground = {}
    if places.configured():
        ground = await places.find_place(
            body.venue_name, _city_display_name(trip.get("city", "")), await _city_country(trip.get("city", ""))
        )
    anchor = {
        "venue_name": body.venue_name,
        "start_time": body.start_time,
        "addr": ground.get("addr", ""),
        "place_id": ground.get("place_id", ""),
        "lat": ground.get("lat"),
        "lng": ground.get("lng"),
    }
    await asyncio.to_thread(ref.update, {"anchor": anchor})
    return {"id": trip_id, **trip, "anchor": anchor}


@app.delete("/api/trips/{trip_id}/anchor")
def clear_anchor_event(trip_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = _trips_collection(user["uid"]).document(trip_id)
    if not ref.get().exists:
        raise HTTPException(status_code=404, detail="trip not found")
    ref.update({"anchor": firestore.DELETE_FIELD})
    return {"ok": True}


# (name, from_hour, to_hour) in 24h local wall-clock time — generic enough
# to cover a restaurant-and-a-show day without pretending to know anyone's
# actual arrival/checkout times, which this app doesn't collect (TripBody
# only has start_date/end_date, not times). Spans the full 0-24 range (not
# just 8-22) so a late anchor (an 11pm show, a post-midnight reservation)
# still lands in some bucket and blocks it — a late/early anchor outside
# 8-22 used to silently vanish from the "open time slots" view, since
# is_anchor_slot below never matched any bucket for it.
_DAYPARTS = [("morning", 0, 12), ("afternoon", 12, 17), ("evening", 17, 24)]


def _trip_time_slots(trip: dict) -> list:
    """Every (date, daypart) block from start_date to end_date inclusive,
    each marked open unless the anchor event's start_time falls inside
    it — the "open time slots" story. Deliberately just the data: no
    per-venue scheduling or day/slot-aware ranking here yet (that's its
    own, UI-shaped story), just which blocks of the trip are actually
    free.
    """
    start = date.fromisoformat(trip["start_date"])
    end = date.fromisoformat(trip["end_date"])
    anchor = trip.get("anchor") or {}
    anchor_dt = None
    if anchor.get("start_time"):
        try:
            anchor_dt = datetime.fromisoformat(anchor["start_time"])
        except ValueError:
            anchor_dt = None  # malformed anchor data shouldn't break the whole trip's slots

    slots = []
    d = start
    while d <= end:
        for name, from_hour, to_hour in _DAYPARTS:
            is_anchor_slot = anchor_dt is not None and anchor_dt.date() == d and from_hour <= anchor_dt.hour < to_hour
            slot = {
                "date": d.isoformat(),
                "daypart": name,
                "start": f"{d.isoformat()}T{from_hour:02d}:00",
                "end": f"{d.isoformat()}T{to_hour:02d}:00",
                "open": not is_anchor_slot,
            }
            if is_anchor_slot:
                slot["anchor"] = anchor
            slots.append(slot)
        d += timedelta(days=1)
    return slots


@app.get("/api/trips/{trip_id}/slots")
def get_trip_slots(trip_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    doc = _trips_collection(user["uid"]).document(trip_id).get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="trip not found")
    return {"trip_id": trip_id, "slots": _trip_time_slots(doc.to_dict())}


async def _trip_booking_targets(uid: str, trip_id: str) -> dict:
    # Plain Firestore reads (blocking) — kept off the event loop so they
    # don't stall every other in-flight request on this instance.
    return await asyncio.to_thread(_trip_booking_targets_blocking, uid, trip_id)


def _trip_booking_targets_blocking(uid: str, trip_id: str) -> dict:
    """One trip's shortlist, shaped for handing off to a separate
    booking-capable agent (e.g. Muse, via an MCP tool or a ChatGPT Action)
    to actually make reservations — this app does taste-matched curation
    and trip planning, not booking/payment itself (see CLAUDE.md). Shared
    by GET /api/trips/{trip_id}/booking-targets below and
    mcp_server.py's get_trip_booking_targets tool, so the two integration
    surfaces can't drift apart on what a trip handoff actually contains.

    Known limitation: saved_picks/{uid} isn't linked to a trip_id anywhere
    in this app yet (see SavedItemBody/save_item below) — a saved pick
    only carries the city it was saved from (see ResultsFeed.jsx's
    saveItem call). So "this trip's picks" here really means "this
    account's saved picks whose city matches this trip's city," best
    effort — a separate save for a different visit to the same city would
    show up here too.
    """
    doc = _trips_collection(uid).document(trip_id).get()
    if not doc.exists:
        return {}
    trip = doc.to_dict()

    return {
        "trip_id": trip_id,
        "city": trip.get("city"),
        "start_date": trip.get("start_date"),
        "end_date": trip.get("end_date"),
        "base_address": trip.get("base_address"),
        "party_size": trip.get("party_size", 1),
        "anchor": trip.get("anchor"),
        "items": _matching_saved_picks(uid, trip.get("city")),
    }


def _matching_saved_picks(uid: str, city: str) -> list:
    """This account's saved picks whose city matches — see
    _trip_booking_targets' "Known limitation" above; same best-effort
    city-match stand-in for a real trip_id link, reused by the shared
    (public) trip page below so the two don't drift on what "this
    trip's picks" means.
    """
    saved_doc = auth.firestore_client().collection("saved_picks").document(uid).get()
    saved_items = saved_doc.to_dict().get("items", {}) if saved_doc.exists else {}
    return [i for i in saved_items.values() if i.get("city") == city]


@app.post("/api/trips/{trip_id}/share")
def share_trip(trip_id: str, user: dict = Depends(auth.current_user)):
    """Mints (or returns the already-minted) public link for the
    "shareable trip page" story — a bare token is the only access
    control, so it's generated once per trip and reused rather than
    rotated on every call, and never derived from anything guessable
    (trip_id/uid). See unshare_trip to revoke it and get_shared_trip for
    what the link actually exposes.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = _trips_collection(user["uid"]).document(trip_id)
    doc = ref.get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="trip not found")
    token = doc.to_dict().get("share_token") or secrets.token_urlsafe(16)
    ref.update({"share_token": token})
    return {"share_token": token, "url": f"{WEB_URL}/trip/shared/{token}"}


@app.delete("/api/trips/{trip_id}/share")
def unshare_trip(trip_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    ref = _trips_collection(user["uid"]).document(trip_id)
    if not ref.get().exists:
        raise HTTPException(status_code=404, detail="trip not found")
    ref.update({"share_token": firestore.DELETE_FIELD})
    return {"ok": True}


@app.get("/api/trips/shared/{token}")
def get_shared_trip(token: str):
    """Public, unauthenticated counterpart to share_trip — deliberately
    no auth.current_user dependency, since whoever gets sent the link is
    never expected to have (or need) a TravelDiscovery account. A bare
    token carries no uid, so this is a Firestore collection-group query
    across every account's users/{uid}/trips rather than a lookup scoped
    to one user's subcollection.

    Returns only the public-safe subset of a trip, per the "hide base
    address" decision on this story: never base_address/base_lat/base_lng
    (someone's actual hotel/home location) — just city, dates, anchor
    event, and matched picks.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    docs = list(
        auth.firestore_client().collection_group("trips").where("share_token", "==", token).limit(1).stream()
    )
    if not docs:
        raise HTTPException(status_code=404, detail="trip not found")
    trip = docs[0].to_dict()
    uid = docs[0].reference.parent.parent.id
    return {
        "city": trip.get("city"),
        "city_name": _city_display_name(trip.get("city", "")),
        "start_date": trip.get("start_date"),
        "end_date": trip.get("end_date"),
        "party_size": trip.get("party_size", 1),
        "anchor": trip.get("anchor"),
        "items": _matching_saved_picks(uid, trip.get("city")),
    }


@app.get("/api/trips/{trip_id}/scorecard")
def get_trip_scorecard(trip_id: str, user: dict = Depends(auth.current_user)):
    """A before-the-trip readiness snapshot — "is this trip actually
    taste-matched and planned," not an after-the-fact rating (see the
    Product Backlog's "before/after-trip scorecards" story; there's no
    visited/rated feedback mechanism in this app yet, so only the before
    half is buildable). Entirely derived from data that already exists
    — the trip, this account's saved picks (via _matching_saved_picks),
    and this account's cuisine prefs (see App.jsx's savePrefs — the
    whole onboarding `state` object, cuisines included, is what's
    sitting in user_prefs/{uid}) — nothing new for the user to enter.
    """
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    doc = _trips_collection(user["uid"]).document(trip_id).get()
    if not doc.exists:
        raise HTTPException(status_code=404, detail="trip not found")
    trip = doc.to_dict()
    picks = _matching_saved_picks(user["uid"], trip.get("city"))

    prefs_doc = auth.firestore_client().collection("user_prefs").document(user["uid"]).get()
    prefs = prefs_doc.to_dict() if prefs_doc.exists else {}
    wanted_cuisines = {c.strip().lower() for c in prefs.get("cuisines", []) if c}
    covered_cuisines = {p["cuisine"].strip().lower() for p in picks if p.get("cuisine")}

    nearest_pick_km = None
    base_lat, base_lng = trip.get("base_lat"), trip.get("base_lng")
    if base_lat is not None and base_lng is not None:
        distances = [
            _haversine_km(base_lat, base_lng, p["lat"], p["lng"])
            for p in picks if p.get("lat") is not None and p.get("lng") is not None
        ]
        if distances:
            nearest_pick_km = round(min(distances), 2)

    days_until = (date.fromisoformat(trip["start_date"]) - date.today()).days

    return {
        "trip_id": trip_id,
        "days_until": days_until,
        "picks_saved": len(picks),
        "has_anchor": bool(trip.get("anchor")),
        "has_base_address": bool(trip.get("base_address")),
        "cuisines_covered": sorted(wanted_cuisines & covered_cuisines),
        "cuisines_missing": sorted(wanted_cuisines - covered_cuisines),
        "nearest_pick_km": nearest_pick_km,
    }


@app.get("/api/trips/{trip_id}/booking-targets")
async def get_trip_booking_targets(trip_id: str, user: dict = Depends(auth.current_user)):
    if not auth.configured():
        raise HTTPException(status_code=404, detail="auth not enabled")
    result = await _trip_booking_targets(user["uid"], trip_id)
    if not result:
        raise HTTPException(status_code=404, detail="trip not found")
    return result


@app.get("/api/cuisines")
def get_cuisines():
    return {"cuisines": CUISINES}


@app.get("/api/music-genres")
def get_music_genres():
    return {"genres": MUSIC_GENRES}


@app.get("/api/photo")
async def get_photo(ref: str, w: int = 400):
    """Proxies a Places photo (see places.photo_media) so the browser never
    sees our Places API key — an <img src="/api/photo?ref=...">  hits this
    instead of a Places URL with the key attached as a query param.

    Deliberately not behind auth.current_user: an <img> tag can't attach an
    Authorization header without extra client-side plumbing (fetch + blob
    URL), and `ref` is an opaque Places resource name only ever handed out
    by the already-gated /api/results and /api/results/surprise, so there's
    nothing meaningful to discover by guessing at this endpoint.
    """
    result = await places.photo_media(ref, max_width=w)
    if not result:
        raise HTTPException(status_code=404, detail="photo not found")
    content, content_type = result
    return Response(content=content, media_type=content_type, headers={"Cache-Control": "public, max-age=604800, immutable"})


@app.get("/api/cities")
async def get_cities(q: str = "", _user: dict = Depends(auth.current_user)):
    q_stripped = q.strip()

    # Empty query -> the curated "trending for your taste" list. This is
    # editorial, not a Places lookup, so it always comes from the mock list.
    if not q_stripped:
        return {
            "cities": [
                {
                    "id": c["id"],
                    "slug": c["id"],  # curated ids are already slug-shaped
                    "name": c["name"],
                    "country": c["country"],
                    "pitch": c["pitch"],
                }
                for c in CITIES
            ],
            "source": "curated",
        }

    # A typed query: use real autocomplete if configured, else fall back to
    # substring-filtering the same curated list (old behavior).
    if places.configured():
        results = await places.autocomplete_cities(q_stripped)
        return {"cities": results, "source": "places"}

    q_lower = q_stripped.lower()
    out = [
        {
            "id": c["id"],
            "slug": c["id"],
            "name": c["name"],
            "country": c["country"],
            "pitch": c["pitch"],
        }
        for c in CITIES
        if q_lower in c["name"].lower()
    ]
    return {"cities": out, "source": "curated"}


def _personal_why(item: dict, music_genre: str, cuisine_list: list) -> Optional[str]:
    """A short line naming the actual signed-in account's taste behind a
    pick, distinct from `why` (an editorial/credential reason the same
    for every viewer — see data.py's RESULTS comment: "in the real
    pipeline this line is produced server-side from the user's actual
    cuisine picks / Spotify taste, not hardcoded per pick" — this is
    that line). None when nothing about this account's own taste
    explains the match, so the frontend just keeps showing `why`.

    A chef_match item's `why` is already personal (it names the exact
    chef/restaurant this account favorited), so it's skipped here rather
    than layering a second, redundant line on top.
    """
    if item.get("chef_match"):
        return None
    if item["type"] == "food" and item.get("cuisine"):
        if any(item["cuisine"].lower() == c.lower() for c in cuisine_list):
            return f"Matches your {item['cuisine']} pick"
    if item["type"] == "music" and music_genre and item.get("genre"):
        if music_genre.lower() in item["genre"].lower():
            return f"Matches your {music_genre} taste"
    return None


def _with_personal_why(items: list, music_genre: str, cuisine_list: list) -> list:
    # New dicts only where a line actually applies — items is backed by
    # _cached_grounded_items' shared, cross-account cache, so mutating an
    # entry in place would leak one account's personal_why into every
    # other account's response for the same city/filter combo.
    return [
        {**i, "personal_why": pw} if (pw := _personal_why(i, music_genre, cuisine_list)) else i
        for i in items
    ]


def _diary_affinity(uid: str) -> dict:
    """place_id -> {"rating": int|None, "visited_at": str} for every diary
    entry this account logged that has a place_id — i.e. one created via
    "check in nearby" (see Diary.jsx's pickNearby), not a manually-typed
    entry, which has no reliable id to match against. This is the join key
    the Results catalog's own items already use (see _grounded_items: an
    item's "id" is its place_id, falling back to a synthetic id only when
    Places grounding found nothing) — so a diary place_id that also shows
    up as a result item's id is the same real-world venue, confirmed, not
    a fuzzy name/address guess.
    """
    if not auth.configured() or not uid:
        return {}
    doc = auth.firestore_client().collection("diary_entries").document(uid).get()
    if not doc.exists:
        return {}
    out = {}
    for entry in doc.to_dict().get("items", {}).values():
        pid = entry.get("place_id")
        if not pid:
            continue
        # A revisit logs a second entry — keep the most recent one (diary
        # entries sort newest-last the way they're inserted, so this just
        # takes last-write-wins across the dict's natural iteration order).
        out[pid] = {"rating": entry.get("rating"), "visited_at": entry.get("visited_at")}
    return out


def _with_diary_visit(items: list, diary_map: dict) -> list:
    if not diary_map:
        return items
    return [
        {**i, "diary_visit": diary_map[i["id"]]} if i["id"] in diary_map else i
        for i in items
    ]


def _taste_score(item: dict, diary_map: Optional[dict] = None) -> int:
    diary = (diary_map or {}).get(item["id"])
    if diary:
        rating = diary.get("rating") or 0
        # A confirmed, rated visit outranks a self-reported preference
        # match (chef_match/personal_why below) — it's what this account
        # actually did, not what it said it likes. A visit rated 2★ or
        # under is a clear "don't push this back at me" signal, so it's
        # demoted below an untouched item instead; a 3★/unrated visit is
        # genuinely neutral and falls through to the scores below.
        if rating >= 4:
            return 3
        if rating and rating <= 2:
            return -1
    if item.get("chef_match"):
        return 2
    if item.get("personal_why"):
        return 1
    return 0


def _rank_by_taste(items: list, diary_map: Optional[dict] = None) -> list:
    """Stable sort so a pick this account's own taste actually matches —
    a favorited chef, a cuisine/genre pick (see _personal_why), or (the
    strongest signal of all) a venue this account already visited and
    rated via the diary — surfaces first. The "taste-based ranking"
    story: cuisines/chefs/genre used to only filter food in or out (see
    the cuisine filter in _grounded_items), never reorder anything by how
    well it fits. Python's sort is stable, so same-score items keep
    whatever order they arrived in (editorial/ingest order, then
    live-fallback) instead of being reshuffled arbitrarily.
    _rank_by_trip_distance, applied after this when a trip is set, fully
    re-sorts food/bar by distance — a stronger, more actionable signal
    once there's a real hotel to measure from — so this mainly governs
    music ordering and the no-trip-yet browsing case.
    """
    return sorted(items, key=lambda i: -_taste_score(i, diary_map))


async def _assembled_items(
    city: str, music_genre: str = "", chefs: Optional[list] = None,
    cuisines: Optional[list] = None, uid: str = "",
) -> list:
    """The common pipeline behind every taste-matched-picks surface for a
    city: cached grounded items -> personalized 'why' lines -> taste-based
    ranking -> this account's own dismissed-item filter. Shared by
    get_results, get_surprise, and the MCP server's find_venues/
    surprise_me, so an agent-facing call can't silently skip the cache,
    personalization, ranking, or dismissed-item filter the way it used to
    (those tools used to call _grounded_items directly, bypassing all
    four and drifting from this function's own later fixes — e.g.
    surprise_me's food-or-bar pairing below).
    """
    chefs = chefs or []
    cuisines = cuisines or []
    items = await _cached_grounded_items(city, music_genre, chefs, cuisines)
    items = _with_personal_why(items, music_genre, cuisines)
    # Same cross-account-cache reasoning as the dismissed-item filter below
    # applies to the diary: _cached_grounded_items is shared, so this
    # account's own visit history has to be looked up and applied
    # per-request too, never baked into the cached items themselves.
    diary_map = await asyncio.to_thread(_diary_affinity, uid) if (auth.configured() and uid) else {}
    items = _with_diary_visit(items, diary_map)
    items = _rank_by_taste(items, diary_map)
    # _cached_grounded_items is a shared, cross-account cache, so a
    # dismissal can't be baked into it — filter it back out per-request
    # against this account's own dismissed_picks doc instead.
    if auth.configured() and uid:
        dismissed = await asyncio.to_thread(_dismissed_ids, uid)
        if dismissed:
            items = [i for i in items if i["id"] not in dismissed]
    return items


@app.get("/api/results")
async def get_results(
    city: str, filter: str = "all", music_genre: str = "", chefs: str = "", cuisines: str = "", trip_id: str = "",
    user: dict = Depends(auth.current_user),
):
    cuisine_list = list(_split(cuisines))
    # Run together, not sequentially — the city photo is unrelated to which
    # venues get returned, just an extra Places lookup for ResultsFeed's
    # header banner (see places.find_city_photo).
    items, city_photo_ref = await asyncio.gather(
        _assembled_items(city, music_genre, list(_split(chefs)), cuisine_list, user["uid"]),
        _cached_city_photo(city),
    )
    # trip_id, when given, orders food picks by distance from the trip's
    # base address (the hotel) — see _rank_by_trip_distance. Applied before
    # the filter below so "food only" and "all" both reflect the same order.
    if trip_id and auth.configured():
        items = await _rank_by_trip_distance(items, trip_id, user["uid"])
    if filter in ("food", "music", "bar", "winery", "brewery"):
        items = [i for i in items if i["type"] == filter]
    # Logged only on filter == "all" — ResultsFeed's own default/landing
    # fetch for a city — so switching between the filter chips on a city
    # already being browsed doesn't inflate "cities browsed" per visit.
    if auth.configured() and filter == "all":
        auth.log_event(user["uid"], user["email"], "view_city", detail=city)
    return {"city": city, "count": len(items), "items": items, "city_photo_ref": city_photo_ref}


@app.get("/api/results/surprise")
async def get_surprise(
    city: str, seed: int = 0, music_genre: str = "", chefs: str = "", cuisines: str = "",
    user: dict = Depends(auth.current_user),
):
    items = await _assembled_items(city, music_genre, list(_split(chefs)), list(_split(cuisines)), user["uid"])
    # Bars are an equally valid "main pick" alongside food now, not a
    # second-class category only food got to be — see _DISTANCE_RANKED_TYPES.
    food_or_bar = [i for i in items if i["type"] in _DISTANCE_RANKED_TYPES]
    music = [i for i in items if i["type"] == "music"]
    if not food_or_bar or not music:
        return {"city": city, "items": []}
    rnd = random.Random(seed)
    pick_main = food_or_bar[seed % len(food_or_bar)] if seed else rnd.choice(food_or_bar)
    pick_music = music[(seed * 2 + 1) % len(music)] if seed else rnd.choice(music)
    return {"city": city, "items": [pick_main, pick_music]}
