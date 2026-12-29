// The small line icons of the header and the Table toggles (tangentswarm #962). Each is an inline
// SVG in the text color, hidden from a screen reader: the control has its own name.
const svg = (body: string): string =>
  `<svg class="hicon" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${body}</svg>`;

export const ICONS = {
  table: svg('<path d="M2 3h12v10H2zM2 6.5h12M2 9.8h12M6 3v10"/>'),
  boards: svg('<path d="M2 3h3v10H2zM6.5 3h3v6h-3zM11 3h3v8h-3z"/>'),
  windows: svg('<rect x="2" y="3" width="12" height="10" rx="1.5"/><path d="M2 6h12"/>'),
  events: svg('<path d="M1.5 9H4l2-6 3.5 10L12 7.5h2.5"/>'),
  mergeQueue: svg('<circle cx="4.5" cy="3.5" r="1.7"/><circle cx="4.5" cy="12.5" r="1.7"/><circle cx="11.5" cy="9" r="1.7"/><path d="M4.5 5.2v5.6M4.5 5.2c0 2.6 2 3.8 5.3 3.8"/>'),
  interactive: svg('<rect x="1.5" y="3" width="13" height="10" rx="1.5"/><path d="M4.5 6.2l2 1.8-2 1.8M8.5 10h3"/>'),
  emptyColumns: svg('<path d="M2 3h4v10H2zM10 3h4v10h-4z" stroke-dasharray="2 1.8"/>'),
  swimlanes: svg('<path d="M2 4h12M2 8h12M2 12h12"/>'),
};
