// tangentswarm #690: the column names of the status page are the live GitHub Status option names.
// Some sources give the swarm's own name of a column instead: the Project 4 snapshot
// (~/.cache/swarm-board-snapshot.json, which hr-gate and active-gate fill with their internal
// names), a swarm move row of the events DB (the internal column key), and the configured
// columns of dump_boards.py (the internal keys). The internal key of the Merging column is
// "Pending" (it was shown as Staging before tangentswarm #795), and the Blocked column was "Parked" before tangentswarm #432. Worker-session
// parking (the parked workers) is a different thing: this file does not touch it.
//
// Each group is one column: the GitHub name first, then the other names it has had.
const GROUPS: string[][] = [
  ['Blocked', 'Parked'],
  ['Merging', 'Staging', 'Pending', 'Approved'],
]

// The name of column `name` on a board with these Status options: the name itself when it is an
// option, else the option of its group, else the GitHub name of its group (never "Parked").
// Any other name (or an empty one) comes back as it is.
export function liveColumn(name: string, options?: readonly string[] | null): string {
  if (!name) return name
  const opts = options || []
  if (opts.includes(name)) return name
  const group = GROUPS.find((g) => g.includes(name))
  if (!group) return name
  return group.find((n) => opts.includes(n)) || group[0]
}

// The columns of a board as live names, each once, in order.
export function liveColumns(columns: readonly string[] | null | undefined, options?: readonly string[] | null): string[] {
  return [...new Set((columns || []).map((c) => liveColumn(c, options)))]
}
