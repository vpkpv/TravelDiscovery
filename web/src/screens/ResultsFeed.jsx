import { useEffect, useState } from 'react';
import { theme, withAlpha } from '../theme.js';
import { api, photoUrl } from '../api.js';
import { LOADING_QUOTES, EMPTY_STATE_ASIDES, SURPRISE_OUTROS_FOOD, SURPRISE_OUTROS_BAR, pickFrom } from '../funQuotes.js';
import { openExternal } from '../nativeLinks.js';

function FoodIcon({ color = theme.white }) {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M18 8h1a4 4 0 010 8h-1" /><path d="M2 8h16v9a4 4 0 01-4 4H6a4 4 0 01-4-4V8z" /><path d="M6 1v3M10 1v3M14 1v3" />
    </svg>
  );
}
function MusicIcon({ color = theme.white }) {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M9 18V5l12-2v13" /><circle cx="6" cy="18" r="3" /><circle cx="18" cy="16" r="3" />
    </svg>
  );
}
function BarIcon({ color = theme.white }) {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M4 4h16l-8 9-8-9z" /><path d="M12 13v6M8 19h8" />
    </svg>
  );
}
function WineryIcon({ color = theme.white }) {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M7 3h10l-1 7a4 4 0 01-8 0z" /><path d="M12 14v7M8 21h8" />
    </svg>
  );
}
function BreweryIcon({ color = theme.white }) {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke={color} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
      <path d="M5 9h10v10a2 2 0 01-2 2H7a2 2 0 01-2-2z" /><path d="M15 11h2a2 2 0 012 2v2a2 2 0 01-2 2h-2M8 9V5a2 2 0 012-2 2 2 0 012 2v1" />
    </svg>
  );
}

// Opens the venue in Google Maps by name + its Places-verified address —
// works for every item regardless of type (ingested venues don't carry a
// real place_id — see main.py's _merge_ingested_items — so this can't key
// off place_id uniformly; a text query against the verified address is
// reliable enough without needing one).
function mapsUrl(item) {
  const q = item.addr ? `${item.name}, ${item.addr}` : item.name;
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(q)}`;
}

// Every ingested venue already carries where it actually came from —
// source_url for an article/world-list (ingest/pipeline.py's
// ingest_article/ingest_world_article), source_video_id for a YouTube
// video (ingest_video) — the influencer's own video is the "testimonial"
// a credential badge alone doesn't show. A live Gemini-suggestion
// fallback or the curated seed set has neither, so this returns '' and
// the meta line below just stays plain, unclickable text.
// Flags a bar/winery/brewery that's also a live-music spot (a jazz bar, a
// winery with a weekend band, etc.) — these only ever carry one `type`, so
// without this there's no way to tell one apart from an ordinary bar short
// of switching to the Music tab and cross-checking by name, which is
// exactly what prompted this (a Puebla trip, several categories, "too
// crammed" to check each one for overlap). A plain keyword check against
// the venue's own why/credential text rather than a real tag, since
// nothing upstream (ingest or the live Gemini suggestions) currently
// records "also has live music" as its own field — cheap to add here,
// cheap to replace later if a real tag shows up.
const LIVE_MUSIC_WORDS = /live music|live band|live jazz|live blues|jazz night|open mic|house band|resident (band|musicians?)/i;
function hasLiveMusic(item) {
  if (!['bar', 'winery', 'brewery'].includes(item.type)) return false;
  return LIVE_MUSIC_WORDS.test(`${item.why || ''} ${item.credential || ''}`);
}

function sourceUrl(item) {
  if (item.source_url) return item.source_url;
  if (item.source_video_id) return `https://www.youtube.com/watch?v=${item.source_video_id}`;
  return '';
}

// The picked city's country field can be the bare curated value ("India")
// or, for a Places-autocomplete city, Google's structured secondaryText —
// typically "Maharashtra, India", not just "India". Rather than lean on
// city.country alone (confirmed live: a Mumbai venue still misclassified
// even after handling that secondaryText case — something upstream of
// this function wasn't reliably carrying country through), also check the
// venue's own grounded address, which Places always formats ending in the
// country name regardless of how the city was searched — the screenshot
// that reported this bug shows exactly that: "...Maharashtra 400028,
// India". Two independent signals, either enough. Still used for music
// ticketing below (Ticketmaster doesn't book in India at all — confirmed
// live, it offered up a real Mumbai venue then said it couldn't book
// there).
function _isIndia(item, country) {
  return [country, item.addr].some((s) => (s || '').toLowerCase().includes('india'));
}

// Food/bar booking used to deep-link to a provider's own site (OpenTable's
// /s?term= search, or Zomato for India) — dropped after a live report that
// Maps was consistently the better landing page: a provider's own
// name/address search regularly failed to land on the right restaurant at
// all (no public per-venue ID to link to directly, just a generic search
// users had to disambiguate themselves), while the Maps listing — same
// verified address as mapsUrl() above — always resolves, and itself
// surfaces a "Reserve" button pulling from whichever partner (OpenTable,
// Resy, etc.) that venue actually has, when one exists, plus hours/phone/
// website when it doesn't. So the booking button and tapping the card now
// land in the same place for food/bar; ticketing is the one case Maps
// can't cover, since a concert needs an actual ticket vendor, not a venue
// listing.
function bookingUrl(item, country) {
  if (item.type === 'music') {
    if (_isIndia(item, country)) {
      // &btnI=1 is Google's "I'm Feeling Lucky" redirect — jumps straight
      // to the top result instead of a results page. BookMyShow has no
      // public search-by-name URL (only direct event-slug links), so a
      // Google search restricted to its domain is the reliable
      // equivalent rather than guessing a slug — confirmed live: without
      // btnI=1, this landed on a Google SERP, not BookMyShow's own page.
      const q = item.addr ? `${item.name} ${item.addr}` : item.name;
      return `https://www.google.com/search?q=${encodeURIComponent(`${q} site:in.bookmyshow.com`)}&btnI=1`;
    }
    return `https://www.ticketmaster.com/search?q=${encodeURIComponent(item.name)}`;
  }
  return mapsUrl(item);
}

function bookingLabel(item, country) {
  if (item.type === 'music') return 'Get tickets';
  // Still distinguished for India, independent of where the click lands
  // now: many ingested India picks are street-food stalls or delivery-
  // only, so "reserve a table" would overpromise regardless of
  // destination — Maps doesn't know ahead of time whether that's even
  // possible any more than Zomato's own listing did.
  return _isIndia(item, country) ? 'Order / reserve' : 'Reserve a table';
}

// Which destination bookingUrl() actually routed to — kept in sync with
// that function's own branching, used only for usage-event logging (see
// api.logBookingClick) so a click on India-vs-not, food-vs-music isn't
// all lumped into one undifferentiated "booking click" count.
function bookingProvider(item, country) {
  if (item.type === 'music') return _isIndia(item, country) ? 'bookmyshow' : 'ticketmaster';
  return 'google_maps';
}

function ResultCard({ item, saved, onToggleSave, onDismiss, country }) {
  const isFood = item.type === 'food';
  const isBar = item.type === 'bar';
  const isWinery = item.type === 'winery';
  const isBrewery = item.type === 'brewery';
  const [photoFailed, setPhotoFailed] = useState(false);
  const showPhoto = item.photo_ref && !photoFailed;
  const accent = isFood ? theme.accentFood : isBar ? theme.accentBar : isWinery ? theme.accentWinery : isBrewery ? theme.accentBrewery : theme.accentMusic;
  const accentSoft = isFood ? theme.accentFoodSoft : isBar ? theme.accentBarSoft : isWinery ? theme.accentWinerySoft : isBrewery ? theme.accentBrewerySoft : theme.accentMusicSoft;
  return (
    <div
      onClick={() => openExternal(mapsUrl(item))}
      className="td-card"
      style={{ background: theme.card, borderRadius: 20, padding: 13, display: 'flex', gap: 14, boxShadow: theme.shadowCard, cursor: 'pointer', border: `1px solid ${theme.border}` }}
    >
      {showPhoto ? (
        <img
          src={photoUrl(item.photo_ref, 200)}
          alt=""
          // Off-screen cards' photos wait until scrolled near, so the first
          // screenful (and the hero) isn't competing with 20+ thumbnails.
          loading="lazy"
          decoding="async"
          onError={() => setPhotoFailed(true)}
          style={{ width: 92, height: 104, borderRadius: 15, flexShrink: 0, objectFit: 'cover' }}
        />
      ) : (
        <div
          style={{
            width: 92, height: 104, borderRadius: 15, flexShrink: 0, display: 'flex', alignItems: 'center', justifyContent: 'center',
            background: `linear-gradient(135deg, ${accentSoft}, ${accent})`,
          }}
        >
          {isFood ? <FoodIcon /> : isBar ? <BarIcon /> : isWinery ? <WineryIcon /> : isBrewery ? <BreweryIcon /> : <MusicIcon />}
        </div>
      )}
      <div style={{ flex: 1, minWidth: 0 }}>
        <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between', gap: 8 }}>
          <div style={{ fontSize: 16.5, fontWeight: 700, lineHeight: 1.25, letterSpacing: '-.01em' }}>{item.name}</div>
          <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexShrink: 0 }}>
            <div onClick={(e) => { e.stopPropagation(); onToggleSave(item); }} style={{ padding: 2, cursor: 'pointer' }}>
              <svg width="19" height="19" viewBox="0 0 24 24" fill={saved ? theme.accentFood : 'none'} stroke={saved ? theme.accentFood : theme.textFaint} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                <path d="M6 3h12a1 1 0 011 1v17l-7-4-7 4V4a1 1 0 011-1z" />
              </svg>
            </div>
            <div
              onClick={(e) => { e.stopPropagation(); onDismiss(item); }}
              title="Not interested — hide this everywhere"
              style={{ padding: 2, cursor: 'pointer' }}
            >
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke={theme.textFaint} strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
                <path d="M6 6l12 12M18 6L6 18" />
              </svg>
            </div>
          </div>
        </div>
        {item.credential && (
          <div style={{
            display: 'inline-flex', alignItems: 'center', gap: 5, marginTop: 5,
            background: theme.badgeGoldSoft, color: theme.badgeGold, padding: '3px 9px', borderRadius: 10,
            fontWeight: 600, fontSize: 12,
          }}>
            <svg width="11" height="11" viewBox="0 0 24 24" fill="currentColor" stroke="none">
              <circle cx="12" cy="8" r="6" /><path d="M8 13l-3 8 7-3 7 3-3-8" />
            </svg>
            {item.credential}
          </div>
        )}
        {hasLiveMusic(item) && (
          <div style={{
            display: 'inline-flex', alignItems: 'center', gap: 5, marginTop: 5, marginLeft: item.credential ? 6 : 0,
            background: theme.accentMusicSoft, color: theme.accentMusic, padding: '3px 9px', borderRadius: 10,
            fontWeight: 600, fontSize: 12,
          }}>
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M9 18V5l12-2v13" /><circle cx="6" cy="18" r="3" /><circle cx="18" cy="16" r="3" />
            </svg>
            Live music
          </div>
        )}
        {item.diary_visit && (
          <div style={{
            display: 'inline-flex', alignItems: 'center', gap: 5, marginTop: 5, marginLeft: (item.credential || hasLiveMusic(item)) ? 6 : 0,
            background: withAlpha(theme.spotifyGreen, 0.14), color: theme.spotifyGreenDark, padding: '3px 9px', borderRadius: 10,
            fontWeight: 600, fontSize: 12,
          }}>
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M20 6L9 17l-5-5" />
            </svg>
            {item.diary_visit.rating ? `You've been here · ${item.diary_visit.rating}★` : "You've been here"}
          </div>
        )}
        {sourceUrl(item) ? (
          <div
            onClick={(e) => { e.stopPropagation(); openExternal(sourceUrl(item)); }}
            style={{ fontSize: 13.5, color: theme.textMuted, marginTop: 4, textDecoration: 'underline', cursor: 'pointer', width: 'fit-content' }}
          >
            {item.meta}
          </div>
        ) : (
          <div style={{ fontSize: 13.5, color: theme.textMuted, marginTop: 4 }}>{item.meta}</div>
        )}
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, marginTop: 8, fontSize: 13 }}>
          {isFood || isBar || isWinery || isBrewery ? (
            <>
              <svg width="13" height="13" viewBox="0 0 24 24" fill={accent} stroke="none"><path d="M12 2l2.9 6.4 6.9.8-5.1 4.8 1.4 6.9L12 17.7l-6.1 3.2 1.4-6.9-5.1-4.8 6.9-.8z" /></svg>
              <span style={{ fontWeight: 500 }}>{item.rating}</span>
              <span style={{ color: theme.textFaint }}>· {item.addr}</span>
              {item.distance_km != null && (
                <span style={{ color: theme.textFaint }}>
                  · {(() => {
                    const miles = item.distance_km * 0.621371;
                    return miles < 0.1 ? `${Math.round(miles * 5280)}ft` : `${miles.toFixed(1)}mi`;
                  })()} from {item.distance_from === 'hotel' || !item.distance_from ? 'hotel' : item.distance_from}
                </span>
              )}
            </>
          ) : (
            <>
              <span style={{ background: theme.musicChipBg, color: theme.accentMusic, padding: '3px 9px', borderRadius: 10, fontWeight: 500, fontSize: 12.5 }}>{item.genre}</span>
              <span style={{ color: theme.textFaint }}>· {item.addr}</span>
            </>
          )}
        </div>
        <div style={{ display: 'flex', alignItems: 'flex-start', gap: 6, marginTop: 10, background: theme.quoteBg, borderRadius: 11, padding: '8px 10px' }}>
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke={theme.quoteIcon} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" style={{ marginTop: 2, flexShrink: 0 }}>
            <path d="M12 3l1.9 4.6L18 9l-4.1 1.4L12 15l-1.9-4.6L6 9l4.1-1.4z" />
          </svg>
          <div style={{ fontSize: 13, color: theme.textMuted, lineHeight: 1.45, fontStyle: 'italic' }}>{item.personal_why || item.why}</div>
        </div>
        <div
          onClick={(e) => {
            e.stopPropagation();
            api.logBookingClick(item.name, bookingProvider(item, country)).catch(() => {});
            openExternal(bookingUrl(item, country));
          }}
          style={{
            marginTop: 10, display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer',
            background: `linear-gradient(135deg, ${accent}, ${isFood ? theme.berry : accentSoft})`, color: theme.white, padding: '8px 14px', borderRadius: 12, fontSize: 13, fontWeight: 700,
          }}
        >
          {bookingLabel(item, country)}
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke={theme.white} strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round">
            <path d="M5 12h14M13 6l6 6-6 6" />
          </svg>
        </div>
      </div>
    </div>
  );
}

// Builds the prompt text a booking-capable assistant (Muse, ChatGPT with
// the TravelDiscovery Action, Gemini) needs to act on this trip via its
// own MCP/Action connection — see docs/agent-integrations.md. Deliberately
// not a deep link: no assistant here publishes a documented URL scheme for
// "open with this prompt pre-filled," so copy-to-paste is the only
// reliable hand-off, not a missing nice-to-have.
function museHandoffPrompt(cityName, trip) {
  const fmt = (d) => new Date(`${d}T00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
  return (
    `Book my ${cityName} trip from TravelDiscovery (${fmt(trip.start_date)} - ${fmt(trip.end_date)}, ` +
    `party of ${trip.party_size || 1}). Use the TravelDiscovery MCP server: call list_trips to find it, ` +
    `then get_trip_booking_targets to get the shortlist and dates, and book whatever you can.`
  );
}

function TripSlots({ slots }) {
  if (!slots || slots.length === 0) return null;
  // Group the flat (date, daypart) list api/main.py's _trip_time_slots
  // returns into one row per date, in the order the API already returns
  // them (one date's dayparts are always contiguous) — no sort needed.
  const byDate = [];
  for (const slot of slots) {
    const last = byDate[byDate.length - 1];
    if (last && last.date === slot.date) {
      last.slots.push(slot);
    } else {
      byDate.push({ date: slot.date, slots: [slot] });
    }
  }
  const fmtDay = (d) => new Date(`${d}T00:00`).toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric' });
  return (
    <div style={{ marginTop: 10 }}>
      <div style={{ fontSize: 10.5, fontWeight: 700, letterSpacing: '.06em', textTransform: 'uppercase', color: theme.textFaint, marginBottom: 6 }}>Open time</div>
      <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
        {byDate.map(({ date, slots: daySlots }) => (
          <div key={date} style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
            <span style={{ fontSize: 11.5, color: theme.textFaint, width: 64, flexShrink: 0 }}>{fmtDay(date)}</span>
            <div style={{ display: 'flex', gap: 5, flexWrap: 'wrap' }}>
              {daySlots.map((slot) => (
                <span
                  key={slot.daypart}
                  title={slot.open ? '' : slot.anchor?.venue_name || ''}
                  style={{
                    fontSize: 11, fontWeight: 600, padding: '3px 9px', borderRadius: 8, textTransform: 'capitalize',
                    background: slot.open ? theme.card : theme.accentBar,
                    color: slot.open ? theme.textMuted : theme.white,
                    border: slot.open ? `1px solid ${theme.border}` : 'none',
                  }}
                >
                  {slot.daypart}
                </span>
              ))}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}

function TripBanner({ trip, cityName, savedCount }) {
  const [copied, setCopied] = useState(false);
  const [sharing, setSharing] = useState(false);
  const [shareCopied, setShareCopied] = useState(false);
  const [scorecard, setScorecard] = useState(null);
  const [slots, setSlots] = useState(null);
  const tripId = trip?.id;

  // Before-the-trip readiness snapshot (see api/main.py's
  // get_trip_scorecard) — silently stays empty on any failure, same
  // graceful-degradation stance as the saved-picks hydration above.
  // Re-fetched on every savedCount change, not just on mount — without
  // this, saving/unsaving a card never updated the "N picks saved" line
  // here, since this effect only ever ran once per trip id (confirmed
  // live: saving 2 restaurants left the banner stuck at "0 picks saved").
  useEffect(() => {
    if (!tripId) return;
    api.getTripScorecard(tripId).then(setScorecard).catch(() => {});
  }, [tripId, savedCount]);

  // Which of the trip's (date, daypart) blocks are actually free vs. taken
  // by the anchor event — see api/main.py's _trip_time_slots. Same silent
  // stance as the scorecard fetch above: a failure here just means the
  // "Open time" row doesn't render, not a broken trip banner.
  useEffect(() => {
    if (!tripId) return;
    api.getTripSlots(tripId).then((d) => setSlots(d.slots)).catch(() => {});
  }, [tripId]);

  if (!trip) return null;
  const fmt = (d) => new Date(`${d}T00:00`).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
  const anchor = trip.anchor;

  const handOff = async () => {
    try {
      await navigator.clipboard.writeText(museHandoffPrompt(cityName, trip));
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard access denied/unavailable — nothing to recover to, the
      // button just silently doesn't show the "Copied" confirmation.
    }
  };

  // Mints the link on first click rather than at trip-creation time — most
  // trips are never shared, so there's no reason for every trip to carry
  // a share_token (see api/main.py's share_trip, which reuses the token on
  // repeat calls rather than minting a new one each time).
  const share = async () => {
    setSharing(true);
    try {
      const { url } = await api.shareTrip(trip.id);
      await navigator.clipboard.writeText(url);
      setShareCopied(true);
      setTimeout(() => setShareCopied(false), 2000);
    } catch {
      // Share-mint failure or clipboard-denied — same silent stance as
      // handOff above; the link just doesn't get copied.
    } finally {
      setSharing(false);
    }
  };

  return (
    <div style={{ background: `linear-gradient(135deg, ${theme.bannerGradientStart}, ${theme.bannerGradientEnd})`, borderRadius: 18, padding: '14px 16px', marginTop: 18, fontSize: 13.5, color: theme.textMuted, border: `1px solid ${theme.bannerBorder}` }}>
      <div style={{ color: theme.accentBar, textTransform: 'uppercase', letterSpacing: '.08em', fontWeight: 700, fontSize: 10.5, marginBottom: 5 }}>Your trip plan</div>
      <div>{fmt(trip.start_date)} – {fmt(trip.end_date)} · {trip.base_address}</div>
      {anchor && (
        <div style={{ marginTop: 4, fontWeight: 600, color: theme.text }}>
          {anchor.venue_name} · {new Date(anchor.start_time).toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}
        </div>
      )}
      {scorecard && (
        <div style={{ marginTop: 8, fontSize: 12.5 }}>
          {scorecard.picks_saved} pick{scorecard.picks_saved === 1 ? '' : 's'} saved
          {scorecard.cuisines_covered.length > 0 && ` · ${scorecard.cuisines_covered.join(', ')} covered`}
          {scorecard.cuisines_missing.length > 0 && ` · still want: ${scorecard.cuisines_missing.join(', ')}`}
          {scorecard.nearest_pick_km != null && ` · nearest pick ${scorecard.nearest_pick_km} km from your base`}
        </div>
      )}
      <TripSlots slots={slots} />
      <div style={{ marginTop: 10, display: 'flex', flexWrap: 'wrap', gap: 14 }}>
        <div
          onClick={handOff}
          style={{
            display: 'inline-flex', alignItems: 'center', gap: 6, cursor: 'pointer',
            fontSize: 12.5, fontWeight: 600, color: theme.text, textDecoration: copied ? 'none' : 'underline',
          }}
        >
          {copied ? 'Copied — paste into Muse, ChatGPT, or Gemini' : 'Hand off to Muse / ChatGPT / Gemini'}
        </div>
        <div
          onClick={sharing ? undefined : share}
          style={{
            display: 'inline-flex', alignItems: 'center', gap: 6, cursor: sharing ? 'default' : 'pointer',
            fontSize: 12.5, fontWeight: 600, color: theme.text, textDecoration: shareCopied ? 'none' : 'underline',
            opacity: sharing ? 0.6 : 1,
          }}
        >
          {shareCopied ? 'Link copied — dates and picks, not your address' : sharing ? 'Getting link…' : 'Share this trip'}
        </div>
      </div>
    </div>
  );
}

// Only meaningful with a trip (distance_km is only populated then — see
// main.py's _rank_by_trip_distance) — 'recommended' keeps the server's own
// order (distance-ranked already for food/bar, see that same function),
// so this toggle is an override, not a replacement for ranking that
// already happens server-side.
const SORTS = [
  { id: 'recommended', label: 'Recommended' },
  { id: 'distance', label: 'Distance' },
  { id: 'rating', label: 'Rating' },
];

function sortItems(list, sort) {
  if (sort === 'recommended') return list;
  const withKey = (item) => {
    const v = sort === 'distance' ? item.distance_km : item.rating;
    return v == null ? Infinity : (sort === 'distance' ? v : -v);
  };
  return [...list].sort((a, b) => withKey(a) - withKey(b));
}

export function ResultsFeed({ city, musicGenre = '', favoriteChefs = [], cuisines = [], trip = null, onOpenSettings, onOpenDiary }) {
  const [filter, setFilter] = useState('all');
  const [sort, setSort] = useState('recommended');
  const [items, setItems] = useState([]);
  const [saved, setSaved] = useState({});
  const [surprise, setSurprise] = useState(null); // null = browsing, {items, seed} = surprise mode
  const [cityPhotoRef, setCityPhotoRef] = useState(null);
  const [heroFailed, setHeroFailed] = useState(false);
  // Without this, items/totalCount's empty initial state ("[]"/0) rendered
  // identically to a genuine zero-result city for however long the request
  // took — confirmed live: "0 picks matched to your taste" / "No picks yet"
  // flashing for a few seconds on every city before real results arrived.
  const [loading, setLoading] = useState(true);
  const [loadingQuote, setLoadingQuote] = useState(() => pickFrom(LOADING_QUOTES));
  // Picked alongside loadingQuote (same fetch, same lifetime) rather than
  // inline at render time — an empty result only becomes true once per
  // fetch, so picking it there avoids re-rolling on every unrelated
  // re-render (e.g. toggling the save heart) while the empty state is up.
  const [emptyAside, setEmptyAside] = useState(() => pickFrom(EMPTY_STATE_ASIDES));

  const citySlug = city.slug || city.id; // slug: groups a real Places result with our curated content

  // One-time hydration of which items are already saved, from the
  // account-level store (see api/main.py's /api/saved) — not scoped to
  // this city, since a save persists across cities/trips. Silently stays
  // empty on any failure (auth not configured, signed out, network) — same
  // graceful-degradation stance as savePrefs in App.jsx.
  useEffect(() => {
    api.getSaved().then((d) => {
      const ids = {};
      Object.keys(d.items || {}).forEach((id) => { ids[id] = true; });
      setSaved(ids);
    }).catch(() => {});
  }, []);

  useEffect(() => {
    setHeroFailed(false);
    setLoading(true);
    setLoadingQuote(pickFrom(LOADING_QUOTES));
    setEmptyAside(pickFrom(EMPTY_STATE_ASIDES));
    // A floor on how long the loading state stays up, not a real delay on
    // the request itself — confirmed live: once the _grounded_items
    // parallelization made most fetches fast (especially a warm
    // _cached_grounded_items hit), the loading quote was flashing by too
    // fast to actually read, sometimes not even a full React paint. 500ms
    // is long enough to register as "a quote appeared" without making a
    // genuinely fast load feel artificially slow.
    const minDisplay = new Promise((resolve) => setTimeout(resolve, 500));
    Promise.all([
      // Always the full list — the Food/Music/Bars chips filter it locally
      // below. The server's cache key never included the filter anyway, so
      // refetching per chip only added a network round trip (plus the
      // 500ms loading floor) to what is just a client-side type filter.
      api.results({ city: citySlug, filter: 'all', musicGenre, chefs: favoriteChefs, cuisines, tripId: trip?.id || '' }),
      minDisplay,
    ]).then(([d]) => {
      setItems(d.items);
      setCityPhotoRef(d.city_photo_ref || null);
      setLoading(false);
    }).catch((exc) => {
      // Confirmed live: with no catch here, a failed request (a city
      // whose live-fallback Gemini/Places calls error out server-side,
      // a network blip) left this effect's promise chain dead — items/
      // loading never updated, so the PREVIOUS city's results stayed on
      // screen indefinitely under the NEW city's header/name, looking
      // like a data mix-up bug rather than the request failure it
      // actually was. Clearing items now surfaces the real empty/error
      // state instead of silently showing stale, wrong-city data.
      console.error('results fetch failed:', exc);
      setItems([]);
      setCityPhotoRef(null);
      setLoading(false);
    });
  }, [citySlug, musicGenre, favoriteChefs, cuisines, trip]);

  const showHero = Boolean(cityPhotoRef) && !heroFailed;

  // Takes the full item, not just its id — needed to PUT real display data
  // (name, addr, why, ...) to /api/saved, not just a bare id with nothing
  // to show on a future "saved picks" browse screen. Optimistic locally;
  // the server call's own failure is silent (same stance as above) so a
  // transient network blip doesn't flip the heart back on its own.
  const toggleSave = (item) => {
    const nowSaved = !saved[item.id];
    setSaved((s) => ({ ...s, [item.id]: nowSaved }));
    if (nowSaved) {
      api.saveItem(item.id, { ...item, city: citySlug }).catch(() => {});
    } else {
      api.deleteItem(item.id).catch(() => {});
    }
  };

  // Permanent, account-wide "not interested" (see api/main.py's
  // /api/dismissed) — removes it from the current list right away, not
  // just a local hide, since get_results filters the same set server-side
  // on every future fetch too. No undo here; a dismissed item is still
  // reachable (and un-dismissable) from wherever a future "dismissed"
  // browse screen would list it, same as saved picks today.
  const dismissItem = (item) => {
    setItems((list) => list.filter((i) => i.id !== item.id));
    api.dismissItem(item.id).catch(() => {});
  };

  const rollSurprise = (seed) => {
    api.surprise({ city: citySlug, seed, musicGenre, chefs: favoriteChefs, cuisines }).then((d) => {
      const outro = pickFrom(d.items.some((i) => ['bar', 'winery', 'brewery'].includes(i.type)) ? SURPRISE_OUTROS_BAR : SURPRISE_OUTROS_FOOD);
      setSurprise({ items: d.items, seed, outro });
    });
  };

  const visible = filter === 'all' ? items : items.filter((i) => i.type === filter);
  const totalCount = visible.length;
  const showing = sortItems(surprise ? surprise.items : visible, surprise ? 'recommended' : sort);

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1 }}>
      {showHero && (
        <div style={{ position: 'relative', height: 190, flexShrink: 0 }}>
          <img
            src={photoUrl(cityPhotoRef, 700)}
            alt=""
            onError={() => setHeroFailed(true)}
            style={{ width: '100%', height: '100%', objectFit: 'cover', display: 'block' }}
          />
          <div style={{ position: 'absolute', inset: 0, background: `linear-gradient(180deg, ${withAlpha(theme.ink, 0.05)} 20%, ${withAlpha(theme.ink, 0.82)} 100%)` }} />
          <div style={{ position: 'absolute', left: 24, right: 24, bottom: 18 }}>
            <div style={{ fontSize: 11, letterSpacing: '.13em', textTransform: 'uppercase', color: withAlpha(theme.white, 0.74), fontWeight: 700, marginBottom: 7 }}>Curated for your taste</div>
            <div style={{ fontFamily: theme.fontDisplay, fontWeight: 600, fontSize: 37, letterSpacing: '-.04em', lineHeight: .95, color: theme.white }}>{city.name}</div>
            <div style={{ marginTop: 6, fontSize: 14, color: withAlpha(theme.white, 0.88) }}>
              {surprise ? 'One perfect pairing, chosen for you' : loading ? loadingQuote : `${totalCount} picks matched to your taste`}
            </div>
          </div>
        </div>
      )}
      <div style={{ padding: showHero ? '16px 24px 14px' : '48px 24px 14px' }}>
        <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: showHero ? 'flex-end' : 'space-between' }}>
          {!showHero && (
            <div>
              <div style={{ fontSize: 11, letterSpacing: '.13em', textTransform: 'uppercase', color: theme.accentBar, fontWeight: 700, marginBottom: 7 }}>Curated for your taste</div>
              <div style={{ fontFamily: theme.fontDisplay, fontWeight: 600, fontSize: 37, letterSpacing: '-.04em', lineHeight: .95 }}>{city.name}</div>
              <div style={{ marginTop: 6, fontSize: 14, color: theme.textMuted }}>
                {surprise ? 'One perfect pairing, chosen for you' : loading ? loadingQuote : `${totalCount} picks matched to your taste`}
              </div>
            </div>
          )}
          <div style={{ display: 'flex', gap: 10 }}>
            <div
              onClick={onOpenDiary}
              style={{ width: 42, height: 42, borderRadius: 14, background: theme.card, border: `1px solid ${theme.border}`, display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'pointer', boxShadow: theme.shadowButton }}
            >
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke={theme.text} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                <path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20M4 4.5A2.5 2.5 0 0 1 6.5 2H20v20H6.5A2.5 2.5 0 0 1 4 19.5v-15Z" />
              </svg>
            </div>
            <div
              onClick={onOpenSettings}
              style={{ width: 42, height: 42, borderRadius: 14, background: theme.card, border: `1px solid ${theme.border}`, display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'pointer', boxShadow: theme.shadowButton }}
            >
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke={theme.text} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                <path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6" />
              </svg>
            </div>
          </div>
        </div>

        <TripBanner trip={trip} cityName={city.name} savedCount={Object.values(saved).filter(Boolean).length} />

        {!surprise ? (
          <div style={{ marginTop: 18 }}>
            {/* Scrolls horizontally instead of wrapping to a second line —
                six tabs plus the surprise-shuffle pill below never all fit
                one row on a phone-width screen, and wrapping read as messy
                (confirmed live). A swipeable single row is the standard
                mobile pattern for a filter-chip set that doesn't fit. */}
            <div className="td-scrollbar" style={{ display: 'flex', gap: 8, overflowX: 'auto', paddingBottom: 2 }}>
              {['all', 'food', 'music', 'bar', 'winery', 'brewery'].map((f) => (
                <div
                  key={f}
                  onClick={() => setFilter(f)}
                  style={{
                    flexShrink: 0, whiteSpace: 'nowrap',
                    padding: '9px 14px', borderRadius: 14, fontSize: 13, fontWeight: 700, cursor: 'pointer',
                    background: filter === f ? (f === 'food' ? `linear-gradient(135deg, ${theme.accentFood}, ${theme.berry})` : f === 'music' ? theme.accentMusic : f === 'bar' ? theme.accentBar : f === 'winery' ? theme.accentWinery : f === 'brewery' ? theme.accentBrewery : theme.text) : theme.card,
                    color: filter === f ? theme.white : theme.text,
                    border: filter === f ? 'none' : `1px solid ${theme.border}`,
                  }}
                >
                  {f === 'bar' ? 'Bars' : f === 'winery' ? 'Wineries' : f === 'brewery' ? 'Breweries' : f === 'all' ? 'All' : f === 'food' ? 'Food' : 'Music'}
                </div>
              ))}
            </div>
            <div
              onClick={() => rollSurprise(0)}
              style={{ marginTop: 10, display: 'inline-flex', alignItems: 'center', gap: 6, background: theme.chipBg, borderRadius: 14, padding: '8px 12px', cursor: 'pointer' }}
            >
              <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke={theme.chipText} strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
                <path d="M12 3l1.9 4.6L18 9l-4.1 1.4L12 15l-1.9-4.6L6 9l4.1-1.4z" />
              </svg>
              <span style={{ fontSize: 13, color: theme.chipText, fontWeight: 600 }}>Something different</span>
            </div>
          </div>
        ) : null}

        {!surprise && trip && (
          <div style={{ display: 'flex', gap: 8, marginTop: 10, alignItems: 'center' }}>
            <span style={{ fontSize: 12.5, color: theme.textFaint }}>Sort:</span>
            {SORTS.map((s) => (
              <div
                key={s.id}
                onClick={() => setSort(s.id)}
                style={{
                  padding: '5px 12px', borderRadius: 12, fontSize: 12.5, fontWeight: 500, cursor: 'pointer',
                  background: sort === s.id ? theme.text : theme.chipBg,
                  color: sort === s.id ? theme.white : theme.textMuted,
                }}
              >
                {s.label}
              </div>
            ))}
          </div>
        )}

        {surprise && (
          <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', marginTop: 18 }}>
            <div onClick={() => setSurprise(null)} style={{ cursor: 'pointer', fontSize: 14, color: theme.textMuted, display: 'flex', alignItems: 'center', gap: 4 }}>
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke={theme.textMuted} strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M15 18l-6-6 6-6" /></svg>
              Back to all picks
            </div>
            <div onClick={() => rollSurprise(surprise.seed + 1)} style={{ cursor: 'pointer', display: 'flex', alignItems: 'center', gap: 6, background: theme.text, color: theme.white, padding: '9px 16px', borderRadius: 16, fontSize: 14, fontWeight: 500 }}>
              Shuffle again
            </div>
          </div>
        )}
      </div>

      <div className="td-scrollbar" style={{ flex: 1, overflowY: 'auto', padding: '8px 22px 30px', display: 'flex', flexDirection: 'column', gap: 14 }}>
        {/* Gated on !loading too — without it this flashed on every fetch
            (items starts as [] before the request resolves), not just a
            genuine zero-result city; made more noticeable once a second
            line (the aside) was added below the functional message. */}
        {!loading && showing.length === 0 && (
          <div style={{ fontSize: 14, color: theme.textFaint, padding: '24px 4px' }}>
            <div>
              {filter === 'music'
                ? `No music picks yet for ${city.name}.`
                : filter === 'food'
                ? `No food picks yet for ${city.name}.`
                : filter === 'bar'
                ? `No bar picks yet for ${city.name}.`
                : filter === 'winery'
                ? `No winery picks yet for ${city.name}.`
                : filter === 'brewery'
                ? `No brewery picks yet for ${city.name}.`
                : `No picks yet for ${city.name}.`}
            </div>
            <div style={{ marginTop: 4, fontStyle: 'italic' }}>{emptyAside}</div>
          </div>
        )}
        {showing.map((item) => (
          <ResultCard key={item.id} item={item} saved={!!saved[item.id]} onToggleSave={toggleSave} onDismiss={dismissItem} country={city.country} />
        ))}
        {surprise && showing.length > 0 && (
          <div style={{ textAlign: 'center', fontSize: 13, color: theme.textFaint, marginTop: 4 }}>
            {surprise.outro}
          </div>
        )}
      </div>
    </div>
  );
}
