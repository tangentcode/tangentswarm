# CI on the self-hosted runner on tcode (tangentswarm #532)

Michal (Dec 13, 2026 3:51 PM ET): the CI runs that remain after #531 run on a self-hosted
GitHub Actions runner on tcode. A job on a self-hosted runner costs no Actions minutes.

This repo ships the unit files, the job hook and the checks. The host setup below is done by
hand. It needs Michal's OK and a registration token from an org admin. Nothing here needs root.

## The parts

| Part | File |
| --- | --- |
| One runner (a systemd user unit, one instance for each runner directory) | `deploy/gh-runner@.service` |
| The CPU and memory cap of all runners together | `deploy/gh-runner.slice` |
| The job hook: a clean workdir for each job | `bin/gh-runner-clean.sh` |
| The workflow rule check, the run check, the setup commands | `bin/swarm-ci-runner` (`tangentswarm/cirunner.py`) |

## The rules

1. **Org-level runner.** The runners are registered on the tangentcode org, not on one repo.
   Only repos of the org can use them. In the org settings (Actions, Runner groups), the
   group of the runners must not allow public repositories. This is the GitHub default.
2. **Labels.** A Linux job uses `runs-on: [self-hosted, linux, tcode]`. The runner adds
   `self-hosted` and `Linux` itself; `tcode` is set at registration. A job that names only
   `self-hosted` can run on any runner, so the check refuses it.
3. **The Windows job stays GitHub-hosted, nightly only.** tcode is Linux.
4. **No pull_request_target workflow on the runner.** Such a workflow (no-work-prs) runs with
   the secrets of the base repo and can check out code from a pull request. A job on tcode
   runs as memnar, with the files of memnar. It stays on a GitHub-hosted runner.
5. **A clean workdir for each job.** The runner starts `bin/gh-runner-clean.sh` before and
   after each job. It removes everything in the workspace of the job. When it fails before
   a job, the job does not run and is marked as failed. The hook refuses a path that is not
   a job workspace below the `_work` directory of its runner, and removes nothing then.
6. **The concurrency cap is the number of runner instances.** One runner runs one job at a
   time. Start with 2 (`SWARM_CI_RUNNERS`). All instances run in `gh-runner.slice`: 2 CPUs
   (`CPUQuota=200%`), a low CPU and IO weight, and 3G of memory for all of them together.
   tcode has 4 cores and 7G. Change the slice file to change the cap.

A job on the runner runs as memnar. It has the same access as a swarm worker. Only code
from branches of the org repos runs there: keep rule 4, and do not let the runner group
serve a public repo.

## Host setup

`swarm-ci-runner plan` prints the commands with the configured names and labels.

1. Get a registration token: org settings, Actions, Runners, New self-hosted runner (or
   `gh api -X POST orgs/tangentcode/actions/runners/registration-token` with the
   `admin:org` scope). The token is good for one hour.
2. For each instance (1 and 2), unpack the runner release into `~/actions-runner/<i>` and
   register it:

   ```sh
   cd ~/actions-runner/1 && ./config.sh --unattended --url https://github.com/tangentcode \
     --token <TOKEN> --name tcode-1 --labels tcode --work _work --replace
   ```

   Do not run `svc.sh install`: it makes a system unit and needs root.
3. Install the units and start the instances:

   ```sh
   cp deploy/gh-runner@.service deploy/gh-runner.slice ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now gh-runner@1.service gh-runner@2.service
   ```

   The memnar user has lingering on, so the user units start at boot.
4. The unit puts `~/.cargo/bin`, `~/.local/bin` and `~/bin` on `PATH`. The tools that the
   jobs need (the Rust toolchain, Node, a browser for the web tests) must be installed for
   memnar. A system package goes to CornerBot.

The hooks point at `~/ver/tangentswarm.flow-live/bin/gh-runner-clean.sh`, so a deploy of
tangentswarm updates the hook. The runner reads the hook variables when it starts.

## Switch the workflows

Switch a workflow only after the runners are online. A job that asks for labels that no
online runner has waits in the queue.

`swarm-ci-runner check` reads the workflows on GitHub and names each job that breaks a rule:

```sh
swarm-ci-runner check                           # the default repos (SWARM_CI_REPOS)
swarm-ci-runner check tangentcode/platform --ref my-branch
swarm-ci-runner check --dir . tangentcode/platform   # a checkout, before the push
```

Rules 2 and 3 (Linux on the labels, Windows nightly only) are for the workflows that move:
rs, mna and web of platform, and every workflow of the other repos (`SWARM_CI_MOVED`). The
safety rules (every label named, no pull_request_target on the runner, a runs-on that can be
read) are for every workflow. A reusable workflow of the same repo
(`uses: ./.github/workflows/x.yml`) is checked with the triggers of every workflow that calls
it, so a pull_request_target workflow cannot reach the runner through a call. A call from a
pull_request_target workflow that the check cannot follow (another repo, a missing file) is a
problem. The nightly rule reads the text of the job `if`
(`github.event_name == 'schedule'`); it does not evaluate the expression. Exit 0: no
problem. Exit 1: a rule is broken. Exit 2: a repo was not read (also a `--ref` that does not exist).

## Check a run

```sh
swarm-ci-runner verify-run tangentcode/platform <run id>
```

It reads the jobs of the run and the billed time that GitHub reports
(`actions/runs/<id>/timing`). Exit 0: every Linux job ran on a `tcode-*` runner with the
labels, and no time is billed (a GitHub-hosted Windows job is allowed, and its time is
named). Exit 1: a job ran on another runner, or time is billed. Exit 2: the run is not
finished, or a read failed. GitHub is closing down the timing endpoint: when it is gone,
the command says that the billed minutes were not read, and exits 2.

The merge script reads the workflow run of the head and its conclusion. It does not read
which runner ran it, so a run on tcode is accepted like any other run.
