import { useState } from 'react';
import { theme } from '../theme.js';

// A native date/datetime input that shows a hint while empty. iOS Safari
// renders an empty date input as a blank box (it ignores `placeholder`), so
// the hint is an overlay that lets taps through to the input. While the hint
// shows, the input's own text (desktop Chrome's "mm/dd/yyyy") is hidden so
// the two don't overlap; focusing the field brings it back for typing.
export function DateField({ type = 'date', value, onChange, placeholder, style }) {
  const [focused, setFocused] = useState(false);
  const showHint = !value && !focused;
  return (
    <div style={{ position: 'relative', minWidth: 0 }}>
      <input
        type={type}
        value={value}
        onChange={onChange}
        onFocus={() => setFocused(true)}
        onBlur={() => setFocused(false)}
        aria-label={placeholder}
        style={{ ...style, color: showHint ? 'transparent' : style?.color }}
      />
      {showHint && (
        <span
          aria-hidden="true"
          style={{
            position: 'absolute', left: 17, top: '50%', transform: 'translateY(-50%)',
            fontSize: 15, color: theme.textFaint, pointerEvents: 'none',
            whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis', maxWidth: 'calc(100% - 34px)',
          }}
        >
          {placeholder}
        </span>
      )}
    </div>
  );
}
