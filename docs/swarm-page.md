# The swarm page client (swarm.tangentcode.com)

tangentswarm #246 moved the swarm page client here from the platform repo (platform PR #789,
branch `swarm-app-draw-petri`, tip `70849073`). It is the Petri-net control panel at
swarm.tangentcode.com: a static Vite build on GameSketchLib and the platform VFS.

## Tree

- `app/swarm/index.html`, `app/swarm/swarm.mts`: the page and its entry.
- `web/js/swarm/*.mts`: the board layout, the API client, the controller, the panels, the
  fixture data and the VFS store, with their tests.
- `page/platform-dir.mjs`: finds the platform checkout and makes the import aliases.
- `page/*.test.mts`: tests for those aliases and for the production build.
- `package.json`, `vite.config.mjs`, `vitest.config.mts`: the build and the tests.
- `tangentswarm/swarm_page.py` (`swarm-page`): copies a build into a docroot.

## The platform dependency

The page imports GameSketchLib (`/gs/...`) and the VFS (`/js/fs/...`) from the platform
repo. They are not copied here. The build and the tests need a platform checkout with its
node packages installed:

- `PLATFORM_DIR` names the checkout. The default is `../platform`, next to this repo.
- The checkout must have `web/gs/main.ts` and `web/js/fs/IFs.mts`, else the config stops
  with an error that names the missing files.
- Run `npm ci` in the checkout. GameSketchLib takes `@tangentstorm/b4` from the platform
  `node_modules`. An old install without `dist/b4-hl.mjs` fails the build.

`/js/swarm/...` resolves to this repo. `/gs/`, `/js/` and the other platform web roots
(`/ap/`, `/jp/`, `/tc/`, `/tp/`, `/ui/`) resolve to `$PLATFORM_DIR/web/...`.

The live host serves only the static files. It does not need a platform checkout.

## Build and test

```sh
npm ci
export PLATFORM_DIR=~/ver/platform   # a checkout with npm ci done
npm run dev     # vite dev server on port 5000; /?fixture shows the demo data
npm test        # vitest: the client tests and the build test
npm run build   # writes dist/swarm: index.html and hashed JS and CSS in assets/
```

The page reads swarm-api (`tangentswarm/status_api.py`). It takes the boards from
`GET /api/swarms` (tangentswarm #216): the first board listed, or the boards that `/?board=N` or
`/?board=4,6` names. Two or more boards show side by side, each with its own diagram, panels,
client and VFS files (`swarm/board-N.gsd`, `swarm/panel-N.json`), so a board's data and actions
stay on that board. A board the swarm does not run is named in the bar. When swarm-api lists
two or more boards, a bar at the top shows them by name: click a name to show only that board,
or tick its box to show it beside the others. The choice is in the URL. The adapters in
`web/js/swarm/swarm-api.mts` turn the swarm-api envelopes into the snapshot that the board
draws. A card id is `owner/repo#number`. The steps have no action buttons yet, because the
page has no write route on swarm-api. When swarm-api does not answer, the page shows the
labelled demo data.

The Python suite (`python -m pytest`) does not run these. It tests `swarm-page` only.

## Publish to the docroot

The docroot is `/web/serve/swarm.tangentcode.com` (nginx, basic auth, realm
`swarm preview`). From a clean checkout of the sha to publish:

```sh
npm ci && PLATFORM_DIR=... npm run build
swarm-page publish --docroot /web/serve/swarm.tangentcode.com
```

`swarm-page publish` copies `dist/swarm/assets` first, then replaces `index.html` in one
rename, then writes the checkout HEAD to `.deploy-sha`. It refuses a build without
`index.html` or `assets/`, and a checkout with local changes to the page source. Old hashed
assets stay, so an open page can still load its lazy chunks. It does not change nginx,
`/api/`, `/mcp/`, the basic auth or any service.

Before #246 the docroot was built in the platform checkout
`/home/michal/ver/platform-swarm-preview` (`APP=swarm vite build`, from `b1849519`). That
build also wrote `js/plugins/` and `ptw/`, which the swarm page does not use.
