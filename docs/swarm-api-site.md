# swarm-api on swarm.tangentcode.com (tangentswarm #215)

This makes the control panel at swarm.tangentcode.com read live state from `swarm-api`
instead of its demo data. The first version is one board, read-only.

The files are in this repo:

- `deploy/swarm-api.service`: the memnar user unit. It runs `tangentswarm.status_api` from
  `~/ver/tangentswarm.flow-live` (same `PYTHONPATH` pattern as swarm-webhook and
  swarm-promoted), on `127.0.0.1:8779` only, with `--read-only`.
- `deploy/nginx/swarm-api.location.conf`: the `/api/` location for the site. It replaces
  the `/api/` stub and keeps the site's basic auth.

## Login

Michal's decision (Dec 5): keep the site's basic auth. Do not switch to the work login yet.
nginx checks the basic-auth password, then sends the login to swarm-api as `X-Swarm-User`
with the proxy secret. swarm-api trusts `X-Swarm-User` only with that secret. nginx sets
the header itself from `$remote_user`, so a client cannot choose it. nginx also removes
the `Authorization` header, so the basic-auth password does not go to swarm-api.

## Read-only

The basic-auth login is a shared password, not a person. So the unit runs swarm-api with
`--read-only` (and `TANGENTSWARM_API_READ_ONLY=1`). In that mode:

- every human-action route (`.../triage`, `.../answer`, `.../messages/{id}/answer`) answers
  403, also for an act token;
- `GET /api/whoami` shows `can_write: false`, so the panel shows the buttons off.

Turn writes on only after write auth is settled (a separate ticket).

## Steps on tcode (each one needs Michal's explicit OK)

1. Make the proxy secret, if it is not there:
   `umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.config/tangentswarm/api-proxy-secret`
2. Put the same secret in `/etc/nginx/swarm-api-proxy-secret.conf` (one line, mode 0640,
   owner root:www-data):
   `proxy_set_header X-Swarm-Proxy-Secret "<secret>";`
3. Install and start the unit:
   `cp deploy/swarm-api.service ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now swarm-api`
   Then `curl -s http://127.0.0.1:8779/api/health` gives `{"ok": true}` and
   `~/ver/tangentswarm.flow-live/bin/swarm-unit-check` passes.
4. In `/etc/nginx/sites-enabled/swarm.tangentcode.com`, replace the `location ^~ /api/`
   block with `deploy/nginx/swarm-api.location.conf`. Keep a backup of the old file. Then
   `sudo nginx -t && sudo systemctl reload nginx`.
5. Check with the site login: `GET /api/whoami` gives `kind: human` and `can_write: false`,
   and `GET /api/swarms/4/places` gives the live columns. `/?fixture` still shows the demo
   data.

The swarm page client must also use the landed API (board numbers, the
`{board, at, places}` reply, the events log). The client is in this repo now
(`app/swarm`, `web/js/swarm`); see [swarm-page.md](swarm-page.md).
