"""tangentswarm #818 (methodology #414): p6launch put Michal's answer text in the {path} slot of
"Your brief is in {path}", and the unsent line stayed in the input box. A given brief is used
only when it is an existing file; brief_line refuses anything else; a send that ends not_typed
clears what it left in the box. Fakes only: no tmux, no network."""
import json

import pytest

from tangentswarm import agents, launches, p6launch as L, spool
from test_agents import BoxPane, tui
from test_p6launch import SLUG, TS, World
from test_p6launch_pr import BR, PRWorld
from test_stale_paste import BAR, ClearPane, keys
from test_submit import fake_tell

# the text that went into the {path} slot on 2026-12-20 (methodology #414)
ANSWER = ("Michal lifted the discussion-only hold on #79 (2026-12-20 11:46 AM ET). Document "
          "headline-driven (press-release-driven) design in the methodology docs in this PR "
          "(#414, Fixes #79): ... Commit, push, and mark PR #414 ready for review.")
MR = 'tangentcode/methodology'
PR_BRIEF = 'pr-tangentcode-tangentswarm-40.md'  # the PR launch's fallback brief


# -- brief_line: only an existing file goes in the {path} slot ------------------------------------

@pytest.mark.parametrize('bad', [ANSWER, 'briefs/b.md', '/no/such/brief.md', '', None])
def test_brief_line_refuses_message_text_a_relative_and_a_missing_path(bad):
    with pytest.raises(ValueError, match='not a brief file'):
        launches.brief_line(bad)


def test_brief_line_refuses_a_path_with_a_newline(tmp_path):
    f = tmp_path / 'b.md'
    f.write_text('x')
    with pytest.raises(ValueError):
        launches.brief_line(f"{f}\nsecond line")


def test_brief_line_takes_an_existing_brief_file(brief_path):
    assert launches.brief_line(brief_path).startswith(f"Your brief is in {brief_path}. ")


def test_send_brief_types_nothing_for_message_text():
    class NoHost:
        def __getattr__(self, name):
            pytest.fail(f'the host was used ({name}) for a line that is not a brief file')
    with pytest.raises(ValueError):
        launches.send_brief('%976', 'u', ANSWER, host=NoHost())


def test_send_brief_to_types_nothing_for_message_text():
    with pytest.raises(ValueError):
        L.send_brief_to('codex', '%976', ANSWER, watch=lambda *a, **k: pytest.fail('no watch'),
                        tell=lambda *a, **k: pytest.fail('no tell'))


# -- p6launch: a given brief that is text goes into a restart brief file ---------------------------

def _restart_checks(tmp_path, w, notes, repo, pr, launch_name):
    window, wt, path = w.starts[-1]
    restart = L.restart_brief_path(repo, pr, base=tmp_path / 'briefs')
    launch = tmp_path / 'briefs' / launch_name
    assert path == str(restart) and restart.is_file() and launch.is_file()
    text = restart.read_text()
    assert ANSWER in text and str(launch) in text
    assert launches.brief_line(path).startswith(f"Your brief is in {restart}. ")
    assert ANSWER not in launches.brief_line(path)
    assert any('is text, not a file' in n and str(restart) in n for n in notes)  # the bad value is logged


def test_an_issue_launch_given_answer_text_starts_with_a_restart_brief_file(tmp_path):
    from tangentswarm import board
    w = World(tmp_path, remote={SLUG}, prs={SLUG: (108, 'Fixes #98')}, pr_col=board.IN_PROGRESS,
              issue_col=board.ACTIVE)
    notes = w.launcher(brief=ANSWER).run()
    _restart_checks(tmp_path, w, notes, TS, 108, f'swarm-108-{SLUG}.md')


def test_a_pr_launch_given_answer_text_starts_with_a_restart_brief_file(tmp_path):
    """The methodology #414 case: a PR launch whose brief is the answer."""
    w = PRWorld(tmp_path)
    notes = w.pr_launcher(brief=ANSWER).run()
    _restart_checks(tmp_path, w, notes, TS, 40, PR_BRIEF)
    assert notes[-1].startswith('started Claude') and 'brief line sent' in notes[-1]


def test_a_queued_pr_launch_with_answer_text_reaches_the_launcher_and_gets_a_file(tmp_path):
    rid = L.queue(TS, 40, 'PR #40', brief=ANSWER, kind=L.PR)
    req = json.loads((spool.SPOOL / f'{rid}.req.json').read_text())
    assert req['brief'] == ANSWER  # an old or bad request: the launcher must cope with it
    w = PRWorld(tmp_path)
    made = []

    def make(repo, n, title, **kw):
        made.append(w.pr_launcher(**kw))
        return made[-1]
    L.execute(req, launcher=make)
    assert made and made[0].brief_file == ANSWER
    _restart_checks(tmp_path, w, made[0].notes, TS, 40, PR_BRIEF)


def test_a_given_path_that_is_gone_falls_back_to_the_launch_brief(tmp_path):
    w = PRWorld(tmp_path)
    gone = tmp_path / 'gone.md'
    notes = w.pr_launcher(brief=str(gone)).run()
    launch = tmp_path / 'briefs' / PR_BRIEF
    assert w.starts[-1][2] == str(launch) and launch.is_file()
    assert not L.restart_brief_path(TS, 40, base=tmp_path / 'briefs').exists()
    assert any('is not an existing file' in n for n in notes)


def test_the_launch_runs_again_and_writes_the_same_restart_brief(tmp_path):
    """Duplicate and concurrent runs: one file per repo and PR, written whole (temp + rename)."""
    w = PRWorld(tmp_path)
    w.pr_launcher(brief=ANSWER).run()
    first = L.restart_brief_path(TS, 40, base=tmp_path / 'briefs').read_text()
    w.pr_launcher(brief=ANSWER).run()
    assert L.restart_brief_path(TS, 40, base=tmp_path / 'briefs').read_text() == first
    assert w.starts[0][2] == w.starts[1][2]
    assert not [p for p in (tmp_path / 'briefs').iterdir() if p.name.endswith('.tmp')]


def test_restart_briefs_of_the_same_pr_number_in_two_repos_do_not_collide(tmp_path):
    a = L.restart_brief_path(TS, 414, base=tmp_path)
    b = L.restart_brief_path(MR, 414, base=tmp_path)
    assert a != b and 'tangentswarm' in a.name and 'methodology' in b.name


def test_a_failed_brief_send_keeps_the_restart_file_for_the_run_again(tmp_path):
    """Failure path: the start sends no brief line. The restart file stays, and the record of
    the worker with no brief names its pane, so the run again sends the line to that file."""
    pending = tmp_path / 'pending.json'
    w = PRWorld(tmp_path, start=lambda window, wt, path: {'window': window, 'pane': '%9', 'unit': 'u',
                                                         'brief_error': 'no ready Claude prompt'})
    with pytest.raises(RuntimeError, match='brief line was not sent'):
        w.pr_launcher(brief=ANSWER, pending=pending).run()
    restart = L.restart_brief_path(TS, 40, base=tmp_path / 'briefs')
    assert restart.is_file() and L.brief_pending(TS, 40, path=pending)
    sent = []
    w2 = PRWorld(tmp_path)
    w2.pr_launcher(brief=ANSWER, pending=pending, pending_agent=lambda rec: 'claude',
                   send=lambda agent, pane, unit, path: sent.append((pane, str(path)))).run()
    assert sent == [('%9', str(restart))] and not L.brief_pending(TS, 40, path=pending)


# -- the send: a not_typed line is cleared from the box ------------------------------------------

class MangledPane(ClearPane):
    """The TUI redraws the typed line with its start lost, so it is never recognized as typed
    (the methodology #414 screen). offscreen: only the box's tail is on screen (a long line)."""

    def __init__(self, offscreen=False, **kw):
        super().__init__(**kw)
        self.offscreen = offscreen

    def raw(self):
        self.captures += 1
        if not self.buf:
            return f"{BAR}\n❯ \n{BAR}\n  ? for shortcuts\n"
        if self.offscreen:
            return f"  {self.buf[-60:]}\n{BAR}\n  ? for shortcuts\n"
        return f"{BAR}\n❯ {self.buf[30:]}\n{BAR}\n  ? for shortcuts\n"


LINE = 'Your brief is in /home/u/var/briefs/restart-tangentcode-methodology-414.md. Read the whole file.'


@pytest.mark.parametrize('offscreen', [False, True])
def test_a_not_typed_line_after_a_blank_prompt_is_cleared(offscreen):
    pane = MangledPane(offscreen=offscreen)
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(LINE, blank_before=True)
    assert e.value.state == 'not_typed' and e.value.cleared and pane.buf == ''
    assert 'cleared from the input box' in str(e.value)


def test_a_not_typed_line_is_kept_when_the_prompt_was_not_seen_blank():
    """With no blank prompt before the send, the box may hold someone's own typing."""
    pane = MangledPane()
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(LINE)
    assert not e.value.cleared and keys(pane) == [] and pane.buf


def test_a_dialog_that_took_the_keystrokes_gets_no_clearing_keys():
    pane = ClearPane(eat_typing=True)
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(LINE, blank_before=True)
    assert e.value.state == 'not_typed' and keys(pane) == []


def test_an_offscreen_box_without_our_text_is_not_cleared():
    pane = MangledPane(offscreen=True)
    pane.literal = lambda t, s: (pane.sent.append(('lit', s)), setattr(pane, 'buf', 'someone else typed this'))
    with pytest.raises(agents.SubmitError) as e:
        tui(pane).send_text(LINE, blank_before=True)
    assert not e.value.cleared and keys(pane) == []


def test_tell_agent_leaves_an_empty_prompt_after_a_not_typed_send(monkeypatch):
    """The retry finds an empty prompt: the line that was not typed is gone."""
    pane = MangledPane()
    fake_tell(monkeypatch, pane)
    with pytest.raises(agents.SubmitError) as e:
        agents.tell_agent('%976', LINE)
    assert e.value.state == 'not_typed' and pane.buf == ''
    assert agents.ClaudeTui('%976', capture=pane.capture, send_literal=pane.literal, send_key=pane.key,
                            sleep=lambda s: None).ensure_prompt_is_empty()


def test_box_pane_still_submits_a_line_that_shows(brief_path):
    pane = BoxPane()
    line = launches.brief_line(brief_path)
    assert tui(pane).send_text(line, blank_before=True)['submit_verified'] and pane.submitted == [line]


# -- Codex on PR #819: the fallback of a PR launch is a PR brief, never an issue brief ----------------

@pytest.mark.parametrize('given', [ANSWER, '/gone/brief.md'])
def test_a_pr_launch_falls_back_to_a_pr_brief_not_an_issue_brief(tmp_path, given):
    w = PRWorld(tmp_path)
    w.pr_launcher(brief=given).run()
    text = (tmp_path / 'briefs' / PR_BRIEF).read_text()
    assert f'gh pr view 40 --repo {TS}' in text and 'gh issue view' not in text
    assert 'issue #40' not in text and 'OWNER/REPO#N' in text
    assert not (tmp_path / 'briefs' / f'swarm-40-{BR}.md').exists()  # no issue brief was written


@pytest.mark.parametrize('name', [f'swarm-40-{BR}.md', 'swarm-40-an-older-branch-name.md'])
def test_a_pr_launch_uses_the_prs_own_launch_brief_when_there_is_one(tmp_path, name):
    """The methodology #414 case: the PR's first launch wrote its brief; the restart names it."""
    w = PRWorld(tmp_path)
    own = tmp_path / 'briefs' / name
    own.parent.mkdir(parents=True, exist_ok=True)
    own.write_text('the launch brief of PR #40')
    w.pr_launcher(brief=ANSWER).run()
    restart = L.restart_brief_path(TS, 40, base=tmp_path / 'briefs')
    assert w.starts[-1][2] == str(restart) and str(own) in restart.read_text()
    assert not (tmp_path / 'briefs' / PR_BRIEF).exists() and own.read_text() == 'the launch brief of PR #40'


def test_the_launch_brief_of_another_pr_number_is_not_taken(tmp_path):
    w = PRWorld(tmp_path)
    other = tmp_path / 'briefs' / 'swarm-400-other.md'
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text('PR #400')
    w.pr_launcher(brief='/gone/brief.md').run()
    assert w.starts[-1][2] == str(tmp_path / 'briefs' / PR_BRIEF)


def test_pr_briefs_of_the_same_number_in_two_repos_do_not_collide(tmp_path):
    assert L.pr_brief_path(TS, 414, base=tmp_path) != L.pr_brief_path(MR, 414, base=tmp_path)
