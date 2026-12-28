"""The old name of tslaunch (tangentswarm #905). It is the same module, so a daemon that still runs
the old code while a deploy changes the checkout, and `python -m tangentswarm.p6launch`, go on
working. New code imports tslaunch."""
import sys

from . import tslaunch

if __name__ == '__main__':
    raise SystemExit(tslaunch.main())
sys.modules[__name__] = tslaunch
