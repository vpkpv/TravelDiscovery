import { useRef, useState } from 'react';
import { theme } from '../theme.js';
import { StepHeader } from '../components/StepHeader.jsx';
import { api } from '../api.js';
import { DateField } from '../components/DateField.jsx';

// Trip planning's foundational story (see the Product Backlog artifact's
// "Trips" epic) — dates, base address and party size, saved to
// users/{uid}/trips so a later anchor event/time-slot/ranking story has a
// real trip id to hang off of. Skippable: a trip isn't required to browse
// discovery results, same as every other onboarding step in this flow.
export function TripSetup({ city, onContinue, onSkip }) {
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [baseAddress, setBaseAddress] = useState('');
  const [partySize, setPartySize] = useState('1');
  // Anchor event (a concert, show, reservation — see the "Anchor event"
  // backlog story) is optional and only set once the trip itself exists,
  // since /api/trips/{id}/anchor needs a real trip id to attach to.
  const [anchorVenue, setAnchorVenue] = useState('');
  const [anchorTime, setAnchorTime] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  const canContinue = startDate && endDate && baseAddress.trim();

  // Holds the trip once createTrip succeeds, surviving re-renders (and a
  // retry) without itself triggering one — a plain useState here would
  // work too, but a ref makes it clearer this is just a "did we already
  // do this part" latch, not something that should ever drive a render.
  // Without it, a dropped connection between createTrip succeeding and
  // setAnchorEvent returning landed in the catch block below, and tapping
  // Continue again called createTrip a second time — a duplicate,
  // anchor-less trip alongside the first one, now orphaned in Firestore.
  const createdTripRef = useRef(null);

  const handleContinue = async () => {
    if (!canContinue) return;
    setSaving(true);
    setError('');
    try {
      let trip = createdTripRef.current;
      if (!trip) {
        trip = await api.createTrip({
          city: city.slug || city.id,
          start_date: startDate,
          end_date: endDate,
          base_address: baseAddress.trim(),
          party_size: Math.max(1, parseInt(partySize, 10) || 1),
        });
        createdTripRef.current = trip;
      }
      if (anchorVenue.trim() && anchorTime) {
        trip = await api.setAnchorEvent(trip.id, { venue_name: anchorVenue.trim(), start_time: anchorTime });
      }
      onContinue(trip);
    } catch {
      setError("Couldn't save your trip — check your connection and try again.");
    } finally {
      setSaving(false);
    }
  };

  const inputStyle = {
    border: `1px solid ${theme.border}`, borderRadius: 14, padding: '12px 16px',
    fontSize: 15, color: theme.text, background: theme.card, outline: 'none', width: '100%',
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1 }}>
      <StepHeader
        step={5} total={5}
        title="Set up your trip"
        subtitle={`A few details for ${city.name} — we'll use these to time and place your picks.`}
      />
      <div style={{ flex: 1, overflowY: 'auto', overflowX: 'hidden', padding: '20px 26px 8px', display: 'flex', flexDirection: 'column', gap: 16 }}>
        <div style={{ display: 'flex', gap: 12 }}>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 13, color: theme.textMuted, marginBottom: 6 }}>Arrive</div>
            <DateField value={startDate} onChange={(e) => setStartDate(e.target.value)} placeholder="Pick a date" style={inputStyle} />
          </div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 13, color: theme.textMuted, marginBottom: 6 }}>Depart</div>
            <DateField value={endDate} onChange={(e) => setEndDate(e.target.value)} placeholder="Pick a date" style={inputStyle} />
          </div>
        </div>
        <div>
          <div style={{ fontSize: 13, color: theme.textMuted, marginBottom: 6 }}>Where you're staying</div>
          <input
            type="text"
            value={baseAddress}
            onChange={(e) => setBaseAddress(e.target.value)}
            placeholder="Hotel or neighborhood address"
            style={inputStyle}
          />
        </div>
        <div>
          <div style={{ fontSize: 13, color: theme.textMuted, marginBottom: 6 }}>Party size</div>
          <input
            type="number"
            min={1}
            value={partySize}
            // Plain string state while typing, not an immediately-clamped
            // number — clamping empty input to 1 on every keystroke (the
            // previous Math.max(1, Number(e.target.value) || 1)) forced
            // the field back to "1" the instant a backspace emptied it,
            // so there was no way to clear it and type a different value
            // (confirmed live: the field looked stuck, unable to update).
            onChange={(e) => setPartySize(e.target.value)}
            onBlur={() => setPartySize((p) => String(Math.max(1, parseInt(p, 10) || 1)))}
            style={{ ...inputStyle, width: 90 }}
          />
        </div>
        <div style={{ borderTop: `1px solid ${theme.border}`, paddingTop: 16, marginTop: 4 }}>
          <div style={{ fontSize: 13, color: theme.textMuted, marginBottom: 10 }}>
            Anchor event <span style={{ color: theme.textFaint }}>(optional) — a concert, show, or reservation to plan the trip around</span>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
            <input
              type="text"
              value={anchorVenue}
              onChange={(e) => setAnchorVenue(e.target.value)}
              placeholder="Venue (e.g. Walt Disney Concert Hall)"
              style={inputStyle}
            />
            <DateField
              type="datetime-local"
              value={anchorTime}
              onChange={(e) => setAnchorTime(e.target.value)}
              placeholder="Date and time"
              style={inputStyle}
            />
          </div>
        </div>
        {error && <div style={{ fontSize: 13.5, color: theme.accentFood }}>{error}</div>}
      </div>
      <div style={{ padding: '14px 26px 32px', display: 'flex', flexDirection: 'column', gap: 10 }}>
        <button
          onClick={handleContinue}
          disabled={!canContinue || saving}
          style={{
            background: theme.text, color: theme.white, width: '100%', height: 54, borderRadius: 27,
            border: 'none', fontWeight: 600, fontSize: 16, opacity: canContinue && !saving ? 1 : 0.5,
            cursor: canContinue && !saving ? 'pointer' : 'default',
          }}
        >
          {saving ? 'Saving…' : 'Continue'}
        </button>
        <div onClick={onSkip} style={{ textAlign: 'center', fontSize: 13.5, color: theme.textFaint, cursor: 'pointer' }}>
          Skip for now
        </div>
      </div>
    </div>
  );
}
