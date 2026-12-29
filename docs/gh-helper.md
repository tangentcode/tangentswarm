# The minbot read helper (tangentswarm #969)

Read-only `gh api` calls of the swarm run as the GitHub App tangentcode-minbot, so they use its
quota. Before, each read started four processes:

    ~/bin/ghshim/gh -> sudo -u minbot -> minbot (Python) -> /usr/bin/gh

Now one helper process runs as the minbot user and stays up. Each read starts two processes:

    ~/bin/ghshim/gh -> (socket) minbot-gh-helper -> /usr/bin/gh

The helper also keeps the App token until it is about to expire. Before, each read made a new one.

| Part | File | Runs as |
| --- | --- | --- |
| helper | `tangentswarm/ghhelper.py`, installed as `/opt/minbot/helper/ghhelper.py` | minbot |
| units | `deploy/minbot-gh-helper.socket`, `deploy/minbot-gh-helper.service` | system units |
| gh shim | `deploy/ghshim/gh` and `tangentswarm/ghclient.py`, installed in `~/bin/ghshim/` | the caller |

## Which identity serves a call

| Call | Served by |
| --- | --- |
| a read-only `gh api` call | tangentcode-minbot, through the helper |
| the same, when the helper is down, stuck, or does not know the caller | tangentcode-minbot, through `/usr/local/bin/minbot` (the old way) |
| the same, when stdout is a terminal | tangentcode-minbot, through `/usr/local/bin/minbot` (gh formats for a terminal) |
| a read that minbot refuses (exit 2, for example `--input`) | the gh login |
| a write, a mutation, any other gh command, `GH_SHIM_OFF=1` | the gh login, never the helper |

A helper failure never changes the identity. `GH_SHIM_TRACE=1` prints on stderr who served a
call. The App name in that line is `[minbot] login` of `config.toml`, or `minbot` when it is not set.
The routing rule is the same as before, and `gqlmeter.credential` has the same rule. That
includes one old detail: `-X GET` with a space goes to the gh login.

## Output, errors and restarts

- stdout, stderr and the exit code are those of gh. minbot's own codes stay: 2 refused,
  3 credentials, 75 rate limit on the token request.
- The shim prints nothing before it has the whole answer.
- systemd owns the socket. A request that comes during a restart waits for the new process.
- When the helper dies during a read, the shim asks once more, then uses the `minbot` command.
  Only reads go to the helper, and the helper refuses writes, so no write can run twice.
- When the caller is killed, the helper kills the gh of that read.
- On the first HTTP 401 the helper loads new credentials and runs the read once more.

## Security

- The socket has mode 0660 and group memnar. The helper also checks the uid of each caller.
- The token is only in the helper and in the environment of its gh child, both as minbot. The
  answer has only gh's output. An answer that contains the token is not sent.
- **The helper file must be a root-owned copy.** The helper holds the App credentials. Never point
  the unit at flow-live or at another file that memnar can write.

## Install

The deploy does not install these files. Do step 1 first. The new shim also works without the
helper: it then uses the `minbot` command.

1. Root (CornerBot). Read the files at the merged commit before you copy them.

   ```sh
   install -d -o root -g root -m 755 /opt/minbot/helper
   install -o root -g root -m 644 tangentswarm/ghhelper.py /opt/minbot/helper/ghhelper.py
   install -o root -g root -m 644 deploy/minbot-gh-helper.socket deploy/minbot-gh-helper.service /etc/systemd/system/
   systemctl daemon-reload && systemctl enable --now minbot-gh-helper.socket
   ```

2. memnar (swarmbot). Keep the old shim for a rollback. Copy `ghclient.py` first.

   ```sh
   cp -p ~/bin/ghshim/gh ~/bin/gh-shim.before-969
   install -m 644 tangentswarm/ghclient.py ~/bin/ghshim/ghclient.py
   install -m 755 deploy/ghshim/gh ~/bin/ghshim/gh.new && mv ~/bin/ghshim/gh.new ~/bin/ghshim/gh
   GH_SHIM_TRACE=1 ~/bin/ghshim/gh api rate_limit --jq .resources.core | cat
   ```

   The last command must print `served by <[minbot] login> (helper, ...)`. The `| cat` is
   needed: a terminal uses the `minbot` command.

3. `~/bin/mn-workflow-ghshim/gh` (swarmbot) has its own routing. Keep it, and change only its two
   minbot calls. After the imports:

   ```python
   sys.path.insert(0, '/home/memnar/bin/ghshim')
   import ghclient
   ```

   Then `subprocess.run([MINBOT, "api"] + rest)` becomes `rc = ghclient.minbot_api(rest)`. The
   last call becomes `rc = ghclient.minbot_api(args)`, with `args` without its first two items
   (`MINBOT, "api"`). Use `rc` in place of `p.returncode`.

Restart the helper after an update of `/opt/minbot` or of its credentials:
`systemctl restart minbot-gh-helper.service`.

Rollback: `mv ~/bin/gh-shim.before-969 ~/bin/ghshim/gh`. To stop the helper:
`systemctl disable --now minbot-gh-helper.socket minbot-gh-helper.service`.

## Measure

`journalctl -u minbot-gh-helper` has the errors. In `/var/log/minbot/actions.log` the reads of the
helper have `"via": "helper"`. For the CPU, compare `systemctl show -p CPUUsageNSec` of
`minbot-gh-helper` and of `swarm-promoted`, `swarm-webhook` and `mn-workflow` (`systemctl --user`)
over the same time before and after.
