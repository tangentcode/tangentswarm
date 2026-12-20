// The start-capacity line in the header of the Windows tab (tangentswarm #553): how many more
// workers the swarm can start now. It was the second header line of the Agents screen of the
// events panel. The data is `capacity` of /status/api/windows (server/dump_status.py,
// livestate.capacity): {free, why}. free is null when the host state could not be read.
export interface Capacity {
  free?: number | null;
  why?: string;
  claudes?: number | null;       // the counted Claudes (tangentswarm #663)
  max_claudes?: number | null;   // their cap
  working?: number | null;       // how many of the counted Claudes are busy (tangentswarm #745)
}

export interface CapacityLine {
  text: string;
  cls: 'cap-ok' | 'cap-no' | 'cap-unknown' | '';
}

export function capacityLine(cap: Capacity | null | undefined): CapacityLine {
  if (!cap || typeof cap !== 'object') return { text: '', cls: '' };   // an older server: no line
  const free = cap.free;
  if (typeof free !== 'number' || !Number.isFinite(free)) {
    return { text: `capacity: unknown${cap.why ? `: ${cap.why}` : ''}`, cls: 'cap-unknown' };
  }
  if (free > 0) return { text: `capacity: ${free} ${free === 1 ? 'start' : 'starts'} free`, cls: 'cap-ok' };
  return { text: `capacity: none${cap.why ? `: ${cap.why}` : ''}`, cls: 'cap-no' };
}

// "<N>/<M> active" for the status line of the Table view (tangentswarm #663, #767): N is the
// counted Claudes of the capacity and M their cap. Empty when N or M is not known (an older
// server, or the host state could not be read), so the line never shows a wrong number. The
// working count of the capacity (#745) is not shown: #767 made the line short again.
const count = (v: unknown): v is number => typeof v === 'number' && Number.isInteger(v) && v >= 0;

export function agentsLine(cap: Capacity | null | undefined): string {
  if (!cap || typeof cap !== 'object') return '';
  const { claudes, max_claudes: max } = cap;
  if (!count(claudes) || !count(max)) return '';
  return `${claudes}/${max} active`;
}
