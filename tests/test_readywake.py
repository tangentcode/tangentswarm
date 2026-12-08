"""tangentswarm #208: a card that enters Ready wakes its board's owner bot (readywake)."""
from tangentswarm import readywake

H = 'd' * 40


def test_the_wake_queues_the_plain_ready_merge_with_board_repo_pr_and_head():
    """tangentswarm #414: no helper and no POST to the board owner bot."""
    note = readywake.wake(6, 'tangentcode/tangentswarm', 230, H)
    assert readywake.CALLS == [['6', 'tangentcode/tangentswarm', '230', H]]
    assert note == 'Ready merge of board 6 queued for tangentcode/tangentswarm#230 at dddddddd'


def test_no_head_a_dry_run_or_an_unknown_board_queues_nothing():
    assert 'no head' in readywake.wake(6, 'o/r', 1, '')
    assert readywake.wake(6, 'o/r', 1, H, dry=True).startswith('would queue the plain Ready merge of board 6')
    assert 'has no Ready merge' in readywake.wake(99, 'o/r', 1, H)
    assert readywake.CALLS == []


def test_a_failed_queue_never_raises(monkeypatch):
    def boom(*a):
        raise OSError('disk full')
    monkeypatch.setattr(readywake, 'queue', boom)
    assert readywake.wake(6, 'o/r', 1, H) == 'Ready merge for o/r#1 at dddddddd not queued: OSError: disk full'


