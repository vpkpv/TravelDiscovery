import React from 'react';
import { theme } from '../theme.js';
import { PhoneShell } from './PhoneShell.jsx';

// There's no router or other error handling above App, so before this any
// render-time exception unmounted the whole tree and left a completely
// blank page with no way out short of clearing site data — reported live
// as "tapping the home screen icon doesn't pull up anything". This turns
// that into a visible screen with a reload and a reset of the saved
// on-device state (the usual culprit: a saved shape the current code
// doesn't expect). The account's prefs in Firestore are untouched, so a
// reset still restores taste via App.jsx's cross-device pull.
export class ErrorBoundary extends React.Component {
  constructor(props) {
    super(props);
    this.state = { error: null };
  }

  static getDerivedStateFromError(error) {
    return { error };
  }

  componentDidCatch(error, info) {
    console.error('App crashed:', error, info?.componentStack);
  }

  reset = () => {
    try {
      localStorage.removeItem(this.props.storageKey);
    } catch {
      // storage unavailable — reload below is still the best we can do
    }
    window.location.replace('/');
  };

  render() {
    if (!this.state.error) return this.props.children;
    const btn = {
      border: `1.5px solid ${theme.border}`, borderRadius: 18, padding: '12px 20px',
      background: theme.card, fontSize: 14, fontWeight: 600, color: theme.text, cursor: 'pointer',
    };
    return (
      <PhoneShell>
        <div style={{ display: 'flex', flexDirection: 'column', flex: 1, alignItems: 'center', justifyContent: 'center', padding: 28, textAlign: 'center', gap: 16 }}>
          <div style={{ fontFamily: theme.fontDisplay, fontSize: 26 }}>Something went wrong</div>
          <div style={{ fontSize: 14, color: theme.textMuted, maxWidth: 280 }}>
            The app hit an error loading this screen. Your saved taste is safe.
          </div>
          <button onClick={() => window.location.reload()} style={btn}>Reload</button>
          <div onClick={this.reset} style={{ fontSize: 13, color: theme.textFaint, cursor: 'pointer', textDecoration: 'underline' }}>
            Reset this device and start fresh
          </div>
          <div style={{ fontSize: 11, color: theme.textFaint, maxWidth: 280, wordBreak: 'break-word' }}>
            {String(this.state.error?.message || this.state.error)}
          </div>
        </div>
      </PhoneShell>
    );
  }
}
