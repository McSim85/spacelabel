# CLAUDE.md — spacelabel

Standing brief for every Claude Code session and contributor. Read
**[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)** before touching the load-bearing
invariants — a change that contradicts them needs a deliberate decision, not a
quiet override.

## What this is

`spacelabel` is an open-source (MIT) macOS menu-bar + CLI tool that labels Spaces
(virtual desktops).

**Core invariant — labels are keyed by Space `uuid`, never by index/position.**
That is the whole point versus WhichSpace (which keys by position, so a reorder
shifts every label). Anywhere you key, store, or look up a label, use the
per-Space `uuid` string. `id64`/`ManagedSpaceID`/index are session-scoped and must
never become the label key.

## Architecture map

`src/` layout; one package, one `click` entry point (`spacelabel = spacelabel.cli:main`).
The agent is the `spacelabel agent` subcommand; every other subcommand is a
one-shot CLI action over the same read/store layers.

```text
src/spacelabel/
  cli.py              # click group + main(); dispatches subcommands (heavy imports stay lazy)
  completion.py       # shell tab-completion: dynamic completers + the `completion install` helper
  logging_setup.py    # setup_logging(mode=...) — the ONE place handlers are attached
  model.py            # dataclasses: Space, Display, Label, Config (+ Menubar/Hud/Overlay config)
  labeling.py         # PURE: title_for / pill_text / assign_ordinals / find_orphans (no I/O, no PyObjC)
  store.py            # StorePaths + labels.json/config.json: atomic flock read-modify-write, prune, config schema
  install.py          # LaunchAgent plist (built in code) install/uninstall/status via launchctl
  platform/
    cgs.py            # CGS read path + PURE parse_spaces (connection, spaces, current-space, active display)
    displays.py       # NSScreen <-> CGS display-id mapping (CGDisplayCreateUUIDFromDisplayID via ColorSync); topology
    spaces_plist.py   # com.apple.spaces.plist fallback parser (topology/UUID only; PURE parse_spaces_plist)
    notifications.py  # activeSpaceDidChange + didChangeScreenParameters + debounce
    oslog_handler.py  # OPTIONAL os_log mirror (feature-detected)
    switching.py      # click-to-switch: the "Switch to Desktop N" chord + permission checks
  agent/
    app.py            # NSApplication accessory app + AppDelegate + run loop (single-instance flock; 1s mtime-poll reload)
    geometry.py       # PURE: HUD/overlay font math + the nine-anchor placement grid
    menubar.py menubar item    hud.py transient HUD    overlay.py corner overlay (one per display)
    prefs.py NSOutlineView prefs window
```

Data store: two JSON files under `~/Library/Application Support/spacelabel/`
(`labels.json`, `config.json`), atomic writes (`fcntl.flock` → temp → `os.replace`),
agent watches and reloads live.

## Hard gotchas (load-bearing — get these exact)

- **No SIP disable, ever.** All CGS reads work SIP-on; the project premise dies if
  anything needs SIP off.
- **CGS binds via CoreGraphics with a per-symbol CGS→SLS fallback — NOT a SkyLight
  `dlopen`.** On Tahoe, SkyLight has no on-disk Mach-O and exports
  only `SLS*`; CoreGraphics re-exports the `CGS*` aliases. Resolve each symbol
  `CGS`-name-then-`SLS`-name; on miss raise the logged **`CGSUnavailableError`** and
  fall back to the spaces-plist parser. Never `CFRelease` a `Copy` result that
  PyObjC already owns (`already_retained`). **Verified on macOS 26.5.1:** symbols
  resolve, the PyObjC↔CFArray bridge round-trips, RSS stays flat over 4000 reads
  (`already_retained` correct), forced-nil → plist fallback yields the identical set,
  and every live uuid is persisted in the on-disk plist (uuid reboot-stability
  ~high; literal-reboot confirm still pending).
- **Display UUID comes from `CGDisplayCreateUUIDFromDisplayID`, bound from
  ColorSync — NOT Quartz/CoreGraphics.** On Tahoe
  PyObjC's `Quartz` does not expose it and CoreGraphics does not export it; it lives
  in `ColorSync.framework` (and ApplicationServices). `displays.display_uuid` binds
  it via `objc.loadBundleFunctions` with `already_cfretained`. This CFUUID is the
  join key across NSScreen ↔ the Spaces array ↔ the active-menubar display, so
  `active_display_uuid()` normalizes the `"Main"` sentinel through the **same**
  primary-UUID remap as `parse_spaces` (else the active-Space lookup misses).
- **Notification-center footgun:** observe `activeSpaceDidChange` on the
  **workspace** notification center (`NSWorkspace.sharedWorkspace().notificationCenter()`),
  **not** the default center; the event carries no Space identity, so **re-read the
  UUID every fire**; debounce ~200ms trailing-edge. `didChangeScreenParameters` is
  the **default** center.
- **Space *switching* is SIP/Dock-walled** → only via the opt-in Ctrl+N "Switch to
  Desktop N" shortcut + Accessibility, OFF by default; if it can't be confirmed,
  **disable with a visible reason, never silently no-op**.
  The grant only binds when the agent runs as the
  **signed `.app`** (`dev.mcsim.spacelabel`) — a shared-`python3.x` identity
  (e.g. a dev/uv run) can't be granted, and the **ad-hoc cdhash rotates each release so the grant goes
  stale on upgrade** (re-grant; stale-grant detection is already implemented). **Multi-display:**
  the ordinal matches macOS's Desktop-N numbering. The limit
  is **focus**: macOS only reliably switches the **active (focused) display's** Space;
  a chord for a Space on another display is a near-silent no-op. So click-to-switch is
  **gated to the active display** (`switching.is_switchable_target`) — off-display pills
  show a visible "only works on the focused display" notice instead of failing silently.
  One **ordinal source of truth** (`labeling.assign_ordinals` over
  `include_unlabelable=True`, counting each display's default desktop) backs pills,
  Preferences, and the switch path.
  **Orphaned-desktop caveat (verified 2026-07-23):** after a display is **disconnected**,
  macOS re-homes its Spaces onto the remaining display (all under one display UUID) but
  **refuses to switch to some of them** — the genuine "Switch to Desktop N" shortcut,
  even pressed **by hand**, flashes the target then bounces to Desktop 1. The ordinal
  still matches macOS's Desktop-N order (confirmed by a manual keyboard sweep), so the
  posted chord is correct; macOS just won't complete the switch, and **no key-posting
  method can force it** (SIP wall). So the switch path **polls the current Space after
  posting** (0.3 s × up to 4, on `NSRunLoopCommonModes`), tracks whether the target ever
  flashed, and maps the *settled* state (freshest of the last two reads) via
  `switching.classify_switch`. The orphan bounce is a **sequence** (flash target → land on
  Desktop 1), so the "reconnect the display" wording fires only on a Desktop 1 landing
  **with bounce evidence** (target flashed, or click started on another Space) — a Desktop
  1 no-op with no evidence is a generic "couldn't switch". Irreducible limit: no finite
  window distinguishes "on target, staying" from "on target, about to bounce", so a fresh
  final target is taken as success. The "ordinal matches Desktop-N" guarantee holds
  only for a **clean** topology.
- **On the macOS 27 menu bar, the menu bar process handles status-item clicks.** It
  opens a menu assigned to the item itself (the row's views never see the mouse-down)
  and reports every activation — a click, a trackpad tap, Return or Space — as a
  mouse-down at the **centre of the item**, with no press position. So while pills take
  clicks the menu is detached and opened by the app, and a click is placed from the
  **pointer position** against the **settled item-window frame**
  (`ButtonsRowView._handle_mediated_click`, `_ItemPlacement`). A click that cannot be
  placed **opens the menu, never a guessed pill**. Gate on the feature check
  `menubar.menu_bar_is_mediated()`, never on a version; the older menu bar keeps its
  click path. The application object must be `menubar.KeyNotingApplication`
  (`app.create_application()`): it notes Return and Space key-downs, and without it a
  keyboard activation cannot be told from a click. CI cannot produce these activations:
  a change to this path needs a click test by hand in the built bundle; the accepted
  limits are in `docs/ARCHITECTURE.md` §9.
- **Click-to-switch is not available on macOS 27.3 yet.** Where macOS scopes synthetic
  input per target app (`switching.has_override_permission_model()`),
  `switching.switch_permission` checks silently and requests nothing, and a pill click
  turns click-to-switch off with a visible reason. The Accessibility flow above, its
  stale-grant detection included, is the macOS 26 flow.
- **Never hardcode display/Space topology** — discover displays and Spaces at runtime;
  no hardcoded models, resolutions, UUIDs, scales, orientations, or counts. The
  reference machine is for testing only.

## Conventions

- PEP 8 / 257 / 484, enforced by **ruff** + **mypy `--strict`**.
- **No silent exception handling** — never bare `except: pass`/`continue`; catch a
  specific exception, log with context, then recover or re-raise. CGS/plist read
  sites are the canonical application points.
- **stdlib `logging`, never `print`.** Library code uses `getLogger(__name__)` +
  `NullHandler` and never configures handlers; only `setup_logging()` does.
- **Stdlib-first.** Only third-party deps beyond PyObjC: **`click`**. `rumps` and
  `Pillow` are rejected — don't reintroduce them.
- Conventional Commits (`feat:`, `fix:`, `docs:`, …).
- **`uv.lock` is tracked and changes together with a dependency.** After a change to the
  dependencies, the `dev` extra, the `build` group or `[tool.uv]` in `pyproject.toml`, run
  `uv lock` and commit both; CI relocks and fails when the lock is behind. release-please
  raises `version` in `pyproject.toml` but not spacelabel's own `version` line in `uv.lock`,
  so after a release that line lags until the next relock. A lock diff that shows only that
  line is expected: commit it with your change or `git restore uv.lock`.
- **Workflow actions are pinned to a full commit**, tag in a trailing comment
  (`uses: owner/action@<40-character commit> # vX.Y.Z`); Renovate keeps both current.
  **Write rights and tokens sit only in the job that needs them:** every workflow is
  read-only at its top level, and a job that builds holds no write right and no token.

## Commands

Dev via **`uv`**, always with `--frozen`: it installs and runs from `uv.lock` (versions and
hashes) and leaves the lock alone, where a plain `uv run` rewrites the lagging version line.

```sh
uv sync --frozen --extra dev                # install from uv.lock; the same install CI runs
pre-commit install                          # once per clone: ruff + mypy on every commit
uv run --frozen ruff check .                # lint
uv run --frozen ruff format --check .       # format check (use `ruff format .` to fix)
uv run --frozen mypy src                    # type-check (strict)
uv run --frozen pytest                      # tests
uv run --frozen spacelabel agent --debug    # run the agent in the foreground
```

- **pre-commit** (`.pre-commit-config.yaml`) runs ruff, ruff-format and mypy at commit time,
  only in a clone where `pre-commit install` was run. It does not run the tests; CI does.
- **CI's gates run on macOS** (`macos-26`, the image the release build uses) — PyObjC
  framework wheels don't install on Linux, so a Linux runner can't even build the package.
  CI also builds the bundle on every pull request, the way the release does, without
  publishing it.
- **Distribute as a signed `.app` via a Homebrew cask:** `brew install --cask spacelabel`. Build the bundle with
  `tools/build_app.sh`, which always ad-hoc signs (py2app, build-time only — never a runtime
  dep); the agent process **is** the bundle so Accessibility keys on `dev.mcsim.spacelabel`. The
  cask `binary` stanza puts the same exe on PATH as the `spacelabel` CLI. The dev
  convenience is `uv` (`uv sync --frozen --extra dev`) — pipx is no longer supported.

### Pre-commit checklist (required before every commit)

```sh
# 1. Run the full gate suite
uv run --frozen ruff check . && uv run --frozen ruff format --check . && \
  uv run --frozen mypy src && uv run --frozen pytest

# 2. Run codex review in a loop until no critical findings remain
git add <changed files>
codex review "<focused prompt: changed files + what to flag: crash risks, logic errors,
  missing system-boundary handling, thread-safety; skip style/naming/missing features>"
# fix findings → re-run tests → re-stage → repeat until codex reports no critical findings

# 3. Commit
```

The `--uncommitted` flag on `codex review` conflicts with a positional prompt argument;
work around it by staging files first, then passing the prompt as a positional argument.
- CLI contract: stdout = machine-readable data (TSV default, `--json` opt-in),
  stderr = all diagnostics; exit codes `0` ok / `1` runtime / `2` usage / `3` =
  status "agent not running". (see `docs/CLI.md`)

## Testing reality

Mocked unit tests run in CI (the suite lives in `tests/`; pure logic sits behind
functions that take plain data — `parse_spaces`, the config schema, the plist
parser, the LaunchAgent builder, the CLI with live readers monkeypatched). **Live
CGS / Spaces / GUI behavior is local-only** — it cannot run on a CI runner (no
window server, no real displays). The load-bearing empirical assumptions (uuid
reboot-stability, flat RSS / CF ownership, the PyObjC↔CFArray bridge) were checked on
hardware (results under "Hard gotchas"); nothing in CI re-checks them. See
**[`CONTRIBUTING.md`](CONTRIBUTING.md)**
for the mock boundary and local-only commands.

## Don'ts

- Don't relitigate locked decisions (re-read `docs/ARCHITECTURE.md` first).
- Don't add dependencies casually — stdlib-first; only `click` beyond PyObjC.
- Don't hardcode display/Space topology.

## Identity

- **`dev.mcsim.spacelabel`** is the single reverse-DNS constant (LaunchAgent `Label`,
  plist filename, `os_log` subsystem) — one source of truth so a later move to a
  a future namespace rename is a one-line change.
- Repo: public at github.com/McSim85/spacelabel; MIT © Max Kramarenko.
