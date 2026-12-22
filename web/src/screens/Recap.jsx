import { theme } from '../theme.js';

// Landing screen for a returning user whose taste is already saved (see
// App.jsx's hasSavedTaste) — a one-glance recap of what's on file instead
// of walking them back through Welcome → genres → cuisines → chefs every
// visit. Editing goes through Settings, which edits the same persisted
// state; "Start over" is still there for someone who wants the full flow.
export function Recap({ state, onContinueCity, onPickCity, onEdit, onStartOver }) {
  const music = state.tasteMethod === 'spotify' && state.musicArtists.length
    ? state.musicArtists
    : state.musicGenres;
  const musicLabel = state.tasteMethod === 'spotify' && state.musicArtists.length
    ? 'Music (from Spotify)'
    : 'Music';

  const labelStyle = { fontSize: 12.5, letterSpacing: '0.06em', color: theme.textFaint, textTransform: 'uppercase', marginBottom: 8 };
  const sectionStyle = { padding: '16px 18px', borderTop: `1px solid ${theme.border}` };

  const Pills = ({ items, max = 8, empty }) => {
    if (!items.length) return <div style={{ fontSize: 14, color: theme.textFaint }}>{empty}</div>;
    const shown = items.slice(0, max);
    const extra = items.length - shown.length;
    return (
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8 }}>
        {shown.map((x) => (
          <span key={x} style={{ background: theme.chipBg, color: theme.chipText, borderRadius: 14, padding: '6px 12px', fontSize: 13.5 }}>{x}</span>
        ))}
        {extra > 0 && <span style={{ fontSize: 13.5, color: theme.textFaint, padding: '6px 4px' }}>+{extra} more</span>}
      </div>
    );
  };

  const primaryBtn = {
    border: 'none', borderRadius: 18, padding: '16px 20px', background: theme.accentFood, color: theme.white,
    fontSize: 16, fontWeight: 700, cursor: 'pointer', textAlign: 'center',
  };
  const secondaryBtn = {
    border: `1.5px solid ${theme.border}`, borderRadius: 18, padding: '14px 20px', background: theme.card,
    color: theme.text, fontSize: 15, fontWeight: 600, cursor: 'pointer', textAlign: 'center',
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', flex: 1 }}>
      <div style={{ padding: '48px 24px 0' }}>
        <div style={{ fontFamily: theme.fontDisplay, fontWeight: 600, fontSize: 34, letterSpacing: '-.03em' }}>Welcome back</div>
        <div style={{ marginTop: 8, fontSize: 15, color: theme.textMuted }}>Here's the taste we're matching to.</div>
      </div>

      <div style={{ flex: 1, overflowY: 'auto', padding: '20px 24px 24px' }}>
        <div style={{ background: theme.card, borderRadius: 20, boxShadow: theme.shadowCard, overflow: 'hidden' }}>
          <div style={{ ...sectionStyle, borderTop: 'none' }}>
            <div style={labelStyle}>{musicLabel}</div>
            <Pills items={music} empty="Nothing picked yet." />
          </div>
          <div style={sectionStyle}>
            <div style={labelStyle}>Cuisines</div>
            <Pills items={state.cuisines} max={10} empty="Nothing picked yet." />
          </div>
          <div style={sectionStyle}>
            <div style={labelStyle}>Chefs & places you love</div>
            <Pills items={state.favoriteChefs} empty="None added." />
          </div>
          <div onClick={onEdit} style={{ ...sectionStyle, cursor: 'pointer', color: theme.accentFood, fontWeight: 600, fontSize: 14.5 }}>
            Edit my taste
          </div>
        </div>

        <div style={{ display: 'flex', flexDirection: 'column', gap: 12, marginTop: 24 }}>
          {state.city && (
            <button onClick={onContinueCity} style={primaryBtn}>Continue in {state.city.name}</button>
          )}
          <button onClick={onPickCity} style={state.city ? secondaryBtn : primaryBtn}>
            {state.city ? 'Pick a different city' : 'Pick a city'}
          </button>
        </div>

        <div onClick={onStartOver} style={{ marginTop: 20, textAlign: 'center', fontSize: 13, color: theme.textFaint, textDecoration: 'underline', cursor: 'pointer' }}>
          Start setup over
        </div>
      </div>
    </div>
  );
}
