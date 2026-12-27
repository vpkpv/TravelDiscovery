"""CLI runner: ingest a fixed list of real videos and print the resulting
grounded venue records as JSON.

Usage (from the api/ directory, with GEMINI_API_KEY and
GOOGLE_PLACES_API_KEY set in .env or the environment):

    python -m ingest.run

By default this ingests only sources never ingested before. Set
INGEST_SOURCE_FILTER to re-run specific sources, or INGEST_FULL_REFRESH=true
to re-run everything (~$100, see the comment above INGEST_FULL_REFRESH).

Requires real internet access (YouTube + Gemini + Places) — this cannot
run inside the Claude Code sandbox this pipeline was written in, which
blocks youtube.com by policy. Run it on a normal machine or in Cloud Run.
"""

import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

load_dotenv()

import auth
import places
from ingest.extract import configured as gemini_configured
from ingest.pipeline import ingest_article, ingest_article_via_chefs, ingest_video, ingest_world_article

# Real, verified videos from a small stable of reputable, broad-coverage
# food-travel channels (Mark Wiens, Best Ever Food Review Show, The Food
# Ranger — all verified via web search for subscriber count/reputation and
# genuine coverage of the target city before being added here; none of
# these video IDs are guessed). Add more as the channel/city list grows.
VIDEOS = [
    # Lisbon
    {
        "video_id": "sLtuZEtCSLA",
        "city": "Lisbon",
        "source": "Mark Wiens — Portuguese Food Tour",
    },
    {
        "video_id": "3mJ7YVF8tpw",
        "city": "Lisbon",
        "source": "Mark Wiens — Cervejaria Ramiro deep dive",
    },
    {
        "video_id": "yNEGYdZIsbo",
        "city": "Lisbon",
        "source": "Mark Wiens — Egg Tarts & Chinese Food in Lisbon",
    },
    # Mumbai
    {
        "video_id": "vLSqdRODai0",
        "city": "Mumbai",
        "source": "Mark Wiens — Bombay Duck Fry and Vada Pav",
    },
    {
        "video_id": "VfNqA2ukNrk",
        "city": "Mumbai",
        "source": "Mark Wiens — Nalli Nihari and Bombay Street Sandwich",
    },
    {
        "video_id": "ksubPh-Of4M",
        "city": "Mumbai",
        "source": "Best Ever Food Review Show — Exotic Street Food Tour",
    },
    {
        "video_id": "ltUDZD1vgxQ",
        "city": "Mumbai",
        "source": "The Food Ranger — Street Food Tour, Best Curry",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (every
    # existing video source before this was Mark Wiens or one of 6 other
    # creators; this batch adds new ones). Luke Martin / Chopstick Travel
    # verified via a second, independent search tying the channel name to
    # this exact video title before adding.
    {
        "video_id": "Rus0ItxcvMw",
        "city": "Mumbai",
        "source": "Luke Martin (Chopstick Travel) — Indian Street Food in Mumbai, 161 Year Old Puri",
    },
    # New York (US) — Mark Wiens x National Geographic co-production, still
    # his content/voice, just cross-posted rather than his own channel.
    # City string is "New York", not "New York City" — matches both Google
    # Places' own naming and how Gemini independently tagged NYC venues
    # from World's 50 Best/CNT Hot List, so all NYC content lands in one
    # Firestore doc instead of splitting across two differently-slugged
    # ones (confirmed live: a user filtering to Indian cuisine only saw
    # the smaller of the two buckets, missing everything in the other).
    {
        "video_id": "CE6Y8tqhO4A",
        "city": "New York",
        "source": "Mark Wiens x Nat Geo — NYC's Most Iconic Foods in 24 Hours",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (see
    # Mumbai comment above). One-pizzeria-per-episode format rather than a
    # multi-stop tour, same as the Barstool entries added below for
    # Chicago, but still a real, specifically-named venue each time.
    {
        "video_id": "-ZK3apcuXpk",
        "city": "New York",
        "source": "Dave Portnoy / One Bite (Barstool Sports) — The Original Joe's Pizza, Greenwich Village",
    },
    # Paris (Europe)
    {
        "video_id": "k0B7Va-te44",
        "city": "Paris",
        "source": "Mark Wiens — Paris Street Food, 10 Cheap Eats",
    },
    # Found via ingest/discover.py's Supadata search, 2026-09-17 — Paris only
    # had 1 source video (2 grounded venues). Les Frenchies verified via web
    # search: 437K subscribers, dedicated Paris/France food & travel channel.
    {
        "video_id": "h13cCP9wCpw",
        "city": "Paris",
        "source": "Mark Wiens — Best French Food in Paris for 24 Hours",
    },
    {
        "video_id": "I_Xx1B8Tm-w",
        "city": "Paris",
        "source": "Les Frenchies — Paris Street Food That Locals Actually Eat",
    },
    {
        "video_id": "r62zdMEy7vM",
        "city": "Paris",
        "source": "Les Frenchies — 12 Street Food Where Locals Eat in Paris",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (see
    # Mumbai comment above).
    {
        "video_id": "5Gq8bZuSc3I",
        "city": "Paris",
        "source": "EURO TROTTER (Mark Felice) — Paris Food Tour, Part 3",
    },
    # Rome (Europe)
    {
        "video_id": "vPVqo3MvfVo",
        "city": "Rome",
        "source": "Mark Wiens — Amazing Roman Food and Attractions",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (see
    # Mumbai comment above). Davidsbeenhere (David Hoffmann) verified via a
    # second, independent search tying the channel to this exact title;
    # confidence moderate rather than high since this sandbox's WebFetch
    # couldn't load the page itself to double-check (see the Seoul entries
    # below for the same caveat).
    {
        "video_id": "xgMIbQLktdw",
        "city": "Rome",
        "source": "Davidsbeenhere — Ultimate Rome Food Tour, Beyond the Tourist Traps",
    },
    # Chicago (US) — second US city
    {
        "video_id": "YmEJzrDVACg",
        "city": "Chicago",
        "source": "Mark Wiens — Ultimate Chicago Pizza Tour",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (see
    # Mumbai comment above). One-pizzeria-per-episode format, same note as
    # the New York Barstool entry above.
    {
        "video_id": "OnORNFeIa2M",
        "city": "Chicago",
        "source": "Dave Portnoy / One Bite (Barstool Sports) — The First Ever Deep Dish, Pizzeria Uno",
    },
    {
        "video_id": "tvTEtLIMYeE",
        "city": "Chicago",
        "source": "Dave Portnoy / One Bite (Barstool Sports) — Art Of Pizza, Chicago",
    },
    # Tokyo — already in the app's curated "trending" city list
    {
        "video_id": "u1YtIwW6HGY",
        "city": "Tokyo",
        "source": "Mark Wiens — Tokyo Nightlife Food Tour",
    },
    {
        "video_id": "iszTT9U4OA8",
        "city": "Tokyo",
        "source": "Mark Wiens — Tokyo Hidden Gems Food Tour",
    },
    # Found via ingest/discover.py's Supadata search, 2026-09-12 — reviewed for
    # channel reputation and city relevance before adding, same as the rest.
    {
        "video_id": "90_z41hZg0Y",
        "city": "Tokyo",
        "source": "TabiEats — Tokyo's Ultimate Street Food Tour",
    },
    {
        "video_id": "PuZ4tvODw60",
        "city": "Tokyo",
        "source": "TabiEats — Tokyo Japan Street Food Tour",
    },
    {
        "video_id": "y0-LwK9Ni9U",
        "city": "Tokyo",
        "source": "Strictly Dumpling — 18 Best Local Japanese Cheap Eats in Tokyo",
    },
    {
        "video_id": "An6cuIMTgxo",
        "city": "Tokyo",
        "source": "Best Ever Food Review Show — Japan Street Food $100 Challenge in Asakusa, Tokyo",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (see
    # Mumbai comment above). Paolo fromTOKYO verified via a second,
    # independent search tying the channel to both exact titles.
    {
        "video_id": "6x_fdCi8ZIk",
        "city": "Tokyo",
        "source": "Paolo fromTOKYO — Hidden Japanese Street Food Tour, Tokyo Happy Road",
    },
    {
        "video_id": "LJnuyjpZiwI",
        "city": "Tokyo",
        "source": "Paolo fromTOKYO — Hidden Japanese Street Food Tour, Daikanyama",
    },
    # Mexico City — already in the app's curated "trending" city list
    {
        "video_id": "Xcbf0LyGHpw",
        "city": "Mexico City",
        "source": "Mark Wiens x Nat Geo — Huarache, Tacos & More",
    },
    {
        "video_id": "DGFYeusTrKc",
        "city": "Mexico City",
        "source": "The Food Ranger — Huge Street Food Tour",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (see
    # Mumbai comment above). Title was truncated in search results
    # ("Mexico City's MOST WANTED Street Food..."); confirm the full title
    # on the page before relying on it elsewhere.
    {
        "video_id": "-sO_BWE0rII",
        "city": "Mexico City",
        "source": "Luke Martin (Chopstick Travel) — Mexico City's Most Wanted Street Food",
    },
    # Bangkok — already in the app's curated "trending" city list
    {
        "video_id": "MY3Qy6vAbZQ",
        "city": "Bangkok",
        "source": "Mark Wiens x Nat Geo — 24 Hour Thai Street Food Challenge",
    },
    {
        "video_id": "eCFV-_0UeSI",
        "city": "Bangkok",
        "source": "Mark Wiens x Best Ever Food Review Show — Thailand Collab",
    },
    # Found via ingest/discover.py's Supadata search, 2026-09-15 — the two
    # existing Bangkok videos above produced zero venues (one copyright-
    # removed, one just didn't yield named venues), so this needed backfill.
    {
        "video_id": "bpd6uGHpoYY",
        "city": "Bangkok",
        "source": "Mark Wiens — Chatuchak Weekend Market Street Food Tour",
    },
    {
        "video_id": "Y8TwAYjDkQI",
        "city": "Bangkok",
        "source": "Doobydobap — Michelin Street Food in Bangkok",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (see
    # Mumbai comment above). Gary Butler (The Roaming Cook) verified via a
    # second, independent search tying the channel to both exact titles.
    {
        "video_id": "HpkppmKjmPg",
        "city": "Bangkok",
        "source": "Gary Butler (The Roaming Cook) — Bangkok Food Tour",
    },
    {
        "video_id": "t0Llrf9dWwE",
        "city": "Bangkok",
        "source": "Gary Butler (The Roaming Cook) — Thai Street Food in Bangkok, Authentic Local Tour",
    },
    # Seoul — already in the app's curated "trending" city list
    {
        "video_id": "RbpKkvlHYTw",
        "city": "Seoul",
        "source": "Mark Wiens — Best Korean Food Tour Ever (Seoul to Busan)",
    },
    # Found via WebSearch, 2026-11-03 — creator-diversification pass (see
    # Mumbai comment above; same moderate-confidence caveat as the Rome
    # entry above — channel attribution via search summaries, not a loaded
    # page, since this sandbox's WebFetch can't reach youtube.com).
    {
        "video_id": "H6dSBXfO9P0",
        "city": "Seoul",
        "source": "Davidsbeenhere — 150 Hours in Seoul, South Korea (Full Documentary)",
    },
    {
        "video_id": "SbpA8AkJlFY",
        "city": "Seoul",
        "source": "Davidsbeenhere — Top 10 Korean Street Foods in Seoul",
    },
]

# Real article URLs from reputable food/travel publications (Eater, Condé
# Nast Traveler, local press, etc.) — same manual-vetting principle as
# VIDEOS above: a human confirms each one is a real, currently-live
# article from a real publication before it's added here, same as every
# VIDEOS entry was manually verified against the channel's reputation.
# There's no discover.py equivalent for these yet — find them by browsing
# the publication directly. Empty until the first one is added.
#
# This exists to catch real, well-regarded, currently-open restaurants a
# YouTube-food-influencer-only pipeline structurally can't — confirmed
# live: "The Happy Crane," a real, highly-rated, hard-to-book San
# Francisco restaurant, wasn't findable any other way this app had until
# this was added.
ARTICLES = [
    # URL confirmed live by user in their own browser, 2026-09-20 (this
    # sandbox's tools can't reach eater.com at all — see scrape_articles.py
    # and this file's ARTICLES comment history for why).
    {
        "url": "https://sf.eater.com/maps/best-restaurants-san-francisco-38",
        "city": "San Francisco",
        "source": "Eater SF — 38 Essential Restaurants",
    },
    # Both URLs confirmed live by user in their own browser, 2026-09-30
    # (this sandbox's WebFetch is blocked for dmagazine.com, same as
    # eater.com/cntraveler.com/laliste.com — see this file's other ARTICLES
    # comments). Added after a live report that Sanjh and Jashan — two
    # real, recently-opened (2024, Nov 2025) Dallas Indian restaurants —
    # weren't showing up: Dallas has no curated/ingested content of its
    # own, so results there depend entirely on curated_food.py's live
    # Gemini suggestions, which predictably missed both for being too new.
    {
        "url": "https://www.dmagazine.com/guides/these-are-the-best-indian-restaurants-in-dallas-fort-worth/",
        "city": "Dallas",
        "source": "D Magazine — Best Indian Restaurants in Dallas",
    },
    {
        "url": "https://www.dmagazine.com/guides/best-dallas-restaurants-right-now/",
        "city": "Dallas",
        "source": "D Magazine — The 50 Best Restaurants in Dallas",
    },
    # All four URLs below confirmed live by user in their own browser,
    # 2026-10-03 — single-city guides for cities already covered elsewhere
    # in this file (Paris, Tokyo, Rome, Chicago), adding depth rather than
    # new geographic coverage.
    {
        "url": "https://www.timeout.com/paris/en/restaurants/best-restaurants-in-paris",
        "city": "Paris",
        "source": "Time Out Paris — Best Restaurants in Paris",
    },
    {
        "url": "https://www.timeout.com/tokyo/restaurants/best-restaurants-tokyo",
        "city": "Tokyo",
        "source": "Time Out Tokyo — Best Restaurants",
    },
    {
        "url": "https://www.timeout.com/rome/restaurants/best-restaurants-in-rome",
        "city": "Rome",
        "source": "Time Out Rome — Best Restaurants",
    },
    {
        "url": "https://www.timeout.com/chicago/restaurants/best-new-restaurants-chicago",
        "city": "Chicago",
        "source": "Time Out Chicago — Best New Restaurants",
    },
    # URL confirmed live by user in their own browser, 2026-10-03 (this
    # sandbox's WebFetch is blocked for guide.michelin.com too). Single-city
    # — Tokyo is already covered elsewhere in this file.
    {
        "url": "https://guide.michelin.com/en/article/michelin-guide-ceremony/michelin-guide-tokyo-2026-stars-reveal",
        "city": "Tokyo",
        "source": "MICHELIN Guide — Tokyo 2026 Stars Reveal",
    },
    # All three URLs below confirmed live by user in their own browser,
    # 2026-10-04.
    {
        "url": "https://www.timeout.com/bangkok/restaurants/the-50-best-restaurants-in-bangkok",
        "city": "Bangkok",
        "source": "Time Out Bangkok — The 50 Best Restaurants",
    },
    {
        "url": "https://guide.michelin.com/en/article/travel/michelin-starred-restaurants-paris",
        "city": "Paris",
        "source": "MICHELIN Guide — Starred Restaurants in Paris",
    },
    # URL provided directly by user, 2026-10-04 — added alongside making Los
    # Angeles a fully curated city (see CITIES in data.py and
    # CITY_COUNTRIES below), not just a live-top-up-only destination, ahead
    # of an actual trip there.
    {
        "url": "https://guide.michelin.com/us/en/california/us-los-angeles/restaurants",
        "city": "Los Angeles",
        "source": "MICHELIN Guide — Los Angeles Restaurants",
    },
    # URL confirmed live by user in their own browser, 2026-10-05. London
    # had no dedicated source before — only reachable via the multi-city
    # MICHELIN Guide Great Britain & Ireland list below.
    {
        "url": "https://www.timeout.com/london/news/best-london-restaurants-2026-mapped-061726",
        "city": "London",
        "source": "Time Out — Mapped: 50 Best Restaurants in London 2026",
    },
    # URL confirmed live by user in their own browser, 2026-10-07. New York
    # had no dedicated source before — only ever reachable via live
    # curated_food top-up, same gap London had before the entry above.
    {
        "url": "https://www.timeout.com/newyork/restaurants/best-restaurants-in-nyc",
        "city": "New York",
        "source": "Time Out New York — Best Restaurants in NYC",
    },
    # All four entries below confirmed live by user in their own browser,
    # 2026-10-09.
    {
        "url": "https://www.timeout.fr/paris/actualites/time-out-food-drink-awards-2026-le-palmares-complet-qui-fait-vibrer-les-gastronomies-du-grand-paris-042226",
        "city": "Paris",
        "source": "Time Out Paris — Food & Drink Awards 2026",
    },
    # "mode": "chefs" — this one names chefs behind standout CDMX dishes
    # rather than running a restaurant-by-restaurant list (see
    # ingest_article_via_chefs in pipeline.py).
    {
        "url": "https://www.timeoutmexico.mx/ciudad-de-mexico/restaurantes/cdmx-en-top-3-de-mejores-ciudades-para-comer-en-el-mundo-en-2026",
        "city": "Mexico City",
        "source": "Time Out Mexico — CDMX, Top 3 Best Food Cities 2026",
        "mode": "chefs",
    },
    # Both URLs confirmed live by user in their own browser, 2026-10-10.
    # Seoul had only the global multi-city lists before — first dedicated
    # single-city source for it. (A third candidate, a Korea Times "Seoul
    # Gourmet 100" piece, was confirmed to open but with no actual list
    # content visible on the page — not added, since scrape_url would have
    # nothing to extract from it.)
    {
        "url": "https://guide.michelin.com/sg/en/article/michelin-guide-ceremony/all-the-stars-michelin-guide-seoul-busan-2026",
        "city": "Seoul",
        "source": "MICHELIN Guide — Seoul & Busan 2026 Stars Reveal",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/sf-restaurants-june-2026/",
        "city": "San Francisco",
        "source": "Resy Hit List — San Francisco, June 2026",
    },
    # All three URLs below confirmed live by user in their own browser,
    # 2026-10-11. Lisbon had no dedicated single-city source before this
    # (only ever reachable via live curated_food top-up) despite several
    # days of searching for one. San Francisco gets its first MICHELIN
    # source (Californios' elevation to 3 stars — first Mexican restaurant
    # worldwide to do so). Dallas gets a second, more current-events-y
    # source alongside D Magazine's best-of lists, same Resy Hit List
    # series as the San Francisco entry above.
    {
        "url": "https://www.timeout.com/lisbon/restaurants/the-best-lisbon-restaurants",
        "city": "Lisbon",
        "source": "Time Out Lisbon — The Best Lisbon Restaurants",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/dallas-restaurants-aug-2026/",
        "city": "Dallas",
        "source": "Resy Hit List — Dallas, August 2026",
    },
    {
        "url": "https://guide.michelin.com/us/en/article/michelin-guide-ceremony/guide-michelin-california",
        "city": "San Francisco",
        "source": "MICHELIN Guide — California 2026 Stars",
    },
    # All entries below this point were surfaced by the daily discovery
    # routine (2026-10-12 through 2026-10-16) and verified via WebSearch
    # structured-link hits, not personally browser-confirmed by the user the
    # way every ARTICLES entry above this point was — added directly at the
    # user's explicit request to consolidate the pending backlog in one pass
    # rather than confirm each individually (2026-10-16).
    {
        "url": "https://blog.resy.com/the-hit-list/nyc-restaurants-sept-2026/",
        "city": "New York",
        "source": "Resy Hit List — NYC, September 2026",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/chicago-restaurants-sept-2026/",
        "city": "Chicago",
        "source": "Resy Hit List — Chicago, September 2026",
    },
    {
        "url": "https://www.wbez.org/food-drink/2026/01/25/banchet-awards-ceremony-winners-chicago-chefs-restaurants",
        "city": "Chicago",
        "source": "WBEZ — Jean Banchet Awards 2026 Winners",
    },
    {
        "url": "https://www.timeout.com/miami/news/these-four-miami-restaurants-were-named-among-the-best-in-the-world-for-2026-120825",
        "city": "Miami",
        "source": "Time Out Miami — La Liste 2026",
    },
    # Las Vegas — new city, added after Gymkhana (the London two-Michelin-
    # star Indian restaurant, now at ARIA Resort & Casino) didn't surface in
    # search. A third URL variant (an undated/"rolling" Resy Hit List page)
    # found in the same search was skipped as a likely duplicate of the
    # dated one below.
    {
        "url": "https://blog.resy.com/the-hit-list/las-vegas-restaurants-spring-2026/",
        "city": "Las Vegas",
        "source": "Resy Hit List — Las Vegas, Spring 2026",
    },
    {
        "url": "https://www.timeout.com/usa/restaurants/best-restaurants-in-las-vegas",
        "city": "Las Vegas",
        "source": "Time Out — Best Restaurants in Las Vegas",
    },
    # New Delhi — new city.
    {
        "url": "https://www.timeout.com/delhi/restaurants/best-restaurants-in-delhi",
        "city": "New Delhi",
        "source": "Time Out — Best Restaurants in Delhi",
    },
    {
        "url": "https://www.outlooktraveller.com/News/indian-restaurants-on-asias-50-best-list-2025",
        "city": "New Delhi",
        "source": "Outlook Traveller — Delhi Restaurants on Asia's 50 Best 2025",
    },
    {
        "url": "https://www.afar.com/travel-tips/best-restaurants-in-delhi?guide=43",
        "city": "New Delhi",
        "source": "Afar — Best Restaurants in Delhi",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/la-restaurants-oct-2026/",
        "city": "Los Angeles",
        "source": "Resy Hit List — Los Angeles, October 2026",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/boston-restaurants-sept-2026/",
        "city": "Boston",
        "source": "Resy Hit List — Boston, September 2026",
    },
    {
        "url": "https://www.timeout.com/boston/news/boston-officially-named-a-must-visit-food-destination-for-2026-122225",
        "city": "Boston",
        "source": "Time Out Boston — Must-Visit Food Destination 2026",
    },
    # Three new cities from a city-expansion research pass (2026-10-16),
    # cross-checked against real culinary-tourism rankings (Travel+Leisure's
    # repeated #1/top-5 world rankings for Oaxaca's reputation generally —
    # see WORLD_ARTICLES note below on why Oaxaca itself isn't added yet;
    # Time Out's World's Best Food Cities 2026 for Lima/Barcelona/Melbourne)
    # rather than added on name recognition alone. Guatemala City and Cape
    # Town were researched and deliberately left out: Guatemala City doesn't
    # appear on any real food-destination ranking (only one individual
    # restaurant, unrelated to a city-level claim), and the only Cape Town
    # source found was a secondary aggregator picking up a Time Out ranking
    # rather than a primary-publication guide — below this file's normal bar.
    {
        "url": "https://www.fodors.com/world/south-america/peru/lima/restaurants",
        "city": "Lima",
        "source": "Fodor's — 52 Best Restaurants in Lima",
    },
    {
        "url": "https://www.timeout.com/barcelona/restaurants/the-50-best-restaurants-in-barcelona-the-complete-list",
        "city": "Barcelona",
        "source": "Time Out — The 50 Best Restaurants in Barcelona",
    },
    {
        "url": "https://www.timeout.com/helsinki/news/best-restaurants-helsinki-2026-new-list-030426",
        "city": "Helsinki",
        "source": "Time Out Helsinki — Best Restaurants 2026",
    },
    {
        "url": "https://www.timeout.com/melbourne/news/melbourne-is-officially-one-of-the-10-best-cities-in-the-world-for-food-for-2026-060826",
        "city": "Melbourne",
        "source": "Time Out — Melbourne, One of the 10 Best Food Cities 2026",
    },
    # Surfaced by the daily discovery routine (2026-10-16/10-17), verified
    # via WebSearch structured-link hits, added at the user's request
    # (2026-10-17) — same provenance note as the backlog block above.
    {
        "url": "https://www.timeout.com/singapore/restaurants/the-50-best-restaurants-in-singapore",
        "city": "Singapore",
        "source": "Time Out — The 50 Best Restaurants in Singapore",
    },
    # Lower-confidence than the Time Out entry above: no primary
    # guide.michelin.com URL surfaced in search (WebFetch couldn't reach
    # guide.michelin.com or sethlui.com either, so this rests on a single
    # WebSearch structured-link hit for a secondary Singapore food
    # publication, not a MICHELIN-owned page). Kept in since it's a real,
    # specific source (45 starred restaurants) rather than a guess — if
    # ingest.run turns up nothing from it, that's informative on its own.
    {
        "url": "https://sethlui.com/michelin-guide-singapore-aug-2026/",
        "city": "Singapore",
        "source": "SethLui — MICHELIN Guide Singapore 2026",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/philadelphia-restaurants-aug-2026/",
        "city": "Philadelphia",
        "source": "Resy Hit List — Philadelphia, August 2026",
    },
    {
        "url": "https://timeout.com/new-orleans/restaurants/best-restaurants-in-new-orleans",
        "city": "New Orleans",
        "source": "Time Out — Best Restaurants in New Orleans",
    },
    # Surfaced by the daily discovery routine (2026-10-26), verified via
    # WebSearch structured-link hits, added at the user's request
    # (2026-10-26). Same Resy Hit List series already trusted for SF/
    # Dallas/NYC/Chicago/Vegas/Boston/Nashville/DC/Philly/Austin/Seattle —
    # adds depth to an already-covered city rather than new geography.
    {
        "url": "https://blog.resy.com/the-hit-list/new-orleans-restaurants-summer-2026/",
        "city": "New Orleans",
        "source": "Resy Hit List — New Orleans, Summer 2026",
    },
    # Surfaced by the daily discovery routine (2026-10-18 through 10-21),
    # verified via WebSearch structured-link hits, added at the user's
    # request (2026-10-21) — same provenance note as every prior backlog
    # block above.
    {
        "url": "https://www.timeout.com/sydney/restaurants/the-best-restaurants-in-sydney",
        "city": "Sydney",
        "source": "Time Out — Best Restaurants in Sydney",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/austin-restaurants-summer-2026/",
        "city": "Austin",
        "source": "Resy Hit List — Austin, Summer 2026",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/seattle-restaurants-summer-2026/",
        "city": "Seattle",
        "source": "Resy Hit List — Seattle, Summer 2026",
    },
    # Three La Liste 2026 city-angle pieces — depth on cities already
    # covered, not new geography (same pattern as the existing Miami La
    # Liste entry).
    {
        "url": "https://timeout.com/los-angeles/news/these-four-l-a-restaurants-were-just-ranked-as-some-of-the-best-in-the-world-120825",
        "city": "Los Angeles",
        "source": "Time Out Los Angeles — La Liste 2026",
    },
    {
        "url": "https://timeout.com/chicago/news/these-five-chicago-restaurants-were-just-ranked-as-some-of-the-best-in-the-world-120825",
        "city": "Chicago",
        "source": "Time Out Chicago — La Liste 2026",
    },
    {
        "url": "https://timeout.com/london/news/28-london-restaurants-have-been-honoured-in-a-prestigious-list-of-the-best-places-to-eat-in-the-world-112525",
        "city": "London",
        "source": "Time Out London — La Liste 2026",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/dc-restauraunts-aug-2026/",
        "city": "Washington DC",
        "source": "Resy Hit List — Washington DC, August 2026",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/nashville-restaurants-may-2026/",
        "city": "Nashville",
        "source": "Resy Hit List — Nashville, May 2026",
    },
    {
        "url": "https://washingtonian.com/2026/01/20/100-very-best-restaurants-2026/",
        "city": "Washington DC",
        "source": "Washingtonian — 100 Very Best Restaurants 2026",
    },
    # All four URLs below confirmed live by user in their own browser,
    # 2026-10-23 — three new cities via the same Resy Hit List series
    # already trusted for SF/Dallas/NYC/Chicago/Vegas/Boston/Nashville/
    # DC/Philly/Austin/Seattle, plus one new city via a city-magazine
    # source (same caliber as D Magazine/Washingtonian elsewhere here).
    {
        "url": "https://blog.resy.com/the-hit-list/atlanta-restaurants-aug-2026/",
        "city": "Atlanta",
        "source": "Resy Hit List — Atlanta, August 2026",
    },
    {
        "url": "https://blog.resy.com/the-hit-list/houston-restaurants-summer-2026/",
        "city": "Houston",
        "source": "Resy Hit List — Houston, Summer 2026",
    },
    {
        # "Portland, OR" not "Portland" — genuinely ambiguous with Portland,
        # ME otherwise, and nothing downstream disambiguates a free-text
        # city label by state, only by country (both are USA).
        "url": "https://blog.resy.com/the-hit-list/portland-restaurants-summer-2026/",
        "city": "Portland, OR",
        "source": "Resy Hit List — Portland, Summer 2026",
    },
    {
        "url": "https://sandiegomagazine.com/food-drink/the-best-restaurants-in-san-diego-2026/",
        "city": "San Diego",
        "source": "San Diego Magazine — Best Restaurants 2026",
    },
    # Surfaced by the daily discovery routine (2026-10-28), verified via
    # WebSearch structured-link hits, added at the user's request
    # (2026-10-29). London already has 3 ARTICLES entries, all rankings/
    # awards pieces — this is Time Out's own rolling new-openings guide,
    # a different angle (depth, not new geography).
    {
        "url": "https://www.timeout.com/london/restaurants/the-best-new-restaurants-in-london",
        "city": "London",
        "source": "Time Out London — Best New Restaurants",
    },
    # New country — China has no prior coverage anywhere in this file.
    # Single-city MICHELIN pieces go in ARTICLES with an explicit city,
    # same pattern as the existing Tokyo/Seoul/LA/SF entries, not
    # WORLD_ARTICLES.
    {
        "url": "https://guide.michelin.com/en/article/news-and-views/michelin-guide-beijing-2026",
        "city": "Beijing",
        "source": "MICHELIN Guide — Beijing 2026",
    },
    # New country — Canada has no prior coverage anywhere in this file.
    # Surfaced by the daily discovery routine (2026-10-29), confirmed by
    # the user. Four single-city recaps of the same underlying ranking
    # (Canada's 100 Best Restaurants 2026, announced May 4 in Toronto),
    # same pattern as the Resy Hit List entries above — one city's cut
    # per source rather than one World's-50-Best-style entry, since each
    # recap only names that city's own placements, not the full ranking.
    {
        "url": "https://nowtoronto.com/culture/ontario-dominates-canadas-100-best-restaurants-list-claiming-half-of-the-top-10-spots/",
        "city": "Toronto",
        "source": "Now Toronto — Canada's 100 Best 2026 (Ontario)",
    },
    {
        "url": "https://dailyhive.com/vancouver/canadas-best-restaurants-vancouver-2026",
        "city": "Vancouver",
        "source": "Daily Hive — Canada's 100 Best 2026 (Vancouver)",
    },
    {
        "url": "https://www.avenuecalgary.com/restaurants-food/calgary-restaurants-canadas-100-best-restaurants-list-2026/",
        "city": "Calgary",
        "source": "Avenue Calgary — Canada's 100 Best 2026 (Calgary)",
    },
    {
        "url": "https://tastet.ca/en/news/canadas-100-best-2026-quebec-still-has-plenty-to-impress-you/?region=mtl",
        "city": "Montreal",
        "source": "Tastet — Canada's 100 Best 2026 (Montreal)",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-05 — daily-discovery scheduled search. Washington DC's only
    # prior coverage is a Resy Hit List entry; this names specific
    # finalists from DC's own major local restaurant-industry awards.
    {
        "url": "https://www.axios.com/local/washington-dc/2026/04/06/rammys-2026-finalists-dc-restaurants",
        "city": "Washington DC",
        "source": "Axios DC — RAMMYs 2026 Finalists",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-06 — daily-discovery scheduled search. Scoped to Singapore's
    # own representatives on Asia's 50 Best 2026 (Odette, Seroja, etc.) —
    # same single-city-angle-on-a-bigger-list pattern as the Outlook
    # Traveller/Delhi entry above, not the full multi-city ranking itself
    # (see the separate Asia's 50 Best WORLD_ARTICLES entry below for
    # that).
    {
        "url": "https://www.timeout.com/singapore/news/asias-50-best-restaurants-2026-6-singapore-restaurants-in-the-top-50-032626",
        "city": "Singapore",
        "source": "Time Out Singapore — 6 Singapore Restaurants in Asia's 50 Best 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-06 — daily-discovery scheduled search. Mexico City's only
    # prior coverage is a Spanish-language CDMX-ranking piece, not a
    # restaurant-specific guide.
    {
        "url": "https://www.timeout.com/mexico-city/restaurants/best-restaurant-openings-in-mexico-city-2026",
        "city": "Mexico City",
        "source": "Time Out — Best Restaurant Openings in Mexico City 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-12-27 — added at user request after Carmela y Sal (a real,
    # Michelin-listed, 4.7-rated-on-OpenTable Tabasco-focused restaurant)
    # turned up missing. The "openings 2026" entry above only covers new
    # restaurants, and the other existing Mexico City source is a chef-
    # naming piece, not a restaurant list — neither would ever surface an
    # established place like this one.
    {
        "url": "https://timeout.com/mexico-city/restaurants/best-restaurants-in-mexico-city",
        "city": "Mexico City",
        "source": "Time Out — Best Restaurants in Mexico City",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-07 — daily-discovery scheduled search. Miami has zero Resy
    # Hit List entries despite the series being heavily used for ~16
    # other cities already in this file.
    {
        "url": "https://blog.resy.com/the-hit-list/miami-restaurants-oct-2026/",
        "city": "Miami",
        "source": "Resy — The Hit List (Miami, Oct 2026)",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-07 — daily-discovery scheduled search. Covers Vancouver's
    # 2026 Michelin Guide selections, including the city's first
    # two-star restaurant (AnnaLena). Vancouver is configured (added with
    # the Canada's 100 Best entries) but had no single-city guide yet.
    {
        "url": "https://www.timeout.com/vancouver/news/2026-michelin-starred-restaurants-in-vancouver-102226",
        "city": "Vancouver",
        "source": "Time Out Vancouver — 2026 Michelin-Starred Restaurants",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-09 — daily-discovery scheduled search. Mumbai's only prior
    # coverage is India-wide award roundups (WORLD_ARTICLES, since those
    # span multiple cities) — this is its first dedicated single-city
    # guide.
    {
        "url": "https://www.timeout.com/mumbai/restaurants/best-restaurants-in-mumbai",
        "city": "Mumbai",
        "source": "Time Out — Best Restaurants in Mumbai",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-09 — daily-discovery scheduled search. Athens' only prior
    # coverage is the multi-city MICHELIN Athens/Thessaloniki/Santorini
    # ceremony roundup (WORLD_ARTICLES) — this is its first single-city
    # guide.
    {
        "url": "https://www.timeout.com/athens/restaurants/best-restaurants-in-athens",
        "city": "Athens",
        "source": "Time Out — Best Restaurants in Athens",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-09 — daily-discovery scheduled search. Raleigh's only prior
    # coverage is the multi-city Axios Charlotte/Raleigh Michelin piece
    # above (WORLD_ARTICLES, since it spans two cities) — this is its
    # first single-city guide.
    {
        "url": "https://www.timeout.com/raleigh/restaurants/best-restaurants-in-raleigh",
        "city": "Raleigh",
        "source": "Time Out — Best Restaurants in Raleigh",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-09 — daily-discovery scheduled search. Memphis had zero
    # prior coverage anywhere in this file.
    {
        "url": "https://www.timeout.com/memphis/restaurants/best-restaurants-in-memphis",
        "city": "Memphis",
        "source": "Time Out — Best Restaurants in Memphis",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-09 — daily-discovery scheduled search. San Antonio had zero
    # prior coverage anywhere in this file.
    {
        "url": "https://www.timeout.com/san-antonio/restaurants/best-restaurants-in-san-antonio",
        "city": "San Antonio",
        "source": "Time Out — Best Restaurants in San Antonio",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-09 — daily-discovery scheduled search. A general-news
    # outlet reporting on Foodism's own "23 best Toronto restaurants"
    # ranking, not the food publication itself — lower confidence than
    # this file's usual bar, but Toronto is already configured and every
    # extracted venue is explicitly a Toronto restaurant per the
    # headline, so the single-city tag here is safe regardless.
    {
        "url": "https://www.ctvnews.ca/toronto/photos/2026/03/26/these-23-restaurants-are-the-best-in-toronto-already-this-year-according-to-a-food-magazine/",
        "city": "Toronto",
        "source": "CTV News — Foodism's 23 Best Toronto Restaurants",
    },
    # All three entries below added 2026-11-11 at the user's request, after
    # noticing Lungi (Michelin Bib Gourmand, Sri Lankan/South Indian, Upper
    # East Side) and Kidilum (Kerala, Flatiron, opened Feb 2026) were both
    # missing from NYC's taste-matched Indian results — neither had any
    # dedicated source in this file. URLs verified via WebSearch
    # structured-link hits (direct WebFetch to guide.michelin.com and
    # gothamist.com is DNS-blocked in this sandbox, same restriction already
    # known for eater.com/cntraveler.com). New York had no Michelin source
    # at all before this, unlike LA/SF/Seoul/etc. — this is its first.
    {
        "url": "https://guide.michelin.com/us/new-york/restaurants",
        "city": "New York",
        "source": "MICHELIN Guide — New York Restaurant Selection",
    },
    {
        "url": "https://guide.michelin.com/us/en/article/michelin-guide-ceremony/the-most-affordable-restaurants-in-new-york-city",
        "city": "New York",
        "source": "MICHELIN Guide — Most Affordable Restaurants in NYC",
    },
    # Published June 2025, so likely predates Kidilum's Feb 2026 opening —
    # kept anyway for its other South Indian NYC coverage (Chatti,
    # Kanyakumari, and likely Lungi, which opened ~Jan 2025).
    {
        "url": "https://api-prod.gothamist.com/arts-entertainment/beyond-the-dosa-south-indias-new-moment-in-nyc-restaurants",
        "city": "New York",
        "source": "Gothamist — Beyond the Dosa: South India's New Moment in NYC",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-11 — daily-discovery scheduled search, added at user request
    # 2026-11-12. Eligibility window (Oct 2025-Oct 2026) covers Kidilum's
    # Feb 2026 opening — this is the best single shot at catching it found
    # so far (Michelin doesn't list it; the Gothamist piece above predates
    # it).
    {
        "url": "https://www.theinfatuation.com/new-york/guides/best-new-restaurants-new-york-2026",
        "city": "New York",
        "source": "The Infatuation — Best New Restaurants NYC 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-11 — added at user request 2026-11-12. Resy's Hit List is
    # monthly; the NYC entry above this point is only the September 2026
    # snapshot. This May 2026 edition explicitly flagged Kidilum (opened
    # Feb 2026) as a notable new Flatiron opening.
    {
        "url": "https://blog.resy.com/the-hit-list/nyc-restaurants-may-2026/",
        "city": "New York",
        "source": "Resy Hit List — NYC, May 2026",
    },
    # All three entries below surfaced directly in WebSearch results'
    # structured links, 2026-11-12/13 — daily-discovery scheduled search,
    # added at user request 2026-11-15. Each city previously had only one
    # source (a Resy Hit List or a single news piece), none a dedicated
    # new-openings guide.
    {
        "url": "https://www.theinfatuation.com/atlanta/guides/best-new-restaurants-atlanta-2026",
        "city": "Atlanta",
        "source": "The Infatuation — Best New Restaurants Atlanta 2026",
    },
    {
        "url": "https://www.theinfatuation.com/washington-dc/guides/best-new-restaurants-dc-2026",
        "city": "Washington DC",
        "source": "The Infatuation — Best New Restaurants DC 2026",
    },
    {
        "url": "https://www.theinfatuation.com/boston/guides/best-new-restaurants-boston-2026",
        "city": "Boston",
        "source": "The Infatuation — Best New Restaurants Boston 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-17 — daily-discovery scheduled search, added at user request
    # 2026-11-18 (Denver/Minneapolis/Charleston from the same batch were
    # not wanted — Phoenix only). Phoenix had zero dedicated sources in
    # this file before this (new CITY_COUNTRIES entry added below).
    {
        "url": "https://www.theinfatuation.com/phoenix/guides/phoenix-best-restaurants",
        "city": "Phoenix",
        "source": "The Infatuation — Phoenix Best Restaurants",
    },
    # All six entries below surfaced directly in WebSearch results'
    # structured links, 2026-11-20/23 — daily-discovery scheduled search,
    # added at user request 2026-11-23. Amsterdam, Dublin, Edinburgh,
    # Budapest, Vienna, and Lyon each had zero dedicated sources in this
    # file before this (new CITY_COUNTRIES entries added below for the
    # three new countries — Netherlands, Ireland, Hungary, Austria).
    {
        "url": "https://www.timeout.com/amsterdam/restaurants/best-restaurants-in-amsterdam",
        "city": "Amsterdam",
        "source": "Time Out — Best Restaurants in Amsterdam",
    },
    {
        "url": "https://guide.michelin.com/ie/en/best-of/the-best-restaurants-in-dublin",
        "city": "Dublin",
        "source": "MICHELIN Guide — Best-of Guides Dublin",
    },
    {
        "url": "https://guide.michelin.com/us/en/best-of/the-best-restaurants-in-edinburgh",
        "city": "Edinburgh",
        "source": "MICHELIN Guide — Best-of Guides Edinburgh",
    },
    {
        "url": "https://www.timeout.com/budapest/restaurants/best-restaurants-in-budapest",
        "city": "Budapest",
        "source": "Time Out — Best Restaurants in Budapest",
    },
    {
        "url": "https://www.timeout.com/vienna/restaurants/best-restaurants-in-vienna",
        "city": "Vienna",
        "source": "Time Out — Best Restaurants in Vienna",
    },
    {
        "url": "https://guide.michelin.com/de/de/article/travel/die-besten-restaurants-in-lyon-michelin-guide",
        "city": "Lyon",
        "source": "MICHELIN Guide — Best Restaurants in Lyon",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-25 — daily-discovery scheduled search, added at user request
    # 2026-11-26. Naples had zero dedicated sources before this (Italy
    # already covered via Rome's existing CITY_COUNTRIES entry).
    {
        "url": "https://timeout.com/naples/restaurants/best-restaurants-in-naples",
        "city": "Naples",
        "source": "Time Out — Best Restaurants in Naples",
    },
    # Both URLs surfaced directly in WebSearch results' structured links,
    # 2026-12-12 — daily-discovery scheduled search, added at user request
    # 2026-12-14. Single-city guides adding a second, independent source for
    # two cities that otherwise rely on just one (Seattle: Resy's hit-list;
    # San Francisco: Eater SF's 2026 guide is older than these 2026 openings).
    {
        "url": "https://www.theinfatuation.com/seattle/guides/best-new-restaurants-seattle-2026",
        "city": "Seattle",
        "source": "The Infatuation — Best New Restaurants in Seattle 2026",
    },
    {
        "url": "https://sfstandard.com/food-drink/best-new-restaurants-san-francisco-2026/",
        "city": "San Francisco",
        "source": "SF Standard — Best New Restaurants in San Francisco 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-12-22 — added at user request after verifying Casa 201 (a
    # Michelin-starred restaurant in Rio's Jardim Botânico) is real via
    # Michelin/World's 50 Best/Time Out. Brazil had zero coverage anywhere
    # in this file before this — new country.
    {
        "url": "https://www.timeout.com/rio-de-janeiro/restaurants/best-restaurants-in-rio-de-janeiro",
        "city": "Rio de Janeiro",
        "source": "Time Out — Best Restaurants in Rio de Janeiro",
    },
    # 2026-12-22 batch: the 21 guides from the weekly discovery runs of
    # 2026-12-14 and 2026-12-21 plus 11 older candidates, all approved by
    # VP ("Ingest all"). The older 11 are current replacements found by web
    # search on 2026-12-22, since the original links were lost. Single-city
    # guides here; multi-city ones (Taiwan, Hawaii, Michelin regional
    # editions) are in WORLD_ARTICLES. Run on their own with
    # INGEST_SOURCE_FILTER (see api/ingest/run-now.txt) to stay at ~$25-35.
    {
        "url": "https://www.timeout.com/prague/restaurants/best-restaurants-in-prague",
        "city": "Prague",
        "source": "Time Out — Best Restaurants in Prague",
    },
    {
        "url": "https://www.timeout.com/marrakech/restaurants/best-restaurants-in-marrakech",
        "city": "Marrakech",
        "source": "Time Out — Best Restaurants in Marrakech",
    },
    {
        "url": "https://theinfatuation.com/oaxaca/guides/best-restaurants-oaxaca",
        "city": "Oaxaca",
        "source": "The Infatuation — Best Restaurants in Oaxaca",
    },
    # Organised by genre rather than a ranked list.
    {
        "url": "https://www.timeout.com/osaka/restaurants/must-go-restaurants-by-genre",
        "city": "Osaka",
        "source": "Time Out — Must-Go Osaka Restaurants by Genre",
    },
    # Time Out has two Hong Kong URLs; this one is the current 50-restaurant
    # list (Sept 2025). The other (best-restaurants-hong-kong) now serves a
    # single-restaurant review.
    {
        "url": "https://www.timeout.com/hong-kong/restaurants/best-hong-kong-restaurants",
        "city": "Hong Kong",
        "source": "Time Out — The 50 Best Restaurants in Hong Kong",
    },
    {
        "url": "https://www.timeout.com/berlin/en/restaurants/best-restaurants-in-berlin",
        "city": "Berlin",
        "source": "Time Out — Best Restaurants in Berlin",
    },
    {
        "url": "https://www.theinfatuation.com/madrid/guides/best-madrid-restaurants",
        "city": "Madrid",
        "source": "The Infatuation — Best Restaurants in Madrid",
    },
    {
        "url": "https://theinfatuation.com/buenos-aires/guides/best-restaurants-buenos-aires",
        "city": "Buenos Aires",
        "source": "The Infatuation — Best Restaurants in Buenos Aires",
    },
    {
        "url": "https://www.timeout.com/cape-town/restaurants/best-restaurants-in-cape-town",
        "city": "Cape Town",
        "source": "Time Out — Best Restaurants in Cape Town",
    },
    {
        "url": "https://www.timeout.com/copenhagen/restaurants/best-restaurants-in-copenhagen",
        "city": "Copenhagen",
        "source": "Time Out — Best Restaurants in Copenhagen",
    },
    # Chef Fatih Tutak's picks (Aug 2026). Time Out Istanbul's list is from
    # 2019, so skipped.
    {
        "url": "https://www.the50.com/stories/News/fatih-tutak-best-istanbul-restaurants.html",
        "city": "Istanbul",
        "source": "World's 50 Best — Fatih Tutak's Best Istanbul Restaurants",
    },
    {
        "url": "https://www.timeout.com/stockholm/restaurants/best-restaurants-in-stockholm",
        "city": "Stockholm",
        "source": "Time Out — Best Restaurants in Stockholm",
    },
    # Fine dining only (Time Out Israel, English, updated Jan 2026).
    {
        "url": "https://timeout.co.il/26-most-recommended-fine-dining-restaurants-in-tel-aviv/",
        "city": "Tel Aviv",
        "source": "Time Out Israel — Most Recommended Fine Dining in Tel Aviv",
    },
    {
        "url": "https://www.timeout.com/porto/restaurants/the-best-porto-restaurants",
        "city": "Porto",
        "source": "Time Out — Best Restaurants in Porto",
    },
    {
        "url": "https://www.michelin.com/en/publications/products-and-services/the-michelin-guide-2026-toronto",
        "city": "Toronto",
        "source": "MICHELIN Guide — Toronto 2026",
    },
    {
        "url": "https://blog.resy.com/2026/12/houston-restaurants-2026/",
        "city": "Houston",
        "source": "Resy — Houston Restaurants 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-12-23 — added at user request after Muse recommended Jazzatlán
    # Capital and Parker & Lenox for a Roma Norte trip, which turned up
    # neither venue (confirmed real via Time Out Mexico, Mexico News Daily,
    # Culture Trip, CDMX Secreta and the city's own tourism site) — Mexico
    # City had no dedicated live-music source at all before this, only
    # food ones, so music picks there were 100% live Gemini guesswork.
    # "kind": "music" tags these for the Music tab, not Food (first
    # single-city ARTICLES entry to use `kind` — see pipeline.ingest_article
    # and extract.extract_venues_from_article).
    {
        "url": "https://www.timeoutmexico.mx/ciudad-de-mexico/musica/10-lugares-con-musica-en-vivo-que-debes-conocer",
        "city": "Mexico City",
        "source": "Time Out Mexico — 10 Live Music Venues in CDMX",
        "kind": "music",
    },
]

# Same manual-vetting principle as ARTICLES above, but for a multi-city
# "World's 50 Best Restaurants" / "Top 100 Restaurants in the World" style
# list, spanning many cities and countries in one article — no `city`
# field here, since each extracted venue carries its own (see
# extract.extract_world_venues / pipeline.ingest_world_article).
WORLD_ARTICLES = [
    # URL confirmed live via web search, 2026-09-20. Shows the current
    # standing list — the 2026 rankings aren't announced until Nov 4 in
    # Lima, so this is last year's edition until then, still real content.
    {
        "url": "https://www.theworlds50best.com/restaurants/best-in-the-world/list/1-50",
        "source": "The World's 50 Best Restaurants",
    },
    # URL confirmed live by user in their own browser, 2026-09-20 (this
    # sandbox's tools can't reach cntraveler.com at all — same reason
    # noted for the Eater SF entry in ARTICLES above).
    {
        "url": "https://www.cntraveler.com/story/best-new-restaurants-in-the-world-hot-list-2026",
        "source": "Condé Nast Traveler — The Hot List 2026",
    },
    # URL surfaced directly in web search results (not a guess, unlike the
    # Eater/CNT entries above) and confirmed live by user in their own
    # browser, 2026-09-27 — this sandbox's tools can't reach laliste.com
    # either. La Liste ranks its Top 1000 by analyzing 1,100+ international
    # press/guide/platform sources, distinct methodology from World's 50
    # Best's own panel voting and CNT's editorial picks — a third real,
    # independent source, not a repeat of the same two lists' restaurants.
    {
        "url": "https://www.laliste.com/lists/top-1000-restaurants",
        "source": "La Liste — Top 1000 Restaurants",
    },
    # URL confirmed live by user directly, 2026-09-27, found browsing Food &
    # Wine's Global Tastemakers hub. Small (3 restaurants) but a strong fit:
    # Padma Lakshmi is already one of this app's own real favorite-chef
    # picks (see FavoriteChefs.jsx), and this is a multi-city Indian-food
    # list from her personally — directly relevant to the Indian-cuisine
    # thinness already found and fixed once for New York specifically.
    {
        "url": "https://www.foodandwine.com/padma-lakshmi-favorite-indian-restaurants-11958093",
        "source": "Food & Wine — Padma Lakshmi's Favorite Indian Restaurants",
    },
    # URL confirmed live by user directly, 2026-09-27. Food & Wine's annual
    # "Best New Chefs" — profiles span chefs across different US cities, so
    # this is multi-city like the others above, not single-city.
    {
        "url": "https://www.foodandwine.com/bnc-chefs-11723569/",
        "source": "Food & Wine — Best New Chefs",
    },
    # URL confirmed live by user directly, 2026-09-27 — a direct-fit
    # multi-city "world's best" style list, same pattern as World's 50
    # Best/CNT Hot List/La Liste above, just a different publication's take.
    {
        "url": "https://www.foodandwine.com/top-international-restaurants-2026-11916852",
        "source": "Food & Wine — Top International Restaurants 2026",
    },
    # URL confirmed live by user directly, 2026-09-27 — the US-focused
    # sibling list to Top International Restaurants above, same publication.
    {
        "url": "https://www.foodandwine.com/top-united-states-restaurants-2026-11919583",
        "source": "Food & Wine — Top United States Restaurants 2026",
    },
    # All three URLs below confirmed live by user in their own browser,
    # 2026-10-03 (this sandbox's WebFetch is blocked for jamesbeard.org and
    # guide.michelin.com too). Added at the user's explicit request to pull
    # in Michelin-starred/recognized and James Beard winners specifically —
    # a different, independent-expert-panel kind of signal than the
    # critic/editorial "best of" lists already in this file.
    {
        "url": "https://www.jamesbeard.org/stories/james-beard-award-winners-2026",
        "source": "James Beard Foundation — 2026 Award Winners",
    },
    {
        "url": "https://guide.michelin.com/us/en/article/michelin-guide-ceremony/guide-michelin-california",
        "source": "MICHELIN Guide — California 2026 (83 Starred Restaurants)",
    },
    {
        "url": "https://guide.michelin.com/gb/en/article/michelin-guide-ceremony/every-michelin-star-restaurant-in-great-britain-ireland",
        "source": "MICHELIN Guide — Great Britain & Ireland 2026",
    },
    # URL confirmed live by user in their own browser, 2026-10-04. Multi-city
    # — 62 new stars across France (Paris, Reims, Langres, Savoie, etc.).
    {
        "url": "https://guide.michelin.com/us/en/article/news-and-views/michelin-starred-restaurants-france-new",
        "source": "MICHELIN Guide — New Starred Restaurants in France 2026",
    },
    # URL confirmed live by user in their own browser, 2026-10-05. A new
    # country, not just depth on an existing one — multi-city (Barcelona,
    # Madrid, Málaga, San Sebastián, and more), 307 starred restaurants.
    {
        "url": "https://guide.michelin.com/us/en/article/michelin-guide-ceremony/all-michelin-star-restaurants-in-spain-2026-the-full-list",
        "source": "MICHELIN Guide — All Starred Restaurants in Spain 2026",
    },
    # URL confirmed live by user in their own browser, 2026-10-07 — the
    # North America regional edition of theworlds50best.com's restaurant
    # list already above, a different panel vote than the global one
    # (Smyth in Chicago is #1 regionally). Real credential-badge candidates:
    # ranked restaurants in Chicago, Montréal, New Orleans and more.
    {
        "url": "https://www.theworlds50best.com/restaurants/best-in-north-america/index.html",
        "source": "North America's 50 Best Restaurants 2026",
    },
    # URL confirmed live by user in their own browser, 2026-10-07 — the
    # bars sibling of the restaurant list above, same site, same North
    # America regional edition (Sip & Guzzle, NYC, is #1). First bar
    # source ingest_world_article can actually handle correctly: `kind`
    # tags these as type "bar", not "food" — see pipeline.ingest_world_
    # article and _TYPE_BY_KIND.
    {
        "url": "https://www.theworlds50best.com/bars/best-in-north-america/index.html",
        "source": "North America's 50 Best Bars 2026",
        "kind": "bar",
    },
    # Surfaced by the daily discovery routine (2026-10-12 through 10-15),
    # verified via WebSearch structured-link hits, added directly at the
    # user's request (2026-10-16) — same provenance note as the ARTICLES
    # block above. Three other candidates found the same week were skipped
    # as duplicates of sources already in this file: MICHELIN France &
    # Monaco 2026 and MICHELIN Great Britain & Ireland 2026 (both re-covering
    # events already ingested above under different URLs/outlets), and
    # World's 50 Best North America 2026 (literally the same list already
    # above). The daily routine's exclusion list is hand-maintained from
    # chat history rather than checked against this file directly, which is
    # how these slipped through — worth having future runs grep this file
    # instead of trusting a manually-copied list.
    {
        "url": "https://guide.michelin.com/it/it/notizia/michelin-guide-ceremony/le-nuove-stelle-di-citta-illuminano-roma-milano-napoli-e-firenze",
        "source": "MICHELIN Guide — Italy 2026 (Rome, Milan, Naples, Florence)",
    },
    {
        "url": "https://www.timeout.com/asia/news/these-are-asias-top-food-cities-for-2026-020126",
        "source": "Time Out Asia — Top Food Cities 2026",
    },
    # Global companion to the Asia edition above — same Time Out series,
    # worldwide instead of regional (built with Intrepid Travel from a
    # 24,000-local survey). Surfaced by the daily discovery routine
    # (2026-10-27), added at the user's request same day.
    {
        "url": "https://www.timeout.com/uk/travel/worlds-best-cities-for-food-2026",
        "source": "Time Out — World's Best Cities for Food 2026",
    },
    {
        "url": "https://www.winespectator.com/articles/wine-spectator-restaurant-awards-reveal-2026",
        "source": "Wine Spectator — 2026 Restaurant Awards Reveal",
    },
    {
        "url": "https://www.winespectator.com/articles/latest-greatest-best-new-wine-restaurants-guide-2026",
        "source": "Wine Spectator — Latest & Greatest New Restaurants 2026",
    },
    {
        "url": "https://www.theworlds50best.com/stories/News/menas-50-best-restaurants-2026-highlights.html",
        "source": "World's 50 Best — MENA 2026 Highlights",
    },
    # The full ranked 1-50 list, not just the highlights page above — same
    # highlights+full-list pairing already kept for Asia's bars elsewhere
    # in this file. Surfaced by the daily discovery routine (2026-10-27),
    # added at the user's request same day.
    {
        "url": "https://www.theworlds50best.com/stories/News/menas-50-best-restaurants-2026-1-50-list.html",
        "source": "World's 50 Best — MENA 2026 Full List",
    },
    # New country — Vietnam isn't in CITY_COUNTRIES or any other
    # WORLD_ARTICLES entry (Hanoi, Ho Chi Minh City, Da Nang; 193
    # establishments). Surfaced by the daily discovery routine
    # (2026-10-27), added at the user's request same day.
    {
        "url": "https://guide.michelin.com/en/article/michelin-guide-ceremony/michelin-guide-vietnam-2026",
        "source": "MICHELIN Guide — Vietnam 2026",
    },
    {
        "url": "https://www.timeout.com/usa/news/these-are-the-best-new-restaurants-of-2026-according-to-yelpand-no-1-definitely-surprised-us-092926",
        "source": "Time Out USA — Best New Restaurants of 2026 (Yelp-sourced)",
    },
    # Also fills the "Hong Kong" slot from the city-expansion research pass
    # — the only Hong Kong source found there (a 2023-dated Resy Hit List)
    # was too stale by this file's normal standard, so this is used instead.
    {
        "url": "https://guide.michelin.com/hk/zh_HK/event/michelin-guide-ceremony-hong-kong-macau-2026",
        "source": "MICHELIN Guide — Hong Kong & Macau 2026",
    },
    # Surfaced by the daily discovery routine (2026-10-16/10-17), verified
    # via WebSearch structured-link hits, added at the user's request
    # (2026-10-17).
    {
        "url": "https://www.theworlds50best.com/asia/en/",
        "source": "World's 50 Best — Asia 2026",
    },
    {
        "url": "https://guide.michelin.com/jp/en/article/michelin-guide-ceremony/full-list-michelin-stars-michelin-guide-thailand-2026",
        "source": "MICHELIN Guide — Thailand 2026",
    },
    # The *global* bars ranking — only the North America regional edition
    # (above) was in before this. Different panel/scope, not a repeat.
    {
        "url": "https://www.timeout.com/newyork/news/these-4-nyc-bars-were-the-only-u-s-spots-to-make-the-worlds-best-bars-2026-list-100826",
        "source": "The World's 50 Best Bars 2026 (Global)",
        "kind": "bar",
    },
    {
        "url": "https://www.timeout.com/newyork/news/four-nyc-restaurants-were-just-named-among-the-countrys-best-according-to-the-new-york-times-091526",
        "source": "The New York Times — America's 50 Favorite Restaurants 2026",
    },
    # Destination-level list, distinct from CNT's Hot List (new-openings)
    # already above.
    {
        "url": "https://timeout.com/news/the-worlds-best-food-destinations-for-2026-travel-have-been-crowned-121925",
        "source": "Condé Nast Traveler — Best Places to Eat in 2026",
    },
    # Surfaced by the daily discovery routine (2026-10-18 through 10-21),
    # verified via WebSearch structured-link hits, added at the user's
    # request (2026-10-21).
    {
        "url": "https://www.theworlds50best.com/latinamerica/en/list/1-50",
        "source": "Latin America's 50 Best Restaurants 2026",
    },
    # Two distinct Asia bars pages — a "Destination Awards" sub-page
    # (country/city-level winners) and the main top-50 ranked list — kept
    # as two sources since they're different page content, not the same
    # list twice, same reasoning as keeping NA bars and Global bars as
    # separate entries above.
    {
        "url": "https://www.theworlds50best.com/bars/best-in-asia/awards/destination-awards.html",
        "source": "Asia's 50 Best Bars 2026 — Destination Awards",
        "kind": "bar",
    },
    {
        "url": "https://www.theworlds50best.com/bars/best-in-asia/list/1-50",
        "source": "Asia's 50 Best Bars 2026",
        "kind": "bar",
    },
    # New country — Austria/Vienna wasn't in CITY_COUNTRIES or any prior
    # WORLD_ARTICLES entry before this.
    {
        "url": "https://guide.michelin.com/at/en/article/michelin-guide-ceremony/all-starred-restaurants---michelin-guide-austria-2026",
        "source": "MICHELIN Guide — Austria 2026",
    },
    # Two Australia-wide sources (new country) — an annual awards piece and
    # a companion ongoing best-restaurants guide, different content, same
    # reasoning as keeping multiple sources per city/country elsewhere.
    {
        "url": "https://www.gourmettraveller.com.au/dining-out/restaurant-awards-winners-2026/",
        "source": "Gourmet Traveller — Restaurant Awards 2026",
    },
    {
        "url": "https://gourmettraveller.com.au/dining-out/restaurant-guide/best-restaurants-australia-21192/",
        "source": "Gourmet Traveller — Best Restaurants Australia",
    },
    # New country — Canada wasn't in CITY_COUNTRIES or any prior
    # WORLD_ARTICLES entry before this; spans Toronto, Montreal, Vancouver,
    # Calgary, Edmonton, Winnipeg.
    {
        "url": "https://www.aircanada.com/media/air-canada-unveils-top-30-contenders-for-2026-best-new-restaurants-and-marks-25-years-of-food-worth-flying-for/",
        "source": "Air Canada enRoute — Best New Restaurants 2026",
    },
    # Surfaced by the daily discovery routine (2026-10-22), verified via
    # WebSearch structured-link hits, added at the user's request
    # (2026-10-23).
    {
        "url": "https://www.theworlds50best.com/stories/News/europes-50-best-bars-2026-the-list.html",
        "source": "Europe's 50 Best Bars 2026",
        "kind": "bar",
    },
    # Portugal was previously only reachable via the single-city Time Out
    # Lisbon entry in ARTICLES — this is the first country-level source.
    {
        "url": "https://guide.michelin.com/en/article/michelin-guide-ceremony/All%20MICHELIN-Starred%20Restaurants%20in%20Portugal%202026",
        "source": "MICHELIN Guide — Portugal 2026",
    },
    # Surfaced by the daily discovery routine (2026-10-24, with the primary
    # guide.michelin.com URLs only becoming searchable that day — the prior
    # day's pass found the same two stories but only secondary press
    # coverage), added at the user's request (2026-10-25). Both new
    # countries — UAE and Germany had no prior coverage here at all (only
    # neighboring Austria existed for the latter).
    {
        "url": "https://guide.michelin.com/ae-du/en/article/michelin-guide-ceremony/michelin-guide-restaurant-ceremony-dubai-highlights-2026",
        "source": "MICHELIN Guide — Dubai 2026 Ceremony Highlights",
    },
    {
        "url": "https://guide.michelin.com/ae-du/en/article/michelin-guide-ceremony/full-list-michelin-guide-dubai-selection",
        "source": "MICHELIN Guide — Dubai 2026 Full Selection",
    },
    {
        "url": "https://guide.michelin.com/en/article/michelin-guide-ceremony/the-michelin-guide-germany-2026-is-out",
        "source": "MICHELIN Guide — Germany 2026",
    },
    # All three below surfaced by the daily discovery routine (2026-10-27/
    # 28), verified via WebSearch structured-link hits, added at the
    # user's request (2026-10-29).
    #
    # Ranks 51-100, distinct restaurants from the existing top-50/MENA
    # entries already here — genuinely new content, not a duplicate.
    {
        "url": "https://www.timeout.com/news/the-extended-list-of-the-worlds-50-best-restaurants-in-2026-has-landed-102326",
        "source": "Time Out — World's 50 Best Restaurants 2026 Extended List (51-100)",
    },
    # Multi-city within Texas (Houston/Dallas/Austin + 2 new cities, San
    # Antonio and Paris TX) — regional, not global, but the same
    # multi-city-in-one-article shape as the other WORLD_ARTICLES entries,
    # so it needs the same per-venue city extraction.
    {
        "url": "https://www.texasmonthly.com/food/best-new-restaurants-2026/",
        "source": "Texas Monthly — Best New Texas Restaurants 2026",
    },
    # Entirely new geography — Denmark, Sweden, Norway, Finland, and
    # Iceland had zero prior coverage anywhere in this file.
    {
        "url": "https://guide.michelin.com/en/article/michelin-guide-ceremony/michelin-guide-nordic-denmark-finland-iceland-norway-sweden-2026-new-stars-bib-gourmands-special-awards",
        "source": "MICHELIN Guide — Nordic Countries 2026",
    },
    # Surfaced by the daily discovery routine (2026-10-29) — flagged
    # unverified (this sandbox's WebFetch can't reach bonappetit.com, and
    # the URL only appeared in WebSearch prose, not a structured link) —
    # confirmed working by the user in their own browser before being
    # added, same bar every other source here has to clear. 19 restaurants
    # across many US cities (LA, SF, Philadelphia, Houston, Austin,
    # Manhattan, Santa Fe, ...), genuinely new publication — not in this
    # file at all otherwise.
    {
        "url": "https://www.bonappetit.com/story/best-new-restaurants-2026",
        "source": "Bon Appétit — Best New Restaurants of 2026",
    },
    # Moved here from ARTICLES (confirmed live, 2026-10-30): both were
    # configured as single-city "Mumbai" entries, but are actually
    # national Indian rankings — the Esquire India piece is explicitly
    # titled "...Mumbai, Delhi, Bengaluru or Goa..." and even the
    # Mumbai-framed Free Press Journal piece's "top 3" included a
    # Himachal Pradesh venue (NAAR, #1 overall). ingest_article (ARTICLES'
    # extraction path) stamps every extracted venue with the one city
    # it's given, regardless of the venue's real location — so every
    # non-Mumbai venue from these two was getting bucketed into the
    # Mumbai Firestore doc, and would have shown up as a Mumbai
    # recommendation. ingest_world_article (this list's path) extracts
    # each venue's own real city instead, same as Texas Monthly/MENA
    # above.
    {
        "url": "https://www.esquireindia.co.in/food-and-drinks/what-to-eat/indias-best-restaurants-in-2026-mumbai-delhi-bengaluru-or-goa-who-dominates-the-rankings",
        "source": "Esquire India — India's Best Restaurants in 2026",
    },
    {
        "url": "https://www.freepressjournal.in/lifestyle/mumbai-dominates-indias-50-best-restaurants-list-these-3-eateries-rank-in-top-10",
        "source": "Free Press Journal — Mumbai Dominates India's 50 Best Restaurants",
    },
    # Moved here from ARTICLES (confirmed live, 2026-10-31): configured as
    # a single-city "London" entry, but "Best in the UK" means exactly
    # that — one grounded venue from this exact run was Moor Hall in
    # Ormskirk, Lancashire (near Liverpool), not London. Same bug class,
    # same fix as the two Mumbai entries above.
    {
        "url": "https://www.timeout.com/london/news/38-london-restaurants-have-been-named-the-best-in-the-uk-in-a-prestigious-new-list-and-this-one-ranks-highest-120525",
        "source": "Time Out London — Harden's Guide, Best in the UK",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-02 (this sandbox's tools still can't reach laliste.com
    # directly, confirmed again on this same date — same standing gap
    # noted on the Top 1000 entry above). Explicitly multi-city per the
    # search result itself: names specific venues in Paris, London,
    # Madrid, La Paz, Mumbai, Mexico City, and Tulum — a distinct feature
    # from the Top 1000 ranking already above, not a repeat of it.
    {
        "url": "https://www.laliste.com/awards/special-awards-2026",
        "source": "La Liste — International Special Awards 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-02; laliste.com itself unreachable from this sandbox (see
    # above). Titled as a Seoul feature, but filed here rather than
    # ARTICLES (single fixed city) on the same caution as the Harden's UK
    # entry above and the two Mumbai entries below it: a "Korea Special
    # Awards" program naming it could plausibly also cover Busan, and
    # there's no way to confirm the real per-venue city split without
    # being able to load the page. ingest_world_article extracts each
    # venue's own real city instead of trusting the headline's framing.
    {
        "url": "https://www.laliste.com/news/la-liste-korea-special-awards-seouls-culinary-ascension",
        "source": "La Liste — Korea Special Awards: Seoul's Culinary Ascension",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-02; laliste.com itself unreachable from this sandbox (see
    # above). A national awards ceremony, not a single-city guide — same
    # reasoning as the MICHELIN country-wide ceremony entries elsewhere in
    # this list: Japan's major dining cities (Tokyo, Osaka, Kyoto) are all
    # plausible winners at a national ceremony, so this is filed here
    # rather than assumed Tokyo-only.
    {
        "url": "https://www.laliste.com/news/la-liste-japan-awards-ceremony-2025",
        "source": "La Liste — Japan Awards Ceremony 2025",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-03 (official michelin.com press release; michelin.com is
    # unreachable from this sandbox's WebFetch, same standing gap as
    # laliste.com above — confirmed by two independent search result sets).
    # Multi-city regional ceremony (Oct 21, 2026, 2nd annual American South
    # edition): New Orleans, Atlanta, Nashville, and several cities with no
    # prior coverage anywhere in this file — Charlotte, Raleigh, Memphis,
    # Knoxville, Greenville, Asheville (see new CITY_COUNTRIES entries
    # below). 266 restaurants, 44 cuisine types, 3 new one-star restaurants.
    {
        "url": "https://www.michelin.com/en/publications/products-and-services/new-michelin-starred-restaurants-shine-across-the-american-south",
        "source": "MICHELIN Guide — American South 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-03 (official michelin.com press release; same reachability
    # caveat as the American South entry above — corroborated by secondary
    # Greek press: travel.gr, GreekCityTimes, GreekReporter, all reporting
    # the same Oct 20, 2026 ceremony). A new country — Greece has no prior
    # coverage anywhere in this file (see new CITY_COUNTRIES entries
    # below). Athens (38 of 62 restaurants), plus first-time inclusion of
    # Santorini and Thessaloniki; Lycabettus (Santorini) debuted directly
    # at two stars.
    {
        "url": "https://www.michelin.com/en/publications/products-and-services/the-michelin-guide-athens-thessaloniki-santorini-2027",
        "source": "MICHELIN Guide — Athens, Thessaloniki & Santorini 2027",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-04 — daily-discovery scheduled search. Toronto is already in
    # CITY_COUNTRIES but only had the Canada-wide "100 Best" article above;
    # this is its first dedicated single-city guide.
    {
        "url": "https://torontolife.com/deep-dives/these-are-torontos-best-new-restaurants-of-2026/",
        "source": "Toronto Life — Toronto's Best New Restaurants of 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-04 — daily-discovery scheduled search. Montreal is already in
    # CITY_COUNTRIES with no dedicated single-city guide until now; same
    # evergreen timeout.com/<city>/restaurants/best-restaurants-in-<city>
    # pattern already used successfully for Rome, Tokyo, Sydney, etc.
    {
        "url": "https://www.timeout.com/montreal/restaurants/best-restaurants-in-montreal",
        "source": "Time Out Montreal — Best Restaurants in Montreal",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-04 — daily-discovery scheduled search. Distinct venues/angle
    # from the existing NYC URLs above (a "best new restaurants in the
    # world" naming, not a repeat of the "best restaurants in nyc" or
    # "four NYC restaurants" entries already in this list).
    {
        "url": "https://www.timeout.com/newyork/news/these-two-nyc-spots-were-just-named-the-best-new-restaurants-in-the-world-042525",
        "source": "Time Out New York — Two NYC Spots Named Best New Restaurants in the World",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-05 — daily-discovery scheduled search. A multi-city
    # overview naming several "food destination" cities for 2026, not a
    # single venue list — filed here rather than guessed into any one
    # configured city.
    {
        "url": "https://timeout.com/news/the-best-food-destinations-for-2026-named-by-the-michelin-guide-011226",
        "source": "Time Out — Best Food Destinations for 2026, Named by the Michelin Guide",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-06 — daily-discovery scheduled search. The 2026 North
    # America ranking reveal (a Chicago restaurant took #1) — distinct
    # from the generic theworlds50best.com/restaurants/best-in-north-
    # america/index.html already above, which is an evergreen index page,
    # not this dated reveal article. Spans many North American cities, so
    # filed here rather than tagged to any one of them.
    {
        "url": "https://www.timeout.com/usa/news/here-are-the-50-best-restaurants-in-north-america-052926",
        "source": "Time Out — 50 Best Restaurants in North America 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-06 — daily-discovery scheduled search. Asia's 50 Best 2026
    # full reveal (Hong Kong's The Chairman #1 and Wing #2; Gaggan #3
    # Thailand; Mingles #4 Korea; Nusara #5) — touches several configured
    # cities at once (Bangkok, Seoul, Mumbai, Singapore), so filed here
    # rather than any one of them. See the separate Singapore-angle
    # ARTICLES entry above for that city's own dedicated coverage of the
    # same ranking.
    {
        "url": "https://www.timeout.com/asia/news/asias-50-best-restaurants-2026-are-out-and-hong-kong-just-took-the-top-two-spots-032626",
        "source": "Time Out Asia — Asia's 50 Best Restaurants 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-06 — daily-discovery scheduled search. Covers both
    # Charlotte and Raleigh's 2026 Michelin honors in one piece — two
    # distinct cities, so filed here rather than tagged to either one
    # (same reasoning as every other multi-city regional ceremony piece
    # in this list, e.g. the MICHELIN American South entry below).
    {
        "url": "https://www.axios.com/local/charlotte/2026/10/22/north-carolina-michelin-stars-bib-gourmand-restaurants",
        "source": "Axios — Charlotte and Triangle (Raleigh) 2026 Michelin Honors",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-07 — daily-discovery scheduled search. The main World's 50
    # Best Restaurants 2026 ranking (1-50) — note this is a different URL
    # path than the theworlds50best.com/restaurants/best-in-the-world/
    # list/1-50 entry already above; could turn out to be the same
    # current ranking under a different path, in which case this mostly
    # no-ops against venues already grounded from that one, not a
    # meaningful extra cost either way.
    {
        "url": "https://www.theworlds50best.com/list/1-50",
        "source": "The World's 50 Best Restaurants 2026 (list/1-50)",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-07 — daily-discovery scheduled search. The actual Condé
    # Nast Traveller-affiliated India awards source (distinct from the
    # Esquire India / Free Press Journal / Outlook Traveller India-wide
    # roundups already above) — Mumbai is heavily represented (13
    # entries, including the top-3 finishers), but this spans India-wide
    # like those, so filed here for the same reason they are.
    {
        "url": "https://www.district.in/blog/conde-nast-district-top-restaurants-awards-2026",
        "source": "Condé Nast Traveller x District — India's Top 50 Restaurants Awards 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-07 — daily-discovery scheduled search. Time Out reporting
    # Food & Wine's 2026 Global Tastemakers ranking (Ikoyi #1 London,
    # Maido #2 Lima, Ciel Dining #3) — spans multiple countries, distinct
    # slug/topic from the other Time Out world-best-restaurants entries
    # already in this list.
    {
        "url": "https://timeout.com/news/the-worlds-best-restaurants-have-been-named-for-2026-042226",
        "source": "Time Out — Food & Wine's 2026 Global Tastemakers",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-11 — daily-discovery scheduled search, added at user request
    # 2026-11-12. 25 breakout new openings across 22 cities (eligibility
    # window Oct 2025-Oct 2026) — The Infatuation had no source anywhere in
    # this file before this.
    {
        "url": "https://www.theinfatuation.com/all/guides/best-new-restaurants-america-2026",
        "source": "The Infatuation — America's Best New Restaurants of 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-13 — daily-discovery scheduled search, added at user request
    # 2026-11-15. Published Nov 4 2026 from 11M+ verified diner reviews —
    # no OpenTable source exists anywhere in this file before this.
    {
        "url": "https://www.opentable.com/blog/?p=153397",
        "source": "OpenTable — Top 100 Restaurants in America 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-13 — daily-discovery scheduled search, added at user request
    # 2026-11-15. World fine-dining top 25 (Fogón Asado Buenos Aires #1,
    # KOMA Singapore #2) plus a separate US fine-dining top 25 — no
    # Tripadvisor source exists anywhere in this file before this.
    {
        "url": "https://tripadvisor.com/TravelersChoice-Restaurants-m33202",
        "source": "Tripadvisor — Travelers' Choice Best of the Best Restaurants 2026",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-25 — daily-discovery scheduled search, added at user request
    # 2026-11-26. Poland's first-ever nationwide MICHELIN Guide (May 2026
    # ceremony in Kraków) — spans multiple Polish cities (Kraków's
    # Bottiglieria 1881, Warsaw entries, etc.), so filed here rather than
    # tagged to one city. New country, no prior coverage.
    {
        "url": "https://guide.michelin.com/pl/en/article/michelin-guide-ceremony/the-full-list-of-michelin-star-restaurants-in-poland",
        "source": "MICHELIN Guide — Full List of Michelin Star Restaurants in Poland",
    },
    # URL surfaced directly in a WebSearch result's structured links,
    # 2026-11-28 — daily-discovery scheduled search, added at user request
    # same day. Michelin's first-ever Southwest Edition (Nevada, Arizona,
    # New Mexico, Utah), revealed Aug 2026 — spans multiple states/cities
    # (4 Las Vegas restaurants starred, Joël Robuchon at MGM Grand the
    # region's only 2-star, plus entries in Arizona/New Mexico/Utah), so
    # filed here rather than tagged to one city. Complements Phoenix's
    # existing Infatuation source and Las Vegas's existing Time Out one.
    {
        "url": "https://www.michelin.com/publications/produits-et-services/le-guide-michelin-premiere-selection-restaurants-sud-ouest-americain",
        "source": "MICHELIN Guide — First Selection of Southwest American Restaurants",
    },
    # All three URLs below surfaced directly in WebSearch results' structured
    # links, 2026-12-12 — daily-discovery scheduled search, added at user
    # request 2026-12-14.
    #
    # The 51-100 tier is a distinct set of restaurants/cities from the
    # top-50 World's 50 Best entry already above — not a repeat.
    {
        "url": "https://www.timeout.com/news/the-extended-list-of-the-worlds-50-best-restaurants-in-2026-has-landed-102326",
        "source": "Time Out — The World's 50 Best Restaurants 2026, Extended 51-100 List",
    },
    # One pick per all 50 US states — likely to surface venues in cities
    # with thin or no coverage elsewhere in this file.
    {
        "url": "https://www.tastingtable.com/2309255/best-new-restaurant-every-state-2026/",
        "source": "Tasting Table — Every State's Best New Restaurant of 2026",
    },
    # National list ranked by Yelp's own review data — a different selection
    # methodology than the editorial (Eater/Infatuation/Resy/Michelin) and
    # panel-voted (World's 50 Best) sources already in this file.
    {
        "url": "https://www.yelp.com/article/best-new-restaurants-of-2026",
        "source": "Yelp — Best New Restaurants of 2026",
    },
    # 2026-12-22 batch (see the matching note at the end of ARTICLES):
    # the multi-city guides. Optional "countries" keeps a regional guide to
    # its own area (see pipeline.ingest_world_article and
    # _purge_out_of_area below).
    {
        "url": "https://guide.michelin.com/tw/en/article/dining-out/best-new-restaurants-in-taiwan-2026",
        "source": "MICHELIN Guide — Best New Restaurants in Taiwan 2026",
        "countries": ["Taiwan"],
    },
    # Honolulu Magazine's 2026 Hale ʻAina winners as listed on OpenTable
    # (bookable ones only, ~57, mostly Oahu plus Maui, Big Island, Kauai).
    # Honolulu Magazine's own page wouldn't load from here.
    {
        "url": "https://www.opentable.com/lists/hale-aina-awards",
        "source": "Honolulu Magazine Hale ʻAina Awards 2026 (OpenTable)",
        "countries": ["USA"],
    },
    {
        "url": "https://www.michelin.com/en/publications/products-and-services/michelin-guide-shanghai-jiangsu-zhejiang",
        "source": "MICHELIN Guide — Shanghai, Jiangsu & Zhejiang 2026",
        "countries": ["China"],
    },
    # The 2027 edition. The 2026 Beijing article stays in ARTICLES; venues
    # in both just merge by name.
    {
        "url": "https://www.michelin.com/en/publications/products-and-services/michelin-guide-unveils-the-2027-beijing-tianjin-selection",
        "source": "MICHELIN Guide — Beijing & Tianjin 2027",
        "countries": ["China"],
    },
    {
        "url": "https://www.michelin.com/en/publications/products-and-services/the-new-michelin-guide-rio-de-janeiro-sao-paulo-2026",
        "source": "MICHELIN Guide — Rio de Janeiro & São Paulo 2026",
        "countries": ["Brazil"],
    },
]

# city -> country, so places.find_place can reject a same-named result in
# the wrong country entirely (confirmed live: a Tokyo candidate named "Le"
# grounded to a result in India before this check existed). Keyed by city
# name rather than repeated on every VIDEOS entry above.
CITY_COUNTRIES = {
    "Lisbon": "Portugal",
    "Mumbai": "India",
    "New York": "USA",
    "Paris": "France",
    "Rome": "Italy",
    "Chicago": "USA",
    "Los Angeles": "USA",
    "London": "United Kingdom",
    "Tokyo": "Japan",
    "Mexico City": "Mexico",
    "Bangkok": "Thailand",
    "Seoul": "South Korea",
    "San Francisco": "USA",
    "Dallas": "USA",
    "Miami": "USA",
    "Las Vegas": "USA",
    "New Delhi": "India",
    "Boston": "USA",
    "Lima": "Peru",
    "Barcelona": "Spain",
    "Helsinki": "Finland",
    "Melbourne": "Australia",
    "Singapore": "Singapore",
    "Philadelphia": "USA",
    "New Orleans": "USA",
    "Sydney": "Australia",
    "Austin": "USA",
    "Seattle": "USA",
    "Washington DC": "USA",
    "Nashville": "USA",
    "Atlanta": "USA",
    "Houston": "USA",
    "Portland, OR": "USA",
    "San Diego": "USA",
    "Beijing": "China",
    "San Antonio": "USA",
    # Added with the MICHELIN Guide — American South 2026 WORLD_ARTICLES
    # entry, 2026-11-03 — no prior coverage anywhere in this file before it.
    "Charlotte": "USA",
    "Raleigh": "USA",
    "Memphis": "USA",
    "Knoxville": "USA",
    "Greenville": "USA",
    "Asheville": "USA",
    # Added with the MICHELIN Guide — Athens, Thessaloniki & Santorini 2027
    # WORLD_ARTICLES entry, 2026-11-03 — a new country, no prior coverage.
    "Athens": "Greece",
    "Thessaloniki": "Greece",
    "Santorini": "Greece",
    # New country — Canada has no prior coverage anywhere in this file
    # (see Canada's 100 Best 2026 below).
    "Toronto": "Canada",
    "Vancouver": "Canada",
    "Calgary": "Canada",
    "Montreal": "Canada",
    # Added with the Phoenix ARTICLES entry above, 2026-11-18 — no prior
    # CITY_COUNTRIES entry.
    "Phoenix": "USA",
    # Added with the Amsterdam/Dublin/Budapest/Vienna ARTICLES entries
    # above, 2026-11-23 — new countries, no prior coverage. Edinburgh
    # (UK) and Lyon (France) reuse London's/Paris's existing entries.
    "Amsterdam": "Netherlands",
    "Dublin": "Ireland",
    "Budapest": "Hungary",
    "Vienna": "Austria",
    # Added with the Rio de Janeiro ARTICLES entry above, 2026-12-22 — new
    # country, no prior coverage.
    "Rio de Janeiro": "Brazil",
    # Added with the 2026-12-22 batch. Toronto and Houston were already here.
    "Prague": "Czechia",
    "Marrakech": "Morocco",
    "Oaxaca": "Mexico",
    "Osaka": "Japan",
    "Hong Kong": "Hong Kong",
    "Berlin": "Germany",
    "Madrid": "Spain",
    "Buenos Aires": "Argentina",
    "Cape Town": "South Africa",
    "Copenhagen": "Denmark",
    "Istanbul": "Turkey",
    "Stockholm": "Sweden",
    "Tel Aviv": "Israel",
    "Porto": "Portugal",
}


# Seconds to wait between videos. YouTube rate-limits (sometimes outright
# blocks) an IP that fires many transcript requests back-to-back — this
# spacing is a mitigation, not a guarantee. Override with INGEST_DELAY_SECONDS.
DELAY_SECONDS = float(os.environ.get("INGEST_DELAY_SECONDS", "").strip() or "8")

OUTPUT_FILE = Path(__file__).resolve().parent / "output.json"

# By default a run only processes sources that have never been ingested
# (see INGEST_FULL_REFRESH below for the old everything-every-time
# behavior). INGEST_SOURCE_FILTER is an optional, comma-separated list of
# substrings matched (case-insensitive) against each entry's "source" or
# "url" — set it to deliberately re-run specific sources, even ones already
# ingested, without touching anything else.
INGEST_SOURCE_FILTER = [t.strip().lower() for t in os.environ.get("INGEST_SOURCE_FILTER", "").split(",") if t.strip()]


def _passes_source_filter(entry: dict) -> bool:
    if not INGEST_SOURCE_FILTER:
        return True
    haystack = f"{entry.get('source', '')} {entry.get('url', '')}".lower()
    return any(term in haystack for term in INGEST_SOURCE_FILTER)


# A full run (every source in VIDEOS/ARTICLES/WORLD_ARTICLES, every time)
# re-bills Gemini for all ~200 sources and re-grounds against Places every
# venue last verified more than GROUNDING_REFRESH_DAYS ago — roughly 3,000
# Text Search Enterprise calls, ~$100 a run at Dec 2026 prices. That's what
# the weekly scheduled travel-ingest job used to do. Now a run skips any
# source already ingested (see _already_ingested) and only pays for new
# ones. The cost of that: venues already in Firestore are no longer
# re-checked on a schedule, so a restaurant that closes or moves stays
# listed with its old data until someone runs a full refresh by hand, and
# a source article that later adds entries isn't re-read.
# INGEST_FULL_REFRESH=true restores the full run for that deliberate case.
INGEST_FULL_REFRESH = os.environ.get("INGEST_FULL_REFRESH", "").strip().lower() in ("1", "true", "yes")

# One doc per successfully ingested source, keyed by a hash of its URL or
# video id, so later runs know to skip it.
INGESTED_SOURCES_COLLECTION = "ingested_sources"


def _source_key(entry: dict) -> str:
    """A video's id or an article's URL — the same value the pipeline stamps
    on every venue it produces (source_video_id / source_url)."""
    return entry.get("video_id") or entry.get("url") or ""


def _source_doc_id(key: str) -> str:
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def _already_ingested(db) -> set:
    """Source keys known to have been ingested before. Two signals, unioned:
    the ingested_sources collection this runner writes going forward, and
    the source_url / source_video_id stamped on every venue already in
    Firestore — the second covers every source ingested before the
    collection existed, so the first run after this change doesn't treat the
    whole catalog as new (which would cost exactly the full run this avoids).
    A source whose venues were all later overwritten by a different source
    of the same name can be missed by the second signal and run once more;
    after that the collection records it.
    """
    keys = set()
    for doc in db.collection(INGESTED_SOURCES_COLLECTION).stream():
        key = (doc.to_dict() or {}).get("key")
        if key:
            keys.add(key)
    for doc in db.collection("venues").stream():
        for item in (doc.to_dict() or {}).get("items", []):
            for field in ("source_url", "source_video_id"):
                if item.get(field):
                    keys.add(item[field])
    return keys


def _mark_ingested(db, entry: dict, venue_count: int) -> None:
    """Only called for a source that produced at least one venue. A source
    that produced nothing (a YouTube block, a scrape failure, a page with
    no usable venues) stays unrecorded and is retried next run — usually a
    few cents of Gemini, since nothing grounds."""
    key = _source_key(entry)
    if db is None or not key:
        return
    try:
        db.collection(INGESTED_SOURCES_COLLECTION).document(_source_doc_id(key)).set({
            "key": key,
            "source": entry.get("source", ""),
            "venues": venue_count,
            "ingested_at": time.time(),
        })
    except Exception as exc:
        print(f"  Couldn't record {key} as ingested (it'll be retried next run): {exc}", file=sys.stderr)


def _purge_out_of_area(db) -> None:
    """Removes venues a regional WORLD_ARTICLES guide (one with "countries")
    added outside its own area, e.g. the London restaurant the 2026-12-22
    Michelin Taiwan run picked up before that limit existed. Only items that
    guide itself grounded go: same source_url, its own source label in
    "meta", and an address outside its countries. A venue already listed
    from another source keeps that source's "meta" (see
    ingest_world_article's known-venue path), so it stays. Reads every
    venues doc, writes only the ones that change."""
    limits = {w["url"]: (w["source"], w["countries"]) for w in WORLD_ARTICLES if w.get("countries")}
    if not limits:
        return
    for doc in db.collection("venues").stream():
        data = doc.to_dict() or {}
        items = data.get("items", [])
        keep = []
        for item in items:
            limit = limits.get(item.get("source_url", ""))
            if (limit and item.get("meta") == limit[0]
                    and not any(places._in_target_country(item.get("addr", ""), c) for c in limit[1])):
                print(f"  Removing {item.get('name')!r} from venues/{doc.id}: outside {limit[1]} for {limit[0]}", file=sys.stderr)
                continue
            keep.append(item)
        if len(keep) != len(items):
            try:
                db.collection("venues").document(doc.id).set({**data, "items": keep})
                _stamp_venues_changed(db)
            except Exception as exc:
                print(f"  Couldn't clean venues/{doc.id}: {exc}", file=sys.stderr)


def _stamp_venues_changed(db) -> None:
    """Tells running API instances that venues changed, so they reload
    without waiting for a redeploy (see main._reload_if_ingest_changed)."""
    try:
        db.collection("ingest_meta").document("last_write").set({"at": time.time()})
    except Exception as exc:
        print(f"  Couldn't stamp ingest_meta/last_write (the app shows new venues after its next restart): {exc}", file=sys.stderr)


def _select_sources(entries: list, ingested: set) -> list:
    """What this run processes from one of VIDEOS/ARTICLES/WORLD_ARTICLES.
    An explicit INGEST_SOURCE_FILTER always wins — naming a source means
    you want it run, already ingested or not."""
    if INGEST_SOURCE_FILTER:
        return [e for e in entries if _passes_source_filter(e)]
    if INGEST_FULL_REFRESH:
        return list(entries)
    return [e for e in entries if _source_key(e) not in ingested]


# Confirmed live (2026-10-30): SUPADATA_API_KEY had never been set, and
# scrape_articles.py has no fallback for it (unlike transcripts.py, which
# falls back to a free direct fetch for videos) — so every single
# ARTICLES/WORLD_ARTICLES entry ever ingested has silently produced zero
# venues, while VIDEOS kept working throughout. Confirmed by a real gap:
# Mumbai has 4 VIDEOS entries and 2 ARTICLES entries, but only the video-
# sourced venues ever showed up live. Backfilling means re-running every
# article/world-list source now that a real key is set — re-running videos
# too would just re-pay for YouTube transcripts that already succeeded.
# INGEST_SKIP_VIDEOS=true skips the video loop entirely for that backfill.
INGEST_SKIP_VIDEOS = os.environ.get("INGEST_SKIP_VIDEOS", "").strip().lower() in ("1", "true", "yes")


async def main():
    if not gemini_configured():
        print("GEMINI_API_KEY not set — nothing to do. See api/.env.example.", file=sys.stderr)
        sys.exit(1)
    if not places.configured():
        print(
            "GOOGLE_PLACES_API_KEY not set — extraction would run but nothing would "
            "ground, so every candidate gets dropped. See api/.env.example.",
            file=sys.stderr,
        )
        sys.exit(1)

    db = auth.firestore_client() if auth.configured() else None
    if db is None:
        print(
            "AUTH_ENABLED not set — skipping Firestore writes, output.json is the "
            "only copy. See api/.env.example if you've set up Firebase and want this to "
            "persist there instead of needing a manual copy-and-redeploy each time.",
            file=sys.stderr,
        )

    all_results = []
    by_city = {}  # slug -> {city, items} — rebuilt fully each video, written to
                  # Firestore after every video (not just at the end): this is
                  # meant to run as an ephemeral Cloud Run Job, which can be
                  # killed mid-run by a timeout, so the same "don't lose
                  # everything fetched so far" reasoning that already applies
                  # to the local output.json below applies doubly to Firestore,
                  # since nothing else reads output.json back afterwards.
    def _seed_existing_items(slug: str) -> list:
        """The city's existing venues/{slug} doc, read once per slug per
        run — _save/_save_multi below merge new items on top of this
        instead of replacing the whole document. Without it, a filtered
        run (INGEST_SOURCE_FILTER, or INGEST_SKIP_VIDEOS skipping the
        video loop entirely) only ever populates by_city[slug]["items"]
        with what *this* run's sources produced; the final .set() then
        overwrote the whole doc with just that subset, silently deleting
        every previously-ingested venue whose source wasn't re-run this
        time. db is already known non-None at every call site below.
        """
        doc = db.collection("venues").document(slug).get()
        return list((doc.to_dict() or {}).get("items", [])) if doc.exists else []

    def _merge_items(existing: list, new_items: list) -> list:
        """A same-named new item replaces its existing counterpart (a
        re-run source's fresher data for that venue); every other
        existing item — from a source this run didn't touch — passes
        through untouched; anything genuinely new is appended.
        """
        by_name = {places._normalize(i["name"]): i for i in existing if i.get("name")}
        for item in new_items:
            by_name[places._normalize(item["name"])] = item
        return list(by_name.values())

    def _save(city: str, items: list) -> None:
        """Shared by both loops below: incremental output.json + Firestore
        save after every single source (video or article), not just at the
        end — see the loops' own comments for why.
        """
        all_results.extend(items)
        OUTPUT_FILE.write_text(json.dumps(all_results, indent=2))
        if items and db is not None:
            slug = places._slugify(city)
            if slug not in by_city:
                by_city[slug] = {"city": city, "items": _seed_existing_items(slug)}
            by_city[slug]["items"] = _merge_items(by_city[slug]["items"], items)
            try:
                db.collection("venues").document(slug).set(by_city[slug])
                _stamp_venues_changed(db)
            except Exception as exc:
                print(f"  Firestore write for {slug} failed (output.json still has it): {exc}", file=sys.stderr)

    def _save_multi(items: list) -> None:
        """Like _save(), but for a source whose results can each carry a
        different city (see WORLD_ARTICLES / ingest_world_article) —
        groups by each item's own "city" field instead of one city passed
        in for the whole batch.
        """
        all_results.extend(items)
        OUTPUT_FILE.write_text(json.dumps(all_results, indent=2))
        if not items or db is None:
            return
        by_this_batch = {}
        for item in items:
            by_this_batch.setdefault(item["city"], []).append(item)
        for city, city_items in by_this_batch.items():
            slug = places._slugify(city)
            if slug not in by_city:
                by_city[slug] = {"city": city, "items": _seed_existing_items(slug)}
            by_city[slug]["items"] = _merge_items(by_city[slug]["items"], city_items)
            try:
                db.collection("venues").document(slug).set(by_city[slug])
                _stamp_venues_changed(db)
            except Exception as exc:
                print(f"  Firestore write for {slug} failed (output.json still has it): {exc}", file=sys.stderr)

    if db is None and not INGEST_SOURCE_FILTER and not INGEST_FULL_REFRESH:
        # Nothing persisted to say what's been ingested before, so there's
        # no way to pick out only the new sources. Refuse rather than
        # silently paying for the whole catalog.
        print(
            "AUTH_ENABLED not set, so there's no record of which sources were already "
            "ingested. Set INGEST_SOURCE_FILTER to run specific sources, or "
            "INGEST_FULL_REFRESH=true to run everything (~$100).",
            file=sys.stderr,
        )
        sys.exit(1)
    if db is not None:
        _purge_out_of_area(db)
    ingested = set() if db is None or INGEST_SOURCE_FILTER or INGEST_FULL_REFRESH else _already_ingested(db)

    videos = [] if INGEST_SKIP_VIDEOS else _select_sources(VIDEOS, ingested)
    articles = _select_sources(ARTICLES, ingested)
    world_articles = _select_sources(WORLD_ARTICLES, ingested)
    mode = (
        f"INGEST_SOURCE_FILTER={os.environ.get('INGEST_SOURCE_FILTER', '')!r}" if INGEST_SOURCE_FILTER
        else "INGEST_FULL_REFRESH=true" if INGEST_FULL_REFRESH
        else "new sources only"
    )
    print(
        f"{mode}, INGEST_SKIP_VIDEOS={INGEST_SKIP_VIDEOS} — running "
        f"{len(videos)}/{len(VIDEOS)} videos, {len(articles)}/{len(ARTICLES)} articles, "
        f"{len(world_articles)}/{len(WORLD_ARTICLES)} world-list articles.",
        file=sys.stderr,
    )

    blocked_count = 0
    for i, v in enumerate(videos):
        print(f"Ingesting: {v['source']} ({v['video_id']})...", file=sys.stderr)
        items = await ingest_video(v["video_id"], v["city"], v["source"], CITY_COUNTRIES.get(v["city"], ""), db=db)
        print(f"  -> {len(items)} grounded venue(s)", file=sys.stderr)
        if not items:
            blocked_count += 1  # could be a real zero-venue video too, not just a block

        # Save after every video, not just at the end — a mid-run IP block
        # (YouTube's, not ours) shouldn't lose everything fetched so far.
        _save(v["city"], items)
        if items:
            _mark_ingested(db, v, len(items))

        if i < len(videos) - 1 or articles:
            await asyncio.sleep(DELAY_SECONDS)

    for i, a in enumerate(articles):
        print(f"Scraping: {a['source']} ({a['url']})...", file=sys.stderr)
        # "mode": "chefs" — a source that names chefs rather than listing
        # restaurants directly (see ingest_article_via_chefs and its first
        # live use, the Time Out Mexico CDMX entry below).
        ingest_fn = ingest_article_via_chefs if a.get("mode") == "chefs" else ingest_article
        items = await ingest_fn(a["url"], a["city"], a["source"], CITY_COUNTRIES.get(a["city"], ""), db=db, kind=a.get("kind", "restaurant"))
        print(f"  -> {len(items)} grounded venue(s)", file=sys.stderr)
        if not items:
            blocked_count += 1

        # Same reasoning as the video loop's save — a mid-run failure
        # shouldn't lose articles already scraped, and this is also
        # deliberately being polite to Supadata's own rate limits, not
        # just working around YouTube's.
        _save(a["city"], items)
        if items:
            _mark_ingested(db, a, len(items))

        if i < len(articles) - 1 or world_articles:
            await asyncio.sleep(DELAY_SECONDS)

    for i, w in enumerate(world_articles):
        print(f"Scraping: {w['source']} ({w['url']})...", file=sys.stderr)
        items = await ingest_world_article(w["url"], w["source"], db=db, kind=w.get("kind", "restaurant"), countries=w.get("countries"))
        cities = sorted({item["city"] for item in items})
        print(f"  -> {len(items)} grounded venue(s) across {len(cities)} cities: {', '.join(cities)}", file=sys.stderr)
        if not items:
            blocked_count += 1

        _save_multi(items)
        if items:
            _mark_ingested(db, w, len(items))

        if i < len(world_articles) - 1:
            await asyncio.sleep(DELAY_SECONDS)

    total_sources = len(videos) + len(articles) + len(world_articles)
    print(f"\nDone: {len(all_results)} venues from {len(videos)} videos, {len(articles)} articles, "
          f"and {len(world_articles)} world-list articles "
          f"({blocked_count} of {total_sources} sources produced zero venues — check the warnings "
          f"above for why).", file=sys.stderr)
    print(f"Full results written to {OUTPUT_FILE}", file=sys.stderr)
    if db is not None:
        print(f"Wrote {len(by_city)} cities to Firestore (venues/{{slug}}), incrementally per source.", file=sys.stderr)

    print(json.dumps(all_results, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
