import { useEffect, useState } from 'react';
import { PhoneShell } from './components/PhoneShell.jsx';
import { Welcome } from './screens/Welcome.jsx';
import { MusicGenrePick } from './screens/MusicGenrePick.jsx';
import { CuisinePick } from './screens/CuisinePick.jsx';
import { FavoriteChefs } from './screens/FavoriteChefs.jsx';
import { CitySearch } from './screens/CitySearch.jsx';
import { TripSetup } from './screens/TripSetup.jsx';
import { ResultsFeed } from './screens/ResultsFeed.jsx';
import { SpotifyConfirm } from './screens/SpotifyConfirm.jsx';
import { Settings } from './screens/Settings.jsx';
import { Diary } from './screens/Diary.jsx';
import { Recap } from './screens/Recap.jsx';
import { api, spotifyLoginUrl } from './api.js';
import * as fb from './firebase.js';
import { isNative, connectSpotifyNative } from './nativeLinks.js';

export const STORAGE_KEY = 'traveldiscovery.onboarding.v1';

function loadState() {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

const DEFAULT_STATE = {
  step: 'welcome', // welcome -> genres (manual, or Spotify-failure fallback) -> cuisines -> chefs -> search -> results
  tasteMethod: null, // 'spotify' | 'manual'
  musicGenres: [], // manual path's fixed-vocabulary picks
  musicArtists: [], // Spotify path's top artist names — a freeform signal, not genre-bucketed (see api/spotify.py)
  spotifyFailed: false,
  cuisines: [],
  favoriteChefs: [], // manual, typed names — see FavoriteChefs.jsx's docstring on why this isn't Instagram-sourced
  city: null,
  trip: null, // the created trip record ({id, city, start_date, end_date, base_address, party_size}), or null if skipped
};

// Merged, not `loadState() || DEFAULT_STATE`: a device with progress saved
// before a field like favoriteChefs existed would otherwise resume with
// that key simply missing (not even undefined-via-default), which crashed
// FavoriteChefs.jsx on render (`chefs.map` on undefined) — confirmed live,
// looked like the app "hanging" right after the cuisines step. Merging
// backfills any field a saved object predates, so this can't recur the
// next time a new field is added to this state shape.
const initial = landReturningUser(normalizeState({ ...DEFAULT_STATE, ...(loadState() || {}) }));

// Spreading saved state over DEFAULT_STATE only backfills keys that are
// missing — a key saved as null (or any non-array) still overrides the
// default, and Recap/Settings/Results call .length/.map on these. That
// crashed Recap on load, which with no error handling left a blank page.
// Applied to both the localStorage copy and the server's /api/prefs.
function normalizeState(s) {
  const out = { ...s };
  // Listed inline, not as a module const: this runs during module init
  // (for `initial`, above), before a const declared here would exist.
  for (const k of ['musicGenres', 'musicArtists', 'cuisines', 'favoriteChefs']) {
    if (!Array.isArray(out[k])) out[k] = [];
  }
  return out;
}

// "Returning user" = the taste onboarding collects is already on file:
// some music signal (manual genres or Spotify artists) plus at least one
// cuisine. Chefs are optional in onboarding, so they don't count.
function hasSavedTaste(s) {
  return Boolean((s.musicGenres?.length || s.musicArtists?.length) && s.cuisines?.length);
}

// A returning user lands on the Recap screen, not wherever `step` was last
// left. `step` used to be restored verbatim, so a visit that ended mid-way
// through the flow (or on Welcome, after a "← back" too far) resumed there
// and the user re-walked genres → cuisines → chefs → city every time, even
// though their picks were saved. Only applied at app load; navigation
// inside a visit is unchanged.
function landReturningUser(s) {
  return hasSavedTaste(s) ? { ...s, step: 'recap' } : s;
}

// Settings is reachable from both Recap and Results; Done/back returns to
// whichever opened it. Results needs a city, so fall back to Recap.
function settingsReturnStep(s) {
  if (s.settingsReturn === 'results' && s.city) return 'results';
  return hasSavedTaste(s) ? 'recap' : 'welcome';
}

// Diary is reachable from Results directly, or via Settings — Done there
// returns to whichever one opened it (Settings itself if that's where it
// was opened from, since diary is just a sub-screen of Settings in that case).
function diaryReturnStep(s) {
  if (s.diaryReturn === 'settings') return 'settings';
  if (s.diaryReturn === 'results' && s.city) return 'results';
  return hasSavedTaste(s) ? 'recap' : 'welcome';
}

export default function App() {
  const [state, setState] = useState(initial);
  // Gates the save effect below until the cross-device pull (next effect)
  // has had its one chance to run — true immediately when there's no
  // account to sync against at all. Without this, the save effect's very
  // first fire-on-mount pushed whatever `state` happened to start as
  // (DEFAULT_STATE's blanks, if localStorage was empty — e.g. right after
  // clearing browser history/site data) straight to Firestore, often
  // winning the race against the restore fetch below and overwriting a
  // real saved profile with nothing — confirmed live: clearing history
  // forced a full Spotify-reauth-and-redo-prefs even though the account's
  // real prefs were still sitting in Firestore the whole time.
  const [hydrated, setHydrated] = useState(!fb.configured());

  useEffect(() => {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    // Best-effort cross-device sync (see /api/prefs) — fire-and-forget, same
    // as the localStorage write above. A signed-out or auth-not-configured
    // app just gets a rejected promise here, which is fine to ignore: local
    // storage above is already the source of truth for that case.
    //
    // Debounced: this used to POST on every single state change — each chip
    // toggle, each screen step — and every POST is a Firestore write plus a
    // taste_history log entry server-side, competing with the results fetch
    // for the network on the way into the feed. Coalescing a burst of
    // changes into one save after things settle loses nothing, since
    // localStorage above already has the latest state immediately.
    if (fb.configured() && hydrated) {
      const t = setTimeout(() => {
        api.savePrefs(state).catch(() => {});
      }, 800);
      return () => clearTimeout(t);
    }
    return undefined;
  }, [state, hydrated]);

  // Landing back here after /auth/spotify/callback redirects the browser
  // with the result in the query string — there's no session store yet, so
  // this is the handoff point. Runs once on mount; the URL is cleaned up
  // immediately after so a refresh doesn't re-process stale params.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const artistsRaw = params.get('spotify_artists');
    const genresRaw = params.get('spotify_genres');
    const error = params.get('spotify_error');
    if (artistsRaw) {
      let artists = [];
      let genres = [];
      try {
        artists = JSON.parse(artistsRaw);
      } catch {
        // malformed — treat like any other failure below
      }
      try {
        genres = genresRaw ? JSON.parse(genresRaw) : [];
      } catch {
        genres = [];
      }
      if (artists.length) {
        // musicGenres, not just musicArtists: find_music_venues/
        // _personal_why key off music_genre, not artist names (see
        // api/spotify.py's docstring) — without this, a Spotify-connected
        // account's taste never actually fed into music matching.
        set({ tasteMethod: 'spotify', musicArtists: artists, musicGenres: genres, step: 'spotify-confirm' });
      } else {
        set({ tasteMethod: 'spotify', spotifyFailed: true, step: 'genres' });
      }
      window.history.replaceState(null, '', window.location.pathname);
      setHydrated(true); // a fresh Spotify connection is itself real, current state — safe to save
      return; // mid Spotify handoff — skip the cross-device fetch below, it'd race this
    } else if (error) {
      set({ tasteMethod: 'spotify', spotifyFailed: true, step: 'genres' });
      window.history.replaceState(null, '', window.location.pathname);
      setHydrated(true);
      return;
    }

    // Cross-device sync: pulls this account's saved preferences (see
    // /api/prefs) so a device with no local progress of its own — or one
    // that's had its site data cleared — still resumes where the account
    // left off, instead of only ever working on the one browser that set
    // it. Only overwrites state when the server actually has something
    // saved; a signed-out or auth-not-configured app just keeps whatever
    // loadState() already produced. Either way, this is the one chance the
    // save effect above waits for (`hydrated`) before it's allowed to push
    // anything back — so a real saved profile can never lose a race
    // against this app's own blank starting state.
    if (fb.configured()) {
      api.getPrefs().then((d) => {
        if (!d.prefs) return;
        // Only re-route to Recap if the user hasn't already moved on from
        // the screen they loaded on — a slow fetch shouldn't yank someone
        // back out of the city search they already tapped into.
        setState((s) => {
          const merged = normalizeState({ ...s, ...d.prefs });
          if (s.step !== initial.step) return { ...merged, step: s.step };
          return landReturningUser(merged);
        });
      }).catch(() => {}).finally(() => setHydrated(true));
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const set = (patch) => setState((s) => ({ ...s, ...patch }));

  // Opens Spotify's OAuth consent in a popup instead of navigating the main
  // tab there and back — confirmed live: the full-page round trip through
  // spotify.com was landing users back at the Google sign-in screen despite
  // just having signed in, on top of the earlier "0 picks"/redirect issues
  // this session already chased. The suspected cause is Safari's
  // cross-site "bounce" protections, which can treat our own app's
  // navigate-away-then-straight-back as tracker-style bouncing and clear
  // its storage — including the just-established Firebase session —
  // exactly what a full navigation does here but a popup never touches. A
  // popup keeps the main tab's origin and session untouched throughout, so
  // there's nothing for that protection to react to. Falls back to the old
  // full-navigation flow if the popup itself gets blocked.
  //
  // Picks up the result via localStorage (written by spotify-popup-
  // done.html, the page the popup ends up on) rather than window.opener.
  // postMessage — confirmed live: on iOS Safari, window.open() here often
  // produces a plain new tab rather than a true child popup, and
  // window.opener on that tab wasn't reliable for messaging back (the app
  // tab just sat frozen on "Connect Spotify", never advancing). Same-origin
  // tabs can always see each other's localStorage regardless of any opener
  // relationship, so that's the primary channel; a 'storage' event fires
  // in this tab the moment the popup tab writes it, backed up by a poll in
  // case that event doesn't fire (it's had Safari-specific reliability
  // issues historically).
  const applySpotifyResult = (result) => {
    const { artists, genres, error } = result;
    if (!error && artists && artists.length) {
      set({ tasteMethod: 'spotify', musicArtists: artists, musicGenres: genres || [], step: 'spotify-confirm' });
    } else {
      set({ tasteMethod: 'spotify', spotifyFailed: true, step: 'genres' });
    }
  };

  const connectSpotify = () => {
    // Native shell: no popup/tab model to speak of, and Apple's review
    // guidelines require this OAuth to run in the system browser rather
    // than this embedded WKWebView — see nativeLinks.js.
    if (isNative) {
      connectSpotifyNative(spotifyLoginUrl).then(applySpotifyResult);
      return;
    }

    const popup = window.open(`${spotifyLoginUrl}?popup=1`, 'spotify-connect', 'width=480,height=720');
    if (!popup) {
      window.location.href = spotifyLoginUrl;
      return;
    }

    const RESULT_KEY = 'td-spotify-result';
    let done = false;

    const readResult = () => {
      let raw;
      try {
        raw = localStorage.getItem(RESULT_KEY);
      } catch {
        return null;
      }
      if (!raw) return null;
      try {
        // Written as "<json>|<timestamp>" — the timestamp isn't read back,
        // it's there only so two identical results in a row still count as
        // a distinct localStorage write and reliably fire a 'storage' event.
        const result = JSON.parse(raw.slice(0, raw.lastIndexOf('|')));
        localStorage.removeItem(RESULT_KEY);
        return result;
      } catch {
        return null;
      }
    };

    const finish = (result) => {
      if (done) return;
      done = true;
      clearInterval(poll);
      window.removeEventListener('storage', onStorage);
      applySpotifyResult(result);
    };

    const onStorage = (event) => {
      if (event.key !== RESULT_KEY || !event.newValue) return;
      const result = readResult();
      if (result) finish(result);
    };
    window.addEventListener('storage', onStorage);

    // Also covers the popup being closed by hand with no result ever
    // written (consent denied via the tab's own close button, not
    // Spotify's "cancel") — without this, polling would run forever
    // waiting for a result that's never coming.
    const poll = setInterval(() => {
      const result = readResult();
      if (result) {
        finish(result);
        return;
      }
      if (popup.closed) {
        clearInterval(poll);
        window.removeEventListener('storage', onStorage);
      }
    }, 500);
  };

  let screen;
  switch (state.step) {
    case 'recap':
      screen = (
        <Recap
          state={state}
          onContinueCity={() => set({ step: 'results' })}
          onPickCity={() => set({ step: 'search' })}
          onEdit={() => set({ step: 'settings', settingsReturn: 'recap' })}
          onStartOver={() => set({ step: 'welcome' })}
        />
      );
      break;

    case 'welcome':
      screen = (
        <Welcome
          onChooseSpotify={connectSpotify}
          onChooseManual={() => set({ tasteMethod: 'manual', step: 'genres' })}
        />
      );
      break;

    case 'spotify-confirm':
      screen = (
        <SpotifyConfirm
          artists={state.musicArtists}
          onContinue={() => set({ step: 'cuisines' })}
          onPickManually={() => set({ tasteMethod: 'manual', musicGenres: [], step: 'genres' })}
        />
      );
      break;

    case 'genres':
      screen = (
        <MusicGenrePick
          tasteMethod={state.tasteMethod}
          selected={state.musicGenres}
          onChange={(musicGenres) => set({ musicGenres })}
          onContinue={() => state.musicGenres.length && set({ step: 'cuisines' })}
        />
      );
      break;

    case 'cuisines':
      screen = (
        <CuisinePick
          step={2}
          selected={state.cuisines}
          onChange={(cuisines) => set({ cuisines })}
          onContinue={() => state.cuisines.length && set({ step: 'chefs' })}
        />
      );
      break;

    case 'chefs':
      screen = (
        <FavoriteChefs
          step={3}
          chefs={state.favoriteChefs}
          onChange={(favoriteChefs) => set({ favoriteChefs })}
          onContinue={() => set({ step: 'search' })}
          onSkip={() => set({ step: 'search' })}
        />
      );
      break;

    case 'search':
      screen = (
        <CitySearch
          step={4}
          onPickCity={(city) => set({ city, trip: null, step: 'trip-setup' })}
        />
      );
      break;

    case 'trip-setup':
      screen = (
        <TripSetup
          city={state.city}
          onContinue={(trip) => set({ trip, step: 'results' })}
          onSkip={() => set({ step: 'results' })}
        />
      );
      break;

    case 'results':
      // Only the manual picker's fixed-vocabulary genres bias which live-music
      // venues get found for cities with no music data of their own — Spotify's
      // artist-name signal has no genre to key off (see api/spotify.py).
      screen = (
        <ResultsFeed
          city={state.city}
          musicGenre={state.musicGenres[0] || ''}
          favoriteChefs={state.favoriteChefs}
          cuisines={state.cuisines}
          trip={state.trip}
          onOpenSettings={() => set({ step: 'settings', settingsReturn: 'results' })}
          onOpenDiary={() => set({ step: 'diary', diaryReturn: 'results' })}
        />
      );
      break;

    case 'settings':
      screen = (
        <Settings
          state={state}
          onChange={set}
          onDone={() => set({ step: settingsReturnStep(state) })}
          onOpenDiary={() => set({ step: 'diary', diaryReturn: 'settings' })}
        />
      );
      break;

    case 'diary':
      screen = <Diary onDone={() => set({ step: diaryReturnStep(state) })} currentCity={state.city} />;
      break;

    default:
      screen = null;
  }

  return (
    <PhoneShell>
      {state.step !== 'welcome' && state.step !== 'recap' && (
        <div
          onClick={() => {
            if (state.step === 'results') set({ step: state.trip ? 'trip-setup' : 'search' });
            else if (state.step === 'trip-setup') set({ step: 'search' });
            else if (state.step === 'search') set({ step: hasSavedTaste(state) ? 'recap' : 'chefs' });
            else if (state.step === 'chefs') set({ step: 'cuisines' });
            else if (state.step === 'cuisines') {
              // A successful Spotify connection shows the confirmation
              // screen instead of the genre picker — go back to whichever
              // one this taste method actually used.
              set({ step: state.tasteMethod === 'spotify' && !state.spotifyFailed ? 'spotify-confirm' : 'genres' });
            }
            else if (state.step === 'spotify-confirm') set({ step: 'welcome' });
            else if (state.step === 'genres') set({ step: 'welcome' });
            else if (state.step === 'settings') set({ step: settingsReturnStep(state) });
            else if (state.step === 'diary') set({ step: diaryReturnStep(state) });
          }}
          style={{ position: 'absolute', zIndex: 10, margin: '16px 0 0 16px', cursor: 'pointer', opacity: 0.5, fontSize: 13 }}
        >
          ← back
        </div>
      )}
      {screen}
    </PhoneShell>
  );
}
