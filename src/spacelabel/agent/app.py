"""NSApplication accessory app, AppDelegate, and run loop.

Runs under ``NSApplicationActivationPolicyAccessory`` (set in code -- no Dock icon,
no ``LSUIElement`` plist needed for a dev run) via
``PyObjCTools.AppHelper.runEventLoop()``. The delegate wires the space/display
observer (debounced) to the enabled display modes, all reading the same
UUID->label store.

Single instance only: an ``fcntl.flock`` on ``agent.lock``
guards against a second agent that would aggravate the Tahoe ControlCenter
visibility loop. Config/labels live-reload via a 1.0s mtime-poll ``NSTimer``
(a robust simplification vs kqueue), so a CLI ``label set`` is reflected live.
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import os
import platform
import sys
import time
import traceback
from pathlib import Path
from typing import TYPE_CHECKING, Any

import objc
from AppKit import (
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSControlStateValueOff,
    NSControlStateValueOn,
    NSMenuItem,
    NSObject,
    NSScreen,
)
from Foundation import NSRunLoop, NSRunLoopCommonModes, NSTimer
from PyObjCTools import AppHelper

from spacelabel import __version__, labeling, store
from spacelabel.agent import geometry
from spacelabel.logging_setup import (
    LogMode,
    install_logging_excepthook,
    setup_logging,
    truncate_boot_log,
)
from spacelabel.platform.cgs import CGSUnavailableError  # exception class only (no objc at import)

if TYPE_CHECKING:
    from spacelabel.agent.hud import Hud
    from spacelabel.agent.menubar import MenuBarItem
    from spacelabel.agent.overlay import Overlay
    from spacelabel.agent.prefs import PreferencesWindow
    from spacelabel.model import Config, Display, Label, Space
    from spacelabel.platform.notifications import SpaceObserver

__all__ = ["AppDelegate", "run_agent"]

log = logging.getLogger(__name__)

#: Live-reload poll interval (seconds) for config.json / labels.json mtimes.
_RELOAD_INTERVAL = 1.0

#: How often (in poll ticks ~= seconds) the managed agent re-caps the launchd boot
#: log, so recurring AppKit/PyObjC stderr can't grow it unbounded mid-session.
_BOOT_CAP_EVERY_TICKS = 60

#: How often (in poll ticks ~= seconds) the live CGS topology is read. Decoupled from
#: the 1 s mtime poll: the mtime checks are cheap stat()s (keep `config`/`label` edits
#: reflected within ~1 s), but the CGS read costs ~1 ms (measured; ~6 ms p99) on the
#: AppKit main thread, so it runs every ~3 s — reorder freshness stays imperceptible
#: while cutting main-thread CGS load ~3x (off-main read deferred — DECISIONS 4.2/4.3).
_TOPOLOGY_POLL_EVERY_TICKS = 3
# Single-instance acquisition retries briefly: a status/purge probe (install._probe_lock_path)
# momentarily flocks agent.lock to test it, so a starting agent must ride out that microsecond
# hold rather than mistake it for a real second instance. ~10 x 30 ms = 300 ms worst case
# before a genuine duplicate is rejected.
_LOCK_RETRY_ATTEMPTS = 10
_LOCK_RETRY_DELAY_S = 0.03

#: Verify a posted "Switch to Desktop N" by POLLING the live current Space, not a single
#: fixed-delay sample: a slow switch may not have arrived at one deadline, and the bounce
#: briefly *flashes* the target before reverting. The interval is deliberately >= the
#: observed near-instant flash so two consecutive target reads mean a genuine, HELD
#: landing (not the flash) — that lets us confirm success early and stop watching, so a
#: later user navigation isn't misattributed to the posted switch. interval * max = the
#: ceiling (~1.2 s) before we conclude a switch did not land — long enough for a slow
#: switch to settle, short enough that a failure notice still reads as click feedback.
_SWITCH_VERIFY_POLL_INTERVAL_S = 0.3
_SWITCH_VERIFY_MAX_POLLS = 4

#: The three switch-failure banners (the ONLY strings _flash_switch_notice shows for a
#: verification miss). A confirmed switch clears a still-visible one of these so a stale
#: "could not switch" doesn't outlive the failure it described (there may be no ambient
#: HUD to replace it — HUD mode off, or an unlabelable target).
_SWITCH_NOTICE_ORPHAN = "Orphaned desktop — reconnect its display to switch."
_SWITCH_NOTICE_FAILED = "Could not switch to that desktop."
_SWITCH_NOTICE_UNVERIFIED = "Could not confirm the switch."
_SWITCH_FAILURE_NOTICES = frozenset(
    {_SWITCH_NOTICE_ORPHAN, _SWITCH_NOTICE_FAILED, _SWITCH_NOTICE_UNVERIFIED}
)


def _topology_signature(spaces: list[Space]) -> tuple[tuple[str, str, int], ...]:
    """Ordered signature of the live Space topology for change detection (PURE).

    A ``(display_uuid, uuid, id64)`` tuple per Space, **in order**. Compared
    tick-to-tick by the poll so a Mission Control **reorder** — which fires neither
    ``activeSpaceDidChange`` nor ``didChangeScreenParameters`` — is detected,
    alongside create/delete (length changes). Order is preserved (no sorting): a
    reorder permutes the tuple even when the set is identical.

    Field choices:
    * **No ``is_current``:** an active-Space change is the observer's job
      (``activeSpaceDidChange``), not the poll's, and ``is_current`` is unreliable
      per-tick — ``enumerate_spaces`` degrades to no-current-marked for a display
      whose ``CGSManagedDisplayGetCurrentSpace`` read fails, which would otherwise
      flip the signature and trigger a bogus "topology changed" every few seconds.
    * **``id64`` included:** with ``include_unlabelable=True`` several Spaces on a
      display can share ``uuid == ""`` (no persistent UUID yet); ``id64`` keeps them
      distinct so reordering two no-UUID desktops still changes the signature. This
      is an in-memory, tick-to-tick, never-persisted value — *not* a label key — so
      the "never key on id64" invariant (DECISIONS 1.4) does not apply.
    """
    return tuple((space.display_uuid, space.uuid, space.id64) for space in spaces)


def _is_interactive() -> bool:
    """Whether any standard stream is a TTY (a manual terminal run, not launchd).

    A ``None``, closed, or detached stream counts as non-interactive: ``isatty()``
    raises ``ValueError`` on a closed file (and ``OSError`` on some detached ones),
    which must be treated as "no usable terminal", never crash startup.
    """
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            if stream is not None and stream.isatty():
                return True
        except (ValueError, OSError):
            continue
    return False


def _is_managed_run(
    config_path: Path | None, *, verbose: bool, debug: bool, interactive: bool
) -> bool:
    """Whether this is the launchd-managed production run (PURE given ``interactive``).

    Requires **all** of: default config (no ``--config``), no ``--verbose``/``--debug``,
    and **no controlling TTY**. A launchd LaunchAgent has its std streams wired to
    files (not a terminal), so ``interactive`` is False; a manual ``spacelabel agent``
    from a shell is a TTY and must NOT be treated as the managed agent (no plist
    rewrite / boot-log truncation / ``os._exit`` hard-exit). The TTY check is a
    **fail-safe** launchd proxy: a wrong env-var positive (e.g. ``XPC_SERVICE_NAME``)
    that the real agent must satisfy could silently disable the migration, whereas a
    LaunchAgent reliably has no TTY, so this heuristic never breaks the real agent.

    Residual: a *manual* non-TTY run (``nohup``/redirected/CI) also passes this and is
    treated as managed. The harm is bounded — these actions run only **after** the
    single-instance lock, so only the lock winner acts, and a non-TTY run that wins
    the lock is the de-facto agent (truncate/refresh are idempotent/beneficial,
    ``os._exit`` just exits non-zero with output already redirected). A *verified*
    launchd signal is deferred to Phase 6 (it can't be validated against real launchd
    here, and a wrong positive would be worse than this bounded misclassification).
    """
    return config_path is None and not (verbose or debug) and not interactive


#: Menu checkmark states (NSControlStateValue*).
_STATE_ON = NSControlStateValueOn
_STATE_OFF = NSControlStateValueOff

#: Mode toggle rows in the dropdown (config key -> menu title).
_MODE_MENU_TITLES = (
    ("menubar", "Menu-bar title"),
    ("hud", "On-switch HUD"),
    ("overlay", "Corner overlay"),
)

#: System Settings deep-links offered on the click-to-switch "off" row (best-effort:
#: the Keyboard link lands on the pane; the user navigates to Keyboard Shortcuts →
#: Mission Control from there). Opened via NSWorkspace when the row is clicked (9.5).
_SETTINGS_URL_ACCESSIBILITY = (
    "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"
)
_SETTINGS_URL_KEYBOARD = "x-apple.systempreferences:com.apple.Keyboard-Settings.extension"
_SWITCH_UNAVAILABLE_REASON = (
    "not available on this version of macOS yet; a later spacelabel release is planned "
    "to restore it."
)


def _agent_log_dir(paths: store.StorePaths) -> Path | None:
    """Return the agent's file-log dir, or ``None`` for the shared default ``logs_dir``.

    The default store logs to the shared ``~/Library/Logs/spacelabel`` (where the managed
    agent and its boot log live, and which ``uninstall --purge`` clears under the
    default-lock guard). A genuinely custom ``--config`` logs to its OWN store directory
    instead, so a default purge can never pull the log dir from a live custom-config agent
    (review F3) and each instance's logs stay isolated beside its own store files.
    """
    from spacelabel import install as install_mod

    return None if install_mod._is_default_store(paths.config_file) else paths.directory


def _log_environment() -> None:
    if not log.isEnabledFor(logging.DEBUG):
        return
    from Foundation import NSBundle, NSProcessInfo

    from spacelabel.agent import menubar
    from spacelabel.platform import switching

    log.debug(
        "environment: macOS %s, Python %s, PyObjC %s, bundle %s, cdhash %s, "
        "mediated menu bar %s, activation keys noted %s, permissions %s",
        NSProcessInfo.processInfo().operatingSystemVersionString(),
        platform.python_version(),
        objc.__version__,
        NSBundle.mainBundle().bundleIdentifier(),
        switching.code_signature_hash(),
        menubar.menu_bar_is_mediated(),
        menubar.key_noting_installed(),
        switching.trust_report(),
    )


def create_application() -> Any:
    """Create the application object as the class that notes status-item activation keys."""
    from spacelabel.agent import menubar

    app = menubar.KeyNotingApplication.sharedApplication()
    if not menubar.key_noting_installed():
        log.warning(
            "the application object is %s: a keyboard activation of the pill row "
            "cannot be told from a click",
            type(app).__name__,
        )
    return app


def run_agent(
    config_path: Path | None = None, *, verbose: bool = False, debug: bool = False
) -> None:
    """Start the menu-bar agent in the foreground (blocks on the AppKit run loop).

    Args:
        config_path: Optional alternate ``config.json`` path; ``None`` uses the
            default under Application Support.
        verbose: Foreground dev logging at ``INFO`` (CLI sink instead of file).
        debug: Foreground dev logging at ``DEBUG``.

    Raises:
        SystemExit: If another agent instance already holds the lock (clean exit
            0 — a duplicate is not a crash, so launchd ``KeepAlive`` won't relaunch).
    """
    # Configure the real sink first so EVERY startup failure (incl. the
    # single-instance rejection below) lands in the inspectable log: the rotated
    # agent.log for the launchd agent, stderr for a foreground/dev run. load_config
    # never raises (recovers to defaults), so it can't crash before the lock.
    if verbose or debug:
        setup_logging(LogMode.CLI, verbose=verbose, debug=debug)
    else:
        paths = store.StorePaths.resolve(config_path)
        config = store.load_config(paths)
        agent_level = getattr(logging, config.log_level, logging.WARNING)
        setup_logging(LogMode.AGENT, agent_level=agent_level, log_dir=_agent_log_dir(paths))

    # Route uncaught (top-level) exceptions into the configured sink, not raw stderr.
    install_logging_excepthook()

    # Single-instance lock: a rejected duplicate has logged the reason and exits here.
    lock_handle = _acquire_single_instance_lock(config_path)

    # Only the production login agent (default config, no dev flags) touches the
    # shared/installed artifacts: a `--config` or `--debug`/`--verbose` foreground run
    # must NOT zero the real agent's boot log or rewrite the user's installed plist.
    managed = _is_managed_run(
        config_path, verbose=verbose, debug=debug, interactive=_is_interactive()
    )
    if managed:
        # Cap the unrotated launchd capture file(s), and migrate a stale on-disk plist
        # so the log-path/single-writer fix rolls out on upgrade without a manual
        # `spacelabel install` (applies next login). Before the run loop so each
        # KeepAlive restart bounds the file even if startup later crashes.
        truncate_boot_log()
        from spacelabel import install as install_mod

        install_mod.refresh_plist_if_stale()

    app = create_application()
    delegate = AppDelegate.alloc().initWithConfigPath_(config_path)
    # Keep the lock file handle alive for the process lifetime via the delegate.
    delegate.retainLockHandle_(lock_handle)
    delegate.set_managed_run(managed)
    app.setDelegate_(delegate)
    # Lifecycle marker (INFO, so visible only at log_level=INFO): pid + version + run
    # mode + config let an operator count restarts and tell a managed login start from a
    # dev run. Paired with applicationWillTerminate_'s "agent stopping" line — a start
    # with no preceding stop means the previous instance was killed/crashed, not quit.
    log.info(
        "agent starting: pid=%d version=%s mode=%s config=%s",
        os.getpid(),
        __version__,
        "managed" if managed else "foreground",
        store.StorePaths.resolve(config_path).config_file,
    )
    _log_environment()
    # installInterrupt=True wires a SIGINT handler so Ctrl-C stops the AppKit run
    # loop during a foreground/dev run (the LaunchAgent stops via the menu Quit).
    AppHelper.runEventLoop(installInterrupt=True)

    # A non-managed startup failure stops the loop and stashes the error here (PyObjC
    # swallows a re-raise inside the callback). It was already logged; surface the
    # STANDARD traceback on stderr (the logging sys.excepthook would suppress it) and
    # exit non-zero via SystemExit (which bypasses the excepthook, no double-logging).
    if delegate._startup_error is not None:
        # stderr may be closed/detached; the failure was already logged at startup, so
        # a failed print here must not mask it.
        with contextlib.suppress(ValueError, OSError):
            traceback.print_exception(delegate._startup_error)
        raise SystemExit(1)


def _acquire_single_instance_lock(config_path: Path | None) -> object:
    """Acquire an exclusive non-blocking lock on ``agent.lock``.

    Returns:
        The open lock-file handle (kept open for the process lifetime).

    Raises:
        SystemExit: If the lock is already held by another agent (clean exit 0 —
            see the lock-lost path below).
    """
    paths = store.StorePaths.resolve(config_path)
    paths.directory.mkdir(parents=True, exist_ok=True)
    lock_path = paths.directory / "agent.lock"
    # Open WITHOUT truncating ("a+", not "w"): a losing second instance must not clear the
    # current holder's recorded pid before its flock fails (else `status` reports pid=?).
    handle = lock_path.open("a+")
    # Retry the non-blocking flock briefly: a transient holder is almost always a status/purge
    # probe testing the lock, not a real second agent (which holds it persistently and will
    # still be rejected after the retries). This rides out the probe's microsecond hold so a
    # harmless `spacelabel status` during startup can't make us spuriously exit.
    for attempt in range(_LOCK_RETRY_ATTEMPTS):
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except OSError as exc:
            if attempt + 1 >= _LOCK_RETRY_ATTEMPTS:
                handle.close()  # the loser leaves the winner's recorded pid intact
                log.warning("another spacelabel agent is already running (%s): %s", lock_path, exc)
                # A duplicate is not a crash: exit 0 so launchd KeepAlive
                # (SuccessfulExit:false) does NOT relaunch us into a restart loop after a
                # `brew upgrade` double-start (the winner keeps running). Item AB / §6.4.
                raise SystemExit(0) from exc
            time.sleep(_LOCK_RETRY_DELAY_S)
    log.debug("acquired single-instance lock %s", lock_path)
    # Won the lock: NOW record "<pid>\n<resolved-config>" (truncate the stale content first).
    # The flock itself is anonymous, so `spacelabel status` reads the pid here; the config
    # lets `status --config X` tell whether the agent holding a SHARED store lock is serving
    # THIS config or a sibling (several config files can share one store dir / lock).
    # Best-effort.
    try:
        handle.truncate(0)
        handle.write(f"{os.getpid()}\n{paths.config_file.resolve()}\n")
        handle.flush()
    except OSError as exc:
        log.debug("could not record agent pid/config in %s: %s", lock_path, exc)
    return handle


class AppDelegate(NSObject):
    """Application delegate: builds the surfaces and drives refreshes.

    Constructed via :meth:`initWithConfigPath_`; the surfaces and observer are
    built in :meth:`applicationDidFinishLaunching_` so the activation policy and
    run loop are in place first.
    """

    def initWithConfigPath_(self, config_path: Path | None) -> AppDelegate | None:  # noqa: N802
        """Initialize with the optional config path (no AppKit work yet)."""
        self = objc.super(AppDelegate, self).init()
        if self is None:
            return None
        self._config_path: Path | None = config_path
        self._paths = store.StorePaths.resolve(config_path)
        self._config: Config | None = None
        self._labels: dict[str, Label] = {}
        self._menubar: MenuBarItem | None = None
        self._hud: Hud | None = None
        self._overlays: dict[str, Overlay] = {}
        self._prefs: PreferencesWindow | None = None
        self._observer: SpaceObserver | None = None
        self._reload_timer: object | None = None
        self._lock_handle: object | None = None
        self._config_mtime: float = 0.0
        self._labels_mtime: float = 0.0
        self._displays_mtime: float = 0.0
        # Set by run_agent: True only for the launchd-managed production run (gates
        # the startup hard-exit and the periodic boot-log cap below).
        self._is_managed_run: bool = False
        self._boot_cap_ticks: int = 0
        # A non-managed startup failure is stashed here (PyObjC swallows a re-raise
        # from the callback); run_agent re-raises it after the loop stops.
        self._startup_error: BaseException | None = None
        # Last live Space-topology signature; the (3 s) CGS poll refreshes when it
        # changes — catches a Mission Control reorder, which fires no notification and
        # is invisible in the spaces plist (DECISIONS 4.3).
        self._topology_sig: tuple[tuple[str, str, int], ...] | None = None
        # Last topology signature ANNOUNCED to the log. Distinct from _topology_sig
        # (committed only by a successful _refresh_impl): a failed render leaves
        # _topology_sig stale so the reorder branch keeps firing every poll, but the
        # INFO line must log once per distinct change, not once per failed-render tick.
        self._topology_announced_sig: tuple[tuple[str, str, int], ...] | None = None
        # Spaces-plist path + last mtime: a cheap stat() watched every 1 s tick for
        # create/delete (the plist flushes on those — §3.4), independent of CGS.
        from spacelabel.platform import spaces_plist

        self._spaces_plist_path = spaces_plist.plist_path()
        self._spaces_plist_mtime: float = 0.0
        # Last plist mtime ANNOUNCED to the log (same once-per-change rationale as
        # _topology_announced_sig above — the render baseline _spaces_plist_mtime only
        # advances on a successful refresh).
        self._spaces_plist_announced_mtime: float = 0.0
        # Tick counter so the EXPENSIVE CGS topology read runs every
        # _TOPOLOGY_POLL_EVERY_TICKS, not every 1 s tick (cheap mtime checks stay at 1 s).
        self._topology_poll_ticks: int = 0
        # One-shot guard so an UNEXPECTED topology-read error warns once, not per tick.
        self._topology_read_warned: bool = False
        # Click-to-switch runtime state: availability is verified
        # reactively (on a pill click) and on a fresh opt-in; a failure disables
        # capture with a surfaced reason rather than a silent no-op.
        self._click_to_switch_available: bool = True
        self._click_to_switch_reason: str | None = None
        self._click_to_switch_settings_url: str | None = None
        self._click_to_switch_on: bool = False
        self._ax_prompted: bool = False
        #: Monotonic token so a newer posted switch supersedes an in-flight read-back
        #: verify (rapid clicks / navigating away within the verify delay must not fire a
        #: stale "could not switch" notice for a switch that actually succeeded).
        self._switch_verify_seq: int = 0
        return self

    def retainLockHandle_(self, handle: object) -> None:  # noqa: N802
        """Keep the single-instance lock handle alive for the process lifetime."""
        self._lock_handle = handle

    @objc.python_method
    def set_managed_run(self, managed: bool) -> None:
        """Record whether this is the launchd-managed production run (see run_agent)."""
        self._is_managed_run = managed

    def applicationDidFinishLaunching_(self, _notification: object) -> None:  # noqa: N802
        """Set accessory policy, build surfaces, wire the observer, start polling.

        On an unexpected startup failure, log a traceback to the configured sink
        first (PyObjC would otherwise route a raw callback exception only to stderr /
        the boot file). Then, for the **launchd-managed** run, ``os._exit(1)`` so
        launchd (``KeepAlive``) restarts the agent and releases the single-instance
        lock — swallowing-and-continuing would wedge it (un-initialized, holding the
        lock, never restarted; codex P1). For a **foreground/dev or ``--config``
        run**, a plain ``raise`` would be *swallowed by PyObjC* at this callback
        boundary (same reason :meth:`_refresh` documents), leaving a wedged process;
        so the error is stashed and the run loop is stopped, and :func:`run_agent`
        re-raises it from a normal frame for a clean terminal traceback + non-zero
        exit (with normal Python/atexit cleanup, not an abrupt ``os._exit``).
        """
        try:
            NSApplication.sharedApplication().setActivationPolicy_(
                NSApplicationActivationPolicyAccessory
            )
            self._install_edit_menu()
            self._config = self._load_config()
            self._labels = self._load_labels()
            self._build_surfaces()
            self._start_observer()
            self._start_reload_timer()
            # Call the UNGUARDED impl: the first paint is part of startup, so a
            # failure here must reach this handler (the guarded _refresh would
            # swallow it and leave the agent wedged — codex P1).
            self._refresh_impl()  # also seeds self._topology_sig from what it rendered
        except Exception as exc:
            log.critical("unexpected error during agent startup", exc_info=True)
            if self._is_managed_run:
                os._exit(1)  # launchd-managed: fail fast for a clean KeepAlive restart
            # Foreground/dev or --config: PyObjC would swallow a re-raise here, so
            # stash it and stop the loop; run_agent re-raises it from a normal frame.
            self._startup_error = exc
            AppHelper.stopEventLoop()

    # -- construction -----------------------------------------------------------

    @objc.python_method
    def _install_edit_menu(self) -> None:
        """Add a minimal Edit menu so Cmd+C/V/X/Z/A work in NSTextField fields (item U).

        An accessory app has no visible menu bar, but AppKit still processes the main
        menu's key equivalents — which is what routes Cmd+V to the field editor.
        Appends to an existing main menu rather than replacing it so any entries
        AppHelper or AppKit already installed are preserved. Targets are nil so
        actions dispatch through the standard responder chain.

        Called only from :meth:`applicationDidFinishLaunching_` (NSApp guaranteed
        ready). Uses the module-level ``NSApplication`` import to avoid calling
        ``sharedApplication()`` before AppKit is fully initialized.
        """
        from AppKit import NSApp, NSMenu

        if NSApp is None:
            log.warning("_install_edit_menu: NSApp not yet ready; Edit menu skipped")
            return
        app = NSApp
        main_menu = app.mainMenu()
        if main_menu is None:
            main_menu = NSMenu.alloc().init()
            NSApp.setMainMenu_(main_menu)

        # Idempotent: if an Edit menu is already present (e.g. AppHelper installed one),
        # don't add a second one with duplicate key equivalents.
        if main_menu.itemWithTitle_("Edit") is not None:
            return

        edit_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Edit", "", "")
        edit_menu = NSMenu.alloc().initWithTitle_("Edit")
        for title, action, key in (
            ("Undo", "undo:", "z"),
            ("Redo", "redo:", "Z"),
            ("Cut", "cut:", "x"),
            ("Copy", "copy:", "c"),
            ("Paste", "paste:", "v"),
            ("Select All", "selectAll:", "a"),
        ):
            edit_menu.addItem_(
                NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, action, key)
            )
        edit_item.setSubmenu_(edit_menu)
        main_menu.addItem_(edit_item)

    @objc.python_method
    def _build_surfaces(self) -> None:
        """Build the menu-bar item and any enabled HUD/overlay surfaces."""
        from spacelabel.agent.menubar import MenuBarItem

        config = self._require_config()
        self._menubar = MenuBarItem(show_buttons_row=config.menubar.show_buttons_row)
        # Wire pill click-to-switch (no-op until menubar.click_to_switch is enabled
        # and verified). The menu-open handler is the item's own.
        self._menubar.set_pill_switch_handler(self._on_pill_clicked)
        # The menu is (re)built per refresh from the live Spaces (see _rebuild_menu).
        if config.modes.get("hud"):
            from spacelabel.agent.hud import Hud

            self._hud = Hud()
        # Overlays are built lazily per display in _refresh (one panel per display).

    @objc.python_method
    def _rebuild_menu(self, spaces: list[Space], ordinals: dict[int, int]) -> None:
        """Build the dropdown: rename, per-display Space list, mode toggles, Prefs, Quit.

        Spaces are grouped under a disabled per-display
        header; the current Space on each display is checkmarked; an unlabeled Space
        shows its "Desktop N" number; a Space with no UUID is shown disabled. Clicking
        a labelable Space row renames it; the top item renames the current Space.
        """
        if self._menubar is None:
            return
        from spacelabel.platform import displays

        config = self._require_config()
        display_labels = self._load_display_labels()
        items: list[object] = []

        rename = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Rename this Space…", "renameCurrent:", ""
        )
        rename.setTarget_(self)
        items.append(rename)
        items.append(NSMenuItem.separatorItem())

        for display, group in self._group_by_display(spaces):
            header = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                displays.resolved_name(display, display_labels), "", ""
            )
            header.setEnabled_(False)
            items.append(header)
            for space in group:
                ordinal = ordinals.get(id(space), 0)
                if space.uuid:
                    title = labeling.title_for(
                        space, self._labels, ordinal, max_length=config.menubar.max_length
                    )
                    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                        f"  {title}", "renameSpace:", ""
                    )
                    item.setTarget_(self)
                    item.setRepresentedObject_(space.uuid)
                    label = self._labels.get(space.uuid)
                    swatch = _color_swatch(label.color if label is not None else None)
                    if swatch is not None:
                        item.setImage_(swatch)  # color tag visible in the dropdown
                else:
                    item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                        f"  Desktop {ordinal} — (no UUID)", "", ""
                    )
                    item.setEnabled_(False)
                if space.is_current:
                    item.setState_(_STATE_ON)
                items.append(item)

        items.append(NSMenuItem.separatorItem())
        for mode_name, mode_title in _MODE_MENU_TITLES:
            entry = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                mode_title, "toggleMode:", ""
            )
            entry.setTarget_(self)
            entry.setRepresentedObject_(mode_name)
            entry.setState_(_STATE_ON if config.modes.get(mode_name) else _STATE_OFF)
            items.append(entry)

        # "Switch to Space on click" toggle: shown whenever the menu-bar mode is on
        # so the setting is always reachable even when the buttons row is off (item J).
        if config.modes.get("menubar"):
            cts_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                "Switch to Space on click", "toggleClickToSwitch:", ""
            )
            cts_item.setTarget_(self)
            cts_item.setState_(_STATE_ON if config.menubar.click_to_switch else _STATE_OFF)
            # Disable (gray) when the buttons row is off: there are no pills to capture
            # clicks, so the toggle would have no immediate effect (item J).
            cts_item.setEnabled_(bool(config.menubar.show_buttons_row))
            items.append(cts_item)

        # Surface WHY click-to-switch is off when it is enabled but unusable, so the
        # opt-in never looks active yet silently no-ops.
        if (
            config.modes.get("menubar")
            and config.menubar.show_buttons_row
            and config.menubar.click_to_switch
            and not self._click_to_switch_available
        ):
            reason = self._click_to_switch_reason or "click-to-switch is unavailable"
            items.append(
                self._click_to_switch_warning_item(reason, self._click_to_switch_settings_url)
            )

        items.append(NSMenuItem.separatorItem())
        prefs_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Preferences…", "openPreferences:", ","
        )
        prefs_item.setTarget_(self)
        items.append(prefs_item)
        quit_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Quit spacelabel", "quit:", "q"
        )
        quit_item.setTarget_(self)
        items.append(quit_item)

        # Dim, disabled footer showing the running agent's version (no target/action so
        # AppKit grays it out) — lets the user confirm at a glance which build the live
        # menu-bar process is on, which an ad-hoc upgrade can otherwise leave ambiguous.
        items.append(NSMenuItem.separatorItem())
        version_item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            f"spacelabel v{__version__}", "", ""
        )
        version_item.setEnabled_(False)
        items.append(version_item)

        self._menubar.set_menu_items(items)

    @objc.python_method
    def _start_observer(self) -> None:
        """Start the debounced space/display-change observer."""
        from spacelabel.platform.notifications import SpaceObserver

        config = self._require_config()
        observer = SpaceObserver(
            self._on_space_change,
            self._on_display_change,
            debounce_ms=config.debounce_ms,
        )
        observer.start()
        self._observer = observer

    @objc.python_method
    def _restart_observer(self) -> None:
        """Tear down and re-create the observer so a new debounce_ms takes effect."""
        if self._observer is not None:
            self._observer.stop()
            self._observer = None
        self._start_observer()

    @objc.python_method
    def _start_reload_timer(self) -> None:
        """Start the 1.0s mtime-poll timer for live config/labels reload."""
        self._config_mtime = _mtime(self._paths.config_file)
        self._labels_mtime = _mtime(self._paths.labels_file)
        self._displays_mtime = _mtime(self._paths.displays_file)
        self._reload_timer = NSTimer.scheduledTimerWithTimeInterval_repeats_block_(
            _RELOAD_INTERVAL,
            True,
            self._poll_reload,
        )

    # -- callbacks --------------------------------------------------------------

    @objc.python_method
    def _on_space_change(self) -> None:
        """Debounced space-change callback -> refresh the surfaces."""
        self._refresh()

    @objc.python_method
    def _on_display_change(self) -> None:
        """Display-change callback -> drop cached overlays and refresh."""
        for overlay in self._overlays.values():
            overlay.order_out()
        self._overlays.clear()
        self._refresh()

    @objc.python_method
    def _poll_reload(self, _timer: object) -> None:
        """Reload config/labels if either file's mtime changed (live reload)."""
        # Periodically re-cap the launchd boot log so recurring AppKit/PyObjC stderr
        # warnings can't grow it unbounded across a long-lived session (it is
        # otherwise capped only at startup). Managed run only — a dev/--config run
        # must not zero the real agent's boot log.
        if self._is_managed_run:
            self._boot_cap_ticks += 1
            if self._boot_cap_ticks >= _BOOT_CAP_EVERY_TICKS:
                self._boot_cap_ticks = 0
                truncate_boot_log()
        config_mtime = _mtime(self._paths.config_file)
        labels_mtime = _mtime(self._paths.labels_file)
        displays_mtime = _mtime(self._paths.displays_file)
        changed = False
        # Lifecycle/reload markers below are INFO (visible only at log_level=INFO) and
        # fire once per actual change — each branch is already gated on an mtime delta.
        if config_mtime != self._config_mtime:
            old_debounce = self._config.debounce_ms if self._config is not None else None
            self._config_mtime = config_mtime
            self._config = self._load_config()
            changed = True
            log.info("config reloaded: config.json changed")
            # The SpaceObserver captured debounce_ms at construction; restart it so a
            # `config set debounce_ms ...` actually takes effect live.
            if self._observer is not None and self._config.debounce_ms != old_debounce:
                log.info(
                    "debounce_ms %s -> %s; restarting space observer",
                    old_debounce,
                    self._config.debounce_ms,
                )
                self._restart_observer()
        if labels_mtime != self._labels_mtime:
            self._labels_mtime = labels_mtime
            self._labels = self._load_labels()
            changed = True
            log.info("labels reloaded: labels.json changed (%d entries)", len(self._labels))
        if displays_mtime != self._displays_mtime:
            # Display names are reloaded fresh in _rebuild_menu; just trigger a refresh.
            self._displays_mtime = displays_mtime
            changed = True
            log.info("display settings changed: displays.json changed")
        # Cheap create/delete signal (every 1 s tick, like config/labels/displays): the
        # spaces plist flushes on Space create/delete (§3.4), so its mtime is a stat()-
        # cost watch that works whether or not CGS is available. Reorder is invisible
        # there — that needs the CGS read below.
        # Detect only — do NOT commit the baseline here; _refresh_impl commits it on a
        # successful render, so a failed render retries on the next tick (codex P2),
        # consistent with the CGS topology baseline below.
        plist_mtime = _mtime(self._spaces_plist_path)
        if plist_mtime != self._spaces_plist_mtime:
            changed = True
            # The render baseline (_spaces_plist_mtime) only advances on a successful
            # _refresh_impl, so a failing render would re-enter this branch every tick.
            # Gate the INFO on a separate "announced" mtime so it logs once per distinct
            # create/delete instead of storming agent.log during a stuck refresh (codex P2).
            if plist_mtime != self._spaces_plist_announced_mtime:
                self._spaces_plist_announced_mtime = plist_mtime
                log.info("Spaces changed: com.apple.spaces.plist changed (create/delete)")
        # Live-topology diff for REORDER: a Mission Control reorder fires no
        # notification and is invisible in the plist, so compare a live CGS signature
        # (DECISIONS 4.3). The CGS read (~1 ms, ~6 ms p99) is the one EXPENSIVE part, so
        # it runs every ~3 s on the AppKit main thread (off-main deferred — 4.2);
        # reorder freshness ≤3 s is imperceptible. The baseline is committed by
        # _refresh_impl only on a successful render, so a failed render retries on the
        # next ~3 s tick (codex P1; the cadence bounds the retry — no tight loop).
        self._topology_poll_ticks += 1
        if self._topology_poll_ticks >= _TOPOLOGY_POLL_EVERY_TICKS:
            self._topology_poll_ticks = 0
            topology_sig = self._live_topology_signature()
            if topology_sig is not None and topology_sig != self._topology_sig:
                # Same once-per-change gating as the spaces-plist branch: _topology_sig is
                # committed only by a successful _refresh_impl, so log on a separate
                # "announced" signature to avoid re-logging every 3 s tick if the render
                # keeps failing (codex P2).
                if topology_sig != self._topology_announced_sig:
                    self._topology_announced_sig = topology_sig
                    log.info("space topology changed (reorder); refreshing")
                changed = True
        if changed:
            self._refresh()

    # -- the hot path -----------------------------------------------------------

    @objc.python_method
    def _refresh(self) -> None:
        """Refresh every surface, logging any unexpected error to ``agent.log``.

        Called on user/system events (space switch, display change, config/label
        edits) — not a fixed tick: the 1 s poll only refreshes on a store mtime
        change, so failures here are event-paced, not per-second. Expected failures
        are handled specifically in :meth:`_refresh_impl` (no-silent-except policy);
        an *unexpected* one is logged at CRITICAL and the previous surfaces are kept.

        It is deliberately **not** re-raised: PyObjC swallows exceptions at the
        callback boundary, so propagating would neither reach :func:`sys.excepthook`
        nor terminate the process — it would just vanish to raw stderr and leave the
        agent wedged *without a trace in ``agent.log``*. ``os._exit`` here would be
        worse (restarting the whole agent over one transient refresh glitch, with
        restart-loop risk). So: log it where operators look, keep the last-good
        surfaces, and let the next event retry. (Startup differs — see
        :meth:`applicationDidFinishLaunching_`, which fails fast for a launchd
        restart.) The rotated ``agent.log`` bounds the log even if it recurs.
        """
        try:
            self._refresh_impl()
        except Exception:
            # Last-resort guard at the AppKit callback boundary: log (never silent),
            # keep the previous surfaces, retry on the next event.
            log.critical("unexpected error refreshing surfaces", exc_info=True)

    @objc.python_method
    def _refresh_impl(self) -> None:
        """Read the active Space, resolve its title, and update every surface."""
        # Capture the spaces-plist mtime BEFORE reading topology, so the baseline we
        # commit corresponds to the data we read. If cfprefsd atomically replaces the
        # plist during this refresh, the on-disk mtime moves past this value and the
        # next poll re-detects it — committing a post-read mtime would instead swallow
        # that create/delete (codex P1 TOCTOU).
        plist_mtime_at_read = _mtime(self._spaces_plist_path)
        # Include unlabelable Spaces so the menu/overlays surface every display.
        spaces, from_cgs = self._read_spaces_with_source(include_unlabelable=True)
        ordinals = labeling.assign_ordinals(spaces)
        active_space = self._find_active_space(spaces)
        title = self._title_for_active(active_space, ordinals)
        if self._menubar is not None:
            # Reconcile click-to-switch availability with config BEFORE rebuilding the
            # menu, so a fresh opt-in clears the stale ⚠️ "off" row on the SAME refresh
            # (capture itself is re-applied later in _update_buttons_row, once the row
            # view exists). (P2 review fix.)
            self._sync_click_to_switch_state()
            self._rebuild_menu(spaces, ordinals)
            config = self._require_config()
            if not config.modes.get("menubar"):
                # Menu-bar mode off: stop reflecting the Space label; show a neutral
                # icon so the menu (Preferences/Quit) is still reachable. (P2 fix.)
                self._menubar.set_inactive()
            elif config.menubar.show_buttons_row:
                # The buttons row (pills for all Spaces) and the title (current
                # Space's full label) are mutually exclusive: show one, clear the other.
                self._menubar.set_show_buttons_row(True)
                self._menubar.set_title("")
                self._update_buttons_row(spaces, ordinals)
            else:
                self._menubar.set_show_buttons_row(False)
                self._menubar.set_title(title)
        self._update_hud(title, active_space=active_space)
        self._update_overlays(spaces, ordinals)
        # Resync the change-detection baselines AFTER a render, so the next poll doesn't
        # re-fire for what we just reflected (codex P2):
        #  - CGS topology signature: only from a LIVE CGS read (`from_cgs`). The plist
        #    fallback's order/current is stale and would spuriously diff vs the next CGS
        #    poll; `enumerate_spaces` raises on a nil/empty result, so `from_cgs` implies
        #    real data.
        #  - spaces-plist mtime: always. `read_spaces()` is self-recovering (returns []
        #    for a missing/corrupt plist, never raises), so an empty result is a STABLE
        #    "nothing parseable" state, not a transient one — committing the mtime
        #    consumes the signal and avoids a 1 Hz re-fire loop on a corrupt plist. A
        #    genuine mid-write is self-correcting: cfprefsd writes atomically and the
        #    write's completion bumps the mtime again, so it's re-detected next tick.
        if from_cgs:
            self._topology_sig = _topology_signature(spaces)
        self._spaces_plist_mtime = plist_mtime_at_read

    @objc.python_method
    def _title_for_active(self, active_space: Space | None, ordinals: dict[int, int]) -> str:
        """Resolve the menu-bar/HUD title for the active Space (or a neutral default)."""
        config = self._require_config()
        if active_space is None:
            return "spacelabel"
        ordinal = ordinals.get(id(active_space), 0)
        return labeling.title_for(
            active_space, self._labels, ordinal, max_length=config.menubar.max_length
        )

    @objc.python_method
    def _update_buttons_row(self, spaces: list[Space], ordinals: dict[int, int]) -> None:
        """Populate the optional buttons row grouped by display."""
        config = self._require_config()
        if not config.menubar.show_buttons_row or self._menubar is None:
            return
        # Apply capture AFTER set_show_buttons_row (in _refresh) created the row view;
        # the availability state was already reconciled before the menu rebuild.
        self._apply_click_to_switch_capture()
        groups = self._group_by_display(spaces)
        if config.menubar.buttons_scope == "active_display":
            active_display = self._active_display_uuid()
            groups = [(d, s) for (d, s) in groups if d.uuid == active_display]
        self._menubar.set_buttons_row(
            groups, self._labels, ordinals, pill_chars=config.menubar.pill_label_chars
        )

    @objc.python_method
    def _sync_click_to_switch_state(self) -> None:
        """Reconcile click-to-switch availability with config (run BEFORE the menu rebuild).

        A fresh opt-in (off->on) clears any stale disable + reason so the dropdown stops
        showing the ⚠️ "off" row the moment the user re-enables the feature (rather than
        for one extra refresh). Availability is otherwise verified reactively on a click
        (so the agent never proactively prompts for Accessibility on start); once a click
        fails, capture stays off -- with the reason surfaced -- until the next re-opt-in.
        Pill click *capture* is applied separately in :meth:`_apply_click_to_switch_capture`,
        which must run after the row view exists.
        """
        config = self._require_config()
        on = config.menubar.click_to_switch
        if on and not self._click_to_switch_on:
            self._click_to_switch_available = True
            self._click_to_switch_reason = None
            self._click_to_switch_settings_url = None
            self._ax_prompted = False
        self._click_to_switch_on = on

    @objc.python_method
    def _apply_click_to_switch_capture(self) -> None:
        """Toggle pill click capture to match config + availability.

        Called from :meth:`_update_buttons_row` so the row view is guaranteed to exist;
        the availability state it reads was already reconciled by
        :meth:`_sync_click_to_switch_state` before the menu was rebuilt.
        """
        if self._menubar is None:
            return
        config = self._require_config()
        self._menubar.set_pills_clickable(
            config.menubar.click_to_switch and self._click_to_switch_available
        )

    @objc.python_method
    def _on_pill_clicked(self, uuid: str, display_uuid: str, id64: int) -> None:
        """Switch to the clicked pill's Space via the Mission Control shortcut.

        Resolves the clicked Space LIVE at click time -- by ``uuid`` (a labelable Space)
        or by ``(display_uuid, id64)`` (the default unlabelable Space, which has no UUID;
        switched by its ordinal via the stable session id) -- so an
        ordinal that shifted on a reorder is never cached. ``display_uuid`` disambiguates
        default Spaces across displays, whose ``id64`` can collide. Resolves the target's
        enabled "Switch to Desktop N" shortcut and posts it. Any failure disables capture
        with a specific, surfaced reason (prompting for Accessibility on the first miss),
        never a silent no-op.
        """
        from spacelabel.platform import cgs, switching

        if not uuid and not id64:
            # Defensive: the buttons row routes a pill with no Space identity to the menu
            # (ButtonsRowView._handle_click_at_x), so a click never reaches here with neither.
            log.debug("ignoring click-to-switch for a pill with no Space identity")
            return
        # Supersede any in-flight verification NOW, as a new click begins — not only when a
        # new verify is scheduled. Otherwise a prior click's read-back can later overwrite
        # THIS click's feedback even when this one refuses early (off-display, no shortcut,
        # AX denied) and so never schedules its own verify. (#5)
        self._switch_verify_seq += 1
        try:
            spaces = cgs.enumerate_spaces(include_unlabelable=True)
        except cgs.CGSUnavailableError as exc:
            self._disable_click_to_switch(f"could not read live Spaces: {exc}")
            return
        # Resolve by UUID (labelable, globally unique) or by (display_uuid, id64) for the
        # default unlabelable Space -- keyed by display because a default's id64 can be
        # reused across displays.
        if uuid:
            target = next((space for space in spaces if space.uuid == uuid), None)
        else:
            target = next(
                (s for s in spaces if s.display_uuid == display_uuid and s.id64 == id64), None
            )
        if target is None:
            # Space disappeared between last refresh and click (reorder/close race).
            # Rebuild the row immediately so the stale pill is no longer clickable.
            log.warning(
                "clicked Space (uuid=%r display=%r id64=%s) is no longer present; refreshing row",
                uuid,
                display_uuid,
                id64,
            )
            self._refresh()
            return
        ordinal = labeling.assign_ordinals(spaces)[id(target)]
        if log.isEnabledFor(logging.DEBUG):
            log.debug(
                "click-to-switch: target uuid=%r display=%s id64=%s is Desktop %d; permissions %s",
                target.uuid,
                target.display_uuid,
                target.id64,
                ordinal,
                switching.trust_report(),
            )
        permission = switching.switch_permission(prompt=not self._ax_prompted)
        if permission is not switching.SwitchPermission.GRANTED:
            self._ax_prompted = True
            override_model = switching.has_override_permission_model()
            log.debug(
                "click-to-switch: permission is %s (override model: %s)",
                permission.value,
                override_model,
            )
            if override_model:
                self._disable_click_to_switch(_SWITCH_UNAVAILABLE_REASON)
            else:
                self._disable_click_to_switch(
                    self._accessibility_reason(),
                    settings_url=_SETTINGS_URL_ACCESSIBILITY,
                )
            return
        # Trusted: checkpoint our code identity so a LATER failed check can tell a
        # stale grant (cdhash rotated by an app update — item L) from a missing one.
        self._record_ax_trusted()
        try:
            hotkeys = switching.load_symbolic_hotkeys()
        except switching.HotkeyReadError as exc:
            self._disable_click_to_switch(f"could not read keyboard shortcuts: {exc!s}")
            return
        binding = switching.parse_desktop_binding(hotkeys, ordinal)
        if binding is None:
            self._disable_click_to_switch(
                f"the “Switch to Desktop {ordinal}” shortcut is not enabled — turn it on in "
                "System Settings → Keyboard → Keyboard Shortcuts → Mission Control.",
                settings_url=_SETTINGS_URL_KEYBOARD,
            )
            return
        # Global prerequisites (Accessibility + the Desktop-N shortcut) are satisfied; the
        # LAST gate is per-target. macOS only reliably switches the FOCUSED display's Space,
        # so a chord for a Space on another display is a near-silent no-op (item O, verified
        # dual-display 2026-06-24). Refuse with a visible reason rather than a silent no-op,
        # keeping the feature armed so the same pill works once its
        # display is focused. Checked LAST so a denied-AX / disabled-shortcut blocker
        # surfaces first instead of being masked by the focus notice.
        active_uuid = self._active_display_uuid()
        log.debug(
            "click-to-switch: shortcut key code %d flags 0x%x; active display %s",
            binding.key_code,
            binding.modifier_flags,
            active_uuid,
        )
        if not switching.is_switchable_target(target.display_uuid, active_uuid):
            log.warning(
                "click-to-switch: Space (uuid=%r id64=%s) is on display %s, not the active "
                "display %s; macOS only switches the focused display",
                uuid,
                id64,
                target.display_uuid,
                active_uuid,
            )
            self._flash_switch_notice("Click-to-switch only works on the focused display.")
            return
        # Read-back evidence: the active display's Desktop 1 (home) — the first enumerated
        # Space on that display, where the orphaned bounce lands — and the pre-switch
        # current Space (origin). A bounce is home + evidence (target flashed, or origin !=
        # home); home with neither is a no-op, not an orphan (see classify_switch).
        home_id = next((s.id64 for s in spaces if s.display_uuid == active_uuid), 0)
        origin_id = self._read_current_space_id(active_uuid)
        log.debug(
            "click-to-switch: before posting, current id64=%s, Desktop 1 id64=%s, target id64=%s",
            origin_id,
            home_id,
            target.id64,
        )
        if switching.post_switch(binding):
            log.info(
                "posted “Switch to Desktop %d” for Space (uuid=%r id64=%s)", ordinal, uuid, id64
            )
            self._schedule_switch_verify(active_uuid, target.id64, origin_id, home_id, ordinal)
        else:
            self._disable_click_to_switch(
                "could not post the switch key event (CGEventPost unavailable)."
            )

    @objc.python_method
    def _read_current_space_id(self, display_uuid: str | None) -> int | None:
        """Read the live current Space id64 for ``display_uuid``; None if unreadable.

        Returns None on a failed read AND on id ``0`` — ``CGSManagedDisplayGetCurrentSpace``
        uses ``0`` to mean "this display has no current Space" (a transient during a
        display/fullscreen transition), which the active-Space path rejects the same way.
        Treating it as a real id would let ``classify_switch`` mistake it for a wrong/orphan
        landing.
        """
        from spacelabel.platform import cgs

        if not display_uuid:
            return None
        try:
            sid = cgs.current_space_id(display_uuid)
        except (cgs.CGSUnavailableError, ValueError, TypeError, RuntimeError, objc.error) as exc:
            # objc.error (a PyObjC bridge exception) is NOT a RuntimeError, so it must be
            # named explicitly — else it escapes this best-effort read and turns the caller
            # (a pill click, or a read-back poll) into a silent no-op.
            log.debug("could not read current space id for display %s: %s", display_uuid, exc)
            return None
        return sid or None

    @objc.python_method
    def _schedule_switch_verify(
        self,
        active_uuid: str | None,
        target_id: int,
        origin_id: int | None,
        home_id: int,
        ordinal: int,
    ) -> None:
        """After posting a switch, POLL the current Space and report the settled result.

        macOS refuses to switch to some Spaces — notably ones orphaned onto the built-in
        from a disconnected display: the shortcut flashes the target, then snaps to
        Desktop 1. The orphan bounce is a *sequence* (flash target -> land home), not a
        single value, so we track EVIDENCE — whether the target was ever seen
        (``saw_target``) — and, with the origin, hand the settled state to
        :func:`switching.classify_switch`.

        Success is confirmed as soon as the target is seen HELD (two consecutive reads)
        and the loop then STOPS — so a later user navigation within the window is not
        misattributed to the posted switch. The poll interval is >= the near-instant flash
        precisely so the flash (a single sighting) can't masquerade as a held target. A
        slow switch that only reaches the target on the final poll is still accepted
        (``settled == target``). On confirmation any stale switch-failure banner from an
        earlier click is cleared, since no ambient HUD may replace it.

        A miss is matched to the settled state (freshest of the last two reads, riding out
        one transient CGS ``0``): Desktop 1 with bounce evidence -> the orphan notice; any
        other desktop, or Desktop 1 with no evidence (a no-op) -> a generic "could not
        switch"; both reads unreadable, or an unexpected error -> "could not confirm"
        (never silent — the contract forbids a silent no-op).

        ACCEPTED limits: (a) no finite window distinguishes "on target, staying" from "on
        target, about to bounce" if a flash spans the window's end — pathological, since
        the bounce is near-instant; (b) a click made FROM Desktop 1 whose flash is shorter
        than one poll interval yields no evidence, so its orphan is reported as a generic
        "could not switch". We accept (b) rather than shrink the interval, because a
        shorter interval would let a longer flash forge a "held" target -> a FALSE success,
        which is worse than a generic-instead-of-orphan message.

        A repeating timer on ``NSRunLoopCommonModes`` (like the notification debounce) so a
        menu/modal tracking loop can't postpone it onto a later Space change; the monotonic
        token (bumped by every click in ``_on_pill_clicked``) supersedes an in-flight loop.
        """
        from spacelabel.platform import switching

        if not active_uuid:
            return

        token = self._switch_verify_seq  # bumped in _on_pill_clicked; newer clicks supersede
        polls = 0
        saw_target = False  # was the target ever observed (the flash) — bounce evidence
        prev_obs: int | None = None  # previous poll's raw read (penultimate at the final poll)
        stopped = False  # set before invalidate so a failed invalidate can't relaunch the body

        def _stop(timer: NSTimer, message: str | None = None) -> None:
            # Single exit: mark stopped FIRST (so a bridge error from invalidate() leaves a
            # firing timer harmless — the next tick no-ops), then invalidate and optionally
            # notify, each guarded so neither can escape the callback boundary (#5).
            nonlocal stopped
            stopped = True
            try:
                timer.invalidate()
            except Exception:
                log.exception("failed to invalidate the switch-verify timer")
            if message is not None:
                try:
                    self._flash_switch_notice(message)
                except Exception:
                    log.exception("failed to show the switch-verification failure notice")

        def _poll(timer: NSTimer) -> None:
            nonlocal polls, saw_target, prev_obs
            if stopped:
                return
            try:
                if token != self._switch_verify_seq:
                    _stop(timer)  # a newer click superseded this loop
                    return
                polls += 1
                observed = self._read_current_space_id(active_uuid)  # None if 0 / unreadable
                if observed == target_id:
                    saw_target = True
                log.debug(
                    "switch verify poll %d of %d: current id64=%s, target id64=%s",
                    polls,
                    _SWITCH_VERIFY_MAX_POLLS,
                    observed,
                    target_id,
                )
                # Success confirmed early from a HELD target (two consecutive reads) — then
                # stop, so a later navigation isn't read as this switch's result (#3).
                if observed is not None and observed == target_id and prev_obs == target_id:
                    log.debug("switch verify: Desktop %d held, confirmed", ordinal)
                    _stop(timer)
                    self._clear_switch_failure_notice()
                    return
                if polls < _SWITCH_VERIFY_MAX_POLLS:
                    prev_obs = observed
                    return
                # Settled state = freshest of the last two reads (ride out one transient
                # 0/None); a stale earlier read is NOT reused (#2).
                settled = observed if observed is not None else prev_obs
                if settled is None:
                    log.warning(
                        "could not confirm “Switch to Desktop %d”: current Space unreadable",
                        ordinal,
                    )
                    _stop(timer, _SWITCH_NOTICE_UNVERIFIED)
                    return
                outcome = switching.classify_switch(
                    target_id=target_id,
                    observed_id=settled,
                    home_id=home_id,
                    origin_id=origin_id,
                    saw_target=saw_target,
                )
                log.debug(
                    "switch verify: settled on id64=%s, target seen %s, outcome %s",
                    settled,
                    saw_target,
                    outcome.value,
                )
                if outcome is switching.SwitchOutcome.CONFIRMED:
                    _stop(timer)
                    self._clear_switch_failure_notice()
                    return
                log.warning(
                    "“Switch to Desktop %d” did not land (%s): current id64=%s, target=%s",
                    ordinal,
                    outcome.value,
                    settled,
                    target_id,
                )
                _stop(
                    timer,
                    _SWITCH_NOTICE_ORPHAN
                    if outcome is switching.SwitchOutcome.REVERTED
                    else _SWITCH_NOTICE_FAILED,
                )
            except Exception:
                # Boundary backstop: surface a generic failure (never a silent no-op) and
                # stop — a bridge error (e.g. objc.error) must not leave the switch
                # unverified AND unreported.
                log.exception("unexpected error verifying a posted switch")
                _stop(timer, _SWITCH_NOTICE_UNVERIFIED)

        # Non-scheduled create + add to common modes (NSRunLoopCommonModes already covers
        # the default mode, so one add fires it everywhere the debounce timer does).
        timer = NSTimer.timerWithTimeInterval_repeats_block_(
            _SWITCH_VERIFY_POLL_INTERVAL_S, True, _poll
        )
        NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)

    @objc.python_method
    def _clear_switch_failure_notice(self) -> None:
        """Dismiss a still-visible switch-FAILURE banner (a confirmed switch supersedes it).

        Only dismisses when the HUD is currently showing one of the switch-failure strings
        (:data:`_SWITCH_FAILURE_NOTICES`) — never an unrelated ambient label — so a later
        successful click can't leave a stale "could not switch" up when there is no ambient
        HUD to replace it (HUD mode off, or an unlabelable target).
        """
        if self._hud is not None and self._hud.current_text in _SWITCH_FAILURE_NOTICES:
            self._hud.dismiss()

    @objc.python_method
    def _disable_click_to_switch(self, reason: str, *, settings_url: str | None = None) -> None:
        """Disable pill switching with a visible, logged reason (never silent; 9.5).

        ``settings_url`` (when known) makes the dropdown's attention row open the
        System Settings pane that fixes the blocker on click.
        """
        self._click_to_switch_available = False
        self._click_to_switch_reason = reason
        self._click_to_switch_settings_url = settings_url
        log.warning("click-to-switch disabled: %s", reason)
        if self._menubar is not None:
            # Stop capturing clicks so the menu (Preferences/Quit) is reachable again.
            self._menubar.set_pills_clickable(False)
            self._rebuild_menu_safely()

    @objc.python_method
    def _accessibility_reason(self) -> str:
        """Build the Accessibility 'off' reason, branching STALE-grant vs never-granted.

        A *stale* grant — an enabled entry bound to an OLD ad-hoc cdhash that no longer
        matches this process after an app update — needs REMOVE-and-re-add, not "enable":
        toggling the stale row often re-grants the old cdhash (item L).
        Staleness is inferred from the persisted cdhash / ax-trusted checkpoint (we can't
        read TCC.db — SIP — but we can read our own code identity). The entry name is also
        branched: the signed cask bundle (frozen) lists as “spacelabel”; a dev/uv run
        lists under the Python interpreter.
        """
        from spacelabel.platform import switching

        name = (
            "“spacelabel”"
            if getattr(sys, "frozen", False)
            else "the Python-interpreter entry (a dev/uv install lists it as, "
            "e.g., “python3.x”, not “spacelabel”)"
        )
        state = store.load_agent_state(self._paths)
        stale = switching.is_grant_stale(
            current_cdhash=switching.code_signature_hash(),
            last_cdhash=state.last_cdhash,
            ax_was_trusted=state.ax_was_trusted,
        )
        if stale:
            return (
                f"Accessibility for {name} went stale after an app update (its code "
                "signature changed) — in System Settings → Privacy & Security → "
                "Accessibility REMOVE the existing entry (the “-” button), then "
                "re-enable click-to-switch to re-add and re-grant it."
            )
        return (
            f"Accessibility permission is required — enable {name} in System Settings → "
            "Privacy & Security → Accessibility, then re-enable click-to-switch."
        )

    @objc.python_method
    def _record_ax_trusted(self) -> None:
        """Checkpoint that Accessibility is granted at this process's current cdhash.

        Lets a later failed check distinguish a STALE grant (cdhash changed since we were
        last trusted — an app update, item L) from a never-granted one. Best-effort and
        write-only-on-change: a persist failure is logged, never fatal to the (successful)
        switch this was called from.
        """
        from spacelabel.platform import switching

        desired = store.AgentState(last_cdhash=switching.code_signature_hash(), ax_was_trusted=True)
        try:
            if store.load_agent_state(self._paths) != desired:
                store.save_agent_state(self._paths, desired)
        except store.StoreError as exc:
            log.debug("could not persist Accessibility checkpoint: %s", exc)

    @objc.python_method
    def _rebuild_menu_safely(self) -> None:
        """Rebuild the dropdown from the live Spaces so the disable reason appears."""
        spaces = self._read_spaces(include_unlabelable=True)
        ordinals = labeling.assign_ordinals(spaces)
        self._rebuild_menu(spaces, ordinals)

    @objc.python_method
    def _click_to_switch_warning_item(self, reason: str, settings_url: str | None) -> object:
        """Build the attention 'click-to-switch off' dropdown row.

        ENABLED (so AppKit does NOT gray it out) with a colored ⚠️ emoji, so the reason
        is noticeable rather than the easy-to-miss dim disabled line it was. When a
        Settings deep-link is known the row opens it on click, turning the notice into
        a one-click fix. A plain (non-attributed) title is used deliberately: an enabled
        item already renders the emoji in color and the text at full contrast, and it
        avoids font/attributed-string AppKit calls (e.g. ``NSFont.menuFontOfSize_``) that
        can abort before ``NSApplication`` is fully up -- in unit tests / headless CI,
        and as an early call in general (review P1).
        """
        from AppKit import NSMenuItem

        # The reason already names the System Settings destination; an enabled,
        # colored, highlight-on-hover row signals it is clickable (opens Settings).
        title = f"⚠️ Click-to-switch off — {reason}"
        item = NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(title, "", "")
        if settings_url:
            item.setTarget_(self)
            item.setAction_("openClickToSwitchSettings:")
            item.setRepresentedObject_(settings_url)
        item.setEnabled_(True)  # never gray -- visibility is the whole point
        return item

    @objc.python_method
    def _hud_font_size(self, config: Config, screen: Any) -> int | None:
        """Resolve the HUD banner point size for ``screen``.

        An explicit int ``config.hud.font_size`` overrides; otherwise the auto
        per-display formula sized to the screen's short side. Shared
        by the on-switch HUD and the click-to-switch refusal banner so both honor the
        configured size.

        Returns ``None`` when an auto size is wanted but ``screen`` is ``None`` (no
        active screen and no main screen): ``Hud.show`` treats a ``None`` font as
        "keep current" and a ``None`` screen as "show nothing", so the caller never
        dereferences a missing screen.
        """
        configured = config.hud.font_size
        if isinstance(configured, int):
            return configured
        if screen is None:
            return None
        frame = screen.frame()
        return geometry.hud_font_size((float(frame.size.width), float(frame.size.height)))

    @objc.python_method
    def _update_hud(self, title: str, *, active_space: Space | None = None) -> None:
        """Show the on-switch HUD on the active (switched-to) screen, if enabled.

        Suppressed (Z) when there is no labelable active Space — e.g. when the user
        just entered a fullscreen app, whose Space is filtered out of the enumeration.
        Showing "spacelabel" or "Desktop N" on a fullscreen transition looks stale.
        The existing auto-dismiss timer clears any lingering panel naturally.
        """
        config = self._require_config()
        if not config.modes.get("hud"):
            return
        # Z: no labelable active space (fullscreen / no-UUID default) -> suppress HUD
        if active_space is None or not labeling.is_labelable(active_space):
            return
        if self._hud is None:  # lazily built so a runtime mode-toggle takes effect
            from spacelabel.agent.hud import Hud

            self._hud = Hud()
        # Show on the display the switch landed on, not whatever holds the key window
        # Fall back to mainScreen only if the active screen is unknown.
        active_uuid = self._active_display_uuid()
        screen = None
        if active_uuid is not None:
            screen = self._screens_by_uuid().get(active_uuid)
        if screen is None:
            screen = NSScreen.mainScreen()
        self._hud.show(
            title,
            duration_ms=config.hud.duration_ms,
            screen=screen,
            position=config.hud.position,
            margin=config.hud.margin,
            font_size=self._hud_font_size(config, screen),
        )

    @objc.python_method
    def _flash_switch_notice(self, message: str) -> None:
        """Briefly show ``message`` on the active display (e.g. a cross-display refusal).

        Direct feedback to a user click, so it shows regardless of the ``hud`` mode
        toggle (which only governs the ambient on-switch label) -- this is what keeps a
        refused switch from being a silent no-op. Reuses the HUD
        banner at the configured size; held a touch longer than the default so the
        sentence is readable.
        """
        config = self._require_config()
        if self._hud is None:
            from spacelabel.agent.hud import Hud

            self._hud = Hud()
        active_uuid = self._active_display_uuid()
        screen = self._screens_by_uuid().get(active_uuid) if active_uuid else None
        if screen is None:
            screen = NSScreen.mainScreen()
        self._hud.show(
            message,
            duration_ms=max(config.hud.duration_ms, 1600),
            screen=screen,
            position=config.hud.position,
            margin=config.hud.margin,
            font_size=self._hud_font_size(config, screen),
        )

    @objc.python_method
    def _update_overlays(self, spaces: list[Space], ordinals: dict[int, int]) -> None:
        """Update one overlay panel per display with that display's current label.

        Hides (order_out) the panel for a display when any of these apply:
        - Z: no labelable current Space (fullscreen, tiled, or no-UUID default desktop)
        - P: the display's per-display overlay is toggled off in ``displays.json``
        - Q: ``overlay.hide_on_unlabeled`` is true and the Space has no user label
        """
        config = self._require_config()
        if not config.modes.get("overlay"):
            for panel in self._overlays.values():
                panel.order_out()
            return
        from spacelabel.agent.overlay import Overlay

        overlay_disabled = self._load_display_overlay_disabled()
        screens_by_uuid = self._screens_by_uuid()
        for display, display_spaces in self._group_by_display(spaces):
            current = next((s for s in display_spaces if s.is_current), None)

            # Z: fullscreen/tiled Space (no current in list) or no-UUID unlabelable
            # default desktop → order out this display's overlay and skip it.
            if current is None or not labeling.is_labelable(current):
                if display.uuid in self._overlays:
                    self._overlays[display.uuid].order_out()
                continue

            # P: per-display overlay disabled → order out and skip.
            if display.uuid in overlay_disabled:
                if display.uuid in self._overlays:
                    self._overlays[display.uuid].order_out()
                continue

            # Q: suppress on unlabeled/placeholder if the flag is set. Match
            # title_for's blank-label test (.strip()) so whitespace-only labels
            # are treated as unlabeled (they'd show "Desktop N" anyway).
            # Exception: notes-only entries (Label.text == "" but with notes)
            # still carry user content and must show the
            # overlay — they're an unlabeled task list, not an empty Space.
            if config.overlay.hide_on_unlabeled:
                label = self._labels.get(current.uuid)
                has_real_label = label is not None and bool(label.text.strip())
                has_notes = label is not None and bool(label.notes)
                if not has_real_label and not has_notes:
                    if display.uuid in self._overlays:
                        self._overlays[display.uuid].order_out()
                    continue

            ordinal = ordinals.get(id(current), 0)
            text = labeling.title_for(
                current, self._labels, ordinal, max_length=config.menubar.max_length
            )
            # Per-Space notes ride on the label entry, keyed by the Space UUID
            # show them under the title unless overlay.show_notes
            # is off. An unlabeled Space with notes shows "Desktop N" as the title.
            label = self._labels.get(current.uuid)
            notes = label.notes if (label is not None and config.overlay.show_notes) else []
            font = geometry.overlay_font_size(display.size_pt, config.overlay.font_size)
            note_font = geometry.overlay_note_font_size(font, config.overlay.note_font_size)
            overlay: Overlay | None = self._overlays.get(display.uuid)
            if overlay is None:
                overlay = Overlay(font_size=font, bold=config.overlay.bold)
                self._overlays[display.uuid] = overlay
            else:
                # Re-apply font on a live config reload (no-op when unchanged).
                overlay.set_font(font, config.overlay.bold)
            screen = screens_by_uuid.get(display.uuid) or NSScreen.mainScreen()
            overlay.reposition(screen, config.overlay.corner, config.overlay.margin)
            overlay.set_content(text, notes, note_font_size=note_font)

    # -- menu actions -----------------------------------------------------------

    def openPreferences_(self, _sender: object) -> None:  # noqa: N802
        """Open (building on first use) the preferences window."""
        from spacelabel.agent.prefs import PreferencesWindow

        if self._prefs is None:
            self._prefs = PreferencesWindow(self._config_path)
        self._prefs.show()

    def openClickToSwitchSettings_(self, sender: object) -> None:  # noqa: N802
        """Open the System Settings pane that fixes the click-to-switch blocker (9.5)."""
        url = sender.representedObject()
        if not url:
            return
        from AppKit import NSWorkspace
        from Foundation import NSURL

        ns_url = NSURL.URLWithString_(str(url))
        if ns_url is None:
            log.warning("could not build Settings URL from %r", url)
            return
        if not NSWorkspace.sharedWorkspace().openURL_(ns_url):
            log.warning("could not open Settings URL %s", url)

    def quit_(self, _sender: object) -> None:
        """Stop observers and terminate the application (stays stopped, 6.4)."""
        if self._observer is not None:
            self._observer.stop()
        if self._reload_timer is not None:
            self._reload_timer.invalidate()
        NSApplication.sharedApplication().terminate_(None)

    def applicationWillTerminate_(self, _notification: object) -> None:  # noqa: N802
        """Log a CLEAN shutdown (INFO; visible only at log_level=INFO).

        Fires on an orderly ``NSApplication`` termination only: the menu **Quit**
        (``quit_`` -> ``terminate_``) and the Homebrew cask's ``quit:`` Apple event on
        upgrade/uninstall. It deliberately does NOT fire on a ``SIGTERM`` (the cask's
        ``signal:`` force-stop fallback has no handler), ``SIGKILL``, or the
        ``os._exit(1)`` startup-crash fast-fail. That asymmetry is the diagnostic value:
        an "agent starting" line in ``agent.log`` with no preceding "agent stopping"
        means the previous instance was killed or crashed (e.g. a launchd ``KeepAlive``
        relaunch), not cleanly quit. No SIGTERM handler is added on purpose — it would
        break the deliberate ``KeepAlive`` crash-relaunch contract (see the cask).
        """
        log.info("agent stopping: pid=%d (clean termination)", os.getpid())

    def renameCurrent_(self, _sender: object) -> None:  # noqa: N802
        """Rename the active Space (prompt prefilled with its current label)."""
        uuid = self._read_active_space_uuid()
        if not uuid:
            log.warning("cannot rename: no active Space resolved")
            return
        self._rename_space(uuid)

    def renameSpace_(self, sender: object) -> None:  # noqa: N802
        """Rename the Space whose UUID is the clicked menu item's represented object."""
        uuid = sender.representedObject()
        if not uuid:
            return
        self._rename_space(str(uuid))

    def toggleMode_(self, sender: object) -> None:  # noqa: N802
        """Toggle a display mode from the dropdown, persist it, and refresh live."""
        mode_name = sender.representedObject()
        if not mode_name:
            return
        config = self._require_config()
        new_value = not config.modes.get(str(mode_name), False)
        try:
            store.set_config_value(self._paths, f"modes.{mode_name}", str(new_value))
        except (OSError, store.StoreError) as exc:
            log.error("could not toggle mode %s: %s", mode_name, exc)
            return
        self._config = self._load_config()
        self._config_mtime = _mtime(self._paths.config_file)
        self._refresh()

    def toggleClickToSwitch_(self, _sender: object) -> None:  # noqa: N802
        """Toggle click-to-switch from the dropdown, persist it, and refresh live (item J)."""
        config = self._require_config()
        new_value = not config.menubar.click_to_switch
        try:
            store.set_config_value(self._paths, "menubar.click_to_switch", str(new_value))
        except (OSError, store.StoreError) as exc:
            log.error("could not toggle click-to-switch: %s", exc)
            return
        self._config = self._load_config()
        self._config_mtime = _mtime(self._paths.config_file)
        self._refresh()
        # Sync an open Prefs window so its checkbox reflects the new state immediately
        # (refresh() only updates the Spaces tree, not the settings strip; item J P3).
        if self._prefs is not None:
            self._prefs.sync_cts_state()

    @objc.python_method
    def _rename_space(self, uuid: str) -> None:
        """Prompt for a label and commit it (empty clears), then refresh."""
        existing = self._labels.get(uuid)
        prefill = existing.text if existing is not None else ""
        text = self._prompt_label(prefill)
        if text is None:  # cancelled
            return
        try:
            if text:
                store.set_label(self._paths, uuid, text)
            else:
                store.clear_label(self._paths, uuid)
        except (OSError, store.StoreError) as exc:
            log.error("could not save label for %s: %s", uuid, exc)
            return
        self._labels = self._load_labels()
        self._labels_mtime = _mtime(self._paths.labels_file)
        self._refresh()

    @objc.python_method
    def _prompt_label(self, prefill: str) -> str | None:
        """Show a modal text prompt; return the entered text, or None if cancelled."""
        from AppKit import NSAlert, NSMakeRect, NSTextField

        alert = NSAlert.alloc().init()
        alert.setMessageText_("Rename Space")
        alert.setInformativeText_("Enter a label for this Space (leave empty to clear).")
        alert.addButtonWithTitle_("Save")
        alert.addButtonWithTitle_("Cancel")
        field = NSTextField.alloc().initWithFrame_(NSMakeRect(0.0, 0.0, 240.0, 24.0))
        field.setStringValue_(prefill)
        alert.setAccessoryView_(field)
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        # NSAlertFirstButtonReturn (Save) == 1000.
        if int(alert.runModal()) == 1000:
            return str(field.stringValue()).strip()
        return None

    # -- reads (recover on failure; never crash the agent) ----------------------

    @objc.python_method
    def _read_spaces(self, *, include_unlabelable: bool = False) -> list[Space]:
        """Read Spaces via CGS, falling back to the plist, then empty.

        ``include_unlabelable`` surfaces Spaces with no assigned UUID so the menu /
        overlays show every display (the second-display case).
        """
        spaces, _from_cgs = self._read_spaces_with_source(include_unlabelable=include_unlabelable)
        return spaces

    @objc.python_method
    def _read_spaces_with_source(
        self, *, include_unlabelable: bool = False
    ) -> tuple[list[Space], bool]:
        """Read Spaces; return ``(spaces, from_cgs)``.

        ``from_cgs`` is True only when the live CGS read succeeded; False means the
        stale spaces-plist fallback (or empty). Callers that record a live-topology
        baseline use it to avoid seeding from the plist's intentionally-stale
        ordering/current-Space data (which would spuriously diff vs the next CGS poll).
        """
        from spacelabel.platform import cgs, spaces_plist

        try:
            return cgs.enumerate_spaces(include_unlabelable=include_unlabelable), True
        except cgs.CGSUnavailableError as exc:
            # Only the expected CGS-symbol absence falls back. An ImportError here is a
            # real import regression (the agent is macOS-only with PyObjC as a hard dep),
            # so let it propagate -> CRITICAL via _refresh's guard / startup fail-fast,
            # rather than silently switching to the stale plist (codex P2).
            log.warning("CGS unavailable; falling back to plist: %s", exc)
        try:
            # Forward include_unlabelable so the fallback counts each display's default
            # Space too -- otherwise "Desktop N" reverts to the old off-by-one on the
            # recovery path this consistency fix is meant to hold (item V).
            return spaces_plist.read_spaces(include_unlabelable=include_unlabelable), False
        except (OSError, ValueError) as exc:
            log.warning("plist fallback failed: %s", exc)
            return [], False

    @objc.python_method
    def _live_topology_signature(self) -> tuple[tuple[str, str, int], ...] | None:
        """Live CGS topology signature for the poll, or ``None`` if unreadable.

        Live CGS **only** (no plist fallback): a reorder is invisible in the stale
        spaces plist (cfprefsd flushes it on create/delete only — DECISIONS 3.4), so
        the plist can't drive this. A failed read returns ``None`` so the poll skips
        the tick rather than mistaking a transient CGS hiccup for a topology change
        (which would spuriously refresh). Logged at DEBUG only — not per-second WARNs.
        """
        try:
            from spacelabel.platform import cgs

            spaces = cgs.enumerate_spaces(include_unlabelable=True)
        except CGSUnavailableError as exc:  # module-level name (not the in-try import)
            # Expected degradation (CGS symbols unavailable): quiet.
            log.debug("topology poll: CGS unavailable: %s", exc)
            return None
        except Exception:
            # Anything else must NOT escape this NSTimer callback — including an
            # ImportError from the cgs import line above, or a real bug in the
            # CGS/display stack (the agent is macOS-only with PyObjC as a hard dep, so
            # these are regressions, not expected absences). Surface ONCE at WARNING:
            # reorder detection lives only here, so a silently-disabled feature must be
            # diagnosable, not a DEBUG black hole (codex P2/P3). Re-armed on recovery.
            if not self._topology_read_warned:
                self._topology_read_warned = True
                log.warning(
                    "topology poll: unexpected read error; reorder detection degraded",
                    exc_info=True,
                )
            return None
        self._topology_read_warned = False  # recovered -> re-arm the one-shot warning
        return _topology_signature(spaces)

    @objc.python_method
    def _read_active_space_uuid(self) -> str | None:
        """Read the active display's current Space UUID; None on any failure."""
        from spacelabel.platform import cgs

        try:
            return cgs.read_active_space_uuid()
        except cgs.CGSUnavailableError as exc:
            log.warning("could not read active space uuid: %s", exc)
            return None

    @objc.python_method
    def _active_display_uuid(self) -> str | None:
        """Return the active display UUID (best-effort), else None."""
        from spacelabel.platform import cgs

        try:
            return str(cgs.active_display_uuid())
        except cgs.CGSUnavailableError as exc:
            log.debug("active display uuid unavailable: %s", exc)
            return None

    @objc.python_method
    def _load_config(self) -> Config:
        """Load config, recovering with defaults on any store error."""
        try:
            return store.load_config(self._paths)
        except (OSError, store.StoreError) as exc:
            from spacelabel.model import Config as ConfigModel

            log.warning("config load failed; using defaults: %s", exc)
            return ConfigModel()

    @objc.python_method
    def _load_labels(self) -> dict[str, Label]:
        """Load labels, recovering with an empty mapping on any store error."""
        try:
            return store.load_labels(self._paths)
        except (OSError, store.StoreError) as exc:
            log.warning("labels load failed; using empty store: %s", exc)
            return {}

    @objc.python_method
    def _load_display_labels(self) -> dict[str, str]:
        """Load custom display names, recovering with an empty mapping on error."""
        try:
            return store.load_display_labels(self._paths)
        except (OSError, store.StoreError) as exc:
            log.warning("display-labels load failed; using none: %s", exc)
            return {}

    @objc.python_method
    def _load_display_overlay_disabled(self) -> set[str]:
        """Load per-display overlay-disabled UUIDs (P); empty set = all enabled."""
        try:
            return store.load_display_overlay_disabled(self._paths)
        except (OSError, store.StoreError) as exc:
            log.warning("display overlay-disabled load failed; assuming all enabled: %s", exc)
            return set()

    # -- small helpers ----------------------------------------------------------

    @objc.python_method
    def _require_config(self) -> Config:
        """Return the loaded config, loading defaults if not yet present."""
        if self._config is None:
            self._config = self._load_config()
        return self._config

    @objc.python_method
    def _find_active_space(self, spaces: list[Space]) -> Space | None:
        """Resolve the active display's current Space within ``spaces`` (incl. its default).

        ``spaces`` (a full ``include_unlabelable`` enumeration) already marks each
        display's current Space ``is_current``, so the focused display's current Space --
        labelable OR its **default** unlabelable Space (``uuid=""``) -- is the
        ``is_current`` Space on the active display. Matching it here lets the default
        desktop title as "Desktop N" instead of falling back to another display's current
        Space or the generic app name (item AA).

        When the active display is **known** but has no current Space in ``spaces`` (its
        current Space is a fullscreen/tiled one, filtered out), return ``None`` -> a
        neutral title, never another display's Space (item Z's neutral case). Only when
        the active display itself can't be resolved do we fall back to the first current
        Space (best-effort, the prior behavior).
        """
        active_display = self._active_display_uuid()
        if active_display:
            return next(
                (s for s in spaces if s.display_uuid == active_display and s.is_current), None
            )
        return self._find_space(spaces, None)

    @objc.python_method
    def _find_space(self, spaces: list[Space], uuid: str | None) -> Space | None:
        """Return the Space matching ``uuid`` (or the current one), else None."""
        if uuid is not None:
            for space in spaces:
                if space.uuid == uuid:
                    return space
        return next((s for s in spaces if s.is_current), None)

    @objc.python_method
    def _group_by_display(self, spaces: list[Space]) -> list[tuple[Display, list[Space]]]:
        """Group Spaces under their display in topology order (best-effort)."""
        from spacelabel.platform import displays

        try:
            topology = displays.discover_topology()
        except (RuntimeError, OSError) as exc:
            log.debug("topology discovery failed: %s", exc)
            topology = []
        by_uuid: dict[str, list[Space]] = {}
        for space in spaces:
            by_uuid.setdefault(space.display_uuid, []).append(space)
        groups: list[tuple[Display, list[Space]]] = []
        seen: set[str] = set()
        for display in topology:
            seen.add(display.uuid)
            groups.append((display, by_uuid.get(display.uuid, [])))
        for display_uuid, group in by_uuid.items():
            if display_uuid not in seen:
                groups.append((_synthetic_display(display_uuid), group))
        return groups

    @objc.python_method
    def _screens_by_uuid(self) -> dict[str, object]:
        """Map display UUID -> NSScreen for overlay placement (best-effort)."""
        from spacelabel.platform import displays

        result: dict[str, object] = {}
        for screen in NSScreen.screens():
            description = screen.deviceDescription()
            number = description.get("NSScreenNumber")
            if number is None:
                continue
            uuid = displays.display_uuid(int(number))
            if uuid is not None:
                result[str(uuid)] = screen
        return result


def _synthetic_display(display_uuid: str) -> Display:
    """Build a minimal :class:`~spacelabel.model.Display` for an unmapped UUID."""
    from spacelabel.model import Display as DisplayModel

    return DisplayModel(uuid=display_uuid, cg_display_id=0)


def _mtime(path: Path) -> float:
    """Return ``path``'s mtime, or 0.0 if it does not exist yet."""
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _color_swatch(hex_color: str | None) -> object | None:
    """Return a small rounded NSImage filled with ``#rrggbb``, or None if unset/bad.

    Used as a menu-item image so a label's color tag is visible in the dropdown
    (the color also tints the buttons-row pills).
    """
    if not hex_color:
        return None
    text = hex_color.lstrip("#")
    if len(text) != 6:
        return None
    try:
        red, green, blue = (int(text[i : i + 2], 16) / 255.0 for i in (0, 2, 4))
    except ValueError:
        return None
    from AppKit import NSBezierPath, NSColor, NSImage, NSMakeRect, NSMakeSize

    image = NSImage.alloc().initWithSize_(NSMakeSize(12.0, 12.0))
    image.lockFocus()
    NSColor.colorWithCalibratedRed_green_blue_alpha_(red, green, blue, 1.0).setFill()
    NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(
        NSMakeRect(1.0, 1.0, 10.0, 10.0), 2.0, 2.0
    ).fill()
    image.unlockFocus()
    return image
