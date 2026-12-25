"""Start the staging deploy at once after a push to platform work (tangentswarm #136, #618).

Before, ptw-staging-deploy.timer polled origin/work every 2 min, so a pull waited about 49 s
(up to 2 min) before its deploy started. Michal (2026-11-17 1:06 PM ET): "It doesn't need to
be a webhook. As long as it happens quickly. Make it so." The swarm starts the unit itself
after each push to work; the timer stays as a backup.

cornerbot (2026-11-17 1:07 PM ET) allowed only this exact line for memnar (sudoers):

    sudo -n /usr/bin/systemctl start --no-block ptw-staging-deploy.service

Plain systemctl without sudo -n asks polkit for a password, so never use it. When a deploy
already runs, the start is a no-op: swarm-promoted starts the unit again when that deploy ends
and origin/work moved past what it built (promoted.Promoter.deploy_watch). The deploy script
does nothing when the served .deploy-sha is origin/work already, so an extra start is cheap.

tangentswarm #618 (Michal, 2026-12-14: all staging sites should deploy the same way): the start
is now deploy-hook-reconcile.service, the tcode deploy receiver's reconcile unit. It deploys every
staging site that is behind origin/work, PTW first (tangentcode/platform#972). The Merging place
still waits on PTW's .deploy-sha (SITE). cornerbot adds the memnar sudoers line:

    sudo -n /usr/bin/systemctl start --no-block deploy-hook-reconcile.service

Without that line the start fails, start() only returns a failure note, and the receiver's
2-minute reconcile timer deploys.

SWARM_STAGING_DEPLOY_START=0 turns the start off (the timer alone, as before).
"""
import os

from . import localcfg, proc

# tangentswarm #618: the receiver on the host, every staging site ([staging] deploy_unit; '': no start)
UNIT = localcfg.text('staging', 'deploy_unit')
ARGV = ('sudo', '-n', '/usr/bin/systemctl', 'start', '--no-block', UNIT)
# [staging] deploy_site, else the first of [staging] sites: the hr-gate SITES key the Merging place
# waits on (the receiver deploys it first)
SITE = localcfg.text('staging', 'deploy_site') or next(iter(localcfg.table('staging', 'sites')), '')
TIMEOUT = 20


def enabled():
    return os.environ.get('SWARM_STAGING_DEPLOY_START', '1') != '0'


def start(why='', sh=None):
    """Start deploy-hook-reconcile.service now (no wait for the deploy). Returns one note line.
    Never raises: the timer is the backup."""
    if not enabled():
        return f"staging deploy start is off (SWARM_STAGING_DEPLOY_START=0); the timer deploys ({why})"
    if not UNIT:
        return f"no staging deploy start: [staging] deploy_unit is not set; the timer deploys ({why})"
    try:
        r = (sh or proc.sh)(*ARGV, check=False, timeout=TIMEOUT, who='staging-deploy')
    except Exception as e:
        return f"staging deploy start failed: {type(e).__name__}: {str(e)[:160]}; the timer deploys ({why})"
    if r.returncode:
        err = ' '.join(((r.stderr or '') + (r.stdout or '')).split())[:160]
        return f"staging deploy start failed: rc={r.returncode} {err}; the timer deploys ({why})"
    return f"started {UNIT.removesuffix('.service')} ({why})"
