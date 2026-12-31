"""Harmless GitHub replies (tangentswarm #177). Some GitHub errors mean the wanted state is
already there, or that there is nothing to change:

  already on the board  "Content already exists in this project" (addProjectV2ItemById): the
                        issue or PR has a card already (a bot added it by hand)
  card archived         "The item is archived and cannot be updated": an archived card is not
                        moved (tangentswarm #184)
  label already gone    "Label does not exist" on a label removal: the label is gone already
                        (tangentswarm #206)
  not opted in          no GitHub reply: board.move_card does not move the card of a tracking-only
                        board that has no `swarm` label (tangentswarm #1017)

Such a reply is logged as done or skipped, never as a failure, and it wakes nobody."""

ALREADY_ON_BOARD = 'already on the board'
CARD_ARCHIVED = 'card archived'
LABEL_GONE = 'label already gone'
NOT_OPTED_IN = 'not opted in on a tracking-only board'

_TEXT = ((ALREADY_ON_BOARD, 'content already exists in this project'),
         (CARD_ARCHIVED, 'the item is archived and cannot be updated'))


class Skip(RuntimeError):
    """A step that GitHub refused with a harmless reply: nothing to do. reason: the name."""

    def __init__(self, reason, text=''):
        super().__init__(f"skipped ({reason}): {text}"[:400])
        self.reason = reason


def _removes_label(argv):
    """True for a label removal: minbot label remove, gh ... --remove-label, or a REST DELETE
    of an issue's label."""
    argv = [str(a) for a in argv or ()]
    if '--remove-label' in argv or any(a.startswith('--remove-label=') for a in argv):
        return True
    words = [a for a in argv if not a.startswith('-')]
    for i in range(len(words) - 1):
        if words[i] == 'label' and words[i + 1] == 'remove':
            return True
    if argv[:2] == ['gh', 'api'] and any(a.upper() == 'DELETE' for a in argv) \
            and any('/labels/' in a for a in argv):
        return True
    return False


def reason(text, argv=None):
    """The harmless reason of an error text, or None. 'label already gone' needs argv, the
    command that failed, to be a label removal: 'Label does not exist' on an add is a real error."""
    low = str(text or '').lower()
    for name, needle in _TEXT:
        if needle in low:
            return name
    if 'label does not exist' in low and _removes_label(argv):
        return LABEL_GONE
    return None


def is_(e, name):
    """True if exception e is the harmless reply name (a Skip, or its error text)."""
    return (e.reason == name) if isinstance(e, Skip) else reason(str(e)) == name
