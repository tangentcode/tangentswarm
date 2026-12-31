# AGENTS.md

Guidance for AI agents (swarm workers, Codex and other reviewers) in this repository.
README.md describes the package. This file gives the rules for changes and reviews.

## Tests

- Run only the exact test files you add or change, through `~/bin/test-slot`, never the whole
  suite: `~/bin/test-slot ~/.venvs/swarm-tmux/bin/python -m pytest tests/test_x.py`. The swarm
  runs a fixed unit set before the merge (`tangentswarm.mergesuite`, #977) and in the deploy: each test
  file that is not in `tests/full-only.txt`. It runs every test once an hour on main
  (`tangentswarm.hourlyci`, #1026). test-slot runs your tests at low priority and gives the slot to
  the Merging tests first, so they do not wait for you (#803, `runners.TEST_RULE`).
- A new test file is in the unit set. Add it to `tests/full-only.txt` only when it is slow or heavy (a real
  tmux server, real services, real sleeps).
- Tests use no network. Use the fakes in `tests/` (for example `boardfake.py`, `minbotfake.py`, `fake_shell.py`).
- NEVER delete or weaken a test unless you are told to.
- No test may hardcode a config value (a cap, a memory floor, a slot count, a timeout). Read the
  configured value, or set it with monkeypatch and assert on what you set. Check with
  `TANGENTSWARM_TEST_KNOBS` (README, "Tests"); the deploy runs the suite with non-default knobs. (#321)

## After you report

- Do NOT start background tasks or polling loops (sleep loops, Monitor, watchers) to wait for a
  Codex review or CI. The swarm tells you when one comes in, and it resumes you when you are parked.
- Do NOT file tickets yourself while you wait.
- When your work is done, report done and exit cleanly. The swarm parks you and resumes you when
  there is something to act on.
- Absolute rule (Michal, 2026-12-07): nothing of yours may run after you report done or file your
  question. No background tasks, no polling loops, no watchers. Exit with zero background
  processes. Any runtime after the report is forbidden. The close does not send /exit while
  Claude lists a background task, and it reports that as a worker bug. (#307)

## Pre-ready self-check

Most Codex rounds on tangentswarm PRs came from the same few classes of bug.
Before you mark a PR ready, check every changed code path against each class below.
Then fix the whole class, not only the named instance.
Do this self-review before the first `@codex review`, together with the edge-case checklist of
your brief (failure and rollback, stale or out-of-order events, existing or legacy state,
concurrent callers; `tangentswarm/edgecases.py`, #583). A Codex relay lists the P0/P1 findings
of the PR so far: check every changed code path for those classes too.

1. **Recheck state right before each action.** A card column, PR head, label, pane or file
   that you read earlier can be stale when you act on it. Read it again just before the move,
   merge, push, launch or delete. Skip or retry when it changed. (#68, #117, #138)
2. **Take the lock for every read-modify-write of shared state files.** Two daemons, a hook and
   a CLI can run at the same time. Hold one lock (for example `fcntl.flock`) across the read,
   the change and the write, and write atomically (temp file plus rename). (#66, #71, #103, #117)
3. **Record the outcome, not the attempt.** Write "done", "merged", "moved", "deployed" or
   "sent" only after the action succeeded and you checked the result. A failed or partial
   action must leave state that lets the next pass try again. (#90, #108, #129, #147)
4. **Qualify keys by repo.** PR numbers, issue numbers, branch names and card ids are not
   unique across repos and boards. Key state, caches, locks and log lines by owner/repo (and
   identity where it matters), never by a bare number. (#79, #90, #108, #128)
5. **Handle out-of-order and duplicate webhooks and events.** A late event can arrive after a
   newer one, and the same event can arrive twice. Make handlers idempotent, and ignore an event
   that is older than the state you already have (for example an old head sha). (#66, #71, #103, #117)
6. **Release every claim, lock or label on each failure path.** Code that takes a claim, a
   lock, a label, a slot or a queue entry must give it back when a later step fails: a failed
   move, post, launch or route. Use `try`/`finally` or an explicit rollback, and add a test that
   makes the later step fail and checks the release. (#455, #491, #583)

### One test per touched class

For each class above that your change touches, add at least one test that fails without the fix:

- an interleaving test for classes 1, 2 and 5: change the state between the read and the
  action, run two writers, or deliver events out of order or twice;
- a failure-path test for classes 3, 4 and 6: make the action fail and check that no success
  is recorded and that every claim, lock or label is released, or use the same number in two
  repos and check they do not collide.

Name the classes you checked and the tests you added in the PR body or the push summary.

### Board-flow changes: the state matrix

A change to a board-flow file (`fill.py`, `promoted.py`, `boardflow.py`, `stagingplace.py`,
`prestaging.py`, `watchdog.py` or `readymerge.py` in `tangentswarm/`) needs a state-matrix
test (#243). The matrix: each column empty, partly full and full; unlabeled and
`human-review` PRs at the head of Ready; Project 4 and Project 6; each feature flag on and off.

- Add one table-driven test row for each matrix cell that the change can reach, in a test
  file whose name contains `matrix` (for example `tests/test_fill_matrix.py`).
- In the PR body, list the cells that the tests cover in a `## State matrix` section.
- The swarm does not merge a PR that changes a board-flow file when no
  `tests/test_*matrix*.py` file changed (`tangentswarm/statematrix.py`).

## Review guidelines

For Codex and any other PR reviewer. The goal is a few findings that matter, not many rounds.

- Focus on correctness: bugs that would break users, security holes, data loss, regressions. No style-only, formatting or cleanup nits.
- Review the PR's changed lines and their direct effects. Don't flag code the PR didn't touch; mention pre-existing issues in at most one summary line as follow-up candidates.
- On re-review, look only at what changed since the last reviewed commit. Never repeat a finding already posted on this PR, resolved or not.
- Every finding needs `file:line` evidence and a concrete failure scenario (inputs, steps, what goes wrong). No guesses from a name.
- Do not ask for screenshots on a PR with no visible UI changes (standing rule, #834). Gate check 7a
  waives them by file path (`gatechecks.needs_screenshots`).
- Severity: P0/P1 for real breakage, P2 for minor issues. At most 3 P2s per review.
- Start the summary with the number of findings. When there is nothing to fix, say so plainly.
- After 3 review rounds on a PR, only P0/P1 findings in lines the PR changed get acted on; the rest go to Michal as one line.
- Know what failure looks like here: for docs it's "it lies", for config it's "it misroutes", for the swarm it's a wrong card move, a lost or double action, or work done in the wrong repo.
- Check changed code against the pre-ready self-check classes above: stale state, unlocked read-modify-write, success recorded before the outcome, keys not qualified by repo, out-of-order or duplicate events, and a claim, lock or label not released on a failure path.
