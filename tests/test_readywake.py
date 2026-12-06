"""tangentswarm #208: a card that enters Ready wakes its board's owner bot (readywake)."""
import subprocess

from tangentswarm import readywake

H = 'd' * 40


def test_the_wake_calls_the_helper_with_board_repo_pr_and_head():
    note = readywake.wake(6, 'tangentcode/tangentswarm', 230, H)
    assert readywake.CALLS == [['6', 'tangentcode/tangentswarm', '230', H]]
    assert note == 'Ready wake for tangentcode/tangentswarm#230 at dddddddd: status=200'


def test_the_helper_path_is_read_at_call_time(monkeypatch, tmp_path):
    monkeypatch.delenv('READY_NOTIFY')
    monkeypatch.setenv('HOME', str(tmp_path / 'h'))
    assert readywake.helper() == tmp_path / 'h' / 'bin' / 'ready-notify'


def test_a_missing_helper_no_head_or_a_dry_run_calls_nothing(monkeypatch, tmp_path):
    assert 'no head' in readywake.wake(6, 'o/r', 1, '')
    assert readywake.wake(6, 'o/r', 1, H, dry=True).startswith('would wake the board 6 owner bot')
    monkeypatch.setenv('READY_NOTIFY', str(tmp_path / 'none'))
    assert readywake.wake(6, 'o/r', 1, H).endswith('none is missing')
    assert readywake.CALLS == []


def test_a_failed_helper_never_raises(monkeypatch):
    monkeypatch.setattr(readywake, 'run', lambda argv: subprocess.CompletedProcess(argv, 2, '', 'bad board'))
    assert readywake.wake(6, 'o/r', 1, H) == 'Ready wake for o/r#1 at dddddddd failed: exit 2 bad board'

    def boom(argv):
        raise subprocess.TimeoutExpired(argv, 30)
    monkeypatch.setattr(readywake, 'run', boom)
    assert readywake.wake(6, 'o/r', 1, H) == 'Ready wake for o/r#1 at dddddddd failed: TimeoutExpired'
