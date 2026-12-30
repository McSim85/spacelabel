"""Menu-bar item (primary display mode) -- raw ``NSStatusItem``.

``rumps`` is rejected: it wraps these same ~15 calls, would
seize ``NSApplication``/run-loop ownership, and is poorly packaged (sdist-only,
no PyObjC deps). Tahoe
caveat: "process alive" is not "icon visible" -- run exactly one instance, don't
hardcode contrast against the transparent Liquid-Glass bar, and surface a
non-menu-bar fallback.

The buttons row is ONE status item hosting
one custom CG-drawn view: pills show ``labeling.pill_text`` (leading letter(s)
of the label, else the Space number), the current Space per display is marked by
alpha (1.0 vs ~0.4) -- never color -- and physical displays are split L-to-R by a
thin vertical divider. The title-only path is the functional minimum; the row is
opt-in and drawn here best-effort.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import objc
from AppKit import (
    NSApplication,
    NSApplicationDidChangeScreenParametersNotification,
    NSColor,
    NSEvent,
    NSEventModifierFlagControl,
    NSEventTypeKeyDown,
    NSFont,
    NSMakePoint,
    NSMakeRect,
    NSMenu,
    NSScreen,
    NSStatusBar,
    NSStatusItem,
    NSVariableStatusItemLength,
    NSView,
    NSWindowDidChangeScreenNotification,
    NSWindowDidMoveNotification,
    NSWindowDidResizeNotification,
    NSWorkspace,
)
from Foundation import (
    NSNotificationCenter,
    NSProcessInfo,
    NSRunLoop,
    NSRunLoopCommonModes,
    NSTimer,
)

from spacelabel import labeling

if TYPE_CHECKING:
    from collections.abc import Callable

    from spacelabel.model import Display, Label, Space

__all__ = ["ButtonsRowView", "MenuBarItem", "PillModel", "menu_bar_is_mediated"]

log = logging.getLogger(__name__)

#: Layout constants for the optional buttons row (points). Sizes are deliberate,
#: not display-keyed -- the menu bar is a fixed-height surface.
_PILL_HEIGHT = 16.0
_PILL_MIN_WIDTH = 18.0
_PILL_PAD_X = 6.0
_PILL_GAP = 3.0
_DIVIDER_WIDTH = 1.0
_DIVIDER_GAP = 6.0
_ROW_MARGIN_X = 4.0
_ROW_HEIGHT = 22.0
_ALPHA_CURRENT = 1.0
_ALPHA_INACTIVE = 0.4
_MENU_DROP_GAP = 4.0
_PRIMARY_BUTTON_MASK = 0x1
_SECONDARY_BUTTON_MASK = 0x2
_FRAME_POLL_SECONDS = 0.03
_FRAME_QUIET_SECONDS = 0.15
_FRAME_WAIT_SECONDS = 0.25
_FRAME_SETTLE_DEADLINE = 0.6
_CARRIED_SETTLE_SECONDS = 2.0
_GAP_TOLERANCE = 0.5
_ECHO_SECONDS = 0.2
_ECHO_DISTANCE = 3.0
_ACTIVATION_KEY_SECONDS = 0.3
_ACTIVATION_KEY_CODES = frozenset({0x24, 0x31})
_POINTER = "pointer"
_ECHO = "echo"
_KEYBOARD = "keyboard"
_PLACE_LIVE = "live"
_PLACE_REMEMBERED = "remembered"
_PLACE_WAIT = "wait"
_PLACE_UNKNOWN = "unknown"
_SCREENS_CHANGED_ACTION = "screensChanged:"
_WINDOW_MOVE_NOTIFICATIONS = (
    NSWindowDidMoveNotification,
    NSWindowDidChangeScreenNotification,
    NSWindowDidResizeNotification,
)
_WINDOW_MOVED_ACTION = "itemWindowMoved:"
_EVENT_FIELDS = ("type", "clickCount", "buttonNumber", "pressure", "eventNumber")
_STATUS_BUTTON_ACTION = "statusButtonPressed:"

_monotonic = time.monotonic

_mediated_menu_bar: bool | None = None
_activation_key_at: float | None = None


def menu_bar_is_mediated() -> bool:
    """Return whether the system menu bar process performs status-item clicks itself."""
    global _mediated_menu_bar
    if _mediated_menu_bar is None:
        _mediated_menu_bar = bool(
            NSStatusItem.instancesRespondToSelector_("setExpandedInterfaceDelegate:")
        )
        log.debug("mediated menu bar: %s", _mediated_menu_bar)
    return _mediated_menu_bar


class PillModel:
    """One pill in the buttons row: its text, current-ness, color, Space identity, and title.

    A plain value object (no PyObjC) so the row's per-display layout is easy to
    assemble in :meth:`MenuBarItem.set_buttons_row` and unit-test in isolation. The
    clicked-pill -> Space identity used by click-to-switch hit-testing
    is the ``uuid`` for a labelable Space, or ``(display_uuid, id64)`` for the default
    unlabelable Space (``uuid=""``), switched by ordinal via its stable session id (9.5
    update). ``display_uuid`` disambiguates default Spaces across displays, whose ``id64``
    can collide (a low/reused default id). A pill with no identity (``uuid=""`` and
    ``id64=0``) is not a switch target and a click on it opens the menu. ``title`` is the
    full Space name shown in the hover tooltip (label text, or ``Desktop N`` fallback).
    """

    __slots__ = ("color", "display_uuid", "id64", "is_current", "text", "title", "uuid")

    def __init__(
        self,
        text: str,
        *,
        is_current: bool,
        color: str | None,
        uuid: str = "",
        display_uuid: str = "",
        id64: int = 0,
        title: str = "",
    ) -> None:
        """Store the pill text, its current marker, an optional hex color, identity, and title."""
        self.text = text
        self.is_current = is_current
        self.color = color
        self.uuid = uuid
        self.display_uuid = display_uuid
        self.id64 = id64
        self.title = title


def _pill_width(pill: PillModel) -> float:
    """Estimate a pill's width from its text (monospaced-ish heuristic). Pure."""
    # 7.5 pt/char is a safe upper bound for the small system font used here.
    text_width = max(1, len(pill.text)) * 7.5
    return max(_PILL_MIN_WIDTH, text_width + 2 * _PILL_PAD_X)


def _pill_layout(
    groups: Sequence[Sequence[PillModel]], height: float
) -> tuple[list[tuple[float, float, PillModel]], float, list[float]]:
    """Walk the row once, returning the pill frames, the pill ``y``, and divider ``x``s.

    Returns ``(pills, cy, divider_xs)`` where ``pills`` is ``[(x, width, pill), ...]``
    in draw order and ``cy`` is the shared vertical origin. ONE walk feeds both
    drawing (:meth:`ButtonsRowView._draw_pills`) and hit-testing
    (:func:`_pill_at_x`), so a clicked pixel resolves to the pill that was drawn
    there -- a pill must never look clickable and switch to the wrong Space
    Pure arithmetic over the layout constants: unit-testable
    without a WindowServer.
    """
    cy = (height - _PILL_HEIGHT) / 2.0
    pills: list[tuple[float, float, PillModel]] = []
    divider_xs: list[float] = []
    x = _ROW_MARGIN_X
    for index, group in enumerate(groups):
        if index > 0:
            x += _DIVIDER_GAP
            divider_xs.append(x)
            x += _DIVIDER_WIDTH + _DIVIDER_GAP
        for pill_index, pill in enumerate(group):
            if pill_index > 0:
                x += _PILL_GAP
            width = _pill_width(pill)
            pills.append((x, width, pill))
            x += width
    return pills, cy, divider_xs


def _pill_at_x(pills: Sequence[tuple[float, float, PillModel]], x: float) -> PillModel | None:
    """Return the pill whose horizontal span contains ``x`` (else ``None``). Pure.

    Hit-tests on the x-range only: the row is thin and pills are its sole content,
    so a click in the small vertical padding still selects the pill beneath it.
    """
    for px, width, pill in pills:
        if px <= x <= px + width:
            return pill
    return None


def _row_x_for_cursor(
    local_x: float, row_width: float, cursor_y: float, window_y: float, window_height: float
) -> float | None:
    if not window_y <= cursor_y <= window_y + window_height:
        return None
    if not 0.0 <= local_x <= row_width:
        return None
    return local_x


def _is_secondary_click(pressed_buttons: int, modifier_flags: int) -> bool:
    return bool(pressed_buttons & _SECONDARY_BUTTON_MASK) or bool(
        modifier_flags & NSEventModifierFlagControl
    )


def _is_pointer_press(pressed_buttons: int) -> bool:
    return bool(pressed_buttons & _PRIMARY_BUTTON_MASK)


def note_key_down(key_code: int) -> None:
    """Record a Return or Space key-down, the keys that activate a focused status item."""
    global _activation_key_at
    if key_code in _ACTIVATION_KEY_CODES:
        _activation_key_at = _monotonic()
        log.debug("activation key down (key code 0x%x)", key_code)


def _activation_key_age(now: float) -> float | None:
    return None if _activation_key_at is None else now - _activation_key_at


def _note_event(event: Any) -> None:
    if event.type() == NSEventTypeKeyDown:
        note_key_down(int(event.keyCode()))


class KeyNotingApplication(NSApplication):
    """Application object that notes the keys which activate a focused status item."""

    def sendEvent_(self, event: Any) -> None:  # noqa: N802
        """Note a key-down, then dispatch the event as usual."""
        _note_event(event)
        objc.super(KeyNotingApplication, self).sendEvent_(event)


def key_noting_installed() -> bool:
    """Whether the running application object is the one that notes activation keys."""
    return isinstance(NSApplication.sharedApplication(), KeyNotingApplication)


def _voice_over_running() -> bool:
    return bool(NSWorkspace.sharedWorkspace().isVoiceOverEnabled())


def _classify_activation(
    primary_held: bool,
    key_age: float | None,
    since_handled: float | None,
    moved: float | None,
    in_menu_bar: bool,
    voice_over: bool = False,
) -> str:
    if primary_held:
        return _POINTER
    if (
        since_handled is not None
        and since_handled <= _ECHO_SECONDS
        and moved is not None
        and moved <= _ECHO_DISTANCE
    ):
        return _ECHO
    if key_age is not None and 0.0 <= key_age <= _ACTIVATION_KEY_SECONDS:
        return _KEYBOARD
    if voice_over or not in_menu_bar:
        return _KEYBOARD
    return _POINTER


@dataclass(frozen=True)
class _Click:
    point: tuple[float, float]
    started: float
    serial: int
    groups: list[list[PillModel]]
    geometry: tuple[float, float, float, float]


# On a change of active display AppKit first moves the item window to the new display with a
# guessed origin; the true origin follows in a separate update, if the guess was wrong.
class _ItemPlacement:
    def __init__(self) -> None:
        self._gaps: dict[int, float] = {}
        self._screen: int | None = None
        self._gap: float | None = None
        self._width: float | None = None
        self._carried = False
        self._since = 0.0

    def observe(
        self, screen: int | None, gap: float, now: float, width: float | None = None
    ) -> bool:
        moved = screen != self._screen or self._gap is None or abs(gap - self._gap) > _GAP_TOLERANCE
        resized = (
            width is not None
            and self._width is not None
            and abs(width - self._width) > _GAP_TOLERANCE
        )
        if moved:
            hopped = screen != self._screen and self._gap is not None
            if not hopped and not resized and (not self._carried or self.live_is_true(now)):
                self._gaps.clear()
            self._carried = hopped or resized
            self._screen, self._gap, self._since = screen, gap, now
        if width is not None:
            self._width = width
        if self._screen is not None and self._gap is not None and self.live_is_true(now):
            known = self._gaps.get(self._screen)
            if known is not None and abs(known - self._gap) > _GAP_TOLERANCE:
                self._gaps.clear()
            self._gaps[self._screen] = self._gap
        return moved

    def live_is_true(self, now: float) -> bool:
        if self._screen is None or self._gap is None:
            return False
        if not self._carried:
            return now - self._since >= _FRAME_QUIET_SECONDS
        known = self._gaps.get(self._screen)
        if known is not None and abs(known - self._gap) <= _GAP_TOLERANCE:
            return True
        return now - self._since >= _CARRIED_SETTLE_SECONDS

    def settles_in(self, now: float) -> float | None:
        if self._screen is None or self._gap is None or self.live_is_true(now):
            return None
        wait = _CARRIED_SETTLE_SECONDS if self._carried else _FRAME_QUIET_SECONDS
        return max(0.0, self._since + wait - now)

    def resolve(self, screen: int | None, now: float, waited: float) -> tuple[str, float | None]:
        if screen is None:
            return _PLACE_UNKNOWN, None
        if screen == self._screen:
            if self.live_is_true(now):
                return _PLACE_LIVE, self._gap
        else:
            known = self._gaps.get(screen)
            if known is not None and waited >= _FRAME_WAIT_SECONDS:
                return _PLACE_REMEMBERED, known
        if waited >= _FRAME_SETTLE_DEADLINE:
            return _PLACE_UNKNOWN, None
        return _PLACE_WAIT, None

    def on_screen(self, screen: int | None) -> bool:
        return screen is not None and screen == self._screen

    def forget(self, now: float) -> None:
        self._gaps.clear()
        if self._carried:
            self._since = now

    def describe(self) -> str:
        gaps = ", ".join(f"{number}: {gap:.1f}" for number, gap in sorted(self._gaps.items()))
        return f"carried={self._carried} learned={{{gaps}}}"


def _row_x_on_screen(
    pointer: tuple[float, float],
    screen: tuple[float, float, float, float],
    gap: float,
    window_size: tuple[float, float],
    row_offset_x: float,
    row_width: float,
) -> float | None:
    window_x = screen[0] + screen[2] - gap - window_size[0]
    window_y = screen[1] + screen[3] - window_size[1]
    return _row_x_for_cursor(
        pointer[0] - window_x - row_offset_x, row_width, pointer[1], window_y, window_size[1]
    )


def _screen_number(screen: Any) -> int | None:
    if screen is None:
        return None
    number = screen.deviceDescription().get("NSScreenNumber")
    return None if number is None else int(number)


def _point_on_screen(
    x: float, y: float, frame_x: float, frame_y: float, frame_width: float, frame_height: float
) -> bool:
    return frame_x <= x < frame_x + frame_width and frame_y < y <= frame_y + frame_height


def _screen_number_at(x: float, y: float) -> int | None:
    for screen in NSScreen.screens():
        frame = screen.frame()
        if _point_on_screen(
            x, y, frame.origin.x, frame.origin.y, frame.size.width, frame.size.height
        ):
            return _screen_number(screen)
    return None


def _screen_frame(number: int) -> tuple[float, float, float, float] | None:
    for screen in NSScreen.screens():
        if _screen_number(screen) == number:
            frame = screen.frame()
            return (
                float(frame.origin.x),
                float(frame.origin.y),
                float(frame.size.width),
                float(frame.size.height),
            )
    return None


def _in_menu_bar(x: float, y: float) -> bool:
    bottom = _menu_bar_bottom_at(x, y)
    return bottom is not None and y >= bottom


def _point_in_frame(
    x: float, y: float, frame_x: float, frame_y: float, frame_width: float, frame_height: float
) -> bool:
    return frame_x <= x <= frame_x + frame_width and frame_y <= y <= frame_y + frame_height


def _menu_anchor(
    cursor_x: float,
    cursor_y: float,
    frame_x: float,
    frame_y: float,
    frame_width: float,
    frame_height: float,
    pointer_bar_bottom: float | None,
) -> tuple[float, float]:
    if _point_in_frame(cursor_x, cursor_y, frame_x, frame_y, frame_width, frame_height):
        return cursor_x, frame_y
    if pointer_bar_bottom is not None:
        return cursor_x, pointer_bar_bottom
    return frame_x, frame_y


def _bar_bottom(screen_top: float, visible_top: float, bar_thickness: float) -> float:
    return min(visible_top, screen_top - bar_thickness)


def _menu_bar_bottom_at(x: float, y: float) -> float | None:
    for screen in NSScreen.screens():
        frame = screen.frame()
        if _point_on_screen(
            x, y, frame.origin.x, frame.origin.y, frame.size.width, frame.size.height
        ):
            visible = screen.visibleFrame()
            return _bar_bottom(
                float(frame.origin.y + frame.size.height),
                float(visible.origin.y + visible.size.height),
                float(NSStatusBar.systemStatusBar().thickness()),
            )
    return None


def _call_after(delay: float, callback: Callable[[], None]) -> None:
    timer = NSTimer.timerWithTimeInterval_repeats_block_(delay, False, lambda _timer: callback())
    NSRunLoop.currentRunLoop().addTimer_forMode_(timer, NSRunLoopCommonModes)


def _current_event() -> Any:
    return NSApplication.sharedApplication().currentEvent()


def _frame_text(frame: Any) -> str:
    if frame is None:
        return "none"
    return (
        f"({frame.origin.x:.0f}, {frame.origin.y:.0f} "
        f"{frame.size.width:.0f}x{frame.size.height:.0f})"
    )


def _event_text(event: Any) -> str:
    if event is None:
        return "none"
    parts = []
    for name in _EVENT_FIELDS:
        try:
            value = getattr(event, name)()
        except (AttributeError, objc.error) as exc:
            parts.append(f"{name}=!{type(exc).__name__}")
            continue
        parts.append(f"{name}={value:.2f}" if isinstance(value, float) else f"{name}={value}")
    try:
        age = float(NSProcessInfo.processInfo().systemUptime()) - float(event.timestamp())
    except (AttributeError, objc.error) as exc:
        parts.append(f"age=!{type(exc).__name__}")
    else:
        parts.append(f"age={age:.3f}s")
    return " ".join(parts)


def _preferred_width(groups: Sequence[Sequence[PillModel]]) -> float:
    """Total width the row needs (right edge of the last pill + margin). Pure."""
    pills, _, _ = _pill_layout(groups, _ROW_HEIGHT)
    if not pills:
        return _PILL_MIN_WIDTH + _ROW_MARGIN_X * 2
    last_x, last_width, _ = pills[-1]
    return float(last_x + last_width + _ROW_MARGIN_X)


class ButtonsRowView(NSView):
    """Custom flat view drawing the per-display pill row.

    One view for the whole row (never N status items): pills are laid out
    left-to-right grouped by physical display, displays separated by a thin
    vertical divider, the current Space marked by full alpha and the rest dimmed.

    The view is always the hit target (:meth:`hitTest_` always delegates to super) so
    that tooltip tracking areas fire regardless of click-to-switch state. When
    click-to-switch is enabled, a pill click resolves to its Space
    UUID; when disabled, every click opens the status menu so Preferences/Quit stay
    reachable. Right-click always opens the menu.
    """

    def initWithFrame_(self, frame: object) -> ButtonsRowView | None:  # noqa: N802
        """Initialize with an empty pill layout and click-to-switch disabled."""
        self = objc.super(ButtonsRowView, self).initWithFrame_(frame)
        if self is None:
            return None
        # list of display groups; each group is a list[PillModel]
        self._groups: list[list[PillModel]] = []
        self._click_enabled: bool = False
        self._switch_handler: Callable[[str, str, int], None] | None = None
        self._menu_handler: Callable[[bool, tuple[float, float] | None], None] | None = None
        self._click_serial = 0
        self._handled_at: float | None = None
        self._handled_point: tuple[float, float] | None = None
        self._placement = _ItemPlacement()
        self._placement_state = ""
        return self

    @objc.python_method
    def set_groups(self, groups: Sequence[Sequence[PillModel]]) -> None:
        """Replace the pill groups and refresh tooltip rects."""
        self._groups = [list(group) for group in groups]
        self._register_tooltips()
        self.setNeedsDisplay_(True)

    @objc.python_method
    def _register_tooltips(self) -> None:
        """Re-register one tooltip rect per pill (removeAll then re-add).

        Per-pill rects ensure the tooltip refreshes as the cursor moves between
        pills. Called from :meth:`set_groups` so rects are current after every
        rebuild. Must run on the main thread (AppKit tooltip API).
        """
        self.removeAllToolTips()
        height = float(self.bounds().size.height)
        pills, cy, _ = _pill_layout(self._groups, height)
        for x, width, _ in pills:
            self.addToolTipRect_owner_userData_(NSMakeRect(x, cy, width, _PILL_HEIGHT), self, None)

    def view_stringForToolTip_point_userData_(  # noqa: N802
        self,
        view: object,
        tag: int,
        point: object,
        userData: object,  # noqa: N803
    ) -> str:
        """Return the full Space name for the tooltip under ``point`` (NSToolTipOwner).

        Resolves the pill by x-coordinate at show time so the title is always
        current, regardless of what was stored in ``userData``.
        """
        pills, _, _ = _pill_layout(self._groups, float(self.bounds().size.height))
        pill = _pill_at_x(pills, float(point.x))
        if log.isEnabledFor(logging.DEBUG):
            cursor = NSEvent.mouseLocation()
            frame_x = self._frame_row_x((float(cursor.x), float(cursor.y)))
            log.debug(
                "pill tooltip requested at x=%.1f (item window puts the pointer at %s): %s",
                float(point.x),
                None if frame_x is None else f"{frame_x:.1f}",
                repr(pill.text) if pill is not None else "no pill",
            )
        return pill.title if pill is not None else ""

    @objc.python_method
    def set_handlers(
        self,
        switch_handler: Callable[[str, str, int], None] | None,
        menu_handler: Callable[[bool, tuple[float, float] | None], None] | None,
    ) -> None:
        """Wire the pill-click (uuid, display_uuid, id64) and menu-open callbacks (9.5)."""
        self._switch_handler = switch_handler
        self._menu_handler = menu_handler

    @objc.python_method
    def set_click_enabled(self, enabled: bool) -> None:
        """Enable or disable pill click-to-switch.

        The view is always the hit target (so tooltip tracking fires regardless).
        When disabled, :meth:`mouseDown_` opens the menu instead of switching Spaces.
        """
        self._click_enabled = enabled

    @objc.python_method
    def click_enabled(self) -> bool:
        """Return whether pill clicks switch Spaces."""
        return self._click_enabled

    @objc.python_method
    def preferred_width(self) -> float:
        """Total width this row needs, including gaps and per-display dividers."""
        return _preferred_width(self._groups)

    def isFlipped(self) -> bool:  # noqa: N802
        """Use a bottom-left origin (standard Cocoa); pills are vertically centered."""
        return False

    def hitTest_(self, point: object) -> object:  # noqa: N802
        """Return the view as hit target so tooltip tracking areas fire.

        Previously this returned ``nil`` when click-to-switch was disabled to make the
        view mouse-transparent and let clicks reach the status button. That silently
        broke ``addToolTipRect`` tracking: AppKit stops polling tooltip rects on a view
        that returns ``nil`` for the cursor position. The fix: always return the result
        of ``super`` — the view is always the hit target. :meth:`mouseDown_` handles
        the disabled case by opening the menu directly, which is equivalent to the
        button's natural response.
        """
        return objc.super(ButtonsRowView, self).hitTest_(point)

    def drawRect_(self, rect: object) -> None:  # noqa: N802
        """Draw the pills and dividers (called by AppKit on the main thread)."""
        try:
            self._draw_pills()
        except (ValueError, TypeError) as exc:
            # Drawing must never crash the agent; log and leave the row blank.
            log.warning("buttons-row draw failed: %s", exc)

    def mouseDown_(self, event: Any) -> None:  # noqa: N802
        """Switch to the clicked pill's Space, or open the menu.

        When click-to-switch is disabled, every click opens the menu so
        Preferences/Quit stay reachable (display-only pills). When enabled, a pill
        hit invokes the switch handler; a click in the gap/margin still opens the menu.
        """
        if not self._click_enabled:
            log.debug("pill row click: capture is off, opening the menu")
            self._click_serial += 1
            self._invoke_menu(False, None)
            return
        if menu_bar_is_mediated():
            self._handle_mediated_click(event)
            return
        point = self.convertPoint_fromView_(event.locationInWindow(), None)
        self._handle_click_at_x(float(point.x))

    def rightMouseDown_(self, _event: object) -> None:  # noqa: N802
        """Open the status menu unconditionally (reachable while pills capture clicks)."""
        log.debug("pill row secondary click, opening the menu")
        self._click_serial += 1
        cursor = NSEvent.mouseLocation()
        self._open_menu(True, (float(cursor.x), float(cursor.y)))

    def statusButtonPressed_(self, _sender: object) -> None:  # noqa: N802
        """Open the status menu when the status button is activated without a pointer click."""
        log.debug("status button activated, opening the menu")
        self._click_serial += 1
        self._open_menu(False, None)

    def viewDidMoveToWindow(self) -> None:  # noqa: N802
        """Watch the status item window, whose frame follows the display in use."""
        objc.super(ButtonsRowView, self).viewDidMoveToWindow()
        center = NSNotificationCenter.defaultCenter()
        for name in _WINDOW_MOVE_NOTIFICATIONS:
            center.removeObserver_name_object_(self, name, None)
        center.removeObserver_name_object_(
            self, NSApplicationDidChangeScreenParametersNotification, None
        )
        window = self.window()
        if window is None:
            return
        for name in _WINDOW_MOVE_NOTIFICATIONS:
            center.addObserver_selector_name_object_(self, _WINDOW_MOVED_ACTION, name, window)
        center.addObserver_selector_name_object_(
            self, _SCREENS_CHANGED_ACTION, NSApplicationDidChangeScreenParametersNotification, None
        )
        self._note_frame()

    def itemWindowMoved_(self, _notification: object) -> None:  # noqa: N802
        """Record a move of the status item window."""
        self._note_frame()

    def screensChanged_(self, _notification: object) -> None:  # noqa: N802
        """Drop what was learned about each display when the display layout changes."""
        log.debug("display layout changed, forgetting where the status item sits")
        self._placement.forget(_monotonic())
        self._note_frame()

    @objc.python_method
    def _handle_mediated_click(self, event: Any) -> None:
        # The menu bar process reports every activation as a mouse-down at the centre of the
        # status item: a click, each press of a trackpad tap, and a Return or Space key alike.
        flags = int(event.modifierFlags()) | int(NSEvent.modifierFlags())
        pressed = int(NSEvent.pressedMouseButtons())
        cursor = NSEvent.mouseLocation()
        point = (float(cursor.x), float(cursor.y))
        now = _monotonic()
        self._note_frame()
        since_handled = None if self._handled_at is None else now - self._handled_at
        moved = None if self._handled_point is None else math.dist(point, self._handled_point)
        key_age = _activation_key_age(now)
        held = _is_pointer_press(pressed)
        kind = _POINTER
        if not pressed & _SECONDARY_BUTTON_MASK:
            voice_over = not held and _voice_over_running()
            kind = _classify_activation(
                held, key_age, since_handled, moved, _in_menu_bar(*point), voice_over
            )
        if log.isEnabledFor(logging.DEBUG):
            self._log_mediated_click(
                event, flags, pressed, point, kind, (key_age, since_handled, moved)
            )
        if kind == _ECHO:
            return
        self._click_serial += 1
        self._handled_at = now
        self._handled_point = point
        if kind == _KEYBOARD:
            self._open_menu(False, None)
            return
        if _is_secondary_click(pressed, flags):
            self._open_menu(True, point)
            return
        geometry = self._row_geometry()
        if geometry is None:
            self._open_menu(True, point)
            return
        click = _Click(point, now, self._click_serial, self._groups, geometry)
        if held:
            self._place_click(click)
            return
        _call_after(_FRAME_POLL_SECONDS, lambda: self._confirm_pointer(click))

    @objc.python_method
    def _superseded(self, click: _Click) -> bool:
        return (
            click.serial != self._click_serial or not self._click_enabled or self.window() is None
        )

    @objc.python_method
    def _confirm_pointer(self, click: _Click) -> None:
        if self._superseded(click):
            log.debug("pill row click dropped: a newer activation took over")
            return
        cursor = NSEvent.mouseLocation()
        drift = math.dist(click.point, (float(cursor.x), float(cursor.y)))
        if drift > _ECHO_DISTANCE:
            log.debug(
                "pill row click delivered after the button was released and the pointer is "
                "still moving (%.1f pt since delivery), opening the menu",
                drift,
            )
            self._open_menu(True, click.point)
            return
        self._place_click(click)

    @objc.python_method
    def _place_click(self, click: _Click) -> None:
        if self._superseded(click):
            log.debug("pill row click dropped: a newer activation took over")
            return
        self._note_frame()
        now = _monotonic()
        waited = now - click.started
        screen = _screen_number_at(*click.point)
        source, gap = self._placement.resolve(screen, now, waited)
        if source == _PLACE_WAIT:
            if waited < 2 * _FRAME_POLL_SECONDS:
                log.debug(
                    "pill row click: waiting for the item window, item_window=%s "
                    "pointer_screen=%s %s",
                    self._item_window_text(),
                    screen,
                    self._placement.describe(),
                )
            _call_after(_FRAME_POLL_SECONDS, lambda: self._place_click(click))
            return
        x = None
        if screen is not None and gap is not None:
            x = self._row_x_at(click, screen, gap)
        if log.isEnabledFor(logging.DEBUG):
            frame_x = self._frame_row_x(click.point)
            log.debug(
                "pill row click placed: source=%s waited=%.0f ms gap=%s row_x=%s "
                "frame_row_x=%s item_window=%s %s",
                source,
                waited * 1000,
                None if gap is None else f"{gap:.1f}",
                None if x is None else f"{x:.1f}",
                None if frame_x is None else f"{frame_x:.1f}",
                self._item_window_text(),
                self._placement.describe(),
            )
        if x is not None:
            self._handle_click_at_x(x, click)
            return
        self._open_menu(True, click.point)

    @objc.python_method
    def _note_frame(self) -> None:
        window = self.window()
        if window is None:
            return
        screen = window.screen()
        frame = window.frame()
        if screen is None or frame.size.width <= 0.0 or frame.size.height <= 0.0:
            return
        bounds = screen.frame()
        gap = float(bounds.origin.x + bounds.size.width - frame.origin.x - frame.size.width)
        now = _monotonic()
        moved = self._placement.observe(_screen_number(screen), gap, now, float(frame.size.width))
        state = self._placement.describe()
        if moved or state != self._placement_state:
            self._placement_state = state
            log.debug(
                "status item window %s %s right_gap=%.1f %s",
                "now at" if moved else "still at",
                self._item_window_text(),
                gap,
                state,
            )
        if moved:
            self._recheck_frame_later(self._placement.settles_in(now))

    @objc.python_method
    def _recheck_frame_later(self, delay: float | None) -> None:
        if delay is not None:
            _call_after(delay + _FRAME_POLL_SECONDS, self._note_frame)

    @objc.python_method
    def _row_geometry(self) -> tuple[float, float, float, float] | None:
        window = self.window()
        if window is None:
            return None
        frame = window.frame()
        origin = self.convertPoint_toView_(NSMakePoint(0.0, 0.0), None)
        return (
            float(frame.size.width),
            float(frame.size.height),
            float(origin.x),
            float(self.bounds().size.width),
        )

    @objc.python_method
    def _row_x_at(self, click: _Click, screen: int, gap: float) -> float | None:
        bounds = _screen_frame(screen)
        if bounds is None:
            return None
        window_width, band, row_offset_x, row_width = click.geometry
        if not self._placement.on_screen(screen):
            bar_bottom = _menu_bar_bottom_at(*click.point)
            if bar_bottom is None:
                return None
            band = bounds[1] + bounds[3] - bar_bottom
        return _row_x_on_screen(
            click.point, bounds, gap, (window_width, band), row_offset_x, row_width
        )

    @objc.python_method
    def _frame_row_x(self, point: tuple[float, float]) -> float | None:
        window = self.window()
        if window is None:
            return None
        frame = window.frame()
        local = self.convertPoint_fromView_(
            window.convertPointFromScreen_(NSMakePoint(*point)), None
        )
        return _row_x_for_cursor(
            float(local.x),
            float(self.bounds().size.width),
            point[1],
            float(frame.origin.y),
            float(frame.size.height),
        )

    @objc.python_method
    def _item_window_text(self) -> str:
        window = self.window()
        if window is None:
            return "none"
        screen = window.screen()
        name = screen.localizedName() if screen is not None else None
        return f"{_frame_text(window.frame())} on {name}"

    @objc.python_method
    def _log_mediated_click(
        self,
        event: Any,
        flags: int,
        pressed: int,
        point: tuple[float, float],
        kind: str,
        signals: tuple[float | None, float | None, float | None],
    ) -> None:
        reported = self.convertPoint_fromView_(event.locationInWindow(), None)
        key_age, since_handled, moved = signals
        log.debug(
            "pill row click: kind=%s reported=(%.1f, %.1f) cursor=(%.1f, %.1f) item_window=%s "
            "buttons=0x%x flags=0x%x secondary=%s in_menu_bar=%s key_age=%s since_handled=%s "
            "moved=%s event[%s] current_event[%s]",
            kind,
            float(reported.x),
            float(reported.y),
            point[0],
            point[1],
            self._item_window_text(),
            pressed,
            flags,
            _is_secondary_click(pressed, flags),
            _in_menu_bar(*point),
            None if key_age is None else f"{key_age:.3f}s",
            None if since_handled is None else f"{since_handled:.3f}s",
            None if moved is None else f"{moved:.1f}",
            _event_text(event),
            _event_text(_current_event()),
        )

    @objc.python_method
    def _handle_click_at_x(self, x: float, click: _Click | None = None) -> None:
        """Route a click at view-x ``x``: a switchable pill switches; otherwise open the menu.

        Split out of :meth:`mouseDown_` (which only converts the event point) so the
        pill-resolution dispatch is unit-testable without synthesizing an NSEvent. A
        pill is a switch target when it carries a Space identity -- a ``uuid`` (labelable
        Space) or a session ``id64`` (the default unlabelable Space, switched by ordinal
        via its stable session id. A pill with neither (``uuid=""`` and
        ``id64=0``) opens the menu like a click off any pill, never a dead click.
        ``click`` carries the pills as they were drawn when a delayed click was made.
        """
        groups = self._groups if click is None else click.groups
        pills, _, _ = _pill_layout(groups, float(self.bounds().size.height))
        pill = _pill_at_x(pills, x)
        if pill is not None and (pill.uuid or pill.id64) and self._switch_handler is not None:
            log.debug(
                "pill row click at x=%.1f: pill %r (uuid=%r display=%s id64=%s)",
                x,
                pill.text,
                pill.uuid,
                pill.display_uuid,
                pill.id64,
            )
            self._switch_handler(pill.uuid, pill.display_uuid, pill.id64)
            if click is not None:
                self._handled_at = _monotonic()
            return
        log.debug("pill row click at x=%.1f: no switchable pill, opening the menu", x)
        self._open_menu(True, None if click is None else click.point)

    @objc.python_method
    def _open_menu(self, by_pointer: bool, point: tuple[float, float] | None) -> None:
        self._invoke_menu(by_pointer, point)
        cursor = NSEvent.mouseLocation()
        self._handled_at = _monotonic()
        self._handled_point = (float(cursor.x), float(cursor.y))

    @objc.python_method
    def _invoke_menu(self, by_pointer: bool, point: tuple[float, float] | None) -> None:
        """Invoke the menu-open callback if wired."""
        if self._menu_handler is not None:
            self._menu_handler(by_pointer, point)

    @objc.python_method
    def _draw_pills(self) -> None:
        """Lay out and fill each pill; dim non-current ones via alpha."""
        font = NSFont.menuBarFontOfSize_(0) or NSFont.systemFontOfSize_(11.0)
        pills, cy, divider_xs = _pill_layout(self._groups, float(self.bounds().size.height))
        for divider_x in divider_xs:
            NSColor.tertiaryLabelColor().setFill()
            _fill_rect(NSMakeRect(divider_x, cy, _DIVIDER_WIDTH, _PILL_HEIGHT))
        for x, width, pill in pills:
            self._draw_one_pill(pill, x, cy, width, font)

    @objc.python_method
    def _draw_one_pill(
        self, pill: PillModel, x: float, y: float, width: float, font: object
    ) -> None:
        """Draw a single pill background + centered text at the given origin."""
        from AppKit import (
            NSFontAttributeName,
            NSForegroundColorAttributeName,
            NSString,
        )

        alpha = _ALPHA_CURRENT if pill.is_current else _ALPHA_INACTIVE
        fill = _pill_fill_color(pill.color).colorWithAlphaComponent_(alpha)
        fill.setFill()
        rect = NSMakeRect(x, y, width, _PILL_HEIGHT)
        _fill_rounded_rect(rect, 4.0)
        text_color = NSColor.labelColor().colorWithAlphaComponent_(alpha)
        attrs = {
            NSFontAttributeName: font,
            NSForegroundColorAttributeName: text_color,
        }
        ns_text = NSString.stringWithString_(pill.text)
        text_size = ns_text.sizeWithAttributes_(attrs)
        tx = x + (width - float(text_size.width)) / 2.0
        ty = y + (_PILL_HEIGHT - float(text_size.height)) / 2.0
        ns_text.drawAtPoint_withAttributes_((tx, ty), attrs)


def _fill_rect(rect: object) -> None:
    """Fill a plain rectangle with the current fill color."""
    from AppKit import NSRectFill

    NSRectFill(rect)


def _fill_rounded_rect(rect: object, radius: float) -> None:
    """Fill a rounded rectangle with the current fill color."""
    from AppKit import NSBezierPath

    path = NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, radius, radius)
    path.fill()


def _pill_fill_color(hex_color: str | None) -> object:
    """Resolve a pill fill color from an optional ``#rrggbb`` string.

    Falls back to a neutral control-background color when no/invalid color is set;
    color only tints the fill and never signals "current".
    """
    if hex_color:
        parsed = _color_from_hex(hex_color)
        if parsed is not None:
            return parsed
    return NSColor.controlAccentColor()


def _color_from_hex(hex_color: str) -> object | None:
    """Parse ``#rrggbb`` (or ``rrggbb``) into an ``NSColor``; None if malformed."""
    text = hex_color.lstrip("#")
    if len(text) != 6:
        log.debug("ignoring malformed pill color %r", hex_color)
        return None
    try:
        red = int(text[0:2], 16) / 255.0
        green = int(text[2:4], 16) / 255.0
        blue = int(text[4:6], 16) / 255.0
    except ValueError:
        log.debug("ignoring non-hex pill color %r", hex_color)
        return None
    return NSColor.colorWithCalibratedRed_green_blue_alpha_(red, green, blue, 1.0)


class MenuBarItem:
    """The active Space's label shown as an ``NSStatusItem`` title.

    Title and menu are the functional minimum; the optional buttons row is drawn
    via :class:`ButtonsRowView` when enabled.
    """

    def __init__(self, *, show_buttons_row: bool = False) -> None:
        """Create the variable-length status item and attach an empty menu.

        Args:
            show_buttons_row: When True, host a :class:`ButtonsRowView` in the
                status item's button instead of a plain title.
        """
        self._show_buttons_row = show_buttons_row
        status_bar = NSStatusBar.systemStatusBar()
        self._item = status_bar.statusItemWithLength_(NSVariableStatusItemLength)
        self._menu = NSMenu.alloc().init()
        self._menu.setAutoenablesItems_(False)
        self._item.setMenu_(self._menu)
        self._menu_attached = True
        self._row_view: ButtonsRowView | None = None
        #: Pill-click handler (Space UUID -> switch), wired by the delegate; the
        #: menu-open handler is the item's own :meth:`_pop_up_menu`.
        self._pill_switch_handler: object | None = None
        if show_buttons_row:
            self._install_row_view()

    def _install_row_view(self) -> None:
        """Embed a buttons-row view in the status item's button (display-only until enabled)."""
        button = self._item.button()
        if button is None:
            log.warning("status item has no button; buttons row unavailable")
            return
        frame = NSMakeRect(0.0, 0.0, _PILL_MIN_WIDTH + _ROW_MARGIN_X * 2, _ROW_HEIGHT)
        view = ButtonsRowView.alloc().initWithFrame_(frame)
        # Pills are display-only until click-to-switch enables capture: the view
        # starts with _click_enabled False, so mouseDown_ opens the menu until
        # set_click_enabled(True) arms pill switching.
        button.addSubview_(view)
        self._row_view = view
        # Re-wire handlers if they were set before the row existed (runtime re-install).
        view.set_handlers(self._pill_switch_handler, self._pop_up_menu)

    def set_show_buttons_row(self, enabled: bool) -> None:
        """Install or remove the pill row at runtime (so a mode-toggle takes effect).

        When enabled, the row view becomes the indicator (the caller clears the
        title); when disabled, the row is removed and the title is shown again.
        """
        self._show_buttons_row = enabled
        if enabled and self._row_view is None:
            self._install_row_view()
        elif not enabled and self._row_view is not None:
            self._row_view.removeFromSuperview()
            self._row_view = None
            self._sync_menu_attachment()
            button = self._item.button()
            if button is not None:
                # Let the variable-length item resize back to its title width.
                button.setFrame_(NSMakeRect(0.0, 0.0, _PILL_MIN_WIDTH, 22.0))

    def set_pill_switch_handler(self, handler: object | None) -> None:
        """Wire the pill-click handler (Space UUID -> switch).

        The menu-open handler is always this item's own :meth:`_pop_up_menu`, so the
        delegate only supplies the switch action. Stored so a runtime row re-install
        re-wires it.
        """
        self._pill_switch_handler = handler
        if self._row_view is not None:
            self._row_view.set_handlers(handler, self._pop_up_menu)

    def set_pills_clickable(self, enabled: bool) -> None:
        """Enable/disable pill click-to-switch capture on the row view.

        When disabled (the default, and whenever switching is unavailable) the row
        ignores the mouse so clicks open the menu; the delegate toggles this when
        ``menubar.click_to_switch`` changes or a switch attempt fails.
        """
        if self._row_view is not None:
            self._row_view.set_click_enabled(enabled)
        self._sync_menu_attachment()

    def _sync_menu_attachment(self) -> None:
        # Where the menu bar process handles clicks, it opens an assigned menu itself
        # and the item's views never see the mouse-down.
        capturing = self._row_view is not None and self._row_view.click_enabled()
        attach = not (capturing and menu_bar_is_mediated())
        if attach == self._menu_attached:
            return
        self._item.setMenu_(self._menu if attach else None)
        button = self._item.button()
        if button is not None:
            button.setTarget_(None if attach else self._row_view)
            button.setAction_(None if attach else _STATUS_BUTTON_ACTION)
        self._menu_attached = attach
        log.debug("status menu %s", "attached" if attach else "detached, pills take clicks")

    def _pop_up_menu(
        self, by_pointer: bool = False, point: tuple[float, float] | None = None
    ) -> None:
        """Pop up the status-item menu (so it stays reachable while pills capture clicks).

        Used as the row view's menu-open handler. ``by_pointer`` says a mouse click asked
        for the menu, so it may open under the pointer; ``point`` is where that click was.
        """
        button = self._item.button()
        if button is None:
            return
        window = button.window()
        if menu_bar_is_mediated() and window is not None:
            frame = window.frame()
            cursor = NSEvent.mouseLocation() if point is None else NSMakePoint(*point)
            anchor_x, anchor_y = _menu_anchor(
                float(cursor.x),
                float(cursor.y),
                float(frame.origin.x),
                float(frame.origin.y),
                float(frame.size.width),
                float(frame.size.height),
                _menu_bar_bottom_at(float(cursor.x), float(cursor.y)) if by_pointer else None,
            )
            location = NSMakePoint(anchor_x, anchor_y - _MENU_DROP_GAP)
            log.debug(
                "opening the status menu at screen point (%.0f, %.0f), pointer at (%.0f, %.0f), "
                "item_window=%s by_pointer=%s",
                location.x,
                location.y,
                cursor.x,
                cursor.y,
                _frame_text(frame),
                by_pointer,
            )
            self._menu.popUpMenuPositioningItem_atLocation_inView_(None, location, None)
            return
        location = NSMakePoint(0.0, button.bounds().size.height + 4.0)
        self._menu.popUpMenuPositioningItem_atLocation_inView_(None, location, button)

    def set_title(self, text: str) -> None:
        """Update the status-item title (call on the main thread)."""
        button = self._item.button()
        if button is None:
            log.warning("status item has no button; cannot set title %r", text)
            return
        button.setImage_(None)  # drop any inactive-mode icon
        button.setImagePosition_(0)  # NSNoImage: reset from NSImageOnly so title shows
        button.setTitle_(str(text))

    def set_inactive(self) -> None:
        """Show a neutral icon (menu-bar mode off): no Space label, menu still reachable.

        The status item also hosts the Preferences/Quit menu, so it must stay
        present even when the menu-bar *display* mode is disabled -- it just stops
        reflecting the active Space (item W).
        """
        self.set_show_buttons_row(False)
        button = self._item.button()
        if button is None:
            return
        button.setTitle_("")
        from AppKit import NSImage

        icon = NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "square.dashed", "spacelabel (menu-bar label off)"
        )
        if icon is not None:
            icon.setTemplate_(True)  # correct tint in light/dark menu bar
            button.setImage_(icon)
            button.setImagePosition_(1)  # NSImageOnly: icon without title padding
        else:
            log.warning("square.dashed SF Symbol unavailable; menu-bar-off item shows blank")

    def set_buttons_row(
        self,
        spaces_by_display: Sequence[tuple[Display, Sequence[Space]]],
        labels: dict[str, Label],
        ordinals: dict[int, int],
        *,
        pill_chars: int = 1,
    ) -> None:
        """Populate the optional buttons row from per-display Space groups.

        Args:
            spaces_by_display: Physical displays in draw order, each paired with
                its labelable Spaces.
            labels: The UUID to :class:`~spacelabel.model.Label` store.
            ordinals: UUID to 1-based ordinal (the unlabeled-pill fallback).
            pill_chars: Leading label characters per pill (1..2).
        """
        if self._row_view is None:
            return
        groups: list[list[PillModel]] = []
        for _display, spaces in spaces_by_display:
            group: list[PillModel] = []
            for space in spaces:
                ordinal = ordinals.get(id(space), 0)
                text = labeling.pill_text(space, labels, ordinal, chars=pill_chars)
                title = labeling.title_for(space, labels, ordinal, max_length=0)
                label = labels.get(space.uuid)
                group.append(
                    PillModel(
                        text,
                        is_current=space.is_current,
                        color=label.color if label is not None else None,
                        uuid=space.uuid,
                        display_uuid=space.display_uuid,
                        id64=space.id64,
                        title=title,
                    )
                )
            groups.append(group)
        self._row_view.set_groups(groups)
        self._resize_row(self._row_view.preferred_width())

    def _resize_row(self, width: float) -> None:
        """Resize the status item / row view to fit the pills."""
        button = self._item.button()
        if button is None:
            return
        frame = NSMakeRect(0.0, 0.0, width, 22.0)
        button.setFrame_(frame)
        if self._row_view is not None:
            self._row_view.setFrame_(frame)

    def set_menu_items(self, items: Sequence[object]) -> None:
        """Replace the status item's menu with the given ``NSMenuItem`` objects.

        The agent uses this to populate per-display Space rows and the mode
        toggles / Preferences / Quit entries.
        """
        self._menu.removeAllItems()
        for item in items:
            self._menu.addItem_(item)

    @property
    def menu(self) -> object:
        """Return the backing ``NSMenu`` (for the delegate to build rows)."""
        return self._menu

    def remove(self) -> None:
        """Remove the status item from the menu bar (on agent quit)."""
        NSStatusBar.systemStatusBar().removeStatusItem_(self._item)
