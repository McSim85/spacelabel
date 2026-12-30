"""Buttons-row layout, hit-testing, and click-to-switch dispatch.

The layout/hit-test helpers are pure (no WindowServer); the ``ButtonsRowView`` tests
need PyObjC but no window server (an ``NSView`` allocates headless) and are skipped
where AppKit is absent.
"""

from __future__ import annotations

import pytest

from spacelabel.agent.menubar import (
    PillModel,
    _pill_at_x,
    _pill_layout,
    _preferred_width,
)

_ROW_H = 22.0


def _pill(text, uuid="", *, current=False, display_uuid="", id64=0, title=""):
    return PillModel(
        text,
        is_current=current,
        color=None,
        uuid=uuid,
        display_uuid=display_uuid,
        id64=id64,
        title=title,
    )


# -- pure layout + hit-testing ------------------------------------------------


def test_pill_layout_orders_pills_and_inserts_dividers_between_displays():
    groups = [[_pill("E", "U1"), _pill("C", "U2")], [_pill("T", "U3")]]
    pills, cy, divider_xs = _pill_layout(groups, _ROW_H)

    assert [p.uuid for _, _, p in pills] == ["U1", "U2", "U3"]
    # x positions strictly increase in draw order.
    xs = [x for x, _, _ in pills]
    assert xs == sorted(xs)
    # One divider between the two displays, sitting between groups (after U2, before U3).
    assert len(divider_xs) == 1
    u2_x, u2_w, _ = pills[1]
    u3_x, _, _ = pills[2]
    assert u2_x + u2_w <= divider_xs[0] <= u3_x
    # Pills are vertically centered within the row.
    assert cy == (_ROW_H - 16.0) / 2.0  # _PILL_HEIGHT == 16.0


def test_pill_at_x_resolves_the_pill_under_the_point():
    groups = [[_pill("E", "U1"), _pill("C", "U2")]]
    pills, _, _ = _pill_layout(groups, _ROW_H)
    (x1, w1, _), (x2, w2, _) = pills

    assert _pill_at_x(pills, x1 + w1 / 2).uuid == "U1"
    assert _pill_at_x(pills, x2 + w2 / 2).uuid == "U2"
    # Left margin (before the first pill) is not a hit.
    assert _pill_at_x(pills, 0.0) is None
    # Far right (past the last pill) is not a hit.
    assert _pill_at_x(pills, x2 + w2 + 50.0) is None


def test_pill_at_x_picks_the_right_display_group():
    # A click lands on the correct Space even across a display divider.
    groups = [[_pill("E", "U1")], [_pill("T", "U2")]]
    pills, _, _ = _pill_layout(groups, _ROW_H)
    assert _pill_at_x(pills, pills[1][0] + 1.0).uuid == "U2"


def test_preferred_width_grows_with_content():
    one = _preferred_width([[_pill("E", "U1")]])
    many = _preferred_width([[_pill("Email", "U1"), _pill("Code", "U2")], [_pill("T", "U3")]])
    assert many > one
    assert _preferred_width([]) > 0  # never zero-width


# -- ButtonsRowView (headless: NSView allocates without a window server) -------

pytest.importorskip("AppKit", reason="PyObjC/AppKit not available (non-macOS)")


def _row_view(groups):
    from AppKit import NSMakeRect

    from spacelabel.agent.menubar import ButtonsRowView

    view = ButtonsRowView.alloc().initWithFrame_(NSMakeRect(0.0, 0.0, 200.0, _ROW_H))
    view.set_groups(groups)
    return view


def test_disabled_row_is_always_hit_target_for_tooltip_tracking():
    # hitTest_ must return the view regardless of click-to-switch state so that
    # addToolTipRect tracking areas fire (returning nil makes the view mouse-transparent
    # and breaks tooltip tracking). mouseDown_ handles the disabled case by opening the
    # menu.
    from AppKit import NSMakePoint

    view = _row_view([[_pill("E", "U1")]])
    view.set_click_enabled(False)
    assert view.hitTest_(NSMakePoint(10.0, 10.0)) is view


def test_enabled_row_is_the_hit_target():
    from AppKit import NSMakePoint

    view = _row_view([[_pill("E", "U1")]])
    view.set_click_enabled(True)
    assert view.hitTest_(NSMakePoint(10.0, 10.0)) is view


def test_click_on_pill_invokes_switch_handler_with_uuid():
    switched: list[str] = []
    opened_menu: list[bool] = []
    view = _row_view([[_pill("E", "U1"), _pill("C", "U2")]])
    view.set_handlers(
        lambda u, d, i: switched.append((u, d, i)),
        lambda _by_pointer, _point: opened_menu.append(True),
    )

    pills, _, _ = _pill_layout([[_pill("E", "U1"), _pill("C", "U2")]], _ROW_H)
    x2 = pills[1][0] + pills[1][1] / 2
    view._handle_click_at_x(x2)

    assert switched == [("U2", "", 0)]
    assert opened_menu == []


def test_click_off_a_pill_opens_the_menu():
    switched: list[tuple[str, str, int]] = []
    opened_menu: list[bool] = []
    view = _row_view([[_pill("E", "U1")]])
    view.set_handlers(
        lambda u, d, i: switched.append((u, d, i)),
        lambda _by_pointer, _point: opened_menu.append(True),
    )

    view._handle_click_at_x(0.0)  # left margin, before any pill

    assert switched == []
    assert opened_menu == [True]


def test_click_on_pill_with_no_identity_opens_menu_not_dead_click():
    # A pill with NEITHER a uuid NOR a session id64 has no Space identity to resolve, so
    # a click opens the menu rather than a dead click (review P2). (The default
    # unlabelable Space normally DOES carry an id64 -> see the switch test below.)
    switched: list[tuple[str, str, int]] = []
    opened_menu: list[bool] = []
    groups = [[_pill("1", "")], [_pill("E", "U1")]]  # uuid="" and id64=0 -> no identity
    view = _row_view(groups)
    view.set_handlers(
        lambda u, d, i: switched.append((u, d, i)),
        lambda _by_pointer, _point: opened_menu.append(True),
    )

    pills, _, _ = _pill_layout(groups, _ROW_H)
    no_identity_x = pills[0][0] + pills[0][1] / 2
    view._handle_click_at_x(no_identity_x)

    assert switched == []  # no identity -> no switch attempt
    assert opened_menu == [True]  # opens the menu instead of a dead click

    # The labelable pill in the same row still switches normally.
    labelable_x = pills[1][0] + pills[1][1] / 2
    view._handle_click_at_x(labelable_x)
    assert switched == [("U1", "", 0)]


def test_click_on_default_space_pill_switches_by_display_and_id64():
    # The default unlabelable Space (uuid="") carries (display_uuid, id64) and IS a switch
    # target (DECISIONS 9.5 update): clicking its pill invokes the switch handler with
    # (uuid="", display_uuid, id64) -- display included so a reused default id64 resolves
    # to the right display -- not the menu. A labelable pill still switches by uuid.
    switched: list[tuple[str, str, int]] = []
    opened_menu: list[bool] = []
    groups = [
        [_pill("1", "", display_uuid="D1", id64=1)],
        [_pill("E", "U1", display_uuid="D2", id64=99)],
    ]
    view = _row_view(groups)
    view.set_handlers(
        lambda u, d, i: switched.append((u, d, i)),
        lambda _by_pointer, _point: opened_menu.append(True),
    )

    pills, _, _ = _pill_layout(groups, _ROW_H)
    default_x = pills[0][0] + pills[0][1] / 2
    view._handle_click_at_x(default_x)
    assert switched == [("", "D1", 1)]  # the default Space switches by (display, id64)
    assert opened_menu == []

    labelable_x = pills[1][0] + pills[1][1] / 2
    view._handle_click_at_x(labelable_x)
    assert switched == [("", "D1", 1), ("U1", "D2", 99)]


# -- tooltip (AC) -------------------------------------------------------------


def test_tooltip_callback_returns_label_title():
    from AppKit import NSMakePoint

    groups = [
        [_pill("E", "U1", title="Email"), _pill("C", "U2", title="Code Review")],
    ]
    view = _row_view(groups)
    pills, cy, _ = _pill_layout(groups, _ROW_H)
    x1 = NSMakePoint(pills[0][0] + pills[0][1] / 2, cy)
    x2 = NSMakePoint(pills[1][0] + pills[1][1] / 2, cy)

    assert view.view_stringForToolTip_point_userData_(view, 0, x1, None) == "Email"
    assert view.view_stringForToolTip_point_userData_(view, 0, x2, None) == "Code Review"


def test_tooltip_callback_returns_desktop_n_for_unlabeled():
    from AppKit import NSMakePoint

    groups = [[_pill("3", "", title="Desktop 3")]]
    view = _row_view(groups)
    pills, cy, _ = _pill_layout(groups, _ROW_H)
    pt = NSMakePoint(pills[0][0] + pills[0][1] / 2, cy)

    assert view.view_stringForToolTip_point_userData_(view, 0, pt, None) == "Desktop 3"


def test_tooltip_callback_returns_empty_off_pills():
    from AppKit import NSMakePoint

    groups = [[_pill("E", "U1", title="Email")]]
    view = _row_view(groups)
    # Click in the left margin — not over any pill.
    pt = NSMakePoint(0.0, 0.0)

    assert view.view_stringForToolTip_point_userData_(view, 0, pt, None) == ""


def test_tooltip_stores_untruncated_title():
    # PillModel.title must carry the full label text: the caller is responsible
    # for passing max_length=0 so the tooltip shows the whole name, not the 24-char clip.
    long_title = "A" * 40
    groups = [[_pill("A", "U1", title=long_title)]]
    view = _row_view(groups)
    assert view._groups[0][0].title == long_title


def test_set_groups_registers_tooltip_rects_without_crashing():
    # Smoke test: set_groups calls _register_tooltips internally; must not raise.
    groups = [
        [_pill("E", "U1", title="Email"), _pill("C", "U2", title="Code")],
        [_pill("T", "U3", title="Terminal")],
    ]
    view = _row_view(groups)
    # Replace groups again — removeAllToolTips + re-add must not raise.
    view.set_groups([[_pill("X", "U4", title="Xcode")]])


class _FakeEvent:
    def __init__(self, reported_x=0.0, flags=0):
        self._reported_x = reported_x
        self._flags = flags

    def locationInWindow(self):  # noqa: N802
        from AppKit import NSMakePoint

        return NSMakePoint(self._reported_x, 11.0)

    def modifierFlags(self):  # noqa: N802
        return self._flags


def _fake_nsevent(*, buttons=1, flags=0, cursor=(0.0, 0.0)):
    class _FakeNSEvent:
        @staticmethod
        def pressedMouseButtons():  # noqa: N802
            return buttons

        @staticmethod
        def modifierFlags():  # noqa: N802
            return flags

        @staticmethod
        def mouseLocation():  # noqa: N802
            from AppKit import NSMakePoint

            return NSMakePoint(*cursor)

    return _FakeNSEvent


class _ScriptedPlacement:
    def __init__(self, *answers):
        self._answers = list(answers)
        self.forgotten = 0

    def resolve(self, _screen, _now, _waited):
        return self._answers.pop(0) if len(self._answers) > 1 else self._answers[0]

    def observe(self, _screen, _gap, _now, _width=None):
        return False

    def on_screen(self, _screen):
        return True

    def forget(self, _now):
        self.forgotten += 1

    def describe(self):
        return "scripted"


class _Timers:
    def __init__(self, clock):
        self._clock = clock
        self.pending = []

    def call_after(self, delay, callback):
        self.pending.append((self._clock[0] + delay, callback))

    def advance(self, seconds):
        end = self._clock[0] + seconds
        while True:
            due = [entry for entry in self.pending if entry[0] <= end + 1e-9]
            if not due:
                break
            entry = min(due, key=lambda item: item[0])
            self.pending.remove(entry)
            self._clock[0] = max(self._clock[0], entry[0])
            entry[1]()
        self._clock[0] = end


def _queued_timers(monkeypatch, view):
    from spacelabel.agent import menubar

    timers = _Timers(view._clock)
    monkeypatch.setattr(menubar, "_call_after", timers.call_after)
    return timers


def _two_pill_view(
    monkeypatch,
    *,
    mediated,
    cursor_x=None,
    buttons=1,
    live_flags=0,
    place=("live", 1258.0),
    in_menu_bar=True,
    key_age=None,
    cursor=(2300.0, 2141.0),
    real_geometry=False,
):
    from spacelabel.agent import menubar

    groups = [[_pill("E", "U1"), _pill("C", "U2")]]
    switched: list[tuple[str, str, int]] = []
    opened_menu: list[bool] = []
    view = _row_view(groups)
    view._menu_points = []

    def open_menu(by_pointer, point):
        opened_menu.append(by_pointer)
        view._menu_points.append(point)

    view.set_handlers(lambda u, d, i: switched.append((u, d, i)), open_menu)
    view.set_click_enabled(True)
    view._voice_over = False
    view._waits = []
    view._clock = [100.0]
    view._key_age = key_age
    view._recheck_frame_later = lambda _delay: None
    if not real_geometry:
        view._row_x_at = lambda *_place: cursor_x
        view._frame_row_x = lambda _point: None
        view._note_frame = lambda: None
        view._row_geometry = lambda: (118.0, 30.0, 0.0, 118.0)
        view.window = lambda: _FakeWindow()
        view._placement = _ScriptedPlacement(place)
        monkeypatch.setattr(menubar, "_screen_number_at", lambda _x, _y: 1)
        monkeypatch.setattr(menubar, "_in_menu_bar", lambda _x, _y: in_menu_bar)
    monkeypatch.setattr(menubar, "menu_bar_is_mediated", lambda: mediated)
    monkeypatch.setattr(
        menubar, "NSEvent", _fake_nsevent(buttons=buttons, flags=live_flags, cursor=cursor)
    )
    monkeypatch.setattr(menubar, "_monotonic", lambda: view._clock[0])
    monkeypatch.setattr(menubar, "_activation_key_age", lambda _now: view._key_age)
    monkeypatch.setattr(menubar, "_voice_over_running", lambda: view._voice_over)

    def run_now(delay, callback):
        view._waits.append(delay)
        view._clock[0] += delay
        callback()

    monkeypatch.setattr(menubar, "_call_after", run_now)
    monkeypatch.setattr(menubar, "_current_event", lambda: None)
    pills, _, _ = _pill_layout(groups, _ROW_H)
    centres = [x + width / 2 for x, width, _ in pills]
    return view, centres, switched, opened_menu


def test_row_x_for_cursor_inside_the_item_is_the_local_x():
    from spacelabel.agent.menubar import _row_x_for_cursor

    assert _row_x_for_cursor(19.0, 102.0, 2141.0, 2130.0, 30.0) == 19.0
    assert _row_x_for_cursor(0.0, 102.0, 2130.0, 2130.0, 30.0) == 0.0
    assert _row_x_for_cursor(102.0, 102.0, 2160.0, 2130.0, 30.0) == 102.0


def test_row_x_for_cursor_outside_the_item_is_none():
    from spacelabel.agent.menubar import _row_x_for_cursor

    assert _row_x_for_cursor(-0.5, 102.0, 2141.0, 2130.0, 30.0) is None
    assert _row_x_for_cursor(102.5, 102.0, 2141.0, 2130.0, 30.0) is None
    assert _row_x_for_cursor(19.0, 102.0, 2129.0, 2130.0, 30.0) is None
    assert _row_x_for_cursor(19.0, 102.0, 2161.0, 2130.0, 30.0) is None


def test_secondary_click_is_the_right_button_or_control():
    from AppKit import NSEventModifierFlagControl, NSEventModifierFlagShift

    from spacelabel.agent.menubar import _is_secondary_click

    assert not _is_secondary_click(1, 0)
    assert not _is_secondary_click(0, 0)
    assert not _is_secondary_click(1, NSEventModifierFlagShift)
    assert _is_secondary_click(2, 0)
    assert _is_secondary_click(3, 0)
    assert _is_secondary_click(1, NSEventModifierFlagControl)


def test_mediated_click_resolves_the_pill_under_the_cursor_not_the_reported_point(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == [("U2", "", 0)]
    assert opened_menu == []


def test_mediated_click_with_unmapped_cursor_opens_the_menu(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]


def test_mediated_click_with_control_held_opens_the_menu(monkeypatch):
    from AppKit import NSEventModifierFlagControl

    view, centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, live_flags=NSEventModifierFlagControl
    )
    view._row_x_at = lambda *_place: centres[0]

    view.mouseDown_(_FakeEvent())

    assert switched == []
    assert opened_menu == [True]


def test_mediated_click_with_control_on_the_event_opens_the_menu(monkeypatch):
    from AppKit import NSEventModifierFlagControl

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._row_x_at = lambda *_place: centres[0]

    view.mouseDown_(_FakeEvent(flags=NSEventModifierFlagControl))

    assert switched == []
    assert opened_menu == [True]


def test_mediated_click_with_the_secondary_button_opens_the_menu(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True, buttons=2)
    view._row_x_at = lambda *_place: centres[0]

    view.mouseDown_(_FakeEvent())

    assert switched == []
    assert opened_menu == [True]


def test_mediated_click_with_capture_off_opens_the_menu(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._row_x_at = lambda *_place: centres[0]
    view.set_click_enabled(False)

    view.mouseDown_(_FakeEvent())

    assert switched == []
    assert opened_menu == [False]


def test_unmediated_click_still_uses_the_reported_point(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=False)
    view._row_x_at = lambda *_place: centres[0]

    view.mouseDown_(_FakeEvent(reported_x=centres[1]))

    assert switched == [("U2", "", 0)]
    assert opened_menu == []


def test_status_button_action_opens_the_menu(monkeypatch):
    view, _centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)

    view.statusButtonPressed_(None)

    assert switched == []
    assert opened_menu == [False]


def test_menu_bar_is_mediated_probes_appkit_once(monkeypatch):
    from spacelabel.agent import menubar

    asked: list[str] = []

    class _FakeStatusItem:
        @staticmethod
        def instancesRespondToSelector_(selector):  # noqa: N802
            asked.append(selector)
            return True

    monkeypatch.setattr(menubar, "NSStatusItem", _FakeStatusItem)
    monkeypatch.setattr(menubar, "_mediated_menu_bar", None)

    assert menubar.menu_bar_is_mediated() is True
    assert menubar.menu_bar_is_mediated() is True
    assert asked == ["setExpandedInterfaceDelegate:"]


class _FakeFrame:
    def __init__(self, x, y, width, height):
        from types import SimpleNamespace

        self.origin = SimpleNamespace(x=x, y=y)
        self.size = SimpleNamespace(width=width, height=height)


class _FakeWindow:
    def __init__(self, origin_x=2311.0, screen=None, width=118.0):
        self._origin_x = origin_x
        self._screen = screen
        self._width = width

    def frame(self):
        return _FakeFrame(self._origin_x, 2130.0, self._width, 30.0)

    def screen(self):
        return self._screen if self._screen is not None else _numbered_screen(7, 0.0, 3840.0)

    def convertPointFromScreen_(self, point):  # noqa: N802
        from AppKit import NSMakePoint

        return NSMakePoint(point.x - self._origin_x, point.y - 2130.0)


class _FakeButton:
    def __init__(self, *, window=None):
        self.target = None
        self.action = None
        self._window = window

    def setTarget_(self, target):  # noqa: N802
        self.target = target

    def setAction_(self, action):  # noqa: N802
        self.action = action

    def setFrame_(self, _frame):  # noqa: N802
        pass

    def window(self):
        return self._window

    def addSubview_(self, _view):  # noqa: N802
        pass

    def bounds(self):
        return _FakeFrame(0.0, 0.0, 102.0, 22.0)


class _FakeStatusItemInstance:
    def __init__(self, button):
        self._button = button
        self.menu_calls: list[object] = []

    def button(self):
        return self._button

    def setMenu_(self, menu):  # noqa: N802
        self.menu_calls.append(menu)


class _FakeRow:
    def __init__(self):
        self.enabled = False
        self.removed = False

    def set_click_enabled(self, enabled):
        self.enabled = enabled

    def click_enabled(self):
        return self.enabled

    def removeFromSuperview(self):  # noqa: N802
        self.removed = True


class _FakeMenu:
    def __init__(self):
        self.popups: list[tuple[object, object, object]] = []

    def popUpMenuPositioningItem_atLocation_inView_(self, item, location, view):  # noqa: N802
        self.popups.append((item, location, view))


def _menu_bar_item(monkeypatch, *, mediated, window=None):
    from spacelabel.agent import menubar

    monkeypatch.setattr(menubar, "menu_bar_is_mediated", lambda: mediated)
    item = menubar.MenuBarItem.__new__(menubar.MenuBarItem)
    item._show_buttons_row = True
    item._item = _FakeStatusItemInstance(_FakeButton(window=window))
    item._menu = _FakeMenu()
    item._menu_attached = True
    item._row_view = _FakeRow()
    item._pill_switch_handler = None
    return item


def test_capture_on_a_mediated_menu_bar_detaches_the_menu(monkeypatch):
    item = _menu_bar_item(monkeypatch, mediated=True)
    row = item._row_view

    item.set_pills_clickable(True)

    assert item._item.menu_calls == [None]
    assert item._item.button().target is row
    assert item._item.button().action == "statusButtonPressed:"


def test_capture_off_reattaches_the_menu(monkeypatch):
    item = _menu_bar_item(monkeypatch, mediated=True)
    item.set_pills_clickable(True)

    item.set_pills_clickable(False)

    assert item._item.menu_calls == [None, item._menu]
    assert item._item.button().target is None
    assert item._item.button().action is None


def test_repeated_capture_updates_do_not_touch_the_menu_again(monkeypatch):
    item = _menu_bar_item(monkeypatch, mediated=True)

    item.set_pills_clickable(True)
    item.set_pills_clickable(True)
    item.set_pills_clickable(True)

    assert item._item.menu_calls == [None]


def test_capture_on_an_unmediated_menu_bar_keeps_the_menu(monkeypatch):
    item = _menu_bar_item(monkeypatch, mediated=False)

    item.set_pills_clickable(True)

    assert item._row_view.enabled is True
    assert item._item.menu_calls == []
    assert item._item.button().action is None


def test_removing_the_row_reattaches_the_menu(monkeypatch):
    item = _menu_bar_item(monkeypatch, mediated=True)
    row = item._row_view
    item.set_pills_clickable(True)

    item.set_show_buttons_row(False)

    assert row.removed is True
    assert item._item.menu_calls == [None, item._menu]
    assert item._item.button().target is None


def test_pointer_press_is_the_held_left_button():
    from spacelabel.agent.menubar import _is_pointer_press

    assert _is_pointer_press(1)
    assert _is_pointer_press(3)
    assert not _is_pointer_press(0)
    assert not _is_pointer_press(2)


def test_a_click_delivered_after_the_button_was_released_still_switches(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True, buttons=0)
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == [("U2", "", 0)]
    assert opened_menu == []


def test_an_activation_with_the_pointer_outside_the_menu_bar_opens_the_menu_at_the_item(
    monkeypatch,
):
    view, centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, buttons=0, in_menu_bar=False
    )
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [False]
    assert view._waits == []


def test_a_keyboard_activation_with_the_pointer_resting_on_a_pill_opens_the_menu(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, buttons=0, key_age=0.024
    )
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [False]
    assert view._waits == []


def test_a_held_button_outranks_a_key_pressed_just_before(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, buttons=1, key_age=0.1
    )
    view._row_x_at = lambda *_place: centres[0]

    view.mouseDown_(_FakeEvent(reported_x=centres[1]))

    assert switched == [("U1", "", 0)]
    assert opened_menu == []


def test_mediated_click_waits_for_the_item_window_then_places_the_click(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._placement = _ScriptedPlacement(("wait", None), ("live", 1258.0))
    view._row_x_at = lambda *_place: centres[1]
    pending: list[tuple[float, object]] = []
    monkeypatch.setattr(menubar, "_call_after", lambda delay, cb: pending.append((delay, cb)))

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == []
    [(delay, callback)] = pending
    assert delay == menubar._FRAME_POLL_SECONDS

    callback()

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []
    assert len(pending) == 1


def test_mediated_click_on_a_display_never_seen_gives_up_and_opens_the_menu(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._placement = menubar._ItemPlacement()
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]
    assert sum(view._waits) >= menubar._FRAME_SETTLE_DEADLINE
    assert sum(view._waits) < menubar._FRAME_SETTLE_DEADLINE + 2 * menubar._FRAME_POLL_SECONDS


def test_mediated_click_uses_the_remembered_distance_when_the_window_stays_away(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._placement = menubar._ItemPlacement()
    view._placement.observe(1, 1258.0, 10.0)
    view._placement.observe(1, 1258.0, 11.0)
    view._placement.observe(2, 1290.0, 50.0)
    used: list[tuple[int, float]] = []

    def row_x_at(_point, screen, gap):
        used.append((screen, gap))
        return centres[1]

    view._row_x_at = row_x_at

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []
    assert used == [(1, 1258.0)]
    assert menubar._FRAME_WAIT_SECONDS <= sum(view._waits) < menubar._FRAME_SETTLE_DEADLINE


def test_mediated_click_in_the_item_padding_opens_the_menu_without_waiting(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]
    assert view._waits == []


def test_mediated_right_click_opens_the_menu_at_once_wherever_the_item_window_is(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, buttons=0, place=("wait", None)
    )
    view._row_x_at = lambda *_place: centres[0]

    view.rightMouseDown_(_FakeEvent())
    view._row_x_at = lambda *_place: None
    view.rightMouseDown_(_FakeEvent())

    assert switched == []
    assert opened_menu == [True, True]
    assert view._waits == []


def test_menu_anchor_is_the_pointer_when_it_is_on_the_item():
    from spacelabel.agent.menubar import _menu_anchor

    frame = (2311.0, 2130.0, 118.0, 30.0)
    assert _menu_anchor(2400.0, 2141.0, *frame, None) == (2400.0, 2130.0)
    assert _menu_anchor(2311.0, 2130.0, *frame, None) == (2311.0, 2130.0)
    assert _menu_anchor(2429.0, 2160.0, *frame, 900.0) == (2429.0, 2130.0)


def test_menu_anchor_is_the_item_edge_when_the_pointer_is_elsewhere():
    from spacelabel.agent.menubar import _menu_anchor

    frame = (2311.0, 2130.0, 118.0, 30.0)
    assert _menu_anchor(2300.0, 2141.0, *frame, None) == (2311.0, 2130.0)
    assert _menu_anchor(2430.0, 2141.0, *frame, None) == (2311.0, 2130.0)
    assert _menu_anchor(2400.0, 2100.0, *frame, None) == (2311.0, 2130.0)
    assert _menu_anchor(2400.0, 2161.0, *frame, None) == (2311.0, 2130.0)


def test_menu_anchor_follows_a_pointer_click_made_off_the_item_frame():
    from spacelabel.agent.menubar import _menu_anchor

    frame = (2311.0, 2130.0, 118.0, 30.0)
    assert _menu_anchor(-700.0, 1075.0, *frame, 1050.0) == (-700.0, 1050.0)


def test_bar_bottom_is_below_the_menu_bar_even_when_it_auto_hides():
    from spacelabel.agent.menubar import _bar_bottom

    assert _bar_bottom(2160.0, 2130.0, 24.0) == 2130.0
    assert _bar_bottom(2160.0, 2160.0, 24.0) == 2136.0
    assert _bar_bottom(1117.0, 1079.0, 24.0) == 1079.0


class _FakeNSScreen:
    def __init__(self, frame, visible, number=7):
        self._frame = frame
        self._visible = visible
        self._number = number

    def frame(self):
        return self._frame

    def visibleFrame(self):  # noqa: N802
        return self._visible

    def localizedName(self):  # noqa: N802
        return f"Fake Display {self._number}"

    def deviceDescription(self):  # noqa: N802
        return {"NSScreenNumber": self._number}


def _numbered_screen(number, x, width):
    return _FakeNSScreen(
        _FakeFrame(x, 0.0, width, 2160.0), _FakeFrame(x, 0.0, width, 2130.0), number
    )


def _fake_screens(monkeypatch, *screens):
    from spacelabel.agent import menubar

    class _Screens:
        @staticmethod
        def screens():
            return list(screens)

    class _Bar:
        @staticmethod
        def systemStatusBar():  # noqa: N802
            return _Bar

        @staticmethod
        def thickness():
            return 24.0

    monkeypatch.setattr(menubar, "NSScreen", _Screens)
    monkeypatch.setattr(menubar, "NSStatusBar", _Bar)


def test_menu_bar_bottom_is_read_from_the_screen_under_the_point(monkeypatch):
    from spacelabel.agent.menubar import _menu_bar_bottom_at

    _fake_screens(
        monkeypatch,
        _FakeNSScreen(_FakeFrame(0.0, 0.0, 3840.0, 2160.0), _FakeFrame(0.0, 0.0, 3840.0, 2130.0)),
        _FakeNSScreen(
            _FakeFrame(-1920.0, 0.0, 1920.0, 1080.0), _FakeFrame(-1920.0, 0.0, 1920.0, 1050.0)
        ),
    )

    assert _menu_bar_bottom_at(2400.0, 2141.0) == 2130.0
    assert _menu_bar_bottom_at(-700.0, 1075.0) == 1050.0
    assert _menu_bar_bottom_at(9000.0, 9000.0) is None


def test_pop_up_by_pointer_with_a_frame_on_another_display_opens_under_the_pointer(monkeypatch):
    from spacelabel.agent import menubar

    item = _menu_bar_item(monkeypatch, mediated=True, window=_FakeWindow())
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(cursor=(-700.0, 1075.0)))
    _fake_screens(
        monkeypatch,
        _FakeNSScreen(
            _FakeFrame(-1920.0, 0.0, 1920.0, 1080.0), _FakeFrame(-1920.0, 0.0, 1920.0, 1050.0)
        ),
    )

    item._pop_up_menu(True)

    [(_positioning_item, location, view)] = item._menu.popups
    assert view is None
    assert (location.x, location.y) == (-700.0, 1046.0)


def test_pop_up_without_a_pointer_click_stays_at_the_item(monkeypatch):
    from spacelabel.agent import menubar

    item = _menu_bar_item(monkeypatch, mediated=True, window=_FakeWindow())
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(cursor=(-700.0, 1075.0)))

    item._pop_up_menu(False)

    [(_positioning_item, location, _view)] = item._menu.popups
    assert (location.x, location.y) == (2311.0, 2126.0)


def test_pop_up_on_a_mediated_menu_bar_opens_under_the_pointer(monkeypatch):
    from spacelabel.agent import menubar

    item = _menu_bar_item(monkeypatch, mediated=True, window=_FakeWindow())
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(cursor=(2400.0, 2141.0)))

    item._pop_up_menu()

    [(positioning_item, location, view)] = item._menu.popups
    assert positioning_item is None
    assert view is None
    assert (location.x, location.y) == (2400.0, 2126.0)


def test_pop_up_with_the_pointer_off_the_item_opens_at_the_item_edge(monkeypatch):
    from spacelabel.agent import menubar

    item = _menu_bar_item(monkeypatch, mediated=True, window=_FakeWindow())
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(cursor=(900.0, 500.0)))

    item._pop_up_menu()

    [(_positioning_item, location, view)] = item._menu.popups
    assert view is None
    assert (location.x, location.y) == (2311.0, 2126.0)


def test_pop_up_on_an_unmediated_menu_bar_anchors_in_the_button(monkeypatch):
    item = _menu_bar_item(monkeypatch, mediated=False, window=_FakeWindow())

    item._pop_up_menu()

    [(_positioning_item, location, view)] = item._menu.popups
    assert view is item._item.button()
    assert (location.x, location.y) == (0.0, 26.0)


def _real_cursor_view(monkeypatch, *, window, pill, cursor_y=2141.0, origin_x=2311.0):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, real_geometry=True
    )
    screen = window.screen() if window is not None else _numbered_screen(7, 0.0, 3840.0)
    _fake_screens(monkeypatch, screen)
    view.window = lambda: window
    cursor = (origin_x + centres[pill], cursor_y)
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(cursor=cursor))
    return view, centres, switched, opened_menu


@pytest.mark.parametrize("origin_x", [2311.0, -1200.0])
def test_mediated_click_maps_the_screen_pointer_to_the_pill_under_it(monkeypatch, origin_x):
    screen = _numbered_screen(
        7, 0.0 if origin_x > 0 else -1920.0, 3840.0 if origin_x > 0 else 1920.0
    )
    view, centres, switched, opened_menu = _real_cursor_view(
        monkeypatch, window=_FakeWindow(origin_x, screen), pill=1, origin_x=origin_x
    )

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == [("U2", "", 0)]
    assert opened_menu == []


def test_mediated_click_with_the_pointer_above_or_below_the_item_opens_the_menu(monkeypatch):
    view, centres, switched, opened_menu = _real_cursor_view(
        monkeypatch, window=_FakeWindow(), pill=1, cursor_y=2100.0
    )

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]


def test_mediated_click_on_a_view_without_a_window_opens_the_menu(monkeypatch):
    view, centres, switched, opened_menu = _real_cursor_view(monkeypatch, window=None, pill=1)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]


def test_click_enabled_on_the_real_row_view_follows_the_setter():
    view = _row_view([[_pill("E", "U1")]])
    assert view.click_enabled() is False

    view.set_click_enabled(True)

    assert view.click_enabled() is True


def test_row_view_answers_the_status_button_selector():
    from spacelabel.agent import menubar

    assert _row_view([]).respondsToSelector_(menubar._STATUS_BUTTON_ACTION)


def test_new_menu_bar_item_detaches_its_menu_when_pills_become_clickable(monkeypatch):
    from spacelabel.agent import menubar

    status = _FakeStatusItemInstance(_FakeButton())

    class _FakeStatusBar:
        @staticmethod
        def systemStatusBar():  # noqa: N802
            return _FakeStatusBar

        @staticmethod
        def statusItemWithLength_(_length):  # noqa: N802
            return status

    monkeypatch.setattr(menubar, "NSStatusBar", _FakeStatusBar)
    monkeypatch.setattr(menubar, "menu_bar_is_mediated", lambda: True)

    item = menubar.MenuBarItem(show_buttons_row=True)
    item.set_pills_clickable(True)

    assert status.menu_calls == [item._menu, None]


def test_right_mouse_down_on_a_pill_opens_the_menu_without_switching(monkeypatch):
    view, _centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)

    view.rightMouseDown_(_FakeEvent())

    assert switched == []
    assert opened_menu == [True]


def test_mediated_click_still_switches_with_debug_logging_on(monkeypatch, caplog):
    import logging

    view, centres, switched, opened_menu = _real_cursor_view(
        monkeypatch, window=_FakeWindow(), pill=1
    )

    with caplog.at_level(logging.DEBUG, logger="spacelabel"):
        view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == [("U2", "", 0)]
    assert opened_menu == []


def test_log_environment_runs_with_debug_logging_on(monkeypatch, caplog):
    import logging

    from spacelabel.agent import app, menubar
    from spacelabel.platform import switching

    asked: list[str] = []
    monkeypatch.setattr(menubar, "menu_bar_is_mediated", lambda: True)
    monkeypatch.setattr(switching, "code_signature_hash", lambda: "cdhash")
    monkeypatch.setattr(switching, "trust_report", lambda: asked.append("trust") or {})

    with caplog.at_level(logging.DEBUG, logger="spacelabel"):
        app._log_environment()

    assert asked == ["trust"]


def test_pill_click_with_debug_logging_on_reaches_the_accessibility_check(monkeypatch, caplog):
    import logging

    from spacelabel.agent.app import AppDelegate
    from spacelabel.model import Space
    from spacelabel.platform import cgs, switching

    reasons: list[str] = []
    space = Space(uuid="U1", display_uuid="D1", id64=7)
    monkeypatch.setattr(cgs, "enumerate_spaces", lambda **_kwargs: [space])
    monkeypatch.setattr(switching, "trust_report", lambda: {})
    monkeypatch.setattr(switching, "has_override_permission_model", lambda: False)
    monkeypatch.setattr(switching, "accessibility_trusted", lambda *, prompt=False: False)
    delegate = AppDelegate.alloc().initWithConfigPath_(None)
    monkeypatch.setattr(delegate, "_accessibility_reason", lambda: "no grant")
    monkeypatch.setattr(
        delegate,
        "_disable_click_to_switch",
        lambda reason, *, settings_url=None: reasons.append(reason),
    )

    with caplog.at_level(logging.DEBUG, logger="spacelabel"):
        delegate._on_pill_clicked("U1", "D1", 0)

    assert reasons == ["no grant"]


@pytest.mark.parametrize(
    ("case", "held", "key_age", "since", "moved", "in_bar", "expected"),
    [
        ("click delivered late after a display change", False, None, 13.0, 1500.0, True, "pointer"),
        ("first press of a tap", True, None, 5.0, 40.0, True, "pointer"),
        ("second press of a tap, 57 ms on", False, None, 0.057, 0.0, True, "echo"),
        ("second press of a tap, 98 ms on", False, None, 0.098, 0.0, True, "echo"),
        ("Return on the focused row, pointer on a pill", False, 0.024, 46.0, 0.0, True, "keyboard"),
        ("fast click on the next pill, button held", True, None, 0.12, 22.0, True, "pointer"),
        ("fast click on the next pill, button released", False, None, 0.12, 22.0, True, "pointer"),
        ("fast second click on the same pill, button held", True, None, 0.12, 0.0, True, "pointer"),
        ("first activation ever", False, None, None, None, True, "pointer"),
        ("held button right after a key", True, 0.05, 30.0, 300.0, True, "pointer"),
        (
            "press with the pointer away from any menu bar",
            False,
            None,
            30.0,
            300.0,
            False,
            "keyboard",
        ),
        ("same spot after the echo window", False, None, 0.25, 0.0, True, "pointer"),
        ("a key pressed too long ago to be the cause", False, 0.5, 30.0, 0.0, True, "pointer"),
        ("echo window edge", False, None, 0.2, 3.0, True, "echo"),
        ("moved just past the echo distance", False, None, 0.1, 3.5, True, "pointer"),
    ],
)
def test_classify_activation(case, held, key_age, since, moved, in_bar, expected):
    from spacelabel.agent.menubar import _classify_activation

    assert _classify_activation(held, key_age, since, moved, in_bar) == expected, case


def test_only_return_and_space_count_as_activation_keys(monkeypatch):
    from spacelabel.agent import menubar

    clock = [50.0]
    monkeypatch.setattr(menubar, "_monotonic", lambda: clock[0])
    monkeypatch.setattr(menubar, "_activation_key_at", None)

    menubar.note_key_down(0x35)
    assert menubar._activation_key_age(50.0) is None

    menubar.note_key_down(0x24)
    assert menubar._activation_key_age(50.25) == 0.25

    clock[0] = 60.0
    menubar.note_key_down(0x31)
    assert menubar._activation_key_age(60.0) == 0.0


class _FakeKeyEvent:
    def __init__(self, kind, key_code):
        self._kind = kind
        self._key_code = key_code

    def type(self):
        return self._kind

    def keyCode(self):  # noqa: N802
        if self._kind != 10:
            raise AssertionError("keyCode is only valid on key events")
        return self._key_code


def test_only_key_down_events_are_noted(monkeypatch):
    from spacelabel.agent import menubar

    noted: list[int] = []
    monkeypatch.setattr(menubar, "note_key_down", noted.append)

    menubar._note_event(_FakeKeyEvent(1, 0x24))
    menubar._note_event(_FakeKeyEvent(11, 0x24))
    menubar._note_event(_FakeKeyEvent(10, 0x24))

    assert noted == [0x24]


def test_the_application_class_overrides_event_dispatch():
    from AppKit import NSApplication

    from spacelabel.agent import menubar

    assert issubclass(menubar.KeyNotingApplication, NSApplication)
    assert "sendEvent_" in menubar.KeyNotingApplication.__dict__
    assert menubar.key_noting_installed() is isinstance(
        NSApplication.sharedApplication(), menubar.KeyNotingApplication
    )


_LEFT = (0.0, 0.0, 3840.0, 2160.0)


def test_row_x_on_screen_places_the_item_by_its_distance_from_the_right_edge():
    from spacelabel.agent.menubar import _row_x_on_screen

    pointer = (2327.1, 2145.0)

    assert _row_x_on_screen(pointer, _LEFT, 1258.0, (338.0, 30.0), 0.0, 338.0) == pytest.approx(
        83.1
    )
    assert _row_x_on_screen(pointer, _LEFT, 1290.0, (338.0, 30.0), 0.0, 338.0) == pytest.approx(
        115.1
    )
    assert _row_x_on_screen(pointer, _LEFT, 1258.0, (338.0, 30.0), 4.0, 330.0) == pytest.approx(
        79.1
    )
    assert _row_x_on_screen((2327.1, 2100.0), _LEFT, 1258.0, (338.0, 30.0), 0.0, 338.0) is None
    assert _row_x_on_screen((2200.0, 2145.0), _LEFT, 1258.0, (338.0, 30.0), 0.0, 338.0) is None


def _learned(placement, screen, gap, at):
    placement.observe(screen, gap, at)
    placement.observe(screen, gap, at + 2.1)


def test_placement_believes_a_frame_once_it_has_stayed_put():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()

    assert placement.resolve(2, 0.0, 0.0) == ("wait", None)
    assert placement.observe(2, 1290.0, 1.0) is True
    assert placement.settles_in(1.0) == pytest.approx(0.15)
    assert placement.resolve(2, 1.1, 0.1) == ("wait", None)
    assert placement.observe(2, 1290.2, 1.2) is False
    assert placement.settles_in(1.2) is None
    assert placement.resolve(2, 1.2, 0.2) == ("live", 1290.0)
    assert placement.resolve(None, 2.0, 0.0) == ("unknown", None)


def test_placement_never_learns_a_position_the_window_only_passed_through():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    placement.observe(3, 0.0, 1.0)
    placement.observe(3, 1266.0, 1.077)

    assert placement.resolve(3, 1.1, 0.023) == ("wait", None)
    assert placement.resolve(3, 1.23, 0.153) == ("live", 1266.0)
    placement.observe(3, 1266.0, 1.3)
    assert "learned={3: 1266.0}" in placement.describe()


def test_placement_does_not_believe_a_frame_that_only_carries_the_old_distance():
    from spacelabel.agent import menubar
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 2, 1290.0, 1.0)

    assert placement.observe(1, 1290.0, 10.0) is True
    assert placement.live_is_true(10.2) is False
    assert placement.settles_in(10.0) == pytest.approx(menubar._CARRIED_SETTLE_SECONDS)
    assert placement.resolve(1, 10.1, 0.1) == ("wait", None)

    assert placement.observe(1, 1258.0, 10.2) is True
    assert placement.resolve(1, 10.3, 0.3) == ("wait", None)
    assert placement.resolve(1, 10.35, 0.35) == ("live", 1258.0)
    assert placement.resolve(2, 10.35, 0.3) == ("remembered", 1290.0)


def test_placement_never_answers_from_memory_for_the_display_the_window_is_on():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 1, 1258.0, 1.0)
    _learned(placement, 2, 1290.0, 10.0)
    placement.observe(1, 1290.0, 20.0)

    assert placement.resolve(1, 20.0, 0.0) == ("wait", None)
    assert placement.resolve(1, 20.3, 0.3) == ("wait", None)
    assert placement.resolve(1, 20.59, 0.59) == ("wait", None)
    assert placement.resolve(1, 20.6, 0.6) == ("unknown", None)

    assert placement.resolve(1, 22.0, 0.0) == ("live", 1290.0)
    placement.observe(1, 1290.0, 22.0)
    assert "1: 1290.0" in placement.describe()


def test_placement_believes_a_carried_frame_at_once_when_it_matches_what_was_learned():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 2, 1290.0, 1.0)
    placement.observe(1, 1290.0, 10.0)

    assert placement.resolve(1, 10.5, 0.5) == ("wait", None)
    assert placement.resolve(1, 10.6, 0.6) == ("unknown", None)

    placement.observe(1, 1290.0, 12.1)
    placement.observe(2, 1290.0, 20.0)
    assert placement.resolve(2, 20.0, 0.0) == ("live", 1290.0)
    placement.observe(1, 1290.0, 30.0)
    assert placement.resolve(1, 30.0, 0.0) == ("live", 1290.0)


def test_a_drift_seen_on_one_display_drops_what_was_learned_about_the_others():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 2, 1290.0, 1.0)
    _learned(placement, 1, 1290.0, 10.0)
    assert "learned={1: 1290.0, 2: 1290.0}" in placement.describe()

    placement.observe(1, 1314.0, 20.0)
    assert "learned={}" in placement.describe()
    placement.observe(1, 1314.0, 20.2)
    assert "learned={1: 1314.0}" in placement.describe()

    placement.observe(2, 1314.0, 30.0)
    assert placement.resolve(2, 30.0, 0.0) == ("wait", None)
    assert placement.resolve(2, 30.6, 0.6) == ("unknown", None)
    assert placement.resolve(1, 30.3, 0.3) == ("remembered", 1314.0)


def test_a_drift_right_after_a_correction_still_drops_what_was_learned():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 1, 1258.0, 1.0)
    _learned(placement, 2, 1290.0, 10.0)
    placement.observe(1, 1290.0, 20.0)
    placement.observe(1, 1258.0, 20.1)
    placement.observe(1, 1282.0, 20.2)

    assert "learned={}" in placement.describe()
    placement.observe(1, 1282.0, 20.4)
    assert "learned={1: 1282.0}" in placement.describe()
    assert placement.resolve(2, 20.7, 0.3) == ("wait", None)
    assert placement.resolve(2, 21.0, 0.6) == ("unknown", None)


def test_a_carried_frame_that_matched_what_was_learned_and_then_moves_drops_it():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 2, 1290.0, 1.0)
    _learned(placement, 1, 1290.0, 10.0)
    placement.observe(2, 1290.0, 20.0)
    assert placement.resolve(2, 20.0, 0.0) == ("live", 1290.0)

    placement.observe(2, 1314.0, 20.1)

    assert "learned={}" in placement.describe()
    assert placement.resolve(2, 20.2, 0.2) == ("wait", None)
    assert placement.resolve(2, 20.3, 0.3) == ("live", 1314.0)
    assert placement.resolve(1, 20.5, 0.5) == ("wait", None)


def test_a_carried_frame_believed_for_lack_of_a_correction_replaces_what_was_learned():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 1, 1258.0, 1.0)
    _learned(placement, 2, 1290.0, 10.0)
    _learned(placement, 1, 1258.0, 20.0)
    placement.observe(2, 1258.0, 30.0)
    assert "learned={1: 1258.0, 2: 1290.0}" in placement.describe()

    placement.observe(2, 1258.0, 32.1)

    assert "learned={2: 1258.0}" in placement.describe()


def test_a_gap_that_changes_with_the_item_width_is_a_guess_until_it_is_corrected():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    placement.observe(1, 1258.0, 1.0, 338.0)
    placement.observe(1, 1258.0, 1.2, 338.0)
    placement.observe(2, 1290.0, 5.0, 338.0)
    placement.observe(2, 1290.0, 7.1, 338.0)
    placement.observe(1, 1290.0, 8.0, 338.0)
    placement.observe(1, 1258.0, 8.1, 338.0)
    placement.observe(1, 1258.0, 8.3, 338.0)
    assert "learned={1: 1258.0, 2: 1290.0}" in placement.describe()

    assert placement.observe(1, 1235.5, 10.0, 360.5) is True
    assert "learned={1: 1258.0, 2: 1290.0}" in placement.describe()
    assert placement.resolve(1, 10.2, 0.15) == ("wait", None)
    assert placement.resolve(1, 10.6, 0.55) == ("wait", None)
    assert placement.resolve(1, 10.65, 0.6) == ("unknown", None)

    assert placement.observe(1, 1258.0, 10.7, 360.5) is True
    assert placement.resolve(1, 10.8, 0.1) == ("wait", None)
    assert placement.resolve(1, 10.85, 0.15) == ("live", 1258.0)
    assert placement.resolve(2, 10.85, 0.3) == ("remembered", 1290.0)


def test_a_width_change_that_leaves_the_gap_alone_changes_nothing():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    placement.observe(1, 1258.0, 1.0, 338.0)
    placement.observe(1, 1258.0, 1.2, 338.0)

    assert placement.observe(1, 1258.0, 5.0, 360.5) is False
    assert placement.resolve(1, 5.0, 0.0) == ("live", 1258.0)
    assert placement.observe(1, 1282.0, 9.0, 360.5) is True
    assert "learned={}" in placement.describe()


def test_the_correction_of_a_carried_frame_is_not_taken_for_a_drift():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 2, 1290.0, 1.0)
    placement.observe(1, 1290.0, 10.0)
    placement.observe(1, 1258.0, 10.11)

    assert "learned={2: 1290.0}" in placement.describe()
    placement.observe(1, 1258.0, 10.3)
    assert "learned={1: 1258.0, 2: 1290.0}" in placement.describe()


def test_placement_gives_up_on_a_display_it_knows_nothing_about():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 2, 1290.0, 1.0)

    assert placement.resolve(1, 5.0, 0.3) == ("wait", None)
    assert placement.resolve(1, 5.3, 0.6) == ("unknown", None)


def test_placement_stops_waiting_for_a_frame_that_never_stays_put():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 1, 1258.0, 1.0)
    for step in range(7):
        placement.observe(1, 1300.0 + step, 10.0 + step * 0.1)

    assert placement.resolve(1, 10.55, 0.55) == ("wait", None)
    assert placement.resolve(1, 10.6, 0.6) == ("unknown", None)


def test_placement_forgets_what_it_learned_but_keeps_a_frame_that_never_changed_display():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 1, 1258.0, 1.0)

    placement.forget(5.0)

    assert "learned={}" in placement.describe()
    assert placement.resolve(1, 5.0, 0.0) == ("live", 1258.0)
    assert placement.resolve(2, 5.0, 0.6) == ("unknown", None)


def test_forgetting_restarts_the_wait_for_a_frame_that_came_from_another_display():
    from spacelabel.agent.menubar import _ItemPlacement

    placement = _ItemPlacement()
    _learned(placement, 1, 1258.0, 1.0)
    _learned(placement, 2, 1290.0, 10.0)
    assert placement.resolve(2, 20.0, 0.0) == ("live", 1290.0)

    placement.forget(20.0)

    assert placement.resolve(2, 20.0, 0.0) == ("wait", None)
    assert placement.resolve(2, 21.9, 0.0) == ("wait", None)
    assert placement.resolve(2, 22.0, 0.0) == ("live", 1290.0)
    assert placement.resolve(1, 20.0, 0.6) == ("unknown", None)


def test_a_tap_delivered_as_two_presses_switches_once_and_opens_no_menu(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))
    view._clock[0] += 0.057
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=0, cursor=(2300.0, 2141.0)))
    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []


def test_two_quick_clicks_on_different_pills_both_switch(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._row_x_at = lambda *_place: centres[0]

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))
    view._clock[0] += 0.12
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=0, cursor=(2322.0, 2141.0)))
    view._row_x_at = lambda *_place: centres[1]
    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U1", "U2"]
    assert opened_menu == []


def test_a_keyboard_activation_after_a_pill_click_opens_the_menu(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))
    view._clock[0] += 0.5
    view._key_age = 0.024
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=0, cursor=(2300.0, 2141.0)))
    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == [False]


def test_an_activation_right_after_a_menu_closes_at_the_same_spot_is_ignored(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True, buttons=0)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))
    view._clock[0] += 0.06
    view._row_x_at = lambda *_place: centres[1]
    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]


def test_an_activation_after_a_menu_item_was_chosen_far_from_the_click_is_ignored(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))
    assert opened_menu == [True]
    assert view._menu_points == [(2300.0, 2141.0)]

    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=0, cursor=(2350.0, 2000.0)))
    view._open_menu(True, (2300.0, 2141.0))
    view._clock[0] += 0.05
    view._row_x_at = lambda *_place: centres[1]
    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True, True]


def test_a_change_of_display_layout_forgets_the_learned_distances(monkeypatch):
    view, _centres, _switched, _opened_menu = _two_pill_view(monkeypatch, mediated=True)

    view.screensChanged_(None)

    assert view._placement.forgotten == 1


_LEFT_SCREEN = _numbered_screen(1, 0.0, 3840.0)
_RIGHT_SCREEN = _numbered_screen(2, 3840.0, 1890.0)


class _HoppingWindow:
    def __init__(self, clock, *steps):
        self._clock = clock
        self._steps = steps

    def _step(self):
        current = self._steps[0]
        for step in self._steps:
            if step[0] <= self._clock[0]:
                current = step
        return current

    def frame(self):
        return _FakeFrame(self._step()[1], 2130.0, 338.0, 30.0)

    def screen(self):
        return self._step()[2]

    def convertPointFromScreen_(self, point):  # noqa: N802
        from AppKit import NSMakePoint

        return NSMakePoint(point.x - self._step()[1], point.y - 2130.0)


def _hopping_view(monkeypatch, *steps, pointer_origin):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, real_geometry=True, buttons=0
    )
    _fake_screens(monkeypatch, _LEFT_SCREEN, _RIGHT_SCREEN)
    window = _HoppingWindow(view._clock, *steps)
    view.window = lambda: window
    cursor = (pointer_origin + centres[1], 2145.0)
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=0, cursor=cursor))
    return view, centres, switched, opened_menu


def _note_at(view, *times):
    for at in times:
        view._clock[0] = at
        view.itemWindowMoved_(None)
    view._clock[0] = 100.0


def test_a_click_that_overtakes_the_true_frame_waits_for_it(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _hopping_view(
        monkeypatch,
        (0.0, 4102.0, _RIGHT_SCREEN),
        (100.0, 2212.0, _LEFT_SCREEN),
        (100.1, 2244.0, _LEFT_SCREEN),
        pointer_origin=2244.0,
    )
    _note_at(view, 98.0, 99.0)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []
    assert sum(view._waits) >= 0.1 + menubar._FRAME_QUIET_SECONDS
    assert sum(view._waits) < menubar._CARRIED_SETTLE_SECONDS


def test_a_click_opens_the_menu_when_the_carried_frame_is_never_corrected(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _hopping_view(
        monkeypatch,
        (0.0, 2244.0, _LEFT_SCREEN),
        (95.0, 4102.0, _RIGHT_SCREEN),
        (100.0, 2212.0, _LEFT_SCREEN),
        pointer_origin=2244.0,
    )
    _note_at(view, 90.0, 93.0, 95.0, 96.0)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]
    assert menubar._FRAME_SETTLE_DEADLINE <= sum(view._waits) < menubar._CARRIED_SETTLE_SECONDS


def test_a_click_on_the_display_the_window_never_left_is_placed_at_once(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _hopping_view(
        monkeypatch, (0.0, 2244.0, _LEFT_SCREEN), pointer_origin=2244.0
    )
    _note_at(view, 90.0)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []
    assert view._waits == [menubar._FRAME_POLL_SECONDS]


def test_a_click_while_the_window_is_still_on_the_other_display_uses_what_was_learned(
    monkeypatch,
):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _hopping_view(
        monkeypatch,
        (0.0, 2244.0, _LEFT_SCREEN),
        (95.0, 4102.0, _RIGHT_SCREEN),
        pointer_origin=2244.0,
    )
    _note_at(view, 90.0, 91.0)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []
    assert menubar._FRAME_WAIT_SECONDS <= sum(view._waits) < menubar._FRAME_SETTLE_DEADLINE


def test_a_moved_item_window_is_read_again_once_it_should_have_settled(monkeypatch):
    from spacelabel.agent import menubar

    view, _centres, _switched, _opened_menu = _hopping_view(
        monkeypatch, (0.0, 4102.0, _RIGHT_SCREEN), pointer_origin=4102.0
    )
    del view._recheck_frame_later

    view.itemWindowMoved_(None)

    assert view._waits == [
        pytest.approx(menubar._FRAME_QUIET_SECONDS + menubar._FRAME_POLL_SECONDS)
    ]
    assert "learned={2: 1290.0}" in view._placement.describe()

    view.itemWindowMoved_(None)
    assert len(view._waits) == 1


def test_noting_the_frame_without_a_window_or_a_screen_does_nothing(monkeypatch):
    from spacelabel.agent import menubar

    view, _centres, _switched, _opened_menu = _two_pill_view(
        monkeypatch, mediated=True, real_geometry=True
    )
    view._note_frame()

    class _Offscreen(_FakeWindow):
        def screen(self):
            return None

    view.window = lambda: _Offscreen()
    view._note_frame()
    view.window = lambda: _FakeWindow(width=0.0)
    view._note_frame()

    assert view._placement.resolve(7, 100.0, menubar._FRAME_SETTLE_DEADLINE) == ("unknown", None)


def _waiting_click_view(monkeypatch, **kwargs):
    view, centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, place=("wait", None), **kwargs
    )
    view._row_x_at = lambda click, _screen, _gap: (
        centres[0] if click.point[0] < 2310.0 else centres[1]
    )
    return view, centres, switched, opened_menu, _queued_timers(monkeypatch, view)


def _window_settles(view):
    view._placement = _ScriptedPlacement(("live", 1258.0))


def test_a_newer_click_replaces_one_still_waiting_for_the_item_window(monkeypatch):
    from spacelabel.agent import menubar

    view, _centres, switched, opened_menu, timers = _waiting_click_view(monkeypatch)

    view.mouseDown_(_FakeEvent())
    timers.advance(0.3)
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=1, cursor=(2322.0, 2141.0)))
    view.mouseDown_(_FakeEvent())
    _window_settles(view)
    timers.advance(1.0)

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []
    assert timers.pending == []


def test_a_secondary_click_cancels_a_click_still_waiting(monkeypatch):
    view, _centres, switched, opened_menu, timers = _waiting_click_view(monkeypatch)

    view.mouseDown_(_FakeEvent())
    timers.advance(0.1)
    view.rightMouseDown_(_FakeEvent())
    _window_settles(view)
    timers.advance(1.0)

    assert switched == []
    assert opened_menu == [True]
    assert timers.pending == []


def test_a_keyboard_activation_cancels_a_click_still_waiting(monkeypatch):
    from spacelabel.agent import menubar

    view, _centres, switched, opened_menu, timers = _waiting_click_view(monkeypatch)

    view.mouseDown_(_FakeEvent())
    timers.advance(0.4)
    view._key_age = 0.02
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=0, cursor=(2300.0, 2141.0)))
    view.mouseDown_(_FakeEvent())
    _window_settles(view)
    timers.advance(1.0)

    assert switched == []
    assert opened_menu == [False]


def test_the_second_press_of_a_tap_does_not_cancel_the_click_it_belongs_to(monkeypatch):
    from spacelabel.agent import menubar

    view, _centres, switched, opened_menu, timers = _waiting_click_view(monkeypatch)

    view.mouseDown_(_FakeEvent())
    timers.advance(0.06)
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=0, cursor=(2300.0, 2141.0)))
    view.mouseDown_(_FakeEvent())
    _window_settles(view)
    timers.advance(1.0)

    assert [uuid for uuid, _display, _id in switched] == ["U1"]
    assert opened_menu == []


def test_a_waiting_click_lands_on_the_pill_that_was_drawn_when_it_was_made(monkeypatch):
    view, _centres, switched, opened_menu, timers = _waiting_click_view(monkeypatch)

    view.mouseDown_(_FakeEvent())
    timers.advance(0.1)
    view.set_groups([[_pill("X", "U9"), _pill("Y", "U8")]])
    _window_settles(view)
    timers.advance(1.0)

    assert [uuid for uuid, _display, _id in switched] == ["U1"]
    assert opened_menu == []


def test_a_waiting_click_is_dropped_when_capture_is_switched_off(monkeypatch):
    view, _centres, switched, opened_menu, timers = _waiting_click_view(monkeypatch)

    view.mouseDown_(_FakeEvent())
    timers.advance(0.1)
    view.set_click_enabled(False)
    _window_settles(view)
    timers.advance(1.0)

    assert switched == []
    assert opened_menu == []
    assert timers.pending == []


def test_a_waiting_click_is_dropped_when_the_row_leaves_its_window(monkeypatch):
    view, _centres, switched, opened_menu, timers = _waiting_click_view(monkeypatch)

    view.mouseDown_(_FakeEvent())
    timers.advance(0.1)
    view.window = lambda: None
    _window_settles(view)
    timers.advance(1.0)

    assert switched == []
    assert opened_menu == []
    assert timers.pending == []


def test_a_click_delivered_late_while_the_pointer_is_still_moving_opens_the_menu(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True, buttons=0)
    view._row_x_at = lambda *_place: centres[1]
    timers = _queued_timers(monkeypatch, view)

    view.mouseDown_(_FakeEvent())
    assert switched == []
    assert opened_menu == []
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=0, cursor=(2310.0, 2141.0)))
    timers.advance(0.1)

    assert switched == []
    assert opened_menu == [True]
    assert view._menu_points == [(2300.0, 2141.0)]


def test_a_click_delivered_late_with_the_pointer_at_rest_is_checked_once_then_placed(monkeypatch):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True, buttons=0)
    view._row_x_at = lambda *_place: centres[1]
    timers = _queued_timers(monkeypatch, view)

    view.mouseDown_(_FakeEvent())
    assert switched == []
    timers.advance(menubar._FRAME_POLL_SECONDS)

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []


def test_an_activation_with_no_button_and_no_key_while_voice_over_runs_opens_the_menu(
    monkeypatch,
):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True, buttons=0)
    view._voice_over = True
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent())

    assert switched == []
    assert opened_menu == [False]
    assert view._waits == []


def test_a_held_button_is_a_click_even_while_voice_over_runs(monkeypatch):
    view, centres, switched, opened_menu = _two_pill_view(monkeypatch, mediated=True, buttons=1)
    view._voice_over = True
    view._row_x_at = lambda *_place: centres[1]

    view.mouseDown_(_FakeEvent())

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []


def test_classify_activation_treats_an_unexplained_press_under_voice_over_as_not_a_click():
    from spacelabel.agent.menubar import _classify_activation

    assert _classify_activation(False, None, 30.0, 300.0, True, True) == "keyboard"
    assert _classify_activation(True, None, 30.0, 300.0, True, True) == "pointer"
    assert _classify_activation(False, None, 0.06, 0.0, True, True) == "echo"


def test_a_secondary_click_opens_the_menu_where_it_was_made(monkeypatch):
    view, _centres, switched, opened_menu = _two_pill_view(
        monkeypatch, mediated=True, buttons=2, cursor=(4500.0, 2141.0)
    )

    view.rightMouseDown_(_FakeEvent())
    view.mouseDown_(_FakeEvent())

    assert switched == []
    assert opened_menu == [True, True]
    assert view._menu_points == [(4500.0, 2141.0), (4500.0, 2141.0)]


def test_pop_up_for_a_click_anchors_where_the_click_was_not_where_the_pointer_is_now(
    monkeypatch,
):
    from spacelabel.agent import menubar

    item = _menu_bar_item(monkeypatch, mediated=True, window=_FakeWindow())
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(cursor=(900.0, 500.0)))

    item._pop_up_menu(True, (2400.0, 2141.0))

    [(_positioning_item, location, view)] = item._menu.popups
    assert view is None
    assert (location.x, location.y) == (2400.0, 2126.0)


def test_a_point_on_the_edge_shared_by_two_displays_belongs_to_one_of_them(monkeypatch):
    from spacelabel.agent import menubar

    _fake_screens(monkeypatch, _LEFT_SCREEN, _RIGHT_SCREEN)

    assert menubar._screen_number_at(3839.9, 2145.0) == 1
    assert menubar._screen_number_at(3840.0, 2145.0) == 2
    assert menubar._screen_number_at(100.0, 2160.0) == 1
    assert menubar._screen_number_at(100.0, 0.0) is None
    assert menubar._menu_bar_bottom_at(3840.0, 2145.0) == 2130.0


def test_a_drift_shared_by_both_displays_costs_one_menu_and_never_a_wrong_pill(monkeypatch):
    view, centres, switched, opened_menu = _hopping_view(
        monkeypatch,
        (0.0, 4102.0, _RIGHT_SCREEN),
        (80.0, 2212.0, _LEFT_SCREEN),
        (90.0, 2188.0, _LEFT_SCREEN),
        (100.0, 4078.0, _RIGHT_SCREEN),
        pointer_origin=4078.0,
    )
    _note_at(view, 70.0, 73.0, 80.0, 83.0, 90.0, 91.0)
    assert "learned={1: 1314.0}" in view._placement.describe()

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]

    view._clock[0] = 103.0
    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == [True]


def test_a_stale_learned_distance_is_not_used_while_the_true_frame_is_on_its_way(monkeypatch):
    view, centres, switched, opened_menu = _hopping_view(
        monkeypatch,
        (0.0, 2244.0, _LEFT_SCREEN),
        (50.0, 4102.0, _RIGHT_SCREEN),
        (100.0, 2212.0, _LEFT_SCREEN),
        (100.3, 2220.0, _LEFT_SCREEN),
        pointer_origin=2220.0,
    )
    _note_at(view, 40.0, 43.0, 50.0, 53.0)
    assert "learned={1: 1258.0, 2: 1290.0}" in view._placement.describe()

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert [uuid for uuid, _display, _id in switched] == ["U2"]
    assert opened_menu == []


def test_a_true_frame_that_comes_too_late_costs_a_menu_and_never_a_wrong_pill(monkeypatch):
    view, centres, switched, opened_menu = _hopping_view(
        monkeypatch,
        (0.0, 2244.0, _LEFT_SCREEN),
        (50.0, 4102.0, _RIGHT_SCREEN),
        (100.0, 2212.0, _LEFT_SCREEN),
        (100.58, 2220.0, _LEFT_SCREEN),
        pointer_origin=2220.0,
    )
    _note_at(view, 40.0, 43.0, 50.0, 53.0)

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]


def test_a_remembered_distance_is_only_used_inside_the_menu_bar_of_the_pointer_display(
    monkeypatch,
):
    from spacelabel.agent import menubar

    view, centres, switched, opened_menu = _hopping_view(
        monkeypatch,
        (0.0, 2244.0, _LEFT_SCREEN),
        (95.0, 4102.0, _RIGHT_SCREEN),
        pointer_origin=2244.0,
    )
    _note_at(view, 90.0, 91.0)
    cursor = (2244.0 + centres[1], 2100.0)
    monkeypatch.setattr(menubar, "NSEvent", _fake_nsevent(buttons=1, cursor=cursor))

    view.mouseDown_(_FakeEvent(reported_x=centres[0]))

    assert switched == []
    assert opened_menu == [True]


def test_the_row_view_hears_moves_and_resizes_of_its_window_and_display_changes():
    from AppKit import (
        NSApplication,
        NSApplicationDidChangeScreenParametersNotification,
        NSBackingStoreBuffered,
        NSMakeRect,
        NSWindow,
        NSWindowDidChangeScreenNotification,
        NSWindowDidMoveNotification,
        NSWindowDidResizeNotification,
        NSWindowStyleMaskBorderless,
    )
    from Foundation import NSNotificationCenter

    from spacelabel.agent import menubar

    NSApplication.sharedApplication()
    window = NSWindow.alloc().initWithContentRect_styleMask_backing_defer_(
        NSMakeRect(0.0, 0.0, 120.0, 30.0), NSWindowStyleMaskBorderless, NSBackingStoreBuffered, True
    )
    window.setReleasedWhenClosed_(False)
    view = _row_view([[_pill("E", "U1")]])
    noted: list[str] = []
    view._note_frame = lambda: noted.append("frame")
    view._placement = _ScriptedPlacement(("wait", None))
    center = NSNotificationCenter.defaultCenter()
    moves = (
        NSWindowDidMoveNotification,
        NSWindowDidChangeScreenNotification,
        NSWindowDidResizeNotification,
    )
    assert set(moves) == set(menubar._WINDOW_MOVE_NOTIFICATIONS)

    try:
        window.contentView().addSubview_(view)
        assert noted == ["frame"]

        for name in moves:
            center.postNotificationName_object_(name, window)
        assert noted == ["frame"] * 4

        center.postNotificationName_object_(
            NSApplicationDidChangeScreenParametersNotification, None
        )
        assert view._placement.forgotten == 1
        assert noted == ["frame"] * 5

        view.removeFromSuperview()
        for name in moves:
            center.postNotificationName_object_(name, window)
        center.postNotificationName_object_(
            NSApplicationDidChangeScreenParametersNotification, None
        )
        assert noted == ["frame"] * 5
        assert view._placement.forgotten == 1
    finally:
        window.close()


_KEY_NOTING_SCRIPT = """
import logging
import sys

from AppKit import NSApplication, NSEvent, NSEventTypeKeyDown, NSEventTypeKeyUp, NSMakePoint

from spacelabel.agent import app as agent_app
from spacelabel.agent import menubar

logging.basicConfig(level=logging.WARNING, stream=sys.stdout)
application = agent_app.create_application()
assert type(application).__name__ == "KeyNotingApplication", type(application).__name__
assert application is NSApplication.sharedApplication()
assert menubar.key_noting_installed()


MAKE_KEY_EVENT = (
    "keyEventWithType_location_modifierFlags_timestamp_windowNumber_context_"
    "characters_charactersIgnoringModifiers_isARepeat_keyCode_"
)


def key_event(kind, key_code):
    make = getattr(NSEvent, MAKE_KEY_EVENT)
    return make(kind, NSMakePoint(0.0, 0.0), 0, 0.0, 0, None, " ", " ", False, key_code)


application.sendEvent_(key_event(NSEventTypeKeyUp, 0x31))
assert menubar._activation_key_age(menubar._monotonic()) is None
application.sendEvent_(key_event(NSEventTypeKeyDown, 0x00))
assert menubar._activation_key_age(menubar._monotonic()) is None
application.sendEvent_(key_event(NSEventTypeKeyDown, 0x31))
age = menubar._activation_key_age(menubar._monotonic())
assert age is not None and 0.0 <= age < 5.0, age
print("key noting ok")
"""


def test_the_agent_application_object_notes_activation_keys_in_a_fresh_process():
    import subprocess
    import sys

    result = subprocess.run(
        [sys.executable, "-c", _KEY_NOTING_SCRIPT],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip().splitlines()[-1] == "key noting ok"
    assert "cannot be told from a click" not in result.stdout
