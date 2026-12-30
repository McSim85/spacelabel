"""Synthetic Space switching via the "Switch to Desktop N" Mission Control shortcut.

Space *switching* is the one operation behind the SIP/Dock wall: there is no public
or SIP-free private API that sets the active Space. The only supported path is the
user-enabled per-desktop "Switch to Desktop
N" Mission Control keyboard shortcut, synthesized with ``CGEventPost`` once the
user grants Accessibility.

We do **not** assume the chord is Ctrl+N: we read the *actual* binding (virtual key
code + modifier flags) from ``com.apple.symbolichotkeys`` and post exactly that,
and we refuse -- with a specific, logged reason -- when the shortcut is
absent/disabled or Accessibility is denied (never a silent no-op).

Even a correctly-posted chord is not guaranteed to switch: macOS itself refuses to
make certain Spaces current -- notably ones **orphaned onto another display** after a
monitor is disconnected (they still show in Mission Control, but the genuine shortcut,
even pressed by hand, flashes the target and bounces back to Desktop 1). We cannot
force those. Instead the agent reads the live current Space back after posting
(:func:`classify_switch`) and surfaces a truthful "couldn't switch" notice rather than
a false-success HUD; reconnecting the display (or reordering in Mission Control)
restores them.

Empirically grounded on the reference machine (macOS 26.5.1, build 25F80):
symbolic-hotkey id ``118`` is "Switch to Desktop 1" with the default-but-disabled
binding ``[asciiChar=65535, keyCode=18 (kVK_ANSI_1), modifiers=0x40000 (Control)]``
(i.e. Ctrl+1); ids ``119``/``120`` are Desktop 2/3, so ``id == 117 + ordinal``. The
symbolic-hotkey modifier bits equal the ``kCGEventFlagMask*`` bits (Control ==
0x40000 == ``kCGEventFlagMaskControl``), so they pass straight to ``CGEventSetFlags``.

The pure helpers (:func:`symbolic_hotkey_id`, :func:`parse_desktop_binding`) take
plain data and are unit-tested without a WindowServer; the PyObjC/Quartz calls are
feature-detected and bound lazily, exactly like the CGS and ColorSync read paths.
"""

from __future__ import annotations

import enum
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

__all__ = [
    "HotkeyReadError",
    "KeyBinding",
    "SwitchOutcome",
    "accessibility_trusted",
    "classify_switch",
    "code_signature_hash",
    "is_grant_stale",
    "is_switchable_target",
    "load_symbolic_hotkeys",
    "parse_desktop_binding",
    "post_switch",
    "symbolic_hotkey_id",
    "trust_report",
]

log = logging.getLogger(__name__)


class HotkeyReadError(Exception):
    """Raised when the ``AppleSymbolicHotKeys`` preference cannot be read (system/bridge failure).

    Distinct from "no shortcuts configured" (which returns ``{}``) so callers can
    surface an accurate error message instead of a misleading "shortcut not enabled" hint.
    """


#: Symbolic-hotkey id of "Switch to Desktop 1"; "Switch to Desktop N" == base + N-1.
#: Verified live on macOS 26.5.1 (ids 118/119/120 == Desktop 1/2/3). Phase-6 must
#: confirm the contiguity holds past Desktop 3 (ids 121+ are absent until the user
#: enables the shortcuts, at which point macOS materializes the entries).
_DESKTOP_HOTKEY_BASE_ID = 118

#: ``com.apple.symbolichotkeys`` stores modifier flags as ``kCGEventFlagMask*`` bit
#: values (verified: Control == 0x40000 == ``kCGEventFlagMaskControl``), so they are
#: passed verbatim to ``CGEventSetFlags``. All bits are preserved to honor non-standard
#: chords a user may configure.

#: ``parameters`` layout in a symbolic-hotkey ``value`` dict: the synthetic event is
#: posted by key code, so ``asciiChar`` (index 0) is ignored.
_PARAM_KEY_CODE = 1
_PARAM_MODIFIERS = 2

#: CoreFoundation key for the Accessibility "prompt the user" option -- the literal
#: value of ``kAXTrustedCheckOptionPrompt`` (the constant symbol is not exported to
#: PyObjC on Tahoe, so the string is used directly).
_AX_PROMPT_OPTION = "AXTrustedCheckOptionPrompt"
_AX_TARGET_OPTION_SYMBOL = "kAXTrustedCheckOptionTargetBundleIdentifier"
_AX_ALL_APPLICATIONS_SYMBOL = "kAXTrustedCheckTargetAllApplications"

#: ``com.apple.symbolichotkeys`` preference domain + the top-level key.
_SYMBOLIC_HOTKEYS_DOMAIN = "com.apple.symbolichotkeys"
_SYMBOLIC_HOTKEYS_KEY = "AppleSymbolicHotKeys"

#: HIServices holds the AX trust functions. On Tahoe the ApplicationServices/
#: HIServices bundle has no on-disk Mach-O and will not load by identifier, but
#: ``objc.loadBundle`` by the framework PATH resolves both functions (verified live).
_HISERVICES_PATHS = (
    "/System/Library/Frameworks/ApplicationServices.framework/Frameworks/HIServices.framework",
    "/System/Library/Frameworks/ApplicationServices.framework",
)

#: Memoized AX function map + a "tried to load" flag (cache a miss too, so a host
#: lacking the symbol is not probed on every click).
_AX_FUNCS: dict[str, Any] = {}
_AX_LOADED = False


@dataclass(frozen=True, slots=True)
class KeyBinding:
    """A keyboard chord: a virtual key code plus CGEvent modifier flags."""

    key_code: int
    modifier_flags: int


def symbolic_hotkey_id(ordinal: int) -> int:
    """Return the ``com.apple.symbolichotkeys`` id for "Switch to Desktop ``ordinal``".

    ``ordinal`` is the 1-based "Desktop N" number (Desktop 1 -> id 118). See the
    module docstring for the empirical grounding and the Phase-6 caveat past
    Desktop 3.
    """
    return _DESKTOP_HOTKEY_BASE_ID + ordinal - 1


def parse_desktop_binding(hotkeys: Mapping[str, object], ordinal: int) -> KeyBinding | None:
    """Resolve the *enabled* "Switch to Desktop ``ordinal``" chord, or ``None``.

    ``hotkeys`` is the ``AppleSymbolicHotKeys`` mapping (string id -> entry, as
    returned by :func:`load_symbolic_hotkeys`). A :class:`KeyBinding` is returned
    only when the entry exists AND is ``enabled`` AND carries a parseable
    ``value.parameters`` ``[asciiChar, keyCode, modifierFlags]`` array; otherwise
    ``None`` (the shortcut is unset/disabled, so the caller disables the action with
    a visible reason rather than silently no-op). The ``asciiChar`` element is
    ignored -- the synthetic event is posted by key code.

    Pure (no I/O / no PyObjC): the prime unit-test target.
    """
    if ordinal < 1:
        return None
    entry = hotkeys.get(str(symbolic_hotkey_id(ordinal)))
    if not isinstance(entry, Mapping):
        return None
    if not entry.get("enabled"):
        return None
    value = entry.get("value")
    if not isinstance(value, Mapping):
        return None
    params = value.get("parameters")
    if (
        not isinstance(params, Sequence)
        or isinstance(params, (str, bytes))
        or len(params) <= _PARAM_MODIFIERS
    ):
        log.warning("Switch to Desktop %d has no usable parameters: %r", ordinal, params)
        return None
    try:
        key_code = int(params[_PARAM_KEY_CODE])
        modifier_flags = int(params[_PARAM_MODIFIERS])
    except (TypeError, ValueError) as exc:
        log.warning("malformed parameters for Switch to Desktop %d: %s", ordinal, exc)
        return None
    return KeyBinding(key_code=key_code, modifier_flags=modifier_flags)


def is_switchable_target(target_display_uuid: str, active_display_uuid: str | None) -> bool:
    """Return whether a Space on ``target_display_uuid`` can be reliably switched to now.

    macOS's "Switch to Desktop N" shortcut only reliably switches a Space on the
    **focused (active menu-bar) display**: the chord for a Space on another display is
    a near-silent no-op (verified on a dual-display rig, 2026-06-24 -- the global
    Desktop-N numbering matched our enumeration, but cross-display chords did not
    land). So click-to-switch is offered only when the target Space is on the active
    display; otherwise the caller refuses with a visible reason rather than a silent
    no-op.

    Switchable iff the active display is **known** AND the target is on it. If the
    active display can't be resolved we refuse -- never silently post a possibly
    cross-display chord. In practice the active display almost always resolves
    (``CGSCopyActiveMenuBarDisplayIdentifier`` with an ``NSScreen.mainScreen``
    fallback), so a single-display setup is unaffected; an unresolved active display
    is a degraded, transient state where refusing (per-click, with a visible notice)
    is the conservative, correct choice.

    Pure (no I/O / no PyObjC): takes the two display-UUID strings already resolved by
    the read path, so it stays decoupled from the Space model and is unit-testable.
    """
    return bool(active_display_uuid) and target_display_uuid == active_display_uuid


def load_symbolic_hotkeys() -> dict[str, object]:
    """Read the live ``AppleSymbolicHotKeys`` map via CFPreferences (string id -> entry).

    Reads through ``cfprefsd`` (CFPreferences) so a just-changed System Settings
    binding is seen without the stale-file lag the on-disk plist suffers (the same
    "prefer the live source" ethos for the spaces plist).
    Returns an empty dict when the domain/key is absent or not a mapping (logged) --
    no shortcuts are configured. Raises :exc:`HotkeyReadError` on genuine system
    failures (Foundation unavailable, bridge error) so callers can surface an accurate
    error message rather than a misleading "shortcut not enabled" hint.
    """
    try:
        from Foundation import CFPreferencesCopyAppValue
    except ImportError as exc:
        raise HotkeyReadError(f"CFPreferences unavailable: {exc}") from exc
    try:
        raw = CFPreferencesCopyAppValue(_SYMBOLIC_HOTKEYS_KEY, _SYMBOLIC_HOTKEYS_DOMAIN)
    except Exception as exc:
        raise HotkeyReadError(f"CFPreferences read failed: {exc}") from exc
    if raw is None:
        log.info("no %s set; no Switch-to-Desktop shortcuts configured", _SYMBOLIC_HOTKEYS_KEY)
        return {}
    if not isinstance(raw, Mapping):
        log.warning("%s is not a mapping (%s)", _SYMBOLIC_HOTKEYS_KEY, type(raw).__name__)
        return {}
    # Dict keys are the numeric ids as strings; normalize so the pure parser can
    # look them up by ``str(id)`` regardless of the bridged key type.
    return {str(key): value for key, value in raw.items()}


def accessibility_trusted(*, prompt: bool = False) -> bool:
    """Return whether this process is trusted for Accessibility (``AXIsProcessTrusted``).

    With ``prompt=True`` uses ``AXIsProcessTrustedWithOptions`` so macOS shows the
    one-time "grant Accessibility" dialog and registers the agent in the list; with
    ``prompt=False`` it is a silent check. The AX functions live in HIServices (not
    wrapped by PyObjC on Tahoe), so they are bound via ``objc.loadBundle`` by path --
    the same feature-detected loader pattern as the CGS / ColorSync reads. Returns
    ``False`` (logged) if the symbol cannot be bound.
    """
    funcs = _load_ax_functions()
    if prompt:
        with_options = funcs.get("AXIsProcessTrustedWithOptions")
        if with_options is not None:
            return bool(with_options({_AX_PROMPT_OPTION: True}))
        log.debug("AXIsProcessTrustedWithOptions unavailable; falling back to silent check")
    is_trusted = funcs.get("AXIsProcessTrusted")
    if is_trusted is None:
        log.warning("AXIsProcessTrusted unavailable; cannot confirm Accessibility permission")
        return False
    return bool(is_trusted())


class SwitchPermission(enum.Enum):
    """What macOS lets this process do toward posting the "Switch to Desktop N" shortcut.

    ``GRANTED`` -- it may post key events that the system acts on. ``APPS_ONLY`` -- it
    holds a per-app grant: its key events reach the chosen apps as typing and never
    trigger a system shortcut. ``MISSING`` -- it may post nothing.
    """

    GRANTED = "granted"
    APPS_ONLY = "apps_only"
    MISSING = "missing"


def has_override_permission_model() -> bool:
    """Return whether macOS scopes synthetic input per target app (feature-detected)."""
    return _AX_TARGET_OPTION_SYMBOL in _load_ax_functions()


def switch_permission(*, prompt: bool = False) -> SwitchPermission:
    """Classify this process's permission to post the switch shortcut.

    ``prompt=True`` shows the Accessibility prompt where macOS grants synthetic input as
    one Accessibility permission. Where it scopes the grant per target app, the check is
    silent and nothing is requested.
    """
    if not has_override_permission_model():
        if accessibility_trusted(prompt=prompt):
            return SwitchPermission.GRANTED
        return SwitchPermission.MISSING
    if _post_event_access():
        return SwitchPermission.GRANTED
    if accessibility_trusted():
        return SwitchPermission.APPS_ONLY
    return SwitchPermission.MISSING


def _post_event_access() -> bool:
    try:
        import Quartz

        check = Quartz.CGPreflightPostEventAccess
    except (ImportError, AttributeError) as exc:
        log.warning("CoreGraphics post-event access check unavailable: %s", exc)
        return False
    return bool(check())


def trust_report() -> dict[str, bool | None]:
    """Return every silent permission check this process can make (``None``: unavailable)."""
    report: dict[str, bool | None] = {
        "accessibility": None,
        "accessibility_all_applications": None,
        "post_events": None,
    }
    funcs = _load_ax_functions()
    is_trusted = funcs.get("AXIsProcessTrusted")
    if is_trusted is not None:
        report["accessibility"] = bool(is_trusted())
    with_options = funcs.get("AXIsProcessTrustedWithOptions")
    target_option = funcs.get(_AX_TARGET_OPTION_SYMBOL)
    all_applications = funcs.get(_AX_ALL_APPLICATIONS_SYMBOL)
    if with_options is not None and target_option is not None and all_applications is not None:
        report["accessibility_all_applications"] = bool(
            with_options({target_option: all_applications})
        )
    try:
        import Quartz

        report["post_events"] = bool(Quartz.CGPreflightPostEventAccess())
    except (ImportError, AttributeError) as exc:
        log.debug("CGPreflightPostEventAccess unavailable: %s", exc)
    return report


def post_switch(binding: KeyBinding) -> bool:
    """Post the synthetic key-down/up pair for ``binding`` via ``CGEventPost``.

    Returns ``True`` once the events are posted. This is best-effort: a posted event
    may still be dropped (e.g. Accessibility revoked between the check and the post),
    which is acceptable for an opt-in, documented feature --
    the caller has already verified the prerequisites. Posting requires Accessibility.
    Feature-detected: returns ``False`` (logged) if the Quartz CGEvent symbols are
    unavailable. Posted at the HID tap so the WindowServer's hotkey dispatch (which
    owns the Mission Control shortcut) sees it as genuine input.
    """
    try:
        import Quartz
    except ImportError as exc:
        log.warning("Quartz unavailable; cannot post switch event: %s", exc)
        return False
    try:
        key_down = Quartz.CGEventCreateKeyboardEvent(None, binding.key_code, True)
        key_up = Quartz.CGEventCreateKeyboardEvent(None, binding.key_code, False)
        if key_down is None or key_up is None:
            log.warning("CGEventCreateKeyboardEvent returned nil for key code %d", binding.key_code)
            return False
        Quartz.CGEventSetFlags(key_down, binding.modifier_flags)
        Quartz.CGEventSetFlags(key_up, binding.modifier_flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, key_down)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, key_up)
    except Exception as exc:
        log.warning("failed to post switch key event: %s", exc)
        return False
    log.debug("posted key code %d with flags 0x%x", binding.key_code, binding.modifier_flags)
    return True


class SwitchOutcome(enum.Enum):
    """A posted "Switch to Desktop N" outcome, mapped from the settled state + evidence.

    ``CONFIRMED`` -- the active Space is the target. ``REVERTED`` -- an orphaned-desktop
    **bounce**: it landed on the active display's Desktop 1 *and* the read-back has
    evidence a bounce occurred (the target was seen flashing, or the click started on a
    different Space). ``WRONG_DESKTOP`` -- any other miss, INCLUDING a no-effect no-op
    that merely left us on Desktop 1 without ever reaching the target (a dropped event, a
    revoked grant) -- NOT an orphan. Only ``REVERTED`` warrants the "reconnect the
    display" wording; ``WRONG_DESKTOP`` gets generic failure wording.
    """

    CONFIRMED = "confirmed"
    REVERTED = "reverted"
    WRONG_DESKTOP = "wrong_desktop"


def classify_switch(
    *,
    target_id: int,
    observed_id: int,
    home_id: int,
    origin_id: int | None,
    saw_target: bool,
) -> SwitchOutcome:
    """Map a settled current-Space id + read-back evidence to a switch outcome.

    PURE (a unit-test target). The orphaned-desktop bounce is a *sequence* -- flash the
    target, then snap to the active display's Desktop 1 (``home_id``) -- not a single
    value, so a settled ``observed_id == home_id`` alone cannot tell a real bounce from a
    no-effect no-op that simply left us on Desktop 1. We therefore require **evidence**:
    ``saw_target`` (the target was observed at least once during polling -- the flash) OR
    ``origin_id != home_id`` (the click started on another Space, so ending on Desktop 1
    is itself unexpected). This is what reconciles "key the bounce on home, not origin"
    with "a home no-op is not an orphan": home + evidence -> orphan; home + no evidence ->
    generic.

    ``origin_id`` may be ``None`` (the pre-switch read failed); then only ``saw_target``
    counts. Returns ``CONFIRMED`` iff ``observed_id == target_id`` (the caller decides
    *which* read is the settled one); else ``REVERTED`` for an evidenced Desktop 1 bounce;
    else ``WRONG_DESKTOP``.
    """
    if observed_id == target_id:
        return SwitchOutcome.CONFIRMED
    started_elsewhere = origin_id is not None and origin_id != home_id
    if observed_id == home_id and (saw_target or started_elsewhere):
        return SwitchOutcome.REVERTED
    return SwitchOutcome.WRONG_DESKTOP


def _load_ax_functions() -> dict[str, Any]:
    """Bind ``AXIsProcessTrusted[WithOptions]`` from HIServices once (feature-detected).

    On Tahoe the ApplicationServices/HIServices bundle is not loadable by identifier
    (no on-disk Mach-O), but ``objc.loadBundle`` by the HIServices framework PATH
    resolves both AX functions (verified live). Cached either way, including a miss.
    """
    global _AX_LOADED
    if _AX_LOADED:
        return _AX_FUNCS
    _AX_LOADED = True
    try:
        import objc
    except ImportError as exc:
        log.warning("objc unavailable; cannot bind Accessibility functions: %s", exc)
        return _AX_FUNCS
    # Boolean (b"Z") return; AXIsProcessTrustedWithOptions takes a CFDictionaryRef
    # (auto-bridged from a Python dict).
    specs = [("AXIsProcessTrusted", b"Z"), ("AXIsProcessTrustedWithOptions", b"Z@")]
    for path in _HISERVICES_PATHS:
        try:
            bundle = objc.loadBundle("HIServices", {}, bundle_path=path)
            objc.loadBundleFunctions(bundle, _AX_FUNCS, specs)
            objc.loadBundleVariables(
                bundle,
                _AX_FUNCS,
                [(_AX_TARGET_OPTION_SYMBOL, b"@"), (_AX_ALL_APPLICATIONS_SYMBOL, b"@")],
            )
        except Exception as exc:
            log.debug("could not load HIServices bundle at %s: %s", path, exc)
            continue
        if "AXIsProcessTrusted" in _AX_FUNCS:
            break
    if "AXIsProcessTrusted" not in _AX_FUNCS:
        log.warning("AXIsProcessTrusted could not be bound from HIServices")
    return _AX_FUNCS


# --------------------------------------------------------------------------- #
# Code-signature identity + stale-Accessibility-grant detection (item L)
# --------------------------------------------------------------------------- #
#
# macOS keys an Accessibility (TCC) grant to the code-signing **cdhash** of the
# running binary. The shipping bundle is ad-hoc-signed, so the cdhash **rotates on
# every release**: after an upgrade an already-enabled
# "spacelabel" entry is bound to the OLD cdhash and no longer applies, so
# ``AXIsProcessTrusted`` stays False and toggling the stale row often re-grants the
# OLD hash — the user must REMOVE it and let a fresh prompt re-add it. We can't read
# TCC.db (SIP), but we CAN read our **own** signature and remember it, then tell a
# stale grant from a never-granted one and branch the guidance accordingly.

#: Security.framework holds ``SecCodeCopySelf``/``SecCodeCopySigningInformation``.
#: Loaded by PATH (like HIServices): on Tahoe the framework has no on-disk Mach-O,
#: but ``objc.loadBundle`` by path resolves the symbols (verified live, 26.5.1).
_SECURITY_FRAMEWORK_PATH = "/System/Library/Frameworks/Security.framework"

#: ``kSecCodeInfoUnique`` — the signing-information dict key whose value is the
#: canonical cdhash (CFData). The constant symbol is not exported to PyObjC, so the
#: literal string is used directly (same approach as ``_AX_PROMPT_OPTION``).
_SEC_CODE_INFO_UNIQUE = "unique"

#: Memoized Security function map + a "tried to load" flag (cache a miss too).
_SECURITY_FUNCS: dict[str, Any] = {}
_SECURITY_LOADED = False

#: Memoized cdhash (a process's code signature is constant for its lifetime, so the
#: Security calls run at most once). ``None`` means "computed, undeterminable".
_CDHASH: str | None = None
_CDHASH_COMPUTED = False


def is_grant_stale(
    *, current_cdhash: str | None, last_cdhash: str | None, ax_was_trusted: bool
) -> bool:
    """Heuristically classify a False ``AXIsProcessTrusted`` as STALE vs never-granted.

    PURE (the unit-test target). Returns ``True`` (stale — guide REMOVE-and-re-add)
    when Accessibility was ever confirmed granted (``ax_was_trusted``) OR the process
    cdhash differs from the one recorded when it was last trusted (an app update
    rotated the ad-hoc signature — item L). Returns ``False`` (never granted — guide
    plain "enable") otherwise, including a first-ever run with no recorded state.

    The cdhash comparison only fires when **both** hashes are known; when the
    signature can't be read it degrades to the ``ax_was_trusted`` signal alone. A
    user who manually revoked an unchanged-cdhash grant is reported stale too — a
    benign false positive, since the REMOVE-and-re-add cure still re-grants it.
    """
    if ax_was_trusted:
        return True
    return current_cdhash is not None and last_cdhash is not None and current_cdhash != last_cdhash


def code_signature_hash() -> str | None:
    """Return this process's code-signing cdhash as a hex string, or ``None``.

    Reads ``kSecCodeInfoUnique`` via ``SecCodeCopySelf`` →
    ``SecCodeCopySigningInformation`` — the **running image's** TCC identity (the
    value macOS keys an Accessibility grant on, and the value an ad-hoc rebuild /
    app update rotates). Reading one's OWN signature needs no entitlement (unlike
    TCC.db, which is SIP-locked). The Security functions are bound feature-detected
    by framework PATH like the AX funcs; the result is memoized (constant per
    process). Returns ``None`` (logged) on any binding/read failure — callers then
    fall back to the ``ax_was_trusted`` signal alone (:func:`is_grant_stale`).
    """
    global _CDHASH, _CDHASH_COMPUTED
    if _CDHASH_COMPUTED:
        return _CDHASH
    _CDHASH_COMPUTED = True
    funcs = _load_security_functions()
    copy_self = funcs.get("SecCodeCopySelf")
    copy_info = funcs.get("SecCodeCopySigningInformation")
    if copy_self is None or copy_info is None:
        return None
    try:
        # Out-pointers are passed as a None placeholder and returned in the result
        # tuple (verified on 26.5.1; the hex matches `codesign`'s CDHash). Do NOT
        # CFRelease the +1 Copy results: at one call per process the imbalance is a
        # few hundred bytes once, while an over-release would crash (cf. §1.2).
        status, code = copy_self(0, None)
        if status != 0 or code is None:
            log.debug("SecCodeCopySelf failed (status %d)", status)
            return None
        status, info = copy_info(code, 0, None)
        if status != 0 or info is None:
            log.debug("SecCodeCopySigningInformation failed (status %d)", status)
            return None
        unique = info[_SEC_CODE_INFO_UNIQUE]
        _CDHASH = bytes(unique).hex()
    except Exception as exc:
        log.warning("could not read this process's code signature: %s", exc)
        return None
    log.debug("process cdhash: %s", _CDHASH)
    return _CDHASH


def _load_security_functions() -> dict[str, Any]:
    """Bind ``SecCodeCopySelf``/``SecCodeCopySigningInformation`` from Security once.

    Feature-detected by framework PATH (like :func:`_load_ax_functions`). The
    signatures encode an OSStatus return (``i``) and a trailing OUTPUT pointer
    (``o^@``) for the copied ``SecCodeRef`` / ``CFDictionaryRef``. Cached either way,
    including a miss, so a host lacking the symbols isn't reprobed.
    """
    global _SECURITY_LOADED
    if _SECURITY_LOADED:
        return _SECURITY_FUNCS
    _SECURITY_LOADED = True
    try:
        import objc
    except ImportError as exc:
        log.warning("objc unavailable; cannot bind Security functions: %s", exc)
        return _SECURITY_FUNCS
    specs = [
        ("SecCodeCopySelf", b"iIo^@"),  # OSStatus(SecCSFlags, out SecCodeRef)
        ("SecCodeCopySigningInformation", b"i@Io^@"),  # OSStatus(code, SecCSFlags, out CFDict)
    ]
    try:
        bundle = objc.loadBundle("Security", {}, bundle_path=_SECURITY_FRAMEWORK_PATH)
        objc.loadBundleFunctions(bundle, _SECURITY_FUNCS, specs)
    except Exception as exc:
        log.warning("could not load Security functions: %s", exc)
        return _SECURITY_FUNCS
    if "SecCodeCopySelf" not in _SECURITY_FUNCS:
        log.warning("SecCodeCopySelf could not be bound from Security")
    return _SECURITY_FUNCS
