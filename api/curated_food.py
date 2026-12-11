"""Live, Gemini-generated food suggestions for a city with no curated or
ingested content of its own (see main.py's _grounded_items — this only
fires when a city has zero food items after everything else).

Unlike ingest/extract.py, which extracts venues a real video actually
named, this asks Gemini directly for restaurant suggestions from its own
knowledge — meaningfully more prone to hallucination (a wrong or defunct
name, not just a mis-transcribed one). So every suggestion here still goes
through the exact same Places grounding (places.find_place) as everything
else in this app before it's shown — an ungrounded suggestion is dropped,
never shown, per CLAUDE.md's rule against showing unverified venues. This
module only produces candidates; it never itself decides what's real.
"""

import logging
import os

from google import genai
from google.genai import types
from pydantic import BaseModel

from data import CUISINES, MUSIC_GENRES

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
# `or` on top of .get(), not just a .get() default: Cloud Run can have this
# var explicitly set to "" (deploy.sh always passes it, even when left
# blank in deploy-env.sh) — .get()'s default only applies when the key is
# absent entirely, not when it's present-but-empty, and an empty model
# name reaching the Gemini SDK fails with "model is required".
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "").strip() or "gemini-3.6-flash"

log = logging.getLogger("curated_food")

_client = None


class VenueSuggestion(BaseModel):
    name: str
    why: str
    cuisine: str
    area: str = ""


class BarSuggestion(BaseModel):
    name: str
    why: str
    area: str = ""


class MusicVenueSuggestion(BaseModel):
    name: str
    why: str
    genre: str
    area: str = ""


class WinerySuggestion(BaseModel):
    name: str
    why: str
    area: str = ""


class BrewerySuggestion(BaseModel):
    name: str
    why: str
    area: str = ""


class GenreGuess(BaseModel):
    genres: list[str]


def configured() -> bool:
    return bool(GEMINI_API_KEY)


def _get_client() -> genai.Client:
    global _client
    if _client is None:
        _client = genai.Client(api_key=GEMINI_API_KEY)
    return _client


def suggest_venues(city: str, cuisines: list, limit: int = 10) -> list:
    """Returns [{"name": ..., "why": ..., "cuisine": ...}, ...] — real-name
    candidates per the prompt below, but still unverified until the caller
    grounds each one against Places. Empty list on any failure, same
    convention as everything else here.
    """
    if not configured():
        return []

    # A soft "especially enjoys" hint used to just bias suggestions rather
    # than require them — confirmed live: picking "Indian" for New York (a
    # city with plenty of real Indian restaurants) still surfaced only a
    # handful, because main.py's cuisine filter runs afterward and silently
    # drops any suggestion Gemini didn't itself tag as Indian, and a mere
    # hint let plenty of non-Indian suggestions through. Made into a hard
    # requirement instead, so what's generated already matches what the
    # filter downstream will keep.
    if cuisines:
        cuisine_list = ", ".join(cuisines)
        cuisine_hint = (
            f" Every single suggestion must genuinely be {cuisine_list} cuisine — not "
            f"fusion, not merely influenced by it, not a place that only sometimes serves "
            f"it alongside other cuisines."
        )
    else:
        cuisine_hint = ""
    prompt = (
        f"You are a well-traveled local food guide for {city}. Suggest {limit} genuinely "
        f"interesting, currently-operating restaurants there for a visitor — the kind a "
        f"well-connected local or food writer would specifically recommend by name, not "
        f"generic category picks. A mix of well-loved local spots and a couple of buzzy "
        f"newer places, not just the single most famous tourist stop.{cuisine_hint} Only "
        f"name real restaurants you are confident actually exist and are currently open — "
        f"never invent a name. If you're not confident {city} has {limit} such restaurants, "
        f"return fewer rather than guessing or padding. Give each one's full, most commonly "
        f"used business name — not a nickname or shortened version of it — since this name "
        f"is used to look the place up afterward. For each, also provide a one-sentence "
        f"reason it's worth visiting; its cuisine as the single closest match from this "
        f"exact list: {', '.join(CUISINES)} (use \"Other\" if genuinely none fit); and, only "
        f"if you know it and especially if the name alone could refer to more than one "
        f"location (a chain or multi-branch restaurant), the specific neighborhood or "
        f"district it's in — otherwise leave that field empty rather than guessing."
    )
    try:
        response = _get_client().models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=list[VenueSuggestion],
            ),
        )
    except Exception as exc:
        log.warning("curated_food suggestion request failed for %r: %s", city, exc)
        return []

    suggestions = response.parsed
    if suggestions is None:
        log.warning("curated_food response didn't parse against the schema: %r", response.text)
        return []
    return [
        {"name": s.name, "why": s.why, "cuisine": s.cuisine, "area": s.area}
        for s in suggestions
        if s.name.strip()
    ]


def suggest_bars(city: str, limit: int = 10) -> list:
    """Same contract as suggest_venues, for bars/speakeasies — used in
    main.py as a top-up alongside places.find_bars_venues' raw Places
    category search, for a city with too few real bar picks. Unlike that
    raw search, this asks for specific, well-regarded names rather than
    whatever Places' generic "bar" category happens to return, same gap
    this closes for food vs. a flat restaurant-category search.
    """
    if not configured():
        return []

    prompt = (
        f"You are a well-traveled local nightlife guide for {city}. Suggest {limit} "
        f"genuinely interesting, currently-operating bars there for a visitor — the kind a "
        f"well-connected local would specifically recommend by name (a great cocktail bar, "
        f"speakeasy, wine bar, rooftop, or neighborhood favorite), not generic category "
        f"picks. A mix of well-loved local spots and a couple of buzzy newer places, not "
        f"just the single most famous tourist stop. Only name real bars you are confident "
        f"actually exist and are currently open — never invent a name. If you're not "
        f"confident {city} has {limit} such bars, return fewer rather than guessing or "
        f"padding. Give each one's full, most commonly used business name — not a nickname "
        f"or shortened version of it — since this name is used to look the place up "
        f"afterward. For each, also provide a one-sentence reason it's worth visiting, and, "
        f"only if you know it and especially if the name alone could refer to more than one "
        f"location (a chain or multi-branch bar), the specific neighborhood or district "
        f"it's in — otherwise leave that field empty rather than guessing."
    )
    try:
        response = _get_client().models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=list[BarSuggestion],
            ),
        )
    except Exception as exc:
        log.warning("curated_food bar suggestion request failed for %r: %s", city, exc)
        return []

    suggestions = response.parsed
    if suggestions is None:
        log.warning("curated_food bar response didn't parse against the schema: %r", response.text)
        return []
    return [
        {"name": s.name, "why": s.why, "area": s.area} for s in suggestions if s.name.strip()
    ]


def suggest_music_venues(city: str, genre: str = "", limit: int = 10) -> list:
    """Same contract as suggest_venues/suggest_bars, for live-music venues —
    used in main.py as a top-up alongside places.find_music_venues' raw
    Places category search, for a city with too few real music picks.
    Unlike that raw search, this asks for specific, well-regarded names
    rather than whatever Places' generic "live music venue" category
    happens to return, same gap this closes for food vs. a flat
    restaurant-category search and bars vs. a flat bar-category search.

    `genre` is a hard requirement, not a mere bias, same reasoning as
    suggest_venues' cuisine_hint: main.py's _with_personal_why only adds a
    "Matches your X taste" line when an item's own genre field matches, so
    a suggestion Gemini didn't itself tag with the requested genre would
    never actually read as personalized even if it happened to pass
    through everything else.
    """
    if not configured():
        return []

    if genre:
        genre_hint = (
            f" Every single suggestion must genuinely be a {genre} venue — a place "
            f"actually known for {genre}, not merely a general venue that occasionally "
            f"books it alongside other genres."
        )
    else:
        genre_hint = ""
    prompt = (
        f"You are a well-traveled local nightlife guide for {city}. Suggest {limit} "
        f"genuinely interesting, currently-operating live-music venues there for a "
        f"visitor — the kind a well-connected local would specifically recommend by name "
        f"(a jazz club, concert hall, intimate listening room, or neighborhood favorite), "
        f"not generic category picks. A mix of well-loved local spots and a couple of "
        f"buzzy newer places, not just the single most famous tourist stop.{genre_hint} "
        f"Only name real venues you are confident actually exist and are currently "
        f"operating — never invent a name. If you're not confident {city} has {limit} "
        f"such venues, return fewer rather than guessing or padding. Give each one's "
        f"full, most commonly used business name — not a nickname or shortened version "
        f"of it — since this name is used to look the place up afterward. For each, also "
        f"provide a one-sentence reason it's worth visiting; its primary genre as the "
        f"single closest match from this exact list: {', '.join(MUSIC_GENRES)} (use the "
        f"closest fit even if imperfect); and, only if you know it and especially if the "
        f"name alone could refer to more than one location, the specific neighborhood or "
        f"district it's in — otherwise leave that field empty rather than guessing."
    )
    try:
        response = _get_client().models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=list[MusicVenueSuggestion],
            ),
        )
    except Exception as exc:
        log.warning("curated_food music suggestion request failed for %r: %s", city, exc)
        return []

    suggestions = response.parsed
    if suggestions is None:
        log.warning("curated_food music response didn't parse against the schema: %r", response.text)
        return []
    return [
        {"name": s.name, "why": s.why, "genre": s.genre, "area": s.area}
        for s in suggestions
        if s.name.strip()
    ]


def suggest_wineries(city: str, limit: int = 10) -> list:
    """Same contract as suggest_bars, for wineries/wine bars — used in
    main.py as a top-up alongside places.find_winery_venues' raw Places
    category search, for a city with too few real winery picks.
    """
    if not configured():
        return []

    prompt = (
        f"You are a well-traveled local wine guide for {city}. Suggest {limit} genuinely "
        f"interesting, currently-operating wineries or wine bars there for a visitor — the kind "
        f"a well-connected local would specifically recommend by name (a working winery with "
        f"tastings, a serious wine bar, or a natural-wine spot), not generic category picks. A "
        f"mix of well-loved local spots and a couple of buzzy newer places, not just the single "
        f"most famous tourist stop. Only name real wineries/wine bars you are confident actually "
        f"exist and are currently open — never invent a name. If you're not confident {city} has "
        f"{limit} such places, return fewer rather than guessing or padding. Give each one's "
        f"full, most commonly used business name — not a nickname or shortened version of it — "
        f"since this name is used to look the place up afterward. For each, also provide a "
        f"one-sentence reason it's worth visiting, and, only if you know it and especially if "
        f"the name alone could refer to more than one location, the specific neighborhood or "
        f"district it's in — otherwise leave that field empty rather than guessing."
    )
    try:
        response = _get_client().models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=list[WinerySuggestion],
            ),
        )
    except Exception as exc:
        log.warning("curated_food winery suggestion request failed for %r: %s", city, exc)
        return []

    suggestions = response.parsed
    if suggestions is None:
        log.warning("curated_food winery response didn't parse against the schema: %r", response.text)
        return []
    return [
        {"name": s.name, "why": s.why, "area": s.area} for s in suggestions if s.name.strip()
    ]


def suggest_breweries(city: str, limit: int = 10) -> list:
    """Same contract as suggest_wineries, for breweries/taprooms — used in
    main.py as a top-up alongside places.find_brewery_venues' raw Places
    category search, for a city with too few real brewery picks.
    """
    if not configured():
        return []

    prompt = (
        f"You are a well-traveled local beer guide for {city}. Suggest {limit} genuinely "
        f"interesting, currently-operating breweries or taprooms there for a visitor — the kind "
        f"a well-connected local would specifically recommend by name (a working brewery with "
        f"tastings, a serious taproom, or a notable beer bar), not generic category picks. A "
        f"mix of well-loved local spots and a couple of buzzy newer places, not just the single "
        f"most famous tourist stop. Only name real breweries/taprooms you are confident actually "
        f"exist and are currently open — never invent a name. If you're not confident {city} has "
        f"{limit} such places, return fewer rather than guessing or padding. Give each one's "
        f"full, most commonly used business name — not a nickname or shortened version of it — "
        f"since this name is used to look the place up afterward. For each, also provide a "
        f"one-sentence reason it's worth visiting, and, only if you know it and especially if "
        f"the name alone could refer to more than one location, the specific neighborhood or "
        f"district it's in — otherwise leave that field empty rather than guessing."
    )
    try:
        response = _get_client().models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=list[BrewerySuggestion],
            ),
        )
    except Exception as exc:
        log.warning("curated_food brewery suggestion request failed for %r: %s", city, exc)
        return []

    suggestions = response.parsed
    if suggestions is None:
        log.warning("curated_food brewery response didn't parse against the schema: %r", response.text)
        return []
    return [
        {"name": s.name, "why": s.why, "area": s.area} for s in suggestions if s.name.strip()
    ]


def infer_music_genres(artists: list, limit: int = 3) -> list:
    """Best-effort mapping of a Spotify top-artist list onto this app's
    fixed music-genre vocabulary (data.MUSIC_GENRES) — called from
    main.py's spotify_callback right after spotify.top_artists returns.

    Spotify's own per-artist `genres` field is unusable for this (see
    spotify.py's docstring: it comes back empty on essentially every
    artist in practice), so this asks Gemini to do the same job from
    artist names instead. Without this step, a Spotify-connected
    account's taste signal (its top artists) was captured and shown on
    the confirm screen but never reached find_music_venues/_personal_why
    — both keyed on music_genre, which stayed "" for the entire Spotify
    path. Returns [] (not a guess) on any failure or when nothing in the
    response matches the real vocabulary — the caller then falls back to
    the same unpersonalized music results an empty genre list already
    produces today, not a crash or a made-up genre.
    """
    if not configured() or not artists:
        return []

    prompt = (
        f"Here is a music listener's top artists, most-listened first: "
        f"{', '.join(artists)}. Pick the {limit} best-matching genres for "
        f"this listener, best match first, choosing only from this exact "
        f"list and returning nothing outside it: {', '.join(MUSIC_GENRES)}."
    )
    try:
        response = _get_client().models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=GenreGuess,
            ),
        )
    except Exception as exc:
        log.warning("music-genre inference failed for artists %r: %s", artists, exc)
        return []

    guess = response.parsed
    if guess is None:
        log.warning("genre-inference response didn't parse against the schema: %r", response.text)
        return []
    valid = set(MUSIC_GENRES)
    return [g for g in guess.genres if g in valid][:limit]
