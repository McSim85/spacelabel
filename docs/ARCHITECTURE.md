# spacelabel — Architecture

Contributor essentials distilled from the design history. A change touching any of
these nine points needs careful thought; one that contradicts them needs a deliberate
decision, not a quiet override.

---

## 1. Core invariant — UUID-keyed labels

Labels are keyed by the Space's **`uuid`** string — never by index, position,
`id64`, or `ManagedSpaceID`. The volatile integers are session-scoped and can be
reassigned; only `uuid` is stable across reorders and reboots. This is the entire
point versus WhichSpace, which keys by position and shifts every label on reorder.

**Every code path that stores, reads, or compares a label must use the `uuid` string.**

## 2. CGS read path

Four private `CoreGraphics` functions, all read-only and SIP-on:

| Function | Returns |
|---|---|
| `CGSMainConnectionID()` | process-wide connection id (scalar, no release) |
| `CGSCopyManagedDisplaySpaces(cid)` | per-display Space dicts (`+1` owned) |
| `CGSManagedDisplayGetCurrentSpace(cid, displayUUID)` | live current Space id (scalar) |
| `CGSCopyActiveMenuBarDisplayIdentifier(cid)` | active display UUID (`+1` owned) |

**Binding target:** `objc.loadBundleFunctions` against `CoreGraphics`. That framework
holds the `CGS*` re-exports; on a miss fall back to the `SLS*` name from a lazily-loaded
SkyLight bundle — SkyLight exports only `SLS*` on Tahoe and has no on-disk Mach-O, but
the fallback keeps reads alive if Apple ever drops a `CGS*` alias.

**Ownership:** the two `Copy` functions are `+1` retain. Pass `{'retval': {'already_retained': True}}`
to `loadBundleFunctions` so PyObjC owns and releases the retain. **Never also `CFRelease`
a result PyObjC owns.**

**On any symbol miss:** raise `CGSUnavailableError` → fall back to
`platform/spaces_plist.py` (topology/UUID enumeration only — never a live current-Space
source, since `cfprefsd` caches it and lags ordinary switches).

**Display UUID:** `CGDisplayCreateUUIDFromDisplayID` lives in **ColorSync**, not
CoreGraphics or Quartz. Bind it via `objc.loadBundleFunctions` from `ColorSync.framework`
(ApplicationServices as a fallback) with `already_cfretained`. This CFUUID is the join
key across `NSScreen` device ids, the CGS `"Display Identifier"` strings, and
`CGSCopyActiveMenuBarDisplayIdentifier`.

## 3. Notification-center footgun

Observe `NSWorkspaceActiveSpaceDidChangeNotification` on
**`NSWorkspace.sharedWorkspace().notificationCenter()`** — **not** the default center.
The notification carries no Space identity; re-read the UUID on every fire. Debounce
~200 ms trailing-edge to coalesce rapid switches.

`NSApplicationDidChangeScreenParametersNotification` (display attach/detach) goes on the
**default** `NSNotificationCenter`. React by fully re-discovering topology; never cache
UUIDs across the event.

## 4. Signed `.app` + Accessibility/TCC

The agent must run **as the signed bundle** (`dev.mcsim.spacelabel`) for Accessibility
grants to bind. Under a shared-interpreter identity (`org.python.python`, `python3.x`),
the TCC entry never applies to the agent.

The bundle is **ad-hoc-signed**: the cdhash rotates on every release build, so the
Accessibility grant goes stale after a `brew upgrade --cask spacelabel`. The agent detects
this via `SecCodeCopySelf` + `SecCodeCopySigningInformation` (Security framework) and
tells the user to **remove and re-add** the entry — not just re-toggle the stale one.

**That is the macOS 26 flow.** Where macOS scopes synthetic input per target app
(`switching.has_override_permission_model()`, a feature check; macOS 27.3 does),
click-to-switch is not available yet: `switching.switch_permission` checks silently and
requests nothing, and a pill click turns click-to-switch off with a visible reason in the
dropdown. Nothing is posted.

**Click-to-switch is gated to the active (focused) display.** macOS's "Switch to Desktop N"
shortcut only reliably switches the Space on the display that currently has focus. An
off-display pill shows a visible HUD notice instead of failing silently.

**Orphaned desktops can't be switched to — even by hand.** When a display is
disconnected, macOS re-homes its Spaces onto the remaining display (they still show in
Mission Control), but it *refuses to make some of them current*: the genuine "Switch to
Desktop N" shortcut, even pressed manually, flashes the target and bounces back to
Desktop 1. spacelabel's ordinal numbering still matches macOS's Desktop-N order here —
verified against a manual keyboard sweep — so it posts the correct chord; macOS simply
won't complete the switch. No key-posting method can force it. So the agent **polls the
live current Space after posting** (every 0.3 s up to ~1.2 s, on `NSRunLoopCommonModes`
so a menu/modal tracking loop can't defer it), tracking whether the target was ever seen
(the flash). It decides from the settled state — the freshest of the last two reads (to
ride out one transient CGS `0`/unavailable, without reusing a stale early read) — via
`switching.classify_switch`: settled on the target → confirmed (silent); settled on the
display's **Desktop 1 with bounce evidence** (the target flashed, or the click started on
another Space) → the orphaned-desktop "reconnect the display" notice; any other landing —
including Desktop 1 with *no* evidence, i.e. a clean-topology no-op — → a generic "couldn't
switch"; the last two reads both unreadable, or an unexpected bridge error → "couldn't
confirm" (never a silent no-op). The orphan is a *sequence* (flash → home), so it needs
that evidence, not a bare Desktop-1 reading. Success is confirmed as soon as the target is
seen **held** (two consecutive reads) and the loop then **stops**, so a later navigation
inside the window isn't misread as this switch's result; the interval is kept ≥ the flash
so the flash can't forge a "held" target. On confirmation a stale switch-failure banner
from an earlier click is dismissed (no ambient HUD may replace it). **Accepted limits:**
(a) no finite window separates "on target, staying" from "on target, about to bounce" if a
flash spans the window's end (pathological — the bounce is near-instant); (b) a click made
*from* Desktop 1 whose flash is shorter than one interval yields no evidence, so its orphan
degrades to a generic "couldn't switch" — accepted rather than shrinking the interval,
which would let a longer flash forge a false success (the worse error). The notice replaces
the stale target-label HUD the debounced `activeSpaceDidChange` refresh leaves up.
Reconnecting the display (or reordering in Mission Control) restores them. Note the
"ordinal matches
Desktop-N" guarantee holds for a *clean* topology; a detached-display re-home leaves
individual Spaces unswitchable regardless.

## 5. Three display modes

| Mode | What it does | Default |
|---|---|---|
| **Menu-bar item** | Active Space label as `NSStatusItem` title, or a per-Space pill row | on |
| **On-switch HUD** | Transient centered banner on each Space change | on |
| **Corner overlay** | Always-on-top label pinned to a screen corner | off |

All three read the same UUID→label store. Toggle with `spacelabel mode <name> --on/--off`.

The HUD and the overlay are **non-activating `NSPanel`s** — click-through, never steal
focus, float across all Spaces (`CanJoinAllSpaces | Stationary | FullScreenAuxiliary`).
The pill row is a view inside the status item; how it takes clicks is §9.

Wallpaper mode was removed: it irreversibly clobbers Dynamic/Shuffle wallpapers and there
is no public API to set a non-active Space's wallpaper.

## 6. Data store

Two JSON files under `~/Library/Application Support/spacelabel/`:

- **`labels.json`** — `{ schema_version, labels: { <uuid>: { label, color?, notes?, ... } } }`
- **`config.json`** — `{ schema_version, modes, per-mode settings, debounce_ms, log_level }`

**Atomic writes:** same-directory temp file → `fcntl.flock` → `fsync` → `os.replace`
(atomic on one filesystem). The agent watches both files and reloads on change via a 1 s
poll + file-event.

Two writers exist (CLI + the prefs window); the `flock` prevents lost updates.

## 7. No SIP, never hardcode topology

All CGS reads work SIP-on — the project premise dies if anything requires SIP disabled.
Never hardcode display counts, resolutions, UUIDs, orientations, or Space counts; discover
everything at runtime via `NSScreen.screens()` and `CGSCopyManagedDisplaySpaces`.

React to display changes via `NSApplicationDidChangeScreenParametersNotification` (the
default center). `CGDisplayRegisterReconfigurationCallback` silently stopped firing on
Tahoe 26.1 — do not use it.

## 8. Distribution

**Homebrew cask** is the only supported distribution path:

```sh
brew tap McSim85/spacelabel https://github.com/McSim85/spacelabel
brew install --cask spacelabel
```

`tools/build_app.sh` builds and ad-hoc-signs a self-contained `spacelabel.app` (py2app;
embeds Python.framework + PyObjC + click). `packaging/py2app/` holds the build config.
The cask ships the prebuilt `.app` from a GitHub release asset.

**Build inputs.** The bundle is built from `uv.lock`: the build script installs spacelabel,
its runtime dependencies and py2app (the `build` dependency group) at the locked versions,
and uv checks every downloaded file against the hash in the lock. The build tool,
setuptools, is pinned by version and hash in `pyproject.toml`
(`build-constraint-dependencies`). The workflows pin each action to a full commit and uv to
an exact version; a job that builds holds no write right and no token, and hands the zip to
separate jobs that attest and upload it. Two inputs are not pinned: the Homebrew
`python@3.14` that is embedded as Python.framework, and GitHub's runner image. The build job
prints their versions into its log. CI runs the same build on every pull request, without
publishing. A release zip built this way carries a build attestation:
`gh attestation verify spacelabel-<version>.zip -R McSim85/spacelabel`.

`uv sync --frozen --extra dev` is the **dev-only** path — no Accessibility grant, no signed
bundle identity. pipx is not supported.

## 9. Pill clicks under the macOS 27 menu bar

On macOS 27 the menu bar process handles clicks on status items. Two things follow.

- **It opens a menu assigned to the item itself, and the item's views never see the
  mouse-down.** So while pills take clicks the menu is detached from the item
  (`MenuBarItem._sync_menu_attachment`) and the app opens it (`MenuBarItem._pop_up_menu`):
  on a secondary click, on a click beside the pills, and on keyboard activation.
- **It reports every activation as a mouse-down at the centre of the item, with no press
  position.** So a click is placed from the pointer position read when the activation
  arrives, against the settled frame of the item window
  (`ButtonsRowView._handle_mediated_click`, `_ItemPlacement`). The frame needs settling:
  when the display in use changes, AppKit first moves the item window with a guessed
  origin and corrects it in a separate update.

**A click that cannot be placed opens the menu — never a guessed pill.** That covers a
pointer still moving when a late activation arrives, a frame that did not settle in time,
and the first click on a display where the row's position is not known yet.

**Detect this menu bar by feature, never by version.** `menubar.menu_bar_is_mediated()`
asks once whether `NSStatusItem` responds to `setExpandedInterfaceDelegate:`. Where it
does not, the menu stays attached and a click is placed from the point the event reports.

**Keyboard activation arrives the same way as a click.** Return or Space on a focused
status item is reported as the same mouse-down. `KeyNotingApplication` notes the time of
those key-downs; an activation that follows one, or that arrives while the pointer is
outside the menu bar or VoiceOver is on, opens the menu.

**Accepted limits:** (a) a click delivered after the button is released is placed where
the pointer is by then; (b) a click that waits for the row to settle is placed against
the frame the row settles at; (c) a menu opened from the keyboard gets no key presses,
and a click closes it.

**Local-only.** These activations come from the menu bar process, and CI cannot produce
them. The unit tests drive the placement with faked pointer positions, frames and timers.
A change to this path needs a click test by hand in the built bundle, on each connected
display (see `CONTRIBUTING.md`).
