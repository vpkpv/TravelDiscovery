// In production, window.__API_URL__ is injected at container startup (see
// web/docker-entrypoint.d and web/config.js.template) so the same built
// image can point at whatever API URL a deploy sets, without rebuilding.
// Local dev falls through to VITE_API_URL (build-time) or localhost.
import { API_BASE as BASE } from './apiBase.js';
import { getIdToken } from './firebase.js';

async function get(path) {
  const token = await getIdToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch(`${BASE}${path}`, { headers });
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json();
}

async function post(path, body) {
  const token = await getIdToken();
  const headers = { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) };
  const res = await fetch(`${BASE}${path}`, { method: 'POST', headers, body: JSON.stringify(body) });
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json();
}

async function put(path, body) {
  const token = await getIdToken();
  const headers = { 'Content-Type': 'application/json', ...(token ? { Authorization: `Bearer ${token}` } : {}) };
  const res = await fetch(`${BASE}${path}`, { method: 'PUT', headers, body: JSON.stringify(body) });
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json();
}

async function del(path) {
  const token = await getIdToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const res = await fetch(`${BASE}${path}`, { method: 'DELETE', headers });
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json();
}

// Separate from post() above — a diary photo is a file, not JSON, so this
// sends multipart/form-data and deliberately omits a Content-Type header
// (fetch sets its own, boundary included, only when left out entirely).
async function postFile(path, file) {
  const token = await getIdToken();
  const headers = token ? { Authorization: `Bearer ${token}` } : {};
  const body = new FormData();
  body.append('file', file);
  const res = await fetch(`${BASE}${path}`, { method: 'POST', headers, body });
  if (!res.ok) throw new Error(`${path} -> ${res.status}`);
  return res.json();
}

export const spotifyLoginUrl = `${BASE}/auth/spotify/login`;

// /api/photo proxies Places photos server-side (see main.py) so the
// Places API key never reaches the browser. Not behind auth — an <img>
// tag can't attach a Bearer header — see that endpoint's docstring.
export const photoUrl = (ref, w = 400) =>
  `${BASE}/api/photo?ref=${encodeURIComponent(ref)}&w=${w}`;

export const api = {
  me: () => get('/api/me'),
  // Permanently deletes the signed-in account and all its data (see
  // api/main.py's DELETE /api/account).
  deleteAccount: () => del('/api/account'),
  getPrefs: () => get('/api/prefs'),
  savePrefs: (prefs) => post('/api/prefs', { prefs }),
  cuisines: () => get('/api/cuisines'),
  musicGenres: () => get('/api/music-genres'),
  cities: ({ q = '' } = {}) =>
    get(`/api/cities?q=${encodeURIComponent(q)}`),
  results: ({ city, filter = 'all', musicGenre = '', chefs = [], cuisines = [], tripId = '' }) =>
    get(`/api/results?city=${encodeURIComponent(city)}&filter=${filter}&music_genre=${encodeURIComponent(musicGenre)}&chefs=${encodeURIComponent(chefs.join(','))}&cuisines=${encodeURIComponent(cuisines.join(','))}&trip_id=${encodeURIComponent(tripId)}`),
  surprise: ({ city, seed = 0, musicGenre = '', chefs = [], cuisines = [] }) =>
    get(`/api/results/surprise?city=${encodeURIComponent(city)}&seed=${seed}&music_genre=${encodeURIComponent(musicGenre)}&chefs=${encodeURIComponent(chefs.join(','))}&cuisines=${encodeURIComponent(cuisines.join(','))}`),
  // Cross-device saved picks (see api/main.py's /api/saved) — a browsable
  // history across cities/trips, not the purely-local toggle this used to
  // be (see ResultsFeed.jsx).
  getSaved: () => get('/api/saved'),
  saveItem: (id, item) => put(`/api/saved/${encodeURIComponent(id)}`, { item }),
  deleteItem: (id) => del(`/api/saved/${encodeURIComponent(id)}`),
  // A log of places this account has actually been to (see api/main.py's
  // /api/diary) — distinct from getSaved (planning) and getDismissed (not
  // interested). Keyed by a server-generated entry_id, not the venue's own
  // item_id, since a revisit is its own separate entry.
  getDiary: () => get('/api/diary'),
  addDiaryEntry: (entry) => post('/api/diary', { entry }),
  editDiaryEntry: (entryId, entry) => put(`/api/diary/${encodeURIComponent(entryId)}`, { entry }),
  deleteDiaryEntry: (entryId) => del(`/api/diary/${encodeURIComponent(entryId)}`),
  uploadDiaryPhoto: (entryId, file) => postFile(`/api/diary/${encodeURIComponent(entryId)}/photo`, file),
  nearbyPlaces: (lat, lng) => get(`/api/nearby?lat=${lat}&lng=${lng}`),
  // Not wanted, ever — hidden from this account's results everywhere (see
  // api/main.py's /api/dismissed and the dismissed_picks filter it applies
  // inside get_results/get_surprise), not just removed from the current list.
  getDismissed: () => get('/api/dismissed'),
  dismissItem: (id) => put(`/api/dismissed/${encodeURIComponent(id)}`),
  undismissItem: (id) => del(`/api/dismissed/${encodeURIComponent(id)}`),
  // Usage-event logging only (see api/main.py's /api/log/booking_click) —
  // the booking link itself is a plain client-side deep-link, so this is
  // the only way to know a booking button actually got followed.
  logBookingClick: (itemName, provider) => post('/api/log/booking_click', { item_name: itemName, provider }),
  // Trip planning (see api/main.py's /api/trips, users/{uid}/trips).
  getTrips: () => get('/api/trips'),
  createTrip: (trip) => post('/api/trips', trip),
  getTrip: (id) => get(`/api/trips/${encodeURIComponent(id)}`),
  updateTrip: (id, trip) => put(`/api/trips/${encodeURIComponent(id)}`, trip),
  deleteTrip: (id) => del(`/api/trips/${encodeURIComponent(id)}`),
  setAnchorEvent: (tripId, anchor) => put(`/api/trips/${encodeURIComponent(tripId)}/anchor`, anchor),
  clearAnchorEvent: (tripId) => del(`/api/trips/${encodeURIComponent(tripId)}/anchor`),
  shareTrip: (tripId) => post(`/api/trips/${encodeURIComponent(tripId)}/share`, {}),
  unshareTrip: (tripId) => del(`/api/trips/${encodeURIComponent(tripId)}/share`),
  // Rendered as the trip banner's "Open time" row (ResultsFeed.jsx's
  // TripSlots) — see api/main.py's get_trip_slots/_trip_time_slots. Still
  // just which blocks are free, not which picks go in them — slot-aware
  // ranking is its own, separate story.
  getTripSlots: (tripId) => get(`/api/trips/${encodeURIComponent(tripId)}/slots`),
  getTripScorecard: (tripId) => get(`/api/trips/${encodeURIComponent(tripId)}/scorecard`),
  // Public — no account needed, see api/main.py's get_shared_trip. Reuses
  // get()'s fetch even though there's normally no signed-in token to
  // attach; getIdToken() just resolves to null for an anonymous visitor.
  getSharedTrip: (token) => get(`/api/trips/shared/${encodeURIComponent(token)}`),
  // Mints a personal access token for the MCP server (api/mcp_server.py) —
  // shown once, not retrievable again (see api/main.py's /api/tokens). The
  // only way to get one otherwise is a raw curl with a manually-extracted
  // Firebase ID token, since the signed-in session lives inside the React
  // bundle, not anywhere a browser console can reach it.
  createToken: () => post('/api/tokens', {}),
  // Admin approval page (see web/src/screens/Admin.jsx, at /admin) —
  // gated server-side by ADMIN_EMAILS (api/auth.py's require_admin), not
  // by anything client-side; a non-admin hitting these just gets a 403.
  adminListUsers: () => get('/api/admin/users'),
  adminUsage: (email = '') => get(`/api/admin/usage?email=${encodeURIComponent(email)}`),
  adminApprove: (email) => post('/api/admin/approve', { email }),
  adminPreapprove: (email) => post('/api/admin/preapprove', { email }),
  adminRevoke: (email) => post('/api/admin/revoke', { email }),
};
