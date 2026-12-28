// Which board the swarm's own snapshot keeps current (tangentswarm #901). The snapshot
// (tangentswarm.boardcache.PATH) is of one board, the [project] entry of the config. The swarm
// patches it from each webhook and reads the board again every 30 min with its own quota, so
// the status page does not read that board on its TTL. The snapshot holds only open items; the
// closed ones come from the page's own cache, which the board events patch.

// at: when the swarm last read the board (seconds). An old one means that the swarm does not
// sync it now, so the TTL read of the page counts again.
export function snapshotCovers(
  key: string, snapshotKey: string | undefined,
  snap: {at: number; cards: unknown[]} | null, nowMs: number, maxAgeMs: number,
): boolean {
  return !!snapshotKey && key === snapshotKey && !!snap && snap.cards.length > 0
    && snap.at > 0 && nowMs - snap.at * 1000 < maxAgeMs
}
