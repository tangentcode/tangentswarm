// Which Claude transcript belongs to a window or a parked row (tangentswarm #896).
//
// dump_status.py gives each row transcript_cwd and transcript_session: the recorded session when
// its file exists, else the newest one of the worktree. So the popup offers the transcript only
// when there is one, and /status/api/transcript reads the same file. A row without a transcript
// has two empty strings: then the worktree and the recorded session are used, as before #896.

export interface TranscriptRow {
  worktree?: string;
  session?: string;
  transcript_cwd?: string;
  transcript_session?: string;
}

export function transcriptRef(row: TranscriptRow): { worktree: string; session: string } {
  if (row.transcript_cwd && row.transcript_session) {
    return { worktree: row.transcript_cwd, session: row.transcript_session };
  }
  return { worktree: row.worktree || '', session: row.session || '' };
}

// The name of the Claude project directory of a directory: Claude writes each character that is
// not a letter or a digit as "-" (the same rule as found_session in dump_status.py, #592).
export const projectName = (dir: string): string => dir.replace(/[^A-Za-z0-9]/g, '-');
