import { useEffect, useState } from 'react';
import { theme } from '../theme.js';
import { api } from '../api.js';

// Today's date as YYYY-MM-DD in the device's own local timezone — plain
// `new Date().toISOString()` converts to UTC first, so anyone west of
// Greenwich in the evening (confirmed live: Mexico City, evening) got
// tomorrow's date as the "default" instead of today's.
function todayLocal() {
  const d = new Date();
  return new Date(d.getTime() - d.getTimezoneOffset() * 60000).toISOString().slice(0, 10);
}

// A log of places this account has actually been to — distinct from Saved
// (planning) and the in-feed Dismiss — see api/main.py's /api/diary. Each
// entry is its own id (not keyed by venue), so a revisit is just another
// entry, not an overwrite. `purchases` (optional, per entry) covers
// something like a winery tasting or wine-club order — a list of
// {name, price, quantity} rows — not just a plain restaurant visit.
// `currentCity` — the city the app is currently browsing (App.jsx's
// state.city), used only to default the add-entry form's City field: most
// diary entries happen on an active trip, and "I'm currently looking at
// Puebla" is a much better guess than leaving it blank for the user to
// type every time, including for a "check in nearby" pick, which only
// ever had a name/address from Places, never a clean city name.
export function Diary({ onDone, currentCity }) {
  const [entries, setEntries] = useState(null); // null = still loading
  const [error, setError] = useState('');
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState('');
  const [city, setCity] = useState(currentCity?.name || '');
  const [visitedAt, setVisitedAt] = useState(todayLocal);
  const [rating, setRating] = useState(0);
  const [notes, setNotes] = useState('');
  const [purchases, setPurchases] = useState([]); // [{name, price, quantity}]
  const [addr, setAddr] = useState(''); // filled by "check in nearby" below, or left blank for a manually-typed entry
  const [placeId, setPlaceId] = useState(''); // Google Places id, filled by "check in nearby" only — a manually-typed entry has no reliable way to resolve one, so this stays blank there. Lets the backend match a diary entry back to the exact same venue in the Results catalog (see main.py's _diary_affinity) — a manually-typed entry just can't take part in that until/unless it's resolved some other way.
  const [nearby, setNearby] = useState(null); // null = not searching, [] = no results, [...] = candidates to pick from
  const [nearbyLoading, setNearbyLoading] = useState(false);
  const [photoFiles, setPhotoFiles] = useState([]); // staged File objects, uploaded only once the entry itself exists
  const [photoPreviews, setPhotoPreviews] = useState([]); // matching object URLs, for a thumbnail row while still editing
  const [saving, setSaving] = useState(false);
  const [viewing, setViewing] = useState(null); // the entry object a tap opened, or null — everything on a card is already visible inline, but cramped (full notes/all photos truncated to a small row), so this is a focused, full-size view of the same data, not new data
  const [addingPhotoTo, setAddingPhotoTo] = useState(false); // true while a photo upload to an already-saved entry (from the detail view) is in flight
  const [editingNotes, setEditingNotes] = useState(false);
  const [notesDraft, setNotesDraft] = useState('');
  const [savingNotes, setSavingNotes] = useState(false);
  const [lightbox, setLightbox] = useState(null); // photo URL tapped from a thumbnail, shown full-size, or null

  useEffect(() => {
    api.getDiary()
      .then((d) => setEntries(Object.entries(d.items || {}).map(([id, entry]) => ({ id, ...entry }))))
      .catch(() => setError("Couldn't load your diary — check your connection."));
  }, []);

  const sorted = (entries || []).slice().sort((a, b) => (b.visited_at || '').localeCompare(a.visited_at || ''));

  const addPurchaseRow = () => setPurchases([...purchases, { name: '', price: '', quantity: 1 }]);
  const updatePurchase = (i, patch) =>
    setPurchases(purchases.map((p, idx) => (idx === i ? { ...p, ...patch } : p)));
  const removePurchase = (i) => setPurchases(purchases.filter((_, idx) => idx !== i));

  // Lets a check-in confirm "I'm here" with a tap instead of typing a name
  // and city by hand — real, grounded nearby places (see api/places.py's
  // find_nearby_places), not a free-text guess. Geolocation itself is
  // browser-mediated (the permission prompt, GPS fix) — nothing here can
  // speed that up, only react to what it returns.
  const checkInNearby = () => {
    setNearby([]);
    setNearbyLoading(true);
    setError('');
    if (!navigator.geolocation) {
      setNearbyLoading(false);
      setError("This browser can't share your location — type the name in instead.");
      return;
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        api.nearbyPlaces(pos.coords.latitude, pos.coords.longitude)
          .then((d) => setNearby(d.places || []))
          .catch(() => setError("Couldn't look up nearby places — check your connection."))
          .finally(() => setNearbyLoading(false));
      },
      () => {
        setNearbyLoading(false);
        setError("Couldn't get your location — check Settings > Privacy > Location Services, or type the name in instead.");
      },
      { enableHighAccuracy: true, timeout: 10000 },
    );
  };
  const pickNearby = (place) => {
    setName(place.name);
    setAddr(place.addr || '');
    setPlaceId(place.place_id || '');
    setNearby(null);
  };

  const addPhotos = (fileList) => {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    setPhotoFiles((f) => [...f, ...files]);
    setPhotoPreviews((p) => [...p, ...files.map((f) => URL.createObjectURL(f))]);
  };
  const removePhoto = (i) => {
    setPhotoFiles((f) => f.filter((_, idx) => idx !== i));
    setPhotoPreviews((p) => {
      URL.revokeObjectURL(p[i]);
      return p.filter((_, idx) => idx !== i);
    });
  };

  // Adds a photo to an entry that's already saved — the add-entry form's
  // photo picker above only ever attached to a brand-new entry, with no
  // way to go back and add one to a past visit afterward. The upload
  // endpoint itself (api.uploadDiaryPhoto) already takes any entry_id, not
  // just a fresh one, so this is a thin wrapper: upload, then patch both
  // the detail view and the underlying list with the new photo, same
  // shape api/main.py's own ArrayUnion already produced server side.
  const addPhotoToEntry = async (entryId, fileList) => {
    const files = Array.from(fileList || []);
    if (!files.length) return;
    setAddingPhotoTo(true);
    try {
      // One at a time, not Promise.all — these are real uploads (not just
      // Firestore writes), and uploading several large photos in parallel
      // on a mobile connection is more likely to time one out than to
      // finish any faster; a failed one here still lets the rest proceed.
      for (const file of files) {
        try {
          const { url } = await api.uploadDiaryPhoto(entryId, file);
          setEntries((entries || []).map((e) => (e.id === entryId ? { ...e, photos: [...(e.photos || []), url] } : e)));
          setViewing((v) => (v && v.id === entryId ? { ...v, photos: [...(v.photos || []), url] } : v));
        } catch {
          setError("Couldn't add one of those photos — check your connection and try again.");
        }
      }
    } finally {
      setAddingPhotoTo(false);
    }
  };

  // Notes were visible in the detail view but never editable after an
  // entry was saved — editDiaryEntry (PUT /api/diary/{entry_id}) already
  // existed for exactly this, just never wired to anything. That endpoint
  // replaces the whole stored entry, not a partial patch, so this sends
  // viewing's full current data with just notes swapped in, not notes alone.
  const saveNotesEdit = async () => {
    const { id, ...entryData } = viewing;
    setSavingNotes(true);
    try {
      const updated = { ...entryData, notes: notesDraft.trim() };
      await api.editDiaryEntry(id, updated);
      setEntries((entries || []).map((e) => (e.id === id ? { id, ...updated } : e)));
      setViewing({ id, ...updated });
      setEditingNotes(false);
    } catch {
      setError("Couldn't save that note — check your connection and try again.");
    } finally {
      setSavingNotes(false);
    }
  };

  const resetForm = () => {
    setName('');
    setCity(currentCity?.name || '');
    setAddr('');
    setPlaceId('');
    setVisitedAt(todayLocal());
    setRating(0);
    setNotes('');
    setPurchases([]);
    setNearby(null);
    photoPreviews.forEach((u) => URL.revokeObjectURL(u));
    setPhotoFiles([]);
    setPhotoPreviews([]);
    setAdding(false);
  };

  const submit = async () => {
    const trimmedName = name.trim();
    // Every call to api.addDiaryEntry mints a brand-new entry_id server
    // side — there's nothing idempotent about it, so a second tap while
    // the first is still in flight (or that looked like it failed when it
    // actually hadn't yet) creates a genuine second record, not a retry of
    // the same one (confirmed live: several taps on one slow save produced
    // several diary entries for the same visit). Ignoring re-entrant taps
    // here is the fix; resetForm() below still only fires after a real
    // success, so a tap that's actually needed as a retry still works.
    if (!trimmedName || saving) return;
    setSaving(true);
    const entry = {
      name: trimmedName,
      city: city.trim(),
      addr: addr.trim(),
      place_id: placeId || null,
      visited_at: visitedAt,
      rating: rating || null,
      notes: notes.trim(),
      purchases: purchases
        .map((p) => ({ name: p.name.trim(), price: p.price === '' ? null : Number(p.price), quantity: Number(p.quantity) || 1 }))
        .filter((p) => p.name),
    };
    try {
      const { entry_id } = await api.addDiaryEntry(entry);
      // Uploaded one at a time, after the entry exists — the endpoint
      // needs a real entry_id to attach each photo to (see api/main.py's
      // POST /api/diary/{entry_id}/photo). Best-effort per file: one
      // failing (a dropped connection mid-upload) shouldn't lose the
      // entry itself or the photos that did make it.
      const photos = [];
      for (const file of photoFiles) {
        try {
          const { url } = await api.uploadDiaryPhoto(entry_id, file);
          photos.push(url);
        } catch {
          // best-effort — see comment above
        }
      }
      setEntries([...(entries || []), { id: entry_id, ...entry, photos }]);
      resetForm();
    } catch {
      setError("Couldn't save that entry — check your connection and try again.");
    } finally {
      setSaving(false);
    }
  };

  const removeEntry = async (id) => {
    setEntries((entries || []).filter((e) => e.id !== id));
    try {
      await api.deleteDiaryEntry(id);
    } catch {
      // Best-effort — a failed delete just means it reappears on next load,
      // same tolerance as the optimistic-remove pattern elsewhere in the app.
    }
  };

  const sectionLabelStyle = { fontSize: 13, letterSpacing: '0.06em', color: theme.textFaint, textTransform: 'uppercase', margin: '20px 0 10px' };
  const inputStyle = {
    width: '100%', border: `1px solid ${theme.border}`, borderRadius: 12, padding: '10px 14px',
    fontSize: 15, color: theme.text, outline: 'none', boxSizing: 'border-box', fontFamily: 'inherit',
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1 }}>
      <div style={{ padding: '48px 24px 0', display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
        <div style={{ fontFamily: theme.fontDisplay, fontWeight: 600, fontSize: 28 }}>My Diary</div>
        <div onClick={onDone} style={{ cursor: 'pointer', fontSize: 14, fontWeight: 600, color: theme.text }}>Done</div>
      </div>

      <div style={{ flex: 1, overflowY: 'auto', padding: '0 24px 32px' }}>
        {error && <div style={{ fontSize: 13, color: theme.accentFood, marginTop: 16 }}>{error}</div>}

        {!adding ? (
          <div
            onClick={() => setAdding(true)}
            style={{
              marginTop: 20, display: 'flex', alignItems: 'center', justifyContent: 'center', gap: 8,
              border: `1.5px dashed ${theme.border}`, borderRadius: 16, padding: '14px', cursor: 'pointer',
              color: theme.textMuted, fontWeight: 600, fontSize: 14.5,
            }}
          >
            + Log a visit
          </div>
        ) : (
          <div style={{ marginTop: 20, background: theme.card, border: `1px solid ${theme.border}`, borderRadius: 16, padding: 16, boxShadow: theme.shadowCard }}>
            <div style={{ ...sectionLabelStyle, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <span>Where</span>
              <span onClick={checkInNearby} style={{ cursor: 'pointer', color: theme.accentFood, fontWeight: 600, fontSize: 13, textTransform: 'none', letterSpacing: 0 }}>
                📍 Check in nearby
              </span>
            </div>
            {nearbyLoading && <div style={{ fontSize: 13.5, color: theme.textFaint, marginBottom: 8 }}>Finding places near you…</div>}
            {nearby !== null && !nearbyLoading && (
              <div style={{ marginBottom: 10 }}>
                {nearby.length === 0 && <div style={{ fontSize: 13.5, color: theme.textFaint, marginBottom: 8 }}>Nothing found nearby — type the name in instead.</div>}
                {nearby.map((p) => (
                  <div
                    key={p.place_id}
                    onClick={() => pickNearby(p)}
                    style={{ padding: '10px 12px', borderRadius: 12, background: theme.chipBg, marginBottom: 6, cursor: 'pointer' }}
                  >
                    <div style={{ fontWeight: 600, fontSize: 14.5 }}>{p.name}</div>
                    <div style={{ fontSize: 12.5, color: theme.textFaint, marginTop: 1 }}>{p.addr}</div>
                  </div>
                ))}
              </div>
            )}
            <input style={inputStyle} value={name} onChange={(e) => setName(e.target.value)} placeholder="Restaurant, winery, bar..." />
            {addr && <div style={{ fontSize: 12.5, color: theme.textFaint, marginTop: 4 }}>{addr}</div>}
            <div style={{ display: 'flex', gap: 10, marginTop: 10 }}>
              <input style={inputStyle} value={city} onChange={(e) => setCity(e.target.value)} placeholder="City" />
              <input style={{ ...inputStyle, maxWidth: 160 }} type="date" value={visitedAt} onChange={(e) => setVisitedAt(e.target.value)} />
            </div>

            <div style={sectionLabelStyle}>Your rating</div>
            <div style={{ display: 'flex', gap: 4 }}>
              {[1, 2, 3, 4, 5].map((n) => (
                <svg
                  key={n}
                  onClick={() => setRating(rating === n ? 0 : n)}
                  width="26" height="26" viewBox="0 0 24 24"
                  fill={n <= rating ? theme.badgeGold : 'none'}
                  stroke={n <= rating ? theme.badgeGold : theme.textFaint}
                  strokeWidth="1.6" style={{ cursor: 'pointer' }}
                >
                  <path d="M12 2l2.9 6.4 6.9.8-5.1 4.8 1.4 6.9L12 17.7l-6.1 3.2 1.4-6.9-5.1-4.8 6.9-.8z" />
                </svg>
              ))}
            </div>

            <div style={sectionLabelStyle}>Notes</div>
            <textarea
              style={{ ...inputStyle, minHeight: 70, resize: 'vertical' }}
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="What you had, what you'd order again..."
            />

            <div style={{ ...sectionLabelStyle, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
              <span>Wines / items (optional)</span>
              <span onClick={addPurchaseRow} style={{ cursor: 'pointer', color: theme.accentFood, fontWeight: 600, fontSize: 13, textTransform: 'none', letterSpacing: 0 }}>
                + Add
              </span>
            </div>
            {purchases.map((p, i) => (
              <div key={i} style={{ display: 'flex', gap: 8, alignItems: 'center', marginBottom: 8 }}>
                <input
                  style={{ ...inputStyle, flex: 2 }}
                  value={p.name}
                  onChange={(e) => updatePurchase(i, { name: e.target.value })}
                  placeholder="e.g. Estate Zinfandel"
                />
                <input
                  style={{ ...inputStyle, flex: 1 }}
                  type="number" step="0.01"
                  value={p.price}
                  onChange={(e) => updatePurchase(i, { price: e.target.value })}
                  placeholder="$"
                />
                <input
                  style={{ ...inputStyle, width: 56, flex: '0 0 56px' }}
                  type="number" min="1"
                  value={p.quantity}
                  onChange={(e) => updatePurchase(i, { quantity: e.target.value })}
                />
                <span onClick={() => removePurchase(i)} style={{ cursor: 'pointer', color: theme.textFaint, fontWeight: 700, padding: 4 }}>×</span>
              </div>
            ))}

            <div style={sectionLabelStyle}>Photos (optional)</div>
            <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
              {photoPreviews.map((src, i) => (
                <div key={src} style={{ position: 'relative', width: 64, height: 64 }}>
                  <img src={src} alt="" style={{ width: 64, height: 64, borderRadius: 10, objectFit: 'cover', display: 'block' }} />
                  <div
                    onClick={() => removePhoto(i)}
                    style={{
                      position: 'absolute', top: -6, right: -6, width: 20, height: 20, borderRadius: 10,
                      background: theme.ink, color: theme.white, fontSize: 12, fontWeight: 700, lineHeight: '20px',
                      textAlign: 'center', cursor: 'pointer',
                    }}
                  >
                    ×
                  </div>
                </div>
              ))}
              <label
                style={{
                  width: 64, height: 64, borderRadius: 10, border: `1.5px dashed ${theme.border}`,
                  display: 'flex', alignItems: 'center', justifyContent: 'center', cursor: 'pointer',
                  color: theme.textFaint, fontSize: 24, fontWeight: 300,
                }}
              >
                +
                <input
                  type="file" accept="image/*" multiple
                  onChange={(e) => { addPhotos(e.target.files); e.target.value = ''; }}
                  style={{ display: 'none' }}
                />
              </label>
            </div>

            <div style={{ display: 'flex', gap: 10, marginTop: 16 }}>
              <div
                onClick={saving ? undefined : submit}
                style={{
                  flex: 1, textAlign: 'center', background: `linear-gradient(135deg, ${theme.accentFood}, ${theme.berry})`,
                  color: theme.white, borderRadius: 14, padding: '12px', fontWeight: 600, fontSize: 14.5,
                  cursor: saving ? 'default' : 'pointer',
                  opacity: saving ? 0.7 : name.trim() ? 1 : 0.5,
                }}
              >
                {saving ? 'Saving…' : 'Save entry'}
              </div>
              <div onClick={resetForm} style={{ textAlign: 'center', color: theme.textMuted, borderRadius: 14, padding: '12px 18px', fontWeight: 600, fontSize: 14.5, cursor: 'pointer' }}>
                Cancel
              </div>
            </div>
          </div>
        )}

        <div style={sectionLabelStyle}>Past visits</div>
        {entries === null && <div style={{ fontSize: 14, color: theme.textFaint }}>Loading…</div>}
        {entries !== null && sorted.length === 0 && (
          <div style={{ fontSize: 14, color: theme.textFaint }}>Nothing logged yet — add your first visit above.</div>
        )}
        {sorted.map((e) => (
          <div
            key={e.id}
            onClick={() => { setViewing(e); setEditingNotes(false); }}
            style={{ background: theme.card, border: `1px solid ${theme.border}`, borderRadius: 16, padding: 14, marginBottom: 10, cursor: 'pointer' }}
          >
            <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between' }}>
              <div>
                <div style={{ fontWeight: 700, fontSize: 15.5 }}>{e.name}</div>
                <div style={{ fontSize: 13, color: theme.textFaint, marginTop: 2 }}>
                  {[e.city, e.visited_at].filter(Boolean).join(' · ')}
                </div>
                {/* Not shown anywhere before this — a "check in nearby" entry
                    fills addr but leaves city blank, so without this line
                    that entry showed only a date, nothing identifying which
                    place it actually was (confirmed live: no way to tell
                    several same-day entries apart, or see this was stored). */}
                {e.addr && <div style={{ fontSize: 12, color: theme.textFaint, marginTop: 1 }}>{e.addr}</div>}
              </div>
              <span onClick={(ev) => { ev.stopPropagation(); removeEntry(e.id); }} style={{ cursor: 'pointer', color: theme.textFaint, fontWeight: 700, padding: 4 }}>×</span>
            </div>
            {!!e.rating && (
              <div style={{ display: 'flex', gap: 2, marginTop: 6 }}>
                {[1, 2, 3, 4, 5].map((n) => (
                  <svg key={n} width="14" height="14" viewBox="0 0 24 24" fill={n <= e.rating ? theme.badgeGold : 'none'} stroke={theme.badgeGold} strokeWidth="1.6">
                    <path d="M12 2l2.9 6.4 6.9.8-5.1 4.8 1.4 6.9L12 17.7l-6.1 3.2 1.4-6.9-5.1-4.8 6.9-.8z" />
                  </svg>
                ))}
              </div>
            )}
            {e.notes && <div style={{ fontSize: 13.5, color: theme.textMuted, marginTop: 6 }}>{e.notes}</div>}
            {!!(e.photos && e.photos.length) && (
              <div style={{ display: 'flex', gap: 6, marginTop: 8, overflowX: 'auto' }}>
                {e.photos.map((src) => (
                  <img
                    key={src} src={src} alt=""
                    onClick={(ev) => { ev.stopPropagation(); setLightbox(src); }}
                    style={{ width: 64, height: 64, borderRadius: 10, objectFit: 'cover', flexShrink: 0, cursor: 'pointer' }}
                  />
                ))}
              </div>
            )}
            {!!(e.purchases && e.purchases.length) && (
              <div style={{ marginTop: 8, borderTop: `1px solid ${theme.border}`, paddingTop: 8 }}>
                {e.purchases.map((p, i) => (
                  <div key={i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: 13, color: theme.textMuted, marginTop: 2 }}>
                    <span>{p.quantity > 1 ? `${p.quantity}× ` : ''}{p.name}</span>
                    {p.price != null && <span>${(p.price * p.quantity).toFixed(2)}</span>}
                  </div>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>

      {viewing && (
        <div
          onClick={() => { setViewing(null); setEditingNotes(false); }}
          style={{
            position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.4)', zIndex: 20,
            display: 'flex', alignItems: 'flex-end', justifyContent: 'center',
          }}
        >
          <div
            onClick={(ev) => ev.stopPropagation()}
            style={{
              background: theme.bg, borderRadius: '24px 24px 0 0', padding: '20px 24px 32px',
              width: '100%', maxWidth: 460, maxHeight: '85vh', overflowY: 'auto', boxShadow: theme.shadowCard,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'flex-start', justifyContent: 'space-between' }}>
              <div style={{ fontFamily: theme.fontDisplay, fontWeight: 600, fontSize: 22 }}>{viewing.name}</div>
              <div onClick={() => { setViewing(null); setEditingNotes(false); }} style={{ cursor: 'pointer', fontSize: 14, fontWeight: 600, color: theme.text, flexShrink: 0, marginLeft: 12 }}>Close</div>
            </div>
            <div style={{ fontSize: 13.5, color: theme.textFaint, marginTop: 4 }}>
              {[viewing.city, viewing.visited_at].filter(Boolean).join(' · ')}
            </div>
            {viewing.addr && <div style={{ fontSize: 13, color: theme.textFaint, marginTop: 2 }}>{viewing.addr}</div>}
            {!!viewing.rating && (
              <div style={{ display: 'flex', gap: 3, marginTop: 12 }}>
                {[1, 2, 3, 4, 5].map((n) => (
                  <svg key={n} width="20" height="20" viewBox="0 0 24 24" fill={n <= viewing.rating ? theme.badgeGold : 'none'} stroke={theme.badgeGold} strokeWidth="1.6">
                    <path d="M12 2l2.9 6.4 6.9.8-5.1 4.8 1.4 6.9L12 17.7l-6.1 3.2 1.4-6.9-5.1-4.8 6.9-.8z" />
                  </svg>
                ))}
              </div>
            )}
            <div style={{ marginTop: 16 }}>
              <div style={{ ...sectionLabelStyle, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span>Notes</span>
                {!editingNotes && (
                  <span
                    onClick={() => { setNotesDraft(viewing.notes || ''); setEditingNotes(true); }}
                    style={{ cursor: 'pointer', color: theme.accentFood, fontWeight: 600, fontSize: 13, textTransform: 'none', letterSpacing: 0 }}
                  >
                    {viewing.notes ? 'Edit' : '+ Add'}
                  </span>
                )}
              </div>
              {editingNotes ? (
                <div>
                  <textarea
                    autoFocus
                    value={notesDraft}
                    onChange={(e) => setNotesDraft(e.target.value)}
                    style={{
                      width: '100%', border: `1px solid ${theme.border}`, borderRadius: 12, padding: '10px 14px',
                      fontSize: 14.5, color: theme.text, outline: 'none', boxSizing: 'border-box', fontFamily: 'inherit',
                      minHeight: 80, resize: 'vertical',
                    }}
                  />
                  <div style={{ display: 'flex', gap: 14, marginTop: 8 }}>
                    <span
                      onClick={savingNotes ? undefined : saveNotesEdit}
                      style={{ cursor: savingNotes ? 'default' : 'pointer', color: theme.accentFood, fontWeight: 600, fontSize: 13.5, opacity: savingNotes ? 0.6 : 1 }}
                    >
                      {savingNotes ? 'Saving…' : 'Save'}
                    </span>
                    <span onClick={() => setEditingNotes(false)} style={{ cursor: 'pointer', color: theme.textFaint, fontWeight: 600, fontSize: 13.5 }}>
                      Cancel
                    </span>
                  </div>
                </div>
              ) : (
                viewing.notes && <div style={{ fontSize: 14.5, color: theme.textMuted, lineHeight: 1.5 }}>{viewing.notes}</div>
              )}
            </div>
            <div style={{ marginTop: 16 }}>
              <div style={{ ...sectionLabelStyle, display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span>Photos</span>
                <label style={{ cursor: addingPhotoTo ? 'default' : 'pointer', color: theme.accentFood, fontWeight: 600, fontSize: 13, textTransform: 'none', letterSpacing: 0, opacity: addingPhotoTo ? 0.6 : 1 }}>
                  {addingPhotoTo ? 'Uploading…' : '+ Add'}
                  <input
                    type="file" accept="image/*" multiple
                    disabled={addingPhotoTo}
                    onChange={(e) => { addPhotoToEntry(viewing.id, e.target.files); e.target.value = ''; }}
                    style={{ display: 'none' }}
                  />
                </label>
              </div>
              {!!(viewing.photos && viewing.photos.length) && (
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
                  {viewing.photos.map((src) => (
                    <img
                      key={src} src={src} alt=""
                      onClick={() => setLightbox(src)}
                      style={{ width: 110, height: 110, borderRadius: 14, objectFit: 'cover', cursor: 'pointer' }}
                    />
                  ))}
                </div>
              )}
            </div>
            {!!(viewing.purchases && viewing.purchases.length) && (
              <div style={{ marginTop: 16 }}>
                <div style={sectionLabelStyle}>Wines / items</div>
                {viewing.purchases.map((p, i) => (
                  <div key={i} style={{ display: 'flex', justifyContent: 'space-between', fontSize: 14.5, color: theme.textMuted, marginTop: 4 }}>
                    <span>{p.quantity > 1 ? `${p.quantity}× ` : ''}{p.name}</span>
                    {p.price != null && <span>${(p.price * p.quantity).toFixed(2)}</span>}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      )}

      {lightbox && (
        <div
          onClick={() => setLightbox(null)}
          style={{
            position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.9)', zIndex: 30,
            display: 'flex', alignItems: 'center', justifyContent: 'center', padding: 24,
          }}
        >
          <img src={lightbox} alt="" style={{ maxWidth: '100%', maxHeight: '100%', objectFit: 'contain', borderRadius: 8 }} />
        </div>
      )}
    </div>
  );
}
