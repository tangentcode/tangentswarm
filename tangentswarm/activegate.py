"""The post-merge run of active-gate, for the webhook and the tick (tangentswarm #968).

COMBINED does the demotions and then the promotions from one board read. ~/bin/active-gate is
installed by hand, so it can be a copy from before #968: that copy refuses COMBINED before it
reads anything ("cannot mix", exit 2). SEPARATE is then run instead, as before.
"""
SWEEP = ('--sweep', '--demote')
PROMOTE = ('--promote-missing',)
COMBINED = SWEEP + PROMOTE
SEPARATE = (SWEEP, PROMOTE)


def too_old(text):
    """True when text (the output or the error of a COMBINED run) says that the installed
    active-gate does not know COMBINED. Nothing was read or moved then."""
    return '--promote-missing cannot mix with' in str(text)
