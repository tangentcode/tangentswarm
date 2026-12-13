#!/bin/sh
# gh-runner-clean.sh: the job hook of the self-hosted GitHub Actions runner on tcode
# (tangentswarm #532; tangentswarm.cirunner clean). The runner starts it before and after each
# job (ACTIONS_RUNNER_HOOK_JOB_STARTED, ACTIONS_RUNNER_HOOK_JOB_COMPLETED in
# deploy/gh-runner@.service). It empties $GITHUB_WORKSPACE, so each job gets a clean workdir.
# The name must end in .sh: the runner refuses a hook with any other extension.
# Runs this checkout's tangentswarm with the Python in $TANGENTSWARM_PYTHON (default: python3).
here=$(dirname "$(readlink -f "$0")")
PYTHONPATH="$here/..${PYTHONPATH:+:$PYTHONPATH}" exec "${TANGENTSWARM_PYTHON:-python3}" -m tangentswarm.cirunner clean "$@"
