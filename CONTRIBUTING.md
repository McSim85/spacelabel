# Contributing to spacelabel

Thanks for your interest! This is a small, focused macOS tool. Please read
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) before touching the load-bearing
invariants — a change that contradicts them needs a deliberate decision, not a quiet
override.

## Development setup

Requires macOS, [`uv`](https://docs.astral.sh/uv/) at least as new as `required-version`
in `pyproject.toml` (an older one stops with a version message), and Python 3.11+ (the
reference interpreter is Homebrew `python@3.14`).

```sh
git clone https://github.com/McSim85/spacelabel
cd spacelabel
uv sync --frozen --extra dev  # the versions and hashes in uv.lock; the same install CI runs
pre-commit install            # run the lint/type gates on every commit
```

Run the tool from the dev environment:

```sh
uv run --frozen spacelabel --help
uv run --frozen spacelabel agent --debug
```

> `uv` is the dev environment. Distribution is the Homebrew cask.

## Quality gates (must pass before a PR)

These are enforced by both `pre-commit` and CI:

```sh
uv run --frozen ruff check .            # lint
uv run --frozen ruff format --check .   # format
uv run --frozen mypy src                # type-check
uv run --frozen pytest                  # tests
```

`ruff format` is the autoformatter — run `uv run --frozen ruff format .` to fix style.

## Dependencies, `uv.lock` and the workflows

Every release is built from inputs that the repository pins. Four rules keep it so:

- **`uv.lock` is tracked and changes together with a dependency.** After any change to the
  dependencies, the `dev` extra, the `build` group or `[tool.uv]` in `pyproject.toml`, run
  `uv lock` and commit `uv.lock` in the same change. CI relocks and fails when the lock is
  behind. Installs take the versions and hashes from the lock: CI and the dev setup with
  `uv sync --frozen --extra dev`, the bundle build (`tools/build_app.sh`) with the `build`
  group, which holds py2app.
- **Use `--frozen` with `uv sync` and `uv run`.** release-please raises `version` in
  `pyproject.toml` when it prepares a release, and it does not touch `uv.lock`, which records
  the same version for spacelabel itself. So after a release that one line of the lock lags
  until the next relock: a dependency change, or the weekly lock refresh that
  `renovate.json` asks Renovate for. A plain `uv run` or `uv sync` rewrites the line on the
  spot; `--frozen` leaves the lock alone, and `--locked` would fail on the difference. A
  lock diff that shows only spacelabel's own `version` line is expected: commit it with
  your change, or drop it with `git restore uv.lock`.
- **The build tool is pinned too.** `build-constraint-dependencies` in `pyproject.toml` holds
  the setuptools version and its sha256 for the bundle build and for `uv build`. To move it,
  change both and run `uv lock`.
- **Workflow actions are pinned to a full commit**, with the tag in a trailing comment
  (`uses: owner/action@<40-character commit> # vX.Y.Z`). Renovate keeps the pin and the
  comment current. **Write rights and tokens sit only in the job that needs them:** every
  workflow is read-only at its top level, a job that builds holds no write right and no
  token, and it hands its files to a separate job that attests or uploads.

## Engineering standards

- **PEP 8** style, **PEP 257** docstrings, **PEP 484** type hints — enforced by
  ruff + mypy (`strict`).
- **No silent exception handling.** Never `except: pass` / `continue`. Catch
  specific exceptions, log with context (`logging.getLogger(__name__)`), then
  recover or re-raise.
- **Prefer the standard library.** Add a third-party dependency only when it
  clearly earns its keep. The current set is PyObjC (unavoidable) + `click`.
- Library/module code never configures logging — only `setup_logging()` does.

## Testing

Mocked unit tests run in CI (macOS only — PyObjC wheels don't install on Linux).
Live CGS reads, Spaces, GUI, and LaunchAgent behavior are **local-only on a real
Mac** — a hosted runner has no window server, no displays, and cannot load a
LaunchAgent.

**Mock boundary:** keep pure logic behind functions that take plain Python data.
The live calls (CGS IPC, `NSScreen`, `NSPanel`, launchctl) are thin shells around
that logic and are not unit-tested.

| Test file | Covers (pure) | Mock boundary |
|---|---|---|
| `test_labeling.py` | title / pill / ordinal / orphan resolution | none — pure |
| `test_geometry.py` | HUD/overlay font math + nine-anchor placement | none — pure arithmetic |
| `test_store.py` | atomic locked read-modify-write, label CRUD, prune, config schema | real `tmp_path` files; no GUI |
| `test_cgs_parse.py` | `parse_spaces` — labelable filter, current-marking, "Main" remap, multi-display | mocked `CGSCopyManagedDisplaySpaces` dicts |
| `test_spaces_plist.py` | `parse_spaces_plist` — UUID extraction | mocked plist mapping |
| `test_install.py` | `build_launch_agent`/`render_plist` | pure dict/plist; no launchctl |
| `test_cli.py` | every command, exit codes 0/1/2/3, stdout=data/stderr=diagnostics | monkeypatched `cgs.*`, `displays.*`, `install.agent_status` |
| `test_smoke.py` | package import, `--help`/`--version`, locked command tree | click only |
| `test_menubar_buttons.py` | pill-row layout, hit-testing, click dispatch; click placement under the macOS 27 menu bar | headless `NSView`; faked `NSEvent` (pointer, buttons), item-window frames, clock and timers |
| `test_switching.py` | "Switch to Desktop N" shortcut parsing; permission classification on both permission models | plain dicts; patched permission checks, nothing is posted |
| `test_agent_imports.py` | agent modules import and register their classes; the reason a pill click shows without a permission | PyObjC, no window server; patched permission checks |

**Local-only verification** (live behavior — cannot run in CI):

```sh
uv run --frozen spacelabel spaces                 # live CGS reads across displays
uv run --frozen spacelabel label set current "X"  # exercises read_active_space_uuid end-to-end
uv run --frozen spacelabel agent --debug          # menu-bar agent (needs a GUI session)
spacelabel install && spacelabel status  # LaunchAgent lifecycle
```

**Pill clicks are local-only too.** On the macOS 27 menu bar the menu bar process
delivers them, and no test can stand in for it (`docs/ARCHITECTURE.md` §9). After a
change to the click path, build the bundle with `tools/build_app.sh`, set `log_level`
to `DEBUG` (`spacelabel config set log_level DEBUG`; the agent reads it at start), quit
a running agent (one instance runs at a time), start the bundle and click pills on each
connected display. Each `pill row click at x=…: pill …` line in
`~/Library/Logs/spacelabel/agent.log` must name the pill you clicked. Check a secondary
click too: it must open the menu.

Keep new logic testable without a GUI: put pure work behind a function that takes
plain data (the way `parse_spaces` sits behind `enumerate_spaces`), and unit-test that.

## Commits & pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/)
  (`feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `test:` …).
- Keep PRs focused; describe what changed and why.
- Fill in the pull-request template.

## Reporting issues

Use the bug-report or feature-request templates. For bugs, include your macOS
version, whether "Displays have separate Spaces" is on/off, your display setup,
and any output from `spacelabel spaces --debug`.

For a problem with pill clicks, first set `log_level` to `DEBUG` and restart the agent
(it reads the level only at start), then reproduce it and include the `pill row click`
lines from `~/Library/Logs/spacelabel/agent.log`.
