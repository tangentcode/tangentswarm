// The start-capacity line in the header of the Windows tab (tangentswarm #553): how many more
// workers the swarm can start now. It was the second header line of the Agents screen of the
// events panel. The data is `capacity` of /status/api/windows (server/dump_status.py,
// livestate.capacity): {free, why}. free is null when the host state could not be read.
export interface Capacity {
  free?: number | null;
  why?: string;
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
