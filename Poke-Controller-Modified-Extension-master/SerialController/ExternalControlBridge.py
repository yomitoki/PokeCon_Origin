"""Localhost control bridge so Claude Code can drive this PokeCon without Computer Use.

Protection summary (details in ``EXTERNAL_CONTROL_BRIDGE.md``):

* OFF at every start.  The Manual Control checkbox turns the bridge on, or a
  fresh *enable request file* written next to the descriptors by
  ``pokecon_ctl.py on`` (the ``PokeCon_ブリッジON.bat`` launcher) while this
  PokeCon is already running.  Neither state is persisted to settings, and a
  request older than ``ENABLE_REQUEST_MAX_AGE_SECONDS`` is discarded so a
  leftover file never turns a freshly started PokeCon on.
* Listens on 127.0.0.1 with an ephemeral port.  Every request must carry the
  random token generated for this enable.  Port and token are published only
  through a descriptor file under ``%LOCALAPPDATA%/PokeConModifiedExtension/
  control_bridge/<pid>.json`` which is deleted on disable and on exit.
* Switch inputs run on the existing ``SoftwareControllerSender`` worker through
  ``keys_software_controller`` with the same manual override as the on-screen
  controller, so a Commands packet can never interleave with a bridge press.
  A running Command is refused unless the caller explicitly asks to pause it.
* Press durations, waits, repeat counts and sequence length are capped.  HOME
  is limited to a short tap unless explicitly allowed and can never be held.
* An idle timeout turns the bridge off again.  The client may also turn it
  off with ``POST /disable`` when it is done.
* ``pane`` (JSON body or query) selects the target: ``main`` (default) or
  ``2`` / ``companion`` for the second pane (``CompanionPane``, i.e.
  ``app.companion_pane``) which has its own Sender, Camera, Commands and log.
  Companion inputs run on a bridge-owned worker thread with a bridge-owned
  ``KeyPress(pane.sender, priority=True)``; the same caps, Command / Serial
  checks, HOME limits, held-control bookkeeping and release-on-disable apply
  to each pane separately.  A missing or closing companion pane answers
  ``409 no_pane``.
* ``GET /dialogs`` lists the popups this PokeCon process is showing (tkinter
  Toplevel dialogs and native ``#32770`` message boxes) and ``POST
  /dialog/answer`` presses one of their buttons by name: ``widget.invoke()`` on
  the Tk thread, or ``WM_COMMAND`` posted to the native dialog.  Neither moves
  the mouse, types, nor changes the foreground window; only this process's own
  windows are touched, and every answer is written to the Output panel.  Bridge
  GUI work runs on the bridge's own ``after`` pump (``start_gui_pump``), which
  Window.py starts at the very beginning of ``__init__`` together with the
  enable-request poll, so both keep working while a startup popup blocks
  ``__init__`` (Tk services ``after`` timers inside ``wait_window`` and, with
  ``TCL_SERVICE_ALL``, inside native message boxes).
* ``POST /restart`` asks Window.py's own ``restart_pokecon_same_settings``
  (same InputSet, recordings protected, no automatic resume) on the Tk thread.
  Its confirmation popups are *not* answered automatically: the client lists
  them with ``/dialogs`` and presses them with ``/dialog/answer`` explicitly.
  ``POST /pane/open`` / ``/pane/close`` and ``GET /pane/state`` open the
  companion pane (``CompanionPane``), connect it to a saved InputSet and close
  it, because the restart hand-over does not include the second pane.
* ``POST /run-dialog/select`` / ``GET /run-dialog/steps`` and ``POST
  /command/start`` with ``step`` / ``debug`` / ``confirm`` (2026-11-10) pick the
  start Step and the debug check boxes of the start dialogs on the Tk thread
  (``ExternalControlRunSelection``).  Unknown names are refused before anything
  changes, and the start button is pressed only with ``confirm``.

This module opens no device and touches Tk only through
``app._gui_action_queue`` callbacks.
"""
from __future__ import annotations

import datetime
import http.server
import json
import math
import os
import queue
import secrets
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlparse

from Commands.Keys import Button, Direction, Hat, KeyPress, Stick
import ExternalControlDialogs as dialogs
from ExternalControlDialogs import DialogError
import ExternalControlRunSelection as runsel
from ExternalControlRunSelection import SelectionError
import RecordingRetention

BRIDGE_VERSION = 1
TOKEN_HEADER = "X-PokeCon-Token"
MIN_PRESS_MS = 10
MAX_PRESS_MS = 5000
MAX_HOME_MS = 500
MAX_WAIT_MS = 10000
MAX_REPEAT = 50
MAX_STEPS = 200
MAX_TOTAL_MS = 60000
MAX_BODY_BYTES = 65536
POLL_SECONDS = 0.005
DEFAULT_PRESS_MS = 150
DEFAULT_IDLE_MINUTES = 30.0
GUI_TIMEOUT_SECONDS = 8.0
DIALOG_GUI_TIMEOUT_SECONDS = 2.0
# start with step / debug: how long to wait for Start's 開始位置 / Step実行設定 dialog
RUN_DIALOG_WAIT_SECONDS = 10.0
RUN_DIALOG_MAX_WAIT_SECONDS = 60.0
RUN_DIALOG_POLL_SECONDS = 0.1
GUI_PUMP_INTERVAL_MS = 100
QUEUE_TIMEOUT_SECONDS = 5.0
ENABLE_REQUEST_NAME = "enable_request.json"
ENABLE_REQUEST_MAX_AGE_SECONDS = 120.0
ENABLE_REQUEST_POLL_SECONDS = 2.0
LOOPBACK_ADDRESSES = ("127.0.0.1", "::1", "::ffff:127.0.0.1")

_BUTTONS = {name: getattr(Button, name) for name in (
    "A", "B", "X", "Y", "L", "R", "ZL", "ZR", "PLUS", "MINUS",
    "LCLICK", "RCLICK", "HOME", "CAPTURE")}
_HATS = dict(UP=Hat.TOP, UP_RIGHT=Hat.TOP_RIGHT, RIGHT=Hat.RIGHT,
             DOWN_RIGHT=Hat.BTM_RIGHT, DOWN=Hat.BTM, DOWN_LEFT=Hat.BTM_LEFT,
             LEFT=Hat.LEFT, UP_LEFT=Hat.TOP_LEFT)
_HAT_NAMES = {value: name for name, value in _HATS.items()}
_STICK_ANGLES = dict(UP=90, UP_RIGHT=45, RIGHT=0, DOWN_RIGHT=-45,
                     DOWN=-90, DOWN_LEFT=-135, LEFT=-180, UP_LEFT=135)
_STICKS = {"L": Stick.LEFT, "LS": Stick.LEFT, "LEFT": Stick.LEFT,
           "R": Stick.RIGHT, "RS": Stick.RIGHT, "RIGHT": Stick.RIGHT}
CONTROL_NAMES = (tuple(_BUTTONS) + tuple(_HATS)
                 + tuple("LS_" + key for key in _STICK_ANGLES)
                 + tuple("RS_" + key for key in _STICK_ANGLES))


class BridgeError(Exception):
    """An error reported to the HTTP client with a status and a short code."""

    def __init__(self, status, code, message="", details=None):
        super().__init__(message or code)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message or code)
        self.details = dict(details or {})   # extra JSON fields (e.g. near Step names)


def default_descriptor_dir():
    """One machine-local folder shared by PokeCon profiles and installations."""
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "PokeConModifiedExtension", "control_bridge")


def enable_request_path(directory=None):
    """The one-shot "turn the bridge on" request written by ``pokecon_ctl.py on``."""
    return os.path.join(directory or default_descriptor_dir(), ENABLE_REQUEST_NAME)


def write_enable_request(directory=None, pid=None, profile=None, idle_minutes=None, now=None):
    """Write the request file atomically (same format as ``pokecon_ctl.write_enable_request``)."""
    directory = directory or default_descriptor_dir()
    os.makedirs(directory, exist_ok=True)
    requested_at = time.time() if now is None else float(now)
    payload = {"version": BRIDGE_VERSION, "requested_at": requested_at,
               "requested_at_text": datetime.datetime.fromtimestamp(requested_at).isoformat(timespec="seconds"),
               "pid": int(pid) if pid else None, "profile": str(profile) if profile else None,
               "idle_minutes": None if idle_minutes is None else float(idle_minutes),
               "requested_by_pid": os.getpid()}
    path = enable_request_path(directory)
    temporary = "{}.{}.tmp".format(path, os.getpid())
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(temporary, path)
    return path


def _same_control(left, right):
    return type(left) is type(right) and left == right


def _stick_prefix(stick):
    return "LS" if stick == Stick.LEFT else "RS"


def control_name(control):
    """Return the client-facing name of a Button, Hat or Direction."""
    if type(control) is Button:
        return control.name
    if type(control) is Hat:
        return _HAT_NAMES.get(control, control.name)
    if type(control) is Direction:
        if isinstance(control.angle_for_show, tuple):
            return "{}@({},{})".format(_stick_prefix(control.stick), control.x, control.y)
        text = "{}@{:g}".format(_stick_prefix(control.stick), float(control.angle_for_show))
        if control.mag < 1.0:
            text += "x{:g}".format(control.mag)
        return text
    return str(control)


def _check_finite(value, name):
    if not math.isfinite(value):
        raise BridgeError(400, "bad_control", "{} must be finite".format(name))


def _axis_value(value):
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        raise BridgeError(400, "bad_control", "stick axis must be 0..255: {!r}".format(value))
    if not 0 <= number <= 255:
        raise BridgeError(400, "bad_control", "stick axis must be 0..255: {!r}".format(value))
    return number


def _parse_stick_text(text):
    head, _, tail = text.partition("@")
    stick = _STICKS.get(head.strip())
    if stick is None or not tail:
        raise BridgeError(400, "bad_control", "unknown stick control: {!r}".format(text))
    tail = tail.strip()
    if tail.startswith("(") and tail.endswith(")"):
        parts = tail[1:-1].split(",")
        if len(parts) != 2:
            raise BridgeError(400, "bad_control", "stick position needs (x,y): {!r}".format(text))
        return Direction(stick, (_axis_value(parts[0]), _axis_value(parts[1])))
    angle_text, _, mag_text = tail.partition("X")
    try:
        angle = float(angle_text)
        mag = float(mag_text) if mag_text else 1.0
    except ValueError:
        raise BridgeError(400, "bad_control", "unknown stick control: {!r}".format(text))
    _check_finite(angle, "angle")
    _check_finite(mag, "mag")
    return Direction(stick, angle, mag)


def parse_control(item):
    """Accept 'A', 'UP', 'LS_UP', 'LS@90', 'RS@-45x0.5', 'LS@(128,0)' or a stick dict."""
    if type(item) is Button and item in _BUTTONS.values():
        return item
    if type(item) is Hat and item in _HATS.values():
        return item
    if type(item) is Direction:
        return item
    if isinstance(item, dict):
        stick = _STICKS.get(str(item.get("stick", "")).strip().upper())
        if stick is None:
            raise BridgeError(400, "bad_control", "stick must be L or R: {!r}".format(item))
        if "x" in item or "y" in item:
            return Direction(stick, (_axis_value(item.get("x", 128)), _axis_value(item.get("y", 127))))
        try:
            angle = float(item.get("angle", 0.0))
            mag = float(item.get("mag", item.get("magnification", 1.0)))
        except (TypeError, ValueError):
            raise BridgeError(400, "bad_control", "stick angle/mag must be numbers: {!r}".format(item))
        _check_finite(angle, "angle")
        _check_finite(mag, "mag")
        return Direction(stick, angle, mag)
    if isinstance(item, str):
        name = item.strip().upper()
        if name.startswith("HAT_"):
            name = name[4:]
        if name in _BUTTONS:
            return _BUTTONS[name]
        if name in _HATS:
            return _HATS[name]
        if "@" in name:
            return _parse_stick_text(name)
        if name[:3] in ("LS_", "RS_") and name[3:] in _STICK_ANGLES:
            return Direction(_STICKS[name[:2]], _STICK_ANGLES[name[3:]], showName=name[3:])
    raise BridgeError(400, "bad_control", "unknown control: {!r}".format(item))


def parse_controls(items):
    """Return a de-duplicated tuple with one D-pad value and one direction per stick."""
    if isinstance(items, (str, dict, Button, Hat, Direction)):
        items = [items]
    if not isinstance(items, (list, tuple)) or not items:
        raise BridgeError(400, "bad_control", "controls are required")
    result = []
    for item in items:
        control = parse_control(item)
        if not any(_same_control(control, old) for old in result):
            result.append(control)
    if sum(type(control) is Hat for control in result) > 1:
        raise BridgeError(400, "bad_control", "only one D-pad direction per step")
    sticks = [control.stick for control in result if type(control) is Direction]
    if len(set(sticks)) != len(sticks):
        raise BridgeError(400, "bad_control", "only one direction per stick")
    return tuple(result)


def merge_controls(*groups):
    """Combine held controls; a later stick/D-pad value replaces the earlier one."""
    result = []
    for group in groups:
        for control in group or ():
            if type(control) is Direction:
                result = [held for held in result
                          if not (type(held) is Direction and held.stick == control.stick)]
            elif type(control) is Hat:
                result = [held for held in result if type(held) is not Hat]
            elif any(_same_control(held, control) for held in result):
                continue
            result.append(control)
    return result


def remove_controls(held, controls):
    return [item for item in held if not any(_same_control(item, control) for control in controls)]


def _milliseconds(value, low, high, name):
    if isinstance(value, bool):
        raise BridgeError(400, "bad_duration", "{} must be milliseconds".format(name))
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise BridgeError(400, "bad_duration", "{} must be milliseconds".format(name))
    if not math.isfinite(number) or not low <= number <= high:
        raise BridgeError(400, "bad_duration",
                          "{} must be within {}..{} ms".format(name, low, high))
    return number


def _check_home(controls, ms, allow_long_home):
    if any(type(control) is Button and control == Button.HOME for control in controls):
        if ms > MAX_HOME_MS and not allow_long_home:
            raise BridgeError(400, "home_too_long",
                              "HOME is limited to {} ms unless allow_long_home is true".format(MAX_HOME_MS))


def _forbid_home_hold(controls):
    if any(type(control) is Button and control == Button.HOME for control in controls):
        raise BridgeError(400, "home_hold_forbidden", "HOME can only be pressed, never held")


class BridgeStep:
    """One action executed on the sender worker."""

    __slots__ = ("kind", "controls", "seconds")

    def __init__(self, kind, controls=(), seconds=0.0):
        self.kind = kind
        self.controls = tuple(controls)
        self.seconds = float(seconds)

    def describe(self):
        item = {"kind": self.kind}
        if self.controls:
            item["controls"] = [control_name(control) for control in self.controls]
        if self.seconds:
            item["ms"] = round(self.seconds * 1000.0, 3)
        return item


def build_press_steps(body):
    controls = parse_controls(body.get("controls", body.get("buttons")))
    ms = _milliseconds(body.get("ms", body.get("duration_ms", DEFAULT_PRESS_MS)),
                       MIN_PRESS_MS, MAX_PRESS_MS, "ms")
    _check_home(controls, ms, body.get("allow_long_home"))
    try:
        repeat = int(body.get("repeat", 1))
    except (TypeError, ValueError):
        raise BridgeError(400, "bad_repeat", "repeat must be an integer")
    if not 1 <= repeat <= MAX_REPEAT:
        raise BridgeError(400, "bad_repeat", "repeat must be within 1..{}".format(MAX_REPEAT))
    interval = _milliseconds(body.get("interval_ms", 300), 0, MAX_WAIT_MS, "interval_ms")
    wait_after = _milliseconds(body.get("wait_after_ms", 0), 0, MAX_WAIT_MS, "wait_after_ms")
    steps = []
    for index in range(repeat):
        steps.append(BridgeStep("press", controls, ms / 1000.0))
        if index < repeat - 1 and interval > 0:
            steps.append(BridgeStep("wait", (), interval / 1000.0))
    if wait_after > 0:
        steps.append(BridgeStep("wait", (), wait_after / 1000.0))
    return check_total(steps)


def build_sequence_steps(body):
    raw_steps = body.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        raise BridgeError(400, "bad_sequence", "steps must be a non-empty list")
    allow_long_home = bool(body.get("allow_long_home"))
    steps = []
    for raw in raw_steps:
        if not isinstance(raw, dict):
            raise BridgeError(400, "bad_sequence", "each step must be an object: {!r}".format(raw))
        if "press" in raw:
            controls = parse_controls(raw["press"])
            ms = _milliseconds(raw.get("ms", DEFAULT_PRESS_MS), MIN_PRESS_MS, MAX_PRESS_MS, "ms")
            _check_home(controls, ms, allow_long_home or raw.get("allow_long_home"))
            steps.append(BridgeStep("press", controls, ms / 1000.0))
        elif "hold" in raw:
            controls = parse_controls(raw["hold"])
            _forbid_home_hold(controls)
            steps.append(BridgeStep("hold", controls))
        elif "release" in raw:
            steps.append(BridgeStep("release", parse_controls(raw["release"])))
        elif raw.get("neutral"):
            steps.append(BridgeStep("neutral"))
        elif "wait" in raw:
            ms = _milliseconds(raw.get("wait"), 0, MAX_WAIT_MS, "wait")
            steps.append(BridgeStep("wait", (), ms / 1000.0))
        elif "stick" in raw:
            controls = parse_controls(raw)
            if raw.get("ms") is not None:
                ms = _milliseconds(raw.get("ms"), MIN_PRESS_MS, MAX_PRESS_MS, "ms")
                steps.append(BridgeStep("press", controls, ms / 1000.0))
            else:
                steps.append(BridgeStep("hold", controls))
        else:
            raise BridgeError(400, "bad_sequence", "unknown step: {!r}".format(raw))
    return check_total(steps)


def check_total(steps):
    if len(steps) > MAX_STEPS:
        raise BridgeError(400, "too_many_steps", "at most {} steps per request".format(MAX_STEPS))
    total_ms = sum(step.seconds for step in steps) * 1000.0
    if total_ms > MAX_TOTAL_MS:
        raise BridgeError(400, "too_long", "a request may take at most {} ms".format(MAX_TOTAL_MS))
    return steps


def command_running(command):
    """実行中か。マイコンの Command はスレッドを持たないので isRunning も見る（Window._command_execution_active と同じ）。"""
    check = getattr(getattr(command, "thread", None), "is_alive", None)
    return callable(check) and bool(check()) or getattr(command, "isRunning", False) is True


MAIN_PANE = "main"
COMPANION_PANE = "2"
PANE_LABELS = {MAIN_PANE: "主画面", COMPANION_PANE: "副画面"}
_PANE_ALIASES = {"": MAIN_PANE, "main": MAIN_PANE, "1": MAIN_PANE, "primary": MAIN_PANE,
                 "first": MAIN_PANE, "主画面": MAIN_PANE,
                 "2": COMPANION_PANE, "companion": COMPANION_PANE, "secondary": COMPANION_PANE,
                 "second": COMPANION_PANE, "sub": COMPANION_PANE, "副画面": COMPANION_PANE}


def normalize_pane(value):
    """Map a ``pane`` value from a query or body to ``"main"`` or ``"2"`` (CompanionPane)."""
    if value is None:
        return MAIN_PANE
    if isinstance(value, bool):
        raise BridgeError(400, "bad_pane", "pane must be main or 2 (companion)")
    name = _PANE_ALIASES.get(str(value).strip().lower())
    if name is None:
        raise BridgeError(400, "bad_pane", "pane must be main or 2 (companion): {!r}".format(value))
    return name


class PaneHolds:
    """What the bridge holds on one pane and whether it owns that Sender's manual override."""

    __slots__ = ("held", "_override_owned")

    def __init__(self):
        self.held = ()
        self._override_owned = False


class MainPaneTarget:
    """The primary window: ``app.ser``, ``app.keys_software_controller`` and ``app.camera``.

    ``holds`` is ``None``: the bridge object itself keeps the main pane's held
    controls (``bridge.held`` / ``bridge._override_owned``) as it always did.
    """

    name = MAIN_PANE
    label = PANE_LABELS[MAIN_PANE]
    holds = None

    def __init__(self, app):
        self.app = app

    def alive(self):
        return True

    @property
    def keys(self):
        return getattr(self.app, "keys_software_controller", None)

    @property
    def sender(self):
        return getattr(self.app, "ser", None)

    @property
    def command(self):
        return getattr(self.app, "cur_command", None)

    @property
    def camera(self):
        return getattr(self.app, "camera", None)

    def base_controls(self):
        """Controls the on-screen controller already holds; kept under bridge presses."""
        state = getattr(self.app, "_software_controller_state", None)
        return list(state.latest_snapshot()[1]) if state is not None else []

    def override_active(self):
        return bool(getattr(self.app, "_software_controller_override_active", False))

    def reset_base(self):
        """Forget what the on-screen controller holds (``neutral --reset``).

        2026-11-05: bridge presses on the main pane stopped reaching the Switch
        while the GUI still worked.  Whatever the cause, a held on-screen state is
        merged under every bridge press and keeps the manual override taken, so
        the bridge clears it itself instead of asking the user to release it.
        Runs on the sender worker, like the on-screen controller loop.
        Returns what was cleared."""
        app = self.app
        cleared = self.base_controls()
        state = getattr(app, "_software_controller_state", None)
        if state is not None:
            state.update("neutral")
        app._software_controller_override_active = False
        command = getattr(app, "_software_controller_paused_command", None)
        if command is not None:
            if callable(getattr(command, "resume", None)):
                command.resume()
            else:
                command.pause_requested = False
            app._software_controller_paused_command = None
        return cleared

    def record(self):
        record = getattr(self.app, "_record_software_controller_state", None)
        if callable(record):
            try:
                record()
            except Exception:
                pass


class CompanionPaneTarget:
    """The second pane (``CompanionPane``): its own Sender, Camera, Commands and log.

    ``keys`` is a bridge-owned ``KeyPress`` on the pane's Sender (the pane has no
    software-controller worker of its own) and ``holds`` the bridge's state for it.
    """

    name = COMPANION_PANE
    label = PANE_LABELS[COMPANION_PANE]

    def __init__(self, app, pane, keys, holds):
        self.app = app
        self.pane = pane
        self._keys = keys
        self.holds = holds

    def alive(self):
        return (getattr(self.app, "companion_pane", None) is self.pane
                and not getattr(self.pane, "closing", False))

    @property
    def keys(self):
        keys = self._keys
        # The pane chooses its serial protocol when it connects, after this
        # KeyPress may have been created; follow it on every use.
        name = getattr(self.sender, "serial_data_format_name", None)
        if keys is not None and name:
            keys.serial_data_format_name = name
        return keys

    @property
    def sender(self):
        return getattr(self.pane, "sender", None)

    @property
    def command(self):
        return getattr(self.pane, "command", None)

    @property
    def camera(self):
        return getattr(self.pane, "camera", None)

    def base_controls(self):
        return []   # the companion pane has no on-screen software-controller state

    def override_active(self):
        return False

    def reset_base(self):
        return []   # nothing on-screen to forget; the bridge holds are cleared by the job

    def record(self):
        return None   # the operation recorder belongs to the primary window


class BridgeInputJob:
    """Steps executed on a sender worker.

    For the main pane that is the SoftwareControllerSender worker (``target``
    ``None`` or a ``MainPaneTarget``); for the companion pane the bridge's own
    worker.  The host loop calls ``run(app)`` there.  ``run`` never raises: an
    exception would end the shared sender thread.
    """

    coalescible = False

    def __init__(self, bridge, steps, pause_command=False, allow_disabled=False, label="", target=None):
        self.bridge = bridge
        self.steps = list(steps)
        self.pause_command = bool(pause_command)
        self.allow_disabled = bool(allow_disabled)
        self.label = str(label)
        self.target = target
        # Where this job's held controls live: the bridge for the main pane.
        self.holds = target.holds if target is not None and target.holds is not None else bridge
        self.done = threading.Event()
        self._lock = threading.Lock()
        self._claimed = False
        self.status = "queued"
        self.http_status = 200
        self.error = ""
        self.cancel_reason = ""
        self.elapsed = 0.0
        self.executed_steps = 0
        self.cleared = None   # on-screen controls a ``reset`` step dropped

    def cancel(self, reason="cancelled"):
        with self._lock:
            if not self.cancel_reason:
                self.cancel_reason = str(reason)
            if not self._claimed:
                self.status = "cancelled"
                self.error = self.cancel_reason
                self.http_status = 409
                self.done.set()

    def _cancelled(self):
        if self.cancel_reason:
            return True
        return not self.allow_disabled and not self.bridge.enabled

    def _sleep(self, seconds, clock, sleep):
        deadline = clock() + max(0.0, seconds)
        while True:
            if self._cancelled():
                return False
            remaining = deadline - clock()
            if remaining <= 0.0:
                return True
            sleep(min(POLL_SECONDS, remaining))

    def result(self):
        result = {"status": self.status, "error": self.error,
                  "elapsed_ms": round(self.elapsed * 1000.0, 1),
                  "executed_steps": self.executed_steps,
                  "held": [control_name(control) for control in self.holds.held]}
        if self.cleared is not None:
            result["cleared_on_screen"] = self.cleared
        return result

    def run(self, app):
        with self._lock:
            if self._claimed:
                return
            self._claimed = True
            if self.cancel_reason:
                self.status, self.error, self.http_status = "cancelled", self.cancel_reason, 409
                self.done.set()
                return
        clock, sleep = self.bridge.clock, self.bridge.sleep
        started = clock()
        bridge = self.bridge
        holds = self.holds
        target = self.target if self.target is not None else MainPaneTarget(app)
        keys = None
        paused = None
        own_override = False
        base = []
        held = list(holds.held)
        wire_ok = True

        def wire(extra=()):
            keys.replace_hold(merge_controls(base, held, extra))
            target.record()

        passive = bool(self.steps) and all(step.kind == "wait" for step in self.steps)
        try:
            if passive:
                # Nothing to press, hold or release: only wait.  Never take the
                # manual override or touch the wire, so a running Command keeps
                # sending its own packets.  (2026-11-02: a `seq wait:8000` used to
                # take the override and froze the Command's current input for the
                # whole wait.)  Bridge holds, if any, simply stay as they are.
                if not bridge.enabled and not self.allow_disabled:
                    raise BridgeError(403, "disabled", "bridge is disabled")
                self.status = "running"
                for step in self.steps:
                    if self._cancelled():
                        break
                    self._sleep(step.seconds, clock, sleep)
                    self.executed_steps += 1
                if self._cancelled():
                    self.status, self.error, self.http_status = "cancelled", self.cancel_reason or "disabled", 409
                else:
                    self.status = "completed"
                return
            if not target.alive():
                raise BridgeError(409, "no_pane", "the {} pane is closed".format(target.label))
            keys = target.keys
            if keys is None:
                raise BridgeError(503, "no_controller", "software controller is not ready")
            if not bridge.enabled and not self.allow_disabled:
                raise BridgeError(403, "disabled", "bridge is disabled")
            sender = target.sender
            opened = getattr(sender, "isOpened", None)
            if sender is None or not callable(opened) or not opened():
                raise BridgeError(409, "serial_closed",
                                  "Serial is not connected ({} pane)".format(target.label))
            command = target.command
            if self.allow_disabled and command_running(command) and not (
                    (holds.held or holds._override_owned) and getattr(sender, "_manual_override", True)):
                # The hold already ended (on-screen release, reconnect, or the cancelled press itself): the wire
                # belongs to the running Command, so only forget the marks (F208).
                held, holds._override_owned = [], False
                self.status = "completed"
                return
            # allow_disabled: turning the bridge OFF releases its holds even while a Command runs;
            # otherwise the manual override stays and that Command cannot send anything (F208).
            if not self.allow_disabled and self.steps and command_running(command) and any(
                    step.kind != "wait" for step in self.steps):
                if not self.pause_command:
                    raise BridgeError(409, "command_running",
                                      "a Command is running in the {} pane; stop it or set pause_command"
                                      .format(target.label))
                if callable(getattr(command, "request_pause", None)):
                    command.request_pause()
                else:
                    command.pause_requested = True
                paused = command
            base = list(target.base_controls())
            if holds._override_owned:
                own_override = True
            elif not target.override_active():
                keys.begin_manual_override()
                own_override = True
            self.status = "running"
            for step in self.steps:
                if self._cancelled():
                    break
                if step.kind == "press":
                    wire(step.controls)
                    self._sleep(step.seconds, clock, sleep)
                    wire()
                elif step.kind == "hold":
                    held = merge_controls(held, step.controls)
                    wire()
                elif step.kind == "release":
                    held = remove_controls(held, step.controls)
                    wire()
                elif step.kind == "neutral":
                    held = []
                    wire()
                elif step.kind == "reset":
                    # neutral --reset: also drop the on-screen controller state,
                    # send the all-released packet and give the Sender back to
                    # Commands, whoever took the manual override.
                    self.cleared = [control_name(control) for control in target.reset_base()]
                    base, held = [], []
                    wire()
                    keys.end_manual_override()
                    holds._override_owned = False
                    own_override = False
                elif step.kind == "wait":
                    self._sleep(step.seconds, clock, sleep)
                self.executed_steps += 1
            if self._cancelled():
                if not bridge.enabled:
                    # The checkbox went off mid-request: drop every bridge hold.
                    held = []
                    wire()
                self.status = "cancelled"
                self.error = self.cancel_reason or "disabled"
                self.http_status = 409
            else:
                # Every press step restores the wire itself; no extra packet.
                self.status = "completed"
        except BridgeError as error:
            self.status, self.error, self.http_status = error.code, error.message, error.status
            if keys is not None and self.status not in ("disabled", "no_controller", "serial_closed",
                                                        "command_running", "no_pane"):
                wire_ok = self._restore(wire)
        except Exception as error:  # never kill the shared sender thread
            self.status, self.error, self.http_status = "failed", repr(error), 500
            if keys is not None:
                wire_ok = self._restore(wire)
        finally:
            try:
                holds.held = tuple(held) if wire_ok else ()
                if keys is not None and own_override:
                    if base or holds.held:
                        holds._override_owned = True
                    else:
                        holds._override_owned = False
                        try:
                            keys.end_manual_override()
                        except Exception as error:
                            self.error = self.error or repr(error)
                if paused is not None:
                    if callable(getattr(paused, "resume", None)):
                        paused.resume()
                    else:
                        paused.pause_requested = False
            finally:
                self.elapsed = clock() - started
                self.done.set()

    @staticmethod
    def _restore(wire):
        try:
            wire()
            return True
        except Exception:
            return False


def crop_image(image, text):
    """Cut ``x,y,w,h`` (source pixels) out of a frame; clamp to the frame edges."""
    parts = str(text).replace(";", ",").split(",")
    if len(parts) != 4:
        raise BridgeError(400, "bad_crop", "crop must be x,y,w,h")
    try:
        x, y, w, h = (int(float(part)) for part in parts)
    except ValueError:
        raise BridgeError(400, "bad_crop", "crop must be integers x,y,w,h")
    height, width = image.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(width, x + w), min(height, y + h)
    if w <= 0 or h <= 0 or x1 <= x0 or y1 <= y0:
        raise BridgeError(400, "bad_crop", "crop is outside the frame")
    return image[y0:y1, x0:x1], "{},{},{},{}".format(x0, y0, x1 - x0, y1 - y0)


class _Binary:
    def __init__(self, data, content_type, headers=None):
        self.data = data
        self.content_type = content_type
        self.headers = dict(headers or {})


def _flag(value):
    return str(value if value is not None else "").strip().lower() in ("1", "true", "yes", "on")


class _DialogSupport:
    """Mixed into ExternalControlBridge: popup listing and answering (pane-independent)."""

    def _tk_root(self):
        root = self._gui_root
        if root is None:
            root = getattr(self.app, "root", None)
        return root

    def list_dialogs(self, include_hidden=False):
        """Native ``#32770`` dialogs of this process plus Tk Toplevel dialogs (via the Tk thread)."""
        native = dialogs.list_native_dialogs(pid=os.getpid(), include_hidden=include_hidden)
        tk_dialogs, tk_error = [], None
        root = self._tk_root()
        if root is None:
            tk_error = "no_root"
        else:
            try:
                tk_dialogs = self.run_on_gui(lambda: dialogs.list_tk_dialogs(root, include_hidden=include_hidden, app=self.app),
                                             timeout=DIALOG_GUI_TIMEOUT_SECONDS)
            except BridgeError as error:
                tk_error = error.code   # gui_timeout: the Tk thread is not pumping yet (early startup)
        items = list(native) + list(tk_dialogs)
        return {"pid": os.getpid(), "count": len(items), "dialogs": items,
                "native_count": len(native), "tk_count": len(tk_dialogs), "tk_error": tk_error,
                "gui_pump": self.gui_pump_active()}

    def answer_dialog(self, body):
        """Press ``button`` on the (single matching) open dialog and record it in the Output panel."""
        button = str(body.get("button", "") or "").strip()
        if not button:
            raise BridgeError(400, "bad_button", "button is required (OK / yes / no / cancel / caption / ctrl id)")
        listing = self.list_dialogs(include_hidden=_flag(body.get("include_hidden")))
        try:
            dialog = dialogs.choose_dialog(listing["dialogs"], dialog_id=body.get("id") or body.get("dialog"),
                                           title=body.get("title"), button=button)
            if dialog.get("kind") == "native":
                result = dialogs.answer_native_dialog(dialog, button, pid=os.getpid())
            else:
                root = self._tk_root()
                if root is None:
                    raise BridgeError(503, "no_root", "the Tk root is not available")
                result = self.run_on_gui(lambda: dialogs.answer_tk_dialog(root, dialog, button),
                                         timeout=DIALOG_GUI_TIMEOUT_SECONDS)
        except DialogError as error:
            raise BridgeError(error.status, error.code, error.message)
        result["recorded"] = self._record_dialog_answer(result)
        if listing.get("tk_error"):
            result["tk_error"] = listing["tk_error"]
        return result

    # ------------------------------------------- start confirmation (Tk thread)
    def start_preview_flags(self):
        """Plain flags, safe off the Tk thread: is a Start waiting for its confirmation?"""
        app = self.app
        return {"pending": bool(getattr(app, "_command_start_preview_pending", False)),
                "run_dialog_pending": getattr(app, "_command_run_dialog", None) is not None,
                # First Start after a restart needs an explicit confirmation.
                "restart_confirmation": bool(getattr(app, "_restart_needs_start_confirmation", False))}

    def _preview_listings(self, include_hidden=False):
        """Call on the Tk thread.  The embedded 開始画面の確認 panel and start-preview Toplevels."""
        root = self._tk_root()
        if root is None:
            raise BridgeError(503, "no_root", "the Tk root is not available")
        items = dialogs.list_embedded_panels(root, self.app, include_hidden)
        for item in dialogs.list_tk_dialogs(root, include_hidden=include_hidden):
            if item.get("kind") == "tk" and dialogs.preview_button(item, "confirm") is not None:
                items.append(item)
        return items

    def start_preview_state(self, include_hidden=False):
        flags = self.start_preview_flags()
        try:
            items = self.run_on_gui(lambda: self._preview_listings(include_hidden), timeout=DIALOG_GUI_TIMEOUT_SECONDS)
            tk_error = None
        except BridgeError as error:
            items, tk_error = [], error.code
        for item in items:
            cancel = dialogs.preview_button(item, "cancel")
            confirm = dialogs.preview_button(item, "confirm")
            item["cancel"] = {key: cancel[key] for key in ("text", "enabled", "id")} if cancel else None
            item["confirm"] = {key: confirm[key] for key in ("text", "enabled", "id")} if confirm else None
        flags.update({"previews": items, "count": len(items), "tk_error": tk_error})
        return flags

    def answer_start_preview(self, body):
        action = str(body.get("action", "") or "").strip().lower()
        if action not in ("cancel", "confirm"):
            raise BridgeError(400, "bad_action", "action must be cancel or confirm")
        include_hidden = _flag(body.get("include_hidden"))
        root = self._tk_root()
        if root is None:
            raise BridgeError(503, "no_root", "the Tk root is not available")

        def press():
            # Runs on the Tk thread; DialogError is converted here so run_on_gui
            # passes it through as a BridgeError instead of a 500 gui_error.
            try:
                items = self._preview_listings(include_hidden)
                wanted = body.get("id") or body.get("dialog")
                if wanted:
                    items = [item for item in items if str(item.get("id", "")).lower() == str(wanted).strip().lower()]
                if not items:
                    raise DialogError(404, "no_start_preview", "no start confirmation is pending"
                                      + (" (flags: {})".format(self.start_preview_flags())))
                if len(items) > 1:
                    raise DialogError(409, "ambiguous_dialog", "several start confirmations; pass id: {}".format(
                        [item.get("id") for item in items]))
                item = items[0]
                button = dialogs.preview_button(item, action)
                if button is None:
                    raise DialogError(404, "no_button", "the start confirmation has no {} button".format(action))
                if not button.get("enabled", True):
                    raise DialogError(409, "button_disabled",
                                      "「{}」 is disabled (still loading the reference image or verifying); retry shortly"
                                      .format(button.get("text")))
                if action == "confirm" and getattr(self.app, "_command_start_preview_pending", False):
                    self._refuse_start("start_preview")     # the main pane's; a restart does not stop the other pane's
                return dialogs.answer_tk_dialog(root, item, button["text"])
            except DialogError as error:
                raise BridgeError(error.status, error.code, error.message)

        result = self.run_on_gui(press, timeout=DIALOG_GUI_TIMEOUT_SECONDS)
        result["action"] = action
        result["recorded"] = self._record_dialog_answer(result)
        result["flags"] = self.start_preview_flags()
        return result

    # ------------------------------------------------------- InputSet (Tk thread)
    def _input_sets_data(self):
        reader = getattr(self.app, "_read_input_sets", None)
        if not callable(reader):
            return {"input_sets": {}, "combined_sets": {}, "startup": {}}
        try:
            data = reader() or {}
        except Exception as error:
            raise BridgeError(500, "input_sets_unreadable", repr(error))
        data.setdefault("input_sets", {})
        data.setdefault("combined_sets", {})
        data.setdefault("startup", {})
        return data

    def _gui_input_set_state(self):
        app = self.app
        data = self._input_sets_data()
        return {"profile": str(getattr(app, "profile", "") or ""),
                "active": str(getattr(app, "_active_input_set_name", "") or ""),
                "selected": self._var_text(app, "input_set_name"),
                "available": list(data["input_sets"]),
                "combined_sets": {name: item.get("input_set") for name, item in data["combined_sets"].items()
                                  if isinstance(item, dict)},
                "startup": data["startup"]}

    def _read_profile_input_sets(self, profile):
        path_fn = getattr(self.app, "_input_sets_path", None)
        if not callable(path_fn):
            raise BridgeError(503, "no_profiles", "the InputSet file location is unknown")
        profiles_dir = os.path.dirname(os.path.dirname(os.path.abspath(path_fn())))
        path = os.path.join(profiles_dir, str(profile), "input_sets.json")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            raise BridgeError(404, "profile_not_found", "no profile {!r} under {}".format(profile, profiles_dir))
        except (OSError, ValueError) as error:
            raise BridgeError(500, "input_sets_unreadable", "{}: {}".format(path, error))
        return data if isinstance(data, dict) else {}

    def _gui_input_set_apply(self, body):
        """Select and apply a saved InputSet like the GUI's 呼び出し (queued: it opens devices and may ask)."""
        app = self.app
        name = str(body.get("name", "") or "").strip()
        if not name:
            raise BridgeError(400, "bad_input_set", "name is required")
        data = self._input_sets_data()
        imported = False
        from_profile = str(body.get("from_profile", "") or "").strip()
        if name not in data["input_sets"] and from_profile:
            source = self._read_profile_input_sets(from_profile).get("input_sets", {})
            item = source.get(name)
            if not isinstance(item, dict):
                raise BridgeError(404, "input_set_not_found", "profile {!r} has no InputSet {!r}; available: {}".format(
                    from_profile, name, sorted(source)))
            writer = getattr(app, "_write_input_sets", None)
            if not callable(writer):
                raise BridgeError(503, "no_profiles", "this PokeCon cannot write its InputSet file")
            data["input_sets"][name] = json.loads(json.dumps(item))
            writer(data)
            imported = True
        if name not in data["input_sets"]:
            raise BridgeError(404, "input_set_not_found", "no InputSet {!r}; available: {}".format(
                name, sorted(data["input_sets"])))
        if command_running(getattr(app, "cur_command", None)):
            raise BridgeError(409, "command_running", "stop the Command before switching the InputSet")
        loader = getattr(app, "load_input_set", None)
        if not callable(loader):
            raise BridgeError(503, "no_input_set_loader", "load_input_set is not available")
        app.input_set_name.set(name)
        app._gui_action_queue.put(loader)     # opens camera / Serial; device confirmations go through /dialogs
        return {"requested": True, "name": name, "imported": imported,
                "note": "poll /status (serial_open, camera.opened) and /dialogs for device confirmations"}

    # --------------------------------------------------- recording retention
    def _retention_snapshot(self):
        snapshot_fn = getattr(self.app, "_recording_retention_snapshot", None)
        if not callable(snapshot_fn):
            raise BridgeError(503, "no_retention", "this PokeCon has no recording retention support")
        return self.run_on_gui(snapshot_fn)

    def recordings_report(self, dry_run=True, reason="bridge"):
        """Scan (and unless ``dry_run`` delete) recording folders older than the retention window."""
        snapshot = self._retention_snapshot()
        plan = RecordingRetention.scan_recordings(snapshot["output_dirs"], snapshot["keep_hours"],
                                                  excluded=snapshot["excluded"])
        result = RecordingRetention.prune_recordings(plan, dry_run=dry_run)
        text = RecordingRetention.describe(result, reason)
        if not dry_run and (result["deleted"] or result["errors"]):
            show = getattr(self.app, "show_output", None)
            if callable(show):
                try:
                    show("Analysis", text=text)
                except Exception:
                    pass
        return {"retention_hours": snapshot["keep_hours"], "output_dirs": snapshot["output_dirs"],
                "roots": plan["roots"], "cutoff": plan["cutoff"], "disabled": plan["disabled"],
                "excluded": snapshot["excluded"], "dry_run": dry_run,
                "candidates": plan["candidates"], "candidate_bytes": plan["candidate_bytes"],
                "skipped": plan["skipped"], "recent": plan["recent"],
                "deleted": [] if dry_run else result["deleted"], "freed_bytes": 0 if dry_run else result["freed_bytes"],
                "errors": result["errors"], "summary": text}

    def set_recording_retention(self, body):
        try:
            hours = float(body.get("hours"))
        except (TypeError, ValueError):
            raise BridgeError(400, "bad_hours", "hours must be a number (0 disables the automatic deletion)")
        if hours < 0 or hours > 100000:
            raise BridgeError(400, "bad_hours", "hours must be within 0..100000")
        setter = getattr(self.app, "_set_recording_retention_hours", None)
        if not callable(setter):
            raise BridgeError(503, "no_retention", "this PokeCon has no recording retention support")
        applied = self.run_on_gui(lambda: setter(hours))
        return {"retention_hours": applied, "saved": True}

    # -------------------------------------------- Step 実行設定 dialog (Tk thread)
    def _run_dialog_candidates(self, include_hidden=False):
        """Call on the Tk thread.  Whatever holds Start/Reload: the pending Step 実行設定
        Toplevel (even while withdrawn), the quick-run panel's dialog placement, or its
        embedded confirmation."""
        app = self.app
        items = []
        pending = getattr(app, "_command_run_dialog", None)
        dialog = getattr(pending, "dialog", None)
        if dialog is not None:
            try:
                if dialog.winfo_exists():
                    info = dialogs.describe_tk_dialog(dialog)
                    info["source"] = "step_settings"
                    items.append(info)
            except Exception:
                pass
        panel = getattr(app, "command_quick_run", None)
        host = getattr(panel, "host", None)
        window = getattr(host, "window", None)
        if window is not None:
            try:
                if window.winfo_exists():
                    info = dialogs.describe_tk_dialog(window)
                    if info["visible"] or include_hidden:
                        info["source"] = "quick_run_dialog"
                        items.append(info)
            except Exception:
                pass
        confirmation = getattr(panel, "confirmation", None)
        if confirmation is not None:
            try:
                # Packed counts as shown: on another notebook tab it is not mapped
                # but still holds Start (e.g. the after-restart confirmation).
                if confirmation.winfo_exists() and (confirmation.winfo_ismapped() or include_hidden
                                                    or confirmation.winfo_manager()):
                    info = dialogs.describe_embedded_panel(confirmation)
                    info["title"] = info["title"] or "開始の確認"
                    info["source"] = "quick_run_confirmation"
                    items.append(info)
            except Exception:
                pass
        for info in items:
            cancel = dialogs.run_dialog_button(info, "cancel")
            confirm = dialogs.run_dialog_button(info, "confirm")
            info["cancel"] = {key: cancel[key] for key in ("text", "enabled", "id")} if cancel else None
            info["confirm"] = {key: confirm[key] for key in ("text", "enabled", "id")} if confirm else None
        return items

    def run_dialog_state(self, include_hidden=False):
        flags = {"pending": getattr(self.app, "_command_run_dialog", None) is not None,
                 "start_preview_pending": bool(getattr(self.app, "_command_start_preview_pending", False)),
                 "commands_loaded": bool(getattr(self.app, "_commands_loaded", True)),
                 # 2026-11-10: /run-dialog/select, /run-dialog/steps, /command/start with step / debug.
                 # pokecon_ctl refuses --step / --debug when an older PokeCon lacks this (it would
                 # ignore them and just press Start).
                 "step_selection": True,
                 # 2026-12-06 F134: mode (a start tab of COMMAND_RUN_MODES / the companion pane's 「実行内容」).
                 # pokecon_ctl refuses --mode when an older PokeCon lacks this.
                 "run_mode_selection": True}
        if self._tk_root() is None:
            flags.update({"dialogs": [], "count": 0, "tk_error": "no_root"})
            return flags
        try:
            items = self.run_on_gui(lambda: self._run_dialog_candidates(include_hidden), timeout=DIALOG_GUI_TIMEOUT_SECONDS)
            tk_error = None
        except BridgeError as error:
            items, tk_error = [], error.code
        flags.update({"dialogs": items, "count": len(items), "tk_error": tk_error})
        if flags["pending"] and not items and tk_error is None:
            flags["note"] = ("_command_run_dialog is set but no window is attached: Start is inside "
                             "_prompt_command_run_settings (a nested popup? see /dialogs with include_hidden)")
        return flags

    def answer_run_dialog(self, body):
        action = str(body.get("action", "") or "").strip().lower()
        if action not in ("cancel", "confirm", "activate"):
            raise BridgeError(400, "bad_action", "action must be cancel, confirm or activate")
        include_hidden = _flag(body.get("include_hidden"))
        root = self._tk_root()
        if root is None:
            raise BridgeError(503, "no_root", "the Tk root is not available")

        def press():
            try:
                if action == "activate":
                    pending = getattr(self.app, "_command_run_dialog", None)
                    if pending is None:
                        raise DialogError(404, "no_run_dialog", "no Step 実行設定 dialog is pending")
                    pending.activate()
                    return {"action": action, "activated": True, "flags": self.run_dialog_flags()}
                # The pending Step 実行設定 dialog is always a candidate (even withdrawn);
                # hidden quick-run windows only with include_hidden.
                items = self._run_dialog_candidates(include_hidden)
                wanted = body.get("id") or body.get("dialog")
                if wanted:
                    items = [item for item in items if str(item.get("id", "")).lower() == str(wanted).strip().lower()]
                if not items:
                    raise DialogError(404, "no_run_dialog", "no Step 実行設定 / 開始位置 dialog is open"
                                      + " (flags: {})".format(self.run_dialog_flags()))
                if len(items) > 1:
                    raise DialogError(409, "ambiguous_dialog", "several dialogs; pass id: {}".format(
                        [(item.get("id"), item.get("source")) for item in items]))
                item = items[0]
                button = dialogs.run_dialog_button(item, action)
                if button is None:
                    if action == "cancel" and item.get("kind") == "tk":
                        toplevel = root.nametowidget(item["id"][3:])
                        if dialogs.invoke_close_protocol(toplevel):
                            try:
                                closed = not toplevel.winfo_exists() or toplevel.state() != "normal"
                            except Exception:
                                closed = True
                            return {"dialog": {key: item[key] for key in ("id", "kind", "title", "text")},
                                    "button": {"text": "×", "name": "close", "ctrl_id": None, "id": None},
                                    "method": "wm_delete_window", "closed": closed}
                    raise DialogError(404, "no_button", "the dialog has no {} button: {}".format(
                        action, [button["text"] for button in item.get("buttons", [])]))
                if not button.get("enabled", True):
                    raise DialogError(409, "button_disabled", "「{}」 is disabled".format(button.get("text")))
                if action == "confirm":
                    self._refuse_start(item.get("source"))
                return dialogs.answer_tk_dialog(root, item, button["text"])
            except DialogError as error:
                raise BridgeError(error.status, error.code, error.message)

        result = self.run_on_gui(press, timeout=DIALOG_GUI_TIMEOUT_SECONDS)
        result["action"] = action
        if action != "activate":
            result["recorded"] = self._record_dialog_answer(result)
        result["flags"] = self.run_dialog_flags()
        return result

    def run_dialog_flags(self):
        return {"pending": getattr(self.app, "_command_run_dialog", None) is not None,
                "start_preview_pending": bool(getattr(self.app, "_command_start_preview_pending", False))}

    # ------------------- start Step / debug items of the start dialogs (2026-11-10)
    @staticmethod
    def _selection_request(body):
        """(step, debug, mode, confirm) of a request body; 400 for a malformed debug list or mode with step."""
        try:
            step = runsel.parse_step(body.get("step"))
            debug = runsel.parse_debug(body.get("debug"))
            mode = runsel.parse_mode(body.get("mode"))
            if mode is not None and (step is not None or debug):
                runsel.SourceOptions("", {}).plan(step, debug, mode)   # raises mode_with_step
        except SelectionError as error:
            raise BridgeError(error.status, error.code, error.message, error.details)
        return step, debug, mode, _flag(body.get("confirm"))

    @staticmethod
    def _gui_guard(function):
        """Run ``function`` (Tk thread) with SelectionError / DialogError reported as BridgeError."""
        try:
            return function()
        except SelectionError as error:
            raise BridgeError(error.status, error.code, error.message, error.details)
        except DialogError as error:
            raise BridgeError(error.status, error.code, error.message)

    def _selected_main_command(self):
        selected = getattr(self.app, "_selected_command_name", None)
        if not callable(selected):
            return ""
        try:
            return str(selected() or "")
        except Exception:
            return ""

    def _main_run_options(self, name):
        reader = getattr(self.app, "_command_run_options", None)
        if not callable(reader):
            raise BridgeError(503, "no_run_options", "this PokeCon cannot read the Commands start options")
        if not name:
            raise BridgeError(400, "bad_command", "select a Command first (or pass its name)")
        return reader(name) or {}

    @staticmethod
    def _quick_run_dialog_mode(panel):
        check = getattr(getattr(panel, "host", None), "dialog_mode", None)
        try:
            return bool(callable(check) and check())
        except Exception:
            return False

    def _selection_target(self, wanted_id=None, include_hidden=False, confirm=False):
        """Tk thread: (target, listing) of the open start dialog, or the Commands-tab panel when none is open."""
        app = self.app
        items = self._run_dialog_candidates(include_hidden)
        if wanted_id:
            wanted = str(wanted_id).strip().lower()
            items = [item for item in items if str(item.get("id", "")).lower() == wanted]
        panel = getattr(app, "command_quick_run", None)
        targets = []
        for item in items:
            if item.get("source") == "step_settings":
                controls = getattr(getattr(app, "_command_run_dialog", None), "controls", None)
                if not isinstance(controls, dict):
                    raise BridgeError(409, "run_dialog_not_ready",
                                      "the Step 実行設定 dialog exposes no selection controls (still building, or "
                                      "PokeCon was started before 2026-11-10); use run-dialog --confirm / --cancel")
                targets.append((runsel.StepSettingsTarget(controls), item))
            elif panel is not None:
                targets.append((runsel.QuickRunTarget(panel, item.get("source")), item))
        if not targets:
            if not wanted_id and panel is not None and not self._quick_run_dialog_mode(panel):
                # 「Commandsタブに表示」: the panel is the start dialog; its start button is Start.
                return runsel.QuickRunTarget(panel, "quick_run_panel"), None
            raise BridgeError(404, "no_run_dialog",
                              "no 開始位置 / Step実行設定 dialog is open; `start NAME --step STEP` presses Start and "
                              "selects in the dialog it opens (flags: {})".format(self.run_dialog_flags()))
        if len(targets) > 1:
            quick = [pair for pair in targets if isinstance(pair[0], runsel.QuickRunTarget)]
            if len(quick) == len(targets) and not confirm:
                # The dialog and its embedded confirmation are one panel: selecting is the same in both.
                return next((pair for pair in quick if pair[1].get("source") == "quick_run_dialog"), quick[0])
            raise BridgeError(409, "ambiguous_dialog", "several dialogs; pass id: {}".format(
                [(item.get("id"), item.get("source")) for _target, item in targets]))
        return targets[0]

    def _selection_result(self, target, item, before, after):
        result = {"source": target.source, "command": after.get("command", ""),
                  "dialog": {key: item.get(key) for key in ("id", "kind", "title", "visible")} if item else None,
                  "start": after.get("start"), "choice": after.get("choice"), "tab": after.get("tab"),
                  "run_mode": after.get("run_mode"),
                  "debug": after.get("debug", {}), "changed": runsel.selection_changes(before, after),
                  "status_text": after.get("status_text", ""), "confirmed": False, "start_pressed": False}
        if item is not None:
            button = dialogs.run_dialog_button(item, "confirm")
            result["confirm_button"] = {key: button[key] for key in ("text", "enabled", "id")} if button else None
        else:
            text = self._start_text()
            result["confirm_button"] = {"text": text or "Start", "enabled": text == "Start", "id": None}
        return result

    def _refuse_start(self, source=""):
        """Tk thread: refuse (BridgeError) where startPlay would return without starting anything.

        ``source`` is the start dialog whose button is about to be pressed.  ``step_settings`` and
        ``start_preview`` belong to a Start already under way: only a waiting restart still ends that one.
        """
        app = self.app
        if getattr(app, "_command_debug_restart_request", None) is not None:
            raise BridgeError(409, "restart_pending",
                              "PokeCon is about to restart (it waits for the recording to be closed); Start does nothing now")
        if source not in ("step_settings", "start_preview") and any(getattr(app, name, None) is not None for name in (
                "_command_debug_pulse_job", "_command_debug_retest_request", "_command_debug_fresh_start_request",
                "_command_debug_fresh_start_launch")):
            raise BridgeError(409, "not_idle", "the Command debug panel is working (調整入力／再試験・はじめからの準備中); "
                                               "Start does nothing until it ends")

    def _consume_restart_confirmation(self, body):
        app = self.app
        if getattr(app, "_restart_needs_start_confirmation", False) and _flag(body.get("confirm_restart")):
            app._restart_needs_start_confirmation = False

    def _gui_run_dialog_select(self, body, step, debug, mode, confirm):
        """Tk thread: set ``step`` / ``debug`` / ``mode`` (start tab) in the open start dialog; press its start
        button only with ``confirm``."""
        def work():
            target, item = self._selection_target(body.get("id") or body.get("dialog"),
                                                  _flag(body.get("include_hidden")), confirm)
            if mode is not None and item is not None and item.get("source") == "quick_run_confirmation":
                # Its 「内容を確認して実行」 belongs to what the earlier Start asked; switching tabs under it
                # and pressing it would answer the old question.
                raise BridgeError(409, "tab_confirmation_pending",
                                  "a start confirmation is shown: press it (run-dialog --confirm --id {0}) or cancel "
                                  "it (run-dialog --cancel --id {0}) before choosing a tab".format(item.get("id")))
            button = None
            if confirm and item is None:
                # The Commands-tab panel: its start button is the main Start.  Refuse before changing anything.
                self._main_start_checks(body, consume_restart=False)
            elif confirm:
                button = dialogs.run_dialog_button(item, "confirm")
                if button is None:
                    raise BridgeError(404, "no_button", "the dialog has no start button: {}".format(
                        [entry["text"] for entry in item.get("buttons", [])]))
                if not button.get("enabled", True):
                    raise BridgeError(409, "button_disabled", "「{}」 is disabled".format(button.get("text")))
                self._refuse_start(item.get("source"))
            target.prepare()
            before = target.snapshot()
            target.apply(target.plan(step, debug, mode))   # plan() refuses unknown names before anything changes
            if mode is not None and isinstance(target, runsel.QuickRunTarget):
                self._hide_tab_confirmation(target.panel)
            after = target.snapshot()
            result = self._selection_result(target, item, before, after)
            if confirm and item is None:
                self._consume_restart_confirmation(body)
                self.app._gui_action_queue.put(self.app.startPlay)
                result.update({"confirmed": True, "start_pressed": True, "requested": True})
            elif confirm:
                root = self._tk_root()
                if root is None:
                    raise BridgeError(503, "no_root", "the Tk root is not available")
                result["pressed"] = dialogs.answer_tk_dialog(root, item, button["text"])
                result["confirmed"] = True
            return result
        return self._gui_guard(work)

    def select_run_dialog(self, body, pane=None):
        """``POST /run-dialog/select``: choose the start Step / debug items in the open start dialog."""
        if normalize_pane(pane) == COMPANION_PANE:
            raise BridgeError(404, "no_run_dialog", "the companion pane shows no 開始位置 dialog; use "
                              "start --pane 2 NAME --step STEP --debug NAME=1 --confirm (its Start takes them directly)")
        step, debug, mode, confirm = self._selection_request(body)
        wait = self._selection_wait(body)
        result = self.run_on_gui(lambda: self._gui_run_dialog_select(body, step, debug, mode, confirm),
                                 timeout=GUI_TIMEOUT_SECONDS)
        if mode and result.get("run_mode") and result.get("confirmed"):   # a tab (story starts as before)
            result.update(self._await_tab_start(wait))
        result["recorded"] = self._record_run_selection(result)
        result["flags"] = self.run_dialog_flags()
        return result

    @staticmethod
    def _selection_wait(body):
        try:
            wait = float(body.get("wait", RUN_DIALOG_WAIT_SECONDS))
        except (TypeError, ValueError):
            raise BridgeError(400, "bad_wait", "wait must be seconds")
        return max(0.5, min(RUN_DIALOG_MAX_WAIT_SECONDS, wait))

    @staticmethod
    def _hide_tab_confirmation(panel):
        """Tk thread: a tab's Start asks its confirmation (prepare_start's message) again; hide one left from an
        earlier Start, so ``tab_start`` reports the new one and no stale button is pressed."""
        confirmation = getattr(panel, "confirmation", None)
        if confirmation is not None:
            try:
                confirmation.pack_forget()
            except Exception:
                pass

    def _main_command_classes(self, name):
        """The classes the main pane's 開始位置 panel reads COMMAND_RUN_MODES from (CommandQuickRun.refresh_modes)."""
        reader = getattr(self.app, "_command_classes", None)
        if not callable(reader):
            raise BridgeError(503, "no_run_modes", "this PokeCon cannot read the Commands' start tabs")
        return list(reader(name) or [])

    def _gui_start_select_begin(self, body, step, debug, mode, confirm):
        """Tk thread, first half of ``start`` with step / debug / mode: validate, then select or press Start."""
        def work():
            app = self.app
            panel = getattr(app, "command_quick_run", None)
            name = str(body.get("name", "") or "").strip() or self._selected_main_command()
            options = self._main_run_options(name)
            modes = []
            if mode is not None:
                owners = self._main_command_classes(name)
                if not owners:     # e.g. the bare NAME: the list shows "NAME (folder)" (CommandLoader)
                    raise BridgeError(404, "command_not_found",
                                      "no loaded command named {!r} (give the name as the Commands list shows it, "
                                      "e.g. 'SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)'); nothing was "
                                      "pressed".format(name))
                modes = runsel.run_modes(owners)
            # Unknown Step / debug item / start tab: refuse before selecting the Command or pressing anything.
            runsel.SourceOptions(name, options, allow_special=panel is not None, run_modes=modes).plan(step, debug, mode)
            if mode is not None and panel is None:
                raise BridgeError(409, "no_mode_tabs", "this PokeCon's Start opens the Step 実行設定 dialog, which has "
                                                       "no start tabs; nothing was pressed")
            if panel is None and not (options.get("enabled") and options.get("locations")):
                errors = list(options.get("source_errors") or [])
                raise BridgeError(409, "no_run_settings",
                                  "{!r} has no Step 実行設定 (no start locations{}); Start would run it from its own "
                                  "start, so nothing was pressed".format(name, "; " + " / ".join(errors) if errors else ""))
            self._main_start_checks(body, consume_restart=False)
            if not getattr(app, "_commands_loaded", True):   # startPlay would return without a dialog
                raise BridgeError(409, "commands_loading", "Commands are still loading; retry after they finish")
            if panel is None:
                self._consume_restart_confirmation(body)
                app._gui_action_queue.put(app.startPlay)
                return {"wait_for": "step_settings", "before": None}
            tab_mode = not self._quick_run_dialog_mode(panel)
            target = runsel.QuickRunTarget(panel, "quick_run_panel" if tab_mode else "quick_run_dialog")
            target.prepare()
            before = target.snapshot()
            target.apply(target.plan(step, debug, mode))
            if mode is not None:
                self._hide_tab_confirmation(panel)
            if tab_mode:
                result = self._selection_result(target, None, before, target.snapshot())
                if confirm:
                    self._consume_restart_confirmation(body)
                    app._gui_action_queue.put(app.startPlay)
                    result.update({"confirmed": True, "start_pressed": True, "requested": True})
                else:
                    result["note"] = ("Start was not pressed (no confirm): the Commands tab's 開始位置 panel now "
                                      "shows this selection; start it with start --confirm (or the GUI's Start)")
                return {"result": result}
            # Dialog placement: selected beforehand, so Start opens the dialog already showing it.
            panel._dialog_accepted = False      # never let this Start skip the dialog
            self._consume_restart_confirmation(body)
            app._gui_action_queue.put(app.startPlay)
            return {"wait_for": "quick_run_dialog", "before": before}
        return self._gui_guard(work)

    def _gui_run_dialog_probe(self, wait_for):
        """Tk thread: has Start's dialog (``wait_for`` source) appeared?"""
        app = self.app
        for item in self._run_dialog_candidates(False):
            if item.get("source") != wait_for or not item.get("visible"):
                continue
            if wait_for == "step_settings" and not isinstance(
                    getattr(getattr(app, "_command_run_dialog", None), "controls", None), dict):
                continue
            return {"state": "ready", "id": item.get("id")}
        if getattr(app, "_command_start_preview_pending", False):
            return {"state": "preview_pending",
                    "message": "Start went on to the start confirmation (開始画面の確認); answer it with start-preview"}
        if self._start_text() == "Stop":
            return {"state": "started_without_dialog",
                    "message": "the Command started without showing the start dialog"}
        return {"state": "waiting"}

    def start_with_selection(self, body):
        """``POST /command/start`` with ``step`` / ``debug`` / ``confirm`` on the main pane.

        Validates first (nothing is pressed for an unknown name), then: the
        Commands-tab panel is set directly (Start only with ``confirm``); the
        dialog placement and the Step 実行設定 dialog are opened with Start, the
        selection is made in them and their start button is pressed only with
        ``confirm``.  ``mode`` selects a start tab instead of a Step; with
        ``confirm`` the reply waits for the tab to start or to ask its own
        confirmation (``tab_start``), which is never pressed here.
        """
        step, debug, mode, confirm = self._selection_request(body)
        wait = self._selection_wait(body)
        plan = self.run_on_gui(lambda: self._gui_start_select_begin(body, step, debug, mode, confirm))
        result = plan.get("result")
        if result is None:
            deadline = self.clock() + wait
            while True:
                probe = self.run_on_gui(lambda: self._gui_run_dialog_probe(plan["wait_for"]),
                                        timeout=DIALOG_GUI_TIMEOUT_SECONDS)
                if probe["state"] == "ready":
                    break
                if probe["state"] != "waiting":
                    raise BridgeError(409, probe["state"], probe["message"],
                                      {"start_pressed": True, "flags": self.run_dialog_flags()})
                if self.clock() >= deadline:
                    raise BridgeError(504, "run_dialog_timeout",
                                      "Start was pressed but no {} dialog appeared within {:g} s; see run-dialog, "
                                      "dialogs and status".format(plan["wait_for"], wait),
                                      {"start_pressed": True, "flags": self.run_dialog_flags()})
                self.sleep(RUN_DIALOG_POLL_SECONDS)
            selection = dict(body)
            selection.update({"id": probe["id"], "include_hidden": False})
            result = self.run_on_gui(lambda: self._gui_run_dialog_select(selection, step, debug, mode, confirm),
                                     timeout=GUI_TIMEOUT_SECONDS)
            if plan.get("before") is not None:
                result["changed"] = runsel.selection_changes(plan["before"], result)
            result["start_pressed"] = True      # Start opened the dialog; ``confirmed`` = its start button
        if mode and result.get("run_mode") and result.get("confirmed"):   # a tab (story starts as before)
            result.update(self._await_tab_start(wait))
        result["recorded"] = self._record_run_selection(result)
        result["flags"] = self.run_dialog_flags()
        return result

    def _gui_tab_start_probe(self):
        """Tk thread: after a start tab's Start, has it started or asked its confirmation (prepare_start's message)?"""
        for item in self._run_dialog_candidates(False):
            if item.get("source") == "quick_run_confirmation":
                return {"state": "confirmation", "id": item.get("id"), "text": item.get("text"),
                        "confirm": item.get("confirm"), "cancel": item.get("cancel")}
        if self._start_text() == "Stop":
            return {"state": "started"}
        status = getattr(getattr(self.app, "command_quick_run", None), "status", None)
        try:
            text = str(status.get()) if status is not None else ""
        except Exception:
            text = ""
        return {"state": "waiting", "status_text": text}

    def _await_tab_start(self, wait):
        """Poll ``_gui_tab_start_probe`` up to ``wait`` s; the tab's confirmation is reported, not pressed."""
        deadline = self.clock() + wait
        while True:
            probe = self.run_on_gui(self._gui_tab_start_probe, timeout=DIALOG_GUI_TIMEOUT_SECONDS)
            if probe["state"] != "waiting" or self.clock() >= deadline:
                break
            self.sleep(RUN_DIALOG_POLL_SECONDS)
        result = {"tab_start": probe}
        if probe["state"] == "confirmation":
            result["note"] = ("the tab asks to confirm its settings (tab_start.text); after reading it, press "
                              "「{}」 with run-dialog --confirm --id {}".format(
                                  (probe.get("confirm") or {}).get("text") or "内容を確認して実行", probe.get("id")))
        elif probe["state"] == "waiting":
            result["note"] = ("the tab neither started nor asked a confirmation within {:g} s (status_text: {!r}); "
                              "see status / run-dialog".format(wait, probe.get("status_text", "")))
        return result

    def run_dialog_steps(self, query, pane=None):
        """``GET /run-dialog/steps``: the start Steps (``filter`` / ``limit``) and debug items with their values."""
        text = str(query.get("filter", "") or "")
        try:
            limit = int(query.get("limit") or 100)
        except (TypeError, ValueError):
            raise BridgeError(400, "bad_limit", "limit must be a number")
        if normalize_pane(pane) == COMPANION_PANE:
            target = self.companion_target()
            return self.run_on_gui(lambda: self._gui_guard(
                lambda: self._companion_step_listing(target, query.get("name"), text, limit)))
        return self.run_on_gui(lambda: self._gui_guard(lambda: self._gui_step_listing(query, text, limit)))

    def _gui_step_listing(self, query, text, limit):
        app = self.app
        panel = getattr(app, "command_quick_run", None)
        selected = self._selected_main_command()
        name = str(query.get("name", "") or "").strip()
        if not name:
            target = None
            try:
                target, _item = self._selection_target(query.get("id"), _flag(query.get("include_hidden")))
            except BridgeError as error:
                if error.code not in ("no_run_dialog", "run_dialog_not_ready", "ambiguous_dialog"):
                    raise
            if target is None and panel is not None:
                target = runsel.QuickRunTarget(panel, "quick_run_dialog" if self._quick_run_dialog_mode(panel)
                                               else "quick_run_panel")
            if isinstance(target, runsel.QuickRunTarget) and selected and target.command() != selected:
                target = None          # the panel still shows another Command: read the selected one's source
            if target is not None:
                listing = runsel.step_listing(target, text, limit)
                snapshot = target.snapshot()
                listing["current"] = {key: snapshot.get(key) for key in ("choice", "start", "tab")}
                return listing
        name = name or selected
        options = self._main_run_options(name)
        saved = ((getattr(app, "command_start_overrides", None) or {}).get(name) or {}).get("debug") or {}
        listing = runsel.step_listing(runsel.SourceOptions(name, options, saved, allow_special=panel is not None),
                                      text, limit)
        if options.get("source_errors"):
            listing["source_errors"] = list(options["source_errors"])
        return listing

    def _record_run_selection(self, result):
        text = runsel.describe_selection(result)
        logger = getattr(self.app, "_logger", None)
        if logger is not None:
            try:
                logger.info(text)
            except Exception:
                pass
        show = getattr(self.app, "show_output", None)
        if not callable(show):
            return False
        try:
            show("Analysis", text=text)
            return True
        except Exception:
            return False

    def _record_dialog_answer(self, result):
        dialog = result.get("dialog", {})
        pressed = result.get("button", {})
        text = "[Claude Codeブリッジ] ダイアログ「{}」の「{}」を押しました（{}, {}, {}）".format(
            dialog.get("title") or "(無題)", pressed.get("text") or pressed.get("name") or pressed.get("ctrl_id"),
            dialog.get("kind"), result.get("method"), "閉じた" if result.get("closed") else "まだ開いている")
        logger = getattr(self.app, "_logger", None)
        if logger is not None:
            try:
                logger.info(text)
            except Exception:
                pass
        show = getattr(self.app, "show_output", None)
        if not callable(show):
            return False
        try:
            show("Analysis", text=text)
            return True
        except Exception:
            return False


class ExternalControlBridge(_DialogSupport):
    """Owns the loopback HTTP server, the token and the descriptor file."""

    def __init__(self, app, descriptor_dir=None, clock=time.monotonic, sleep=time.sleep):
        self.app = app
        self.clock = clock
        self.sleep = sleep
        self.descriptor_dir = descriptor_dir or default_descriptor_dir()
        self._lock = threading.RLock()
        self._server = None
        self._thread = None
        self._token = None
        self._port = 0
        self._enabled = False
        self._active_jobs = {}
        self.held = ()
        self._override_owned = False
        # Companion pane (CompanionPane): (pane, KeyPress, PaneHolds) bound to
        # the current pane object, and the bridge's own sender worker for it.
        self._companion = None
        self._companion_queue = None
        self._companion_thread = None
        # Bridge-owned Tk pump (start_gui_pump): None until Window.py starts it.
        self._gui_root = None
        self._gui_queue = None
        self._gui_pump_id = None
        # The last /restart request: requested_at, and the result of
        # restart_pokecon_same_settings once it returned (None while it waits
        # for its confirmation popup).
        self.restart_state = None
        self.idle_seconds = DEFAULT_IDLE_MINUTES * 60.0
        self.enabled_at = None
        self.last_request_at = None
        self.request_count = 0
        self.last_error = ""
        self.last_disable_reason = ""
        self.enabled_by = ""

    # ------------------------------------------------------------------ state
    @property
    def enabled(self):
        return self._enabled

    @property
    def port(self):
        return self._port

    @property
    def token(self):
        return self._token

    @property
    def descriptor_path(self):
        return os.path.join(self.descriptor_dir, "{}.json".format(os.getpid()))

    def descriptor(self):
        return {"version": BRIDGE_VERSION, "pid": os.getpid(),
                "profile": str(getattr(self.app, "profile", "") or ""),
                "addr": "127.0.0.1", "port": self._port, "token": self._token,
                "token_header": TOKEN_HEADER, "enabled_by": self.enabled_by,
                "started_at": datetime.datetime.now().isoformat(timespec="seconds"),
                "python": os.path.basename(getattr(sys, "executable", "") or "")}

    def idle_text(self):
        if self.idle_seconds <= 0:
            return "自動OFFなし"
        left = self.idle_seconds_left()
        if left is None:
            return "自動OFF {:.0f}分".format(self.idle_seconds / 60.0)
        return "無操作あと{:.0f}分でOFF".format(max(0.0, left) / 60.0)

    def idle_seconds_left(self):
        if self.idle_seconds <= 0 or self.last_request_at is None:
            return None
        return self.idle_seconds - (self.clock() - self.last_request_at)

    def touch(self):
        self.last_request_at = self.clock()
        self.request_count += 1
        note = getattr(self.app, "_note_resource_interaction", None)
        if callable(note):
            try:
                note()
            except Exception:
                pass

    # ------------------------------------------------------------ enable/off
    def enable(self, idle_minutes=DEFAULT_IDLE_MINUTES, source="gui"):
        with self._lock:
            if self._enabled:
                return self.descriptor()
            self.enabled_by = str(source or "gui")
            server = _BridgeServer(("127.0.0.1", 0), _BridgeHandler, self)
            self._server = server
            self._port = int(server.server_address[1])
            self._token = secrets.token_hex(32)
            try:
                self.idle_seconds = max(0.0, float(idle_minutes or 0.0)) * 60.0
            except (TypeError, ValueError):
                self.idle_seconds = DEFAULT_IDLE_MINUTES * 60.0
            self.enabled_at = self.last_request_at = self.clock()
            self.request_count = 0
            self.last_error = ""
            self.last_disable_reason = ""
            self.held = ()
            self._override_owned = False
            self._companion = None
            try:
                self._sweep_stale_descriptors()
                self._write_descriptor()
            except OSError:
                server.server_close()
                self._server = None
                self._port = 0
                self._token = None
                raise
            self._enabled = True
            self._thread = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.25},
                daemon=True, name="ExternalControlBridge")
            self._thread.start()
            return self.descriptor()

    def disable(self, reason="disabled"):
        with self._lock:
            if not self._enabled and self._server is None:
                return False
            self._enabled = False
            self.last_disable_reason = str(reason)
            self._remove_descriptor()
            server, self._server = self._server, None
            jobs = list(self._active_jobs.values())
            self._active_jobs.clear()
            self._token = None
        for job in jobs:
            job.cancel(str(reason))
        self._release_everything(str(reason))
        if server is not None:
            threading.Thread(target=self._stop_server, args=(server,), daemon=True,
                             name="ExternalControlBridgeStop").start()
        self._notify_gui()
        return True

    @staticmethod
    def _stop_server(server):
        try:
            server.shutdown()
        finally:
            server.server_close()

    def _release_everything(self, reason):
        """Drop every bridge hold on every pane (main first, then the companion pane)."""
        targets = [(self.main_target(), self)]
        binding = self._companion
        if binding is not None:
            targets.append((CompanionPaneTarget(self.app, binding[0], binding[1], binding[2]), binding[2]))
        for target, holds in targets:
            if not (holds.held or holds._override_owned):
                continue
            job = BridgeInputJob(self, [BridgeStep("neutral")], allow_disabled=True,
                                 label="release:" + reason, target=target)
            try:
                self._submit(job, wait=1.5)
            except BridgeError:
                holds.held = ()
            if not target.alive():
                # The pane is gone: its Sender was closed (ending the override) with it.
                holds.held = ()
                holds._override_owned = False

    # ------------------------------------------------------------------ panes
    def make_companion_keys(self, sender):
        """The bridge's own KeyPress on the companion Sender (priority, like the on-screen controller)."""
        return KeyPress(sender, priority=True)

    def main_target(self):
        return MainPaneTarget(self.app)

    def companion_target(self, required=True):
        """The companion pane as a target; ``409 no_pane`` (or None) when it is not open."""
        pane = getattr(self.app, "companion_pane", None)
        if pane is None or getattr(pane, "closing", False):
            if required:
                raise BridgeError(409, "no_pane", "the companion pane (2画面) is not open"
                                  if pane is None else "the companion pane is closing")
            return None
        with self._lock:
            binding = self._companion
            if binding is None or binding[0] is not pane:
                binding = (pane, self.make_companion_keys(getattr(pane, "sender", None)), PaneHolds())
                self._companion = binding
        return CompanionPaneTarget(self.app, binding[0], binding[1], binding[2])

    def companion_holds_input(self, pane):
        """Whether the bridge still holds input on this pane (it must not be reconnected yet)."""
        binding = self._companion
        if binding is None or binding[0] is not pane:
            return False
        return bool(binding[2].held or binding[2]._override_owned)

    def target_for(self, pane):
        if normalize_pane(pane) == COMPANION_PANE:
            return self.companion_target()
        return self.main_target()

    @staticmethod
    def requested_pane(query, body):
        if isinstance(body, dict) and body.get("pane") not in (None, ""):
            return body.get("pane")
        return (query or {}).get("pane")

    def _companion_sender_queue(self):
        with self._lock:
            if self._companion_queue is None:
                self._companion_queue = queue.Queue(maxsize=1)
                self._companion_thread = threading.Thread(
                    target=self._companion_loop, args=(self._companion_queue,),
                    daemon=True, name="ExternalControlBridgeCompanion")
                self._companion_thread.start()
            return self._companion_queue

    def _companion_loop(self, jobs):
        while True:
            job = jobs.get()
            try:
                if isinstance(job, BridgeInputJob):
                    job.run(self.app)
            finally:
                jobs.task_done()

    def check_idle(self):
        if not self._enabled:
            return False
        left = self.idle_seconds_left()
        if left is not None and left <= 0.0:
            self.disable("idle_timeout")
            return True
        return False

    def poll_enable_request(self, now=None):
        """Consume a fresh enable request addressed to this PokeCon; None otherwise.

        Called from the GUI every ``ENABLE_REQUEST_POLL_SECONDS`` whether or not the
        bridge is on.  A request naming another pid/profile is left for that PokeCon.
        A stale, future-dated or unreadable file is deleted without enabling anything.
        """
        path = enable_request_path(self.descriptor_dir)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as handle:
                request = json.load(handle)
        except (OSError, ValueError):
            request = None
        if not isinstance(request, dict):
            self._remove_enable_request(path)
            return None
        moment = time.time() if now is None else float(now)
        try:
            age = moment - float(request.get("requested_at"))
        except (TypeError, ValueError):
            age = None
        if age is None or age > ENABLE_REQUEST_MAX_AGE_SECONDS or age < -60.0:
            self._remove_enable_request(path)
            return None
        pid = request.get("pid")
        if pid not in (None, "", 0) and str(pid) != str(os.getpid()):
            return None
        profile = request.get("profile")
        if profile not in (None, "") and str(profile) != str(getattr(self.app, "profile", "") or ""):
            return None
        self._remove_enable_request(path)
        return request

    @staticmethod
    def _remove_enable_request(path):
        try:
            os.remove(path)
        except OSError:
            pass

    def _notify_gui(self):
        gui_queue = getattr(self.app, "_gui_action_queue", None)
        callback = getattr(self.app, "_external_bridge_state_changed", None)
        if gui_queue is not None and callable(callback):
            try:
                gui_queue.put(callback)
            except Exception:
                pass

    # -------------------------------------------------------------- descriptor
    def _write_descriptor(self):
        os.makedirs(self.descriptor_dir, exist_ok=True)
        path = self.descriptor_path
        temporary = path + ".tmp"
        with open(temporary, "w", encoding="utf-8") as handle:
            json.dump(self.descriptor(), handle, ensure_ascii=False, indent=2)
        os.replace(temporary, path)

    def _remove_descriptor(self):
        for path in (self.descriptor_path, self.descriptor_path + ".tmp"):
            try:
                os.remove(path)
            except OSError:
                pass

    def _sweep_stale_descriptors(self):
        try:
            names = os.listdir(self.descriptor_dir)
        except OSError:
            return
        try:
            from InputSetRuntimeRegistry import process_identity
        except Exception:
            return
        for name in names:
            stem, extension = os.path.splitext(name)
            if extension != ".json" or not stem.isdigit():
                continue
            pid = int(stem)
            if pid == os.getpid() or process_identity(pid) is not None:
                continue
            try:
                os.remove(os.path.join(self.descriptor_dir, name))
            except OSError:
                pass

    # ------------------------------------------------------------------- auth
    def authorize(self, client_address, token):
        if not self._enabled:
            raise BridgeError(403, "disabled", "bridge is disabled in this PokeCon")
        host = client_address[0] if client_address else ""
        if host not in LOOPBACK_ADDRESSES:
            raise BridgeError(403, "forbidden", "loopback clients only")
        expected = self._token
        if not expected or not token or not secrets.compare_digest(str(token), expected):
            raise BridgeError(403, "bad_token", "missing or wrong {}".format(TOKEN_HEADER))

    # ---------------------------------------------------------------- dispatch
    def dispatch(self, method, path, query, body):
        self.touch()
        pane = self.requested_pane(query, body)
        if method == "GET":
            if path == "/status":
                return self.status(pane)
            if path == "/controls":
                return {"controls": list(CONTROL_NAMES),
                        "stick_syntax": ["LS@90", "RS@-45x0.5", "LS@(128,0)",
                                         {"stick": "L", "angle": 90, "mag": 1.0}],
                        "limits": {"press_ms": [MIN_PRESS_MS, MAX_PRESS_MS], "home_ms": MAX_HOME_MS,
                                   "wait_ms": MAX_WAIT_MS, "repeat": MAX_REPEAT,
                                   "steps": MAX_STEPS, "total_ms": MAX_TOTAL_MS},
                        "panes": [MAIN_PANE, COMPANION_PANE],
                        "pane_aliases": {COMPANION_PANE: ["2", "companion", "secondary", "sub"]}}
            if path == "/frame":
                return self.frame(query, self.target_for(pane))
            if path == "/commands":
                target = self.target_for(pane)
                return self.run_on_gui(lambda: self._gui_commands(target))
            if path == "/output":
                target = self.target_for(pane)
                return self.run_on_gui(lambda: self._gui_output(query, target))
            if path == "/dialogs":
                return self.list_dialogs(include_hidden=_flag(query.get("include_hidden")))
            if path == "/pane/state":
                return self.run_on_gui(self._gui_pane_state)
            if path == "/start-preview":
                return self.start_preview_state(include_hidden=_flag(query.get("include_hidden")))
            if path == "/run-dialog":
                return self.run_dialog_state(include_hidden=_flag(query.get("include_hidden")))
            if path == "/run-dialog/steps":
                return self.run_dialog_steps(query, pane)
            if path == "/input-set":
                return self.run_on_gui(self._gui_input_set_state)
            if path == "/recordings":
                return self.recordings_report(dry_run=True)
            raise BridgeError(404, "not_found", "unknown GET path: {}".format(path))
        if method == "POST":
            if path == "/press":
                return self.run_input(build_press_steps(body), body, "press", self.target_for(pane))
            if path == "/hold":
                controls = parse_controls(body.get("controls", body.get("buttons")))
                _forbid_home_hold(controls)
                return self.run_input([BridgeStep("hold", controls)], body, "hold", self.target_for(pane))
            if path == "/release":
                controls = parse_controls(body.get("controls", body.get("buttons")))
                return self.run_input([BridgeStep("release", controls)], body, "release",
                                      self.target_for(pane))
            if path == "/neutral":
                step = BridgeStep("reset") if _flag(body.get("reset")) else BridgeStep("neutral")
                return self.run_input([step], body, "neutral", self.target_for(pane))
            if path == "/stick":
                controls = parse_controls(body)
                target = self.target_for(pane)
                if body.get("ms") is not None:
                    ms = _milliseconds(body.get("ms"), MIN_PRESS_MS, MAX_PRESS_MS, "ms")
                    return self.run_input([BridgeStep("press", controls, ms / 1000.0)], body, "stick", target)
                return self.run_input([BridgeStep("hold", controls)], body, "stick", target)
            if path == "/sequence":
                return self.run_input(build_sequence_steps(body), body, "sequence", self.target_for(pane))
            if path == "/command/select":
                target = self.target_for(pane)
                return self.run_on_gui(lambda: self._gui_select_command(body, target))
            if path == "/command/start":
                target = self.target_for(pane)
                if runsel.selection_requested(body) and target.name != COMPANION_PANE:
                    return self.start_with_selection(body)     # step / debug / confirm: waits for the dialog
                result = self.run_on_gui(lambda: self._gui_start(body, target))
                if isinstance(result, dict) and result.get("source") == "companion_pane":
                    result["recorded"] = self._record_run_selection(result)
                return result
            if path == "/command/stop":
                target = self.target_for(pane)
                return self.run_on_gui(lambda: self._gui_stop(target))
            if path == "/command/reload":
                target = self.target_for(pane)
                return self.run_on_gui(lambda: self._gui_reload(target))
            if path == "/dialog/answer":
                return self.answer_dialog(body)
            if path == "/start-preview":
                return self.answer_start_preview(body)
            if path == "/run-dialog":
                return self.answer_run_dialog(body)
            if path == "/run-dialog/select":
                return self.select_run_dialog(body, pane)
            if path == "/input-set":
                return self.run_on_gui(lambda: self._gui_input_set_apply(body))
            if path == "/recordings/retention":
                return self.set_recording_retention(body)
            if path == "/recordings/prune":
                return self.recordings_report(dry_run=_flag(body.get("dry_run")), reason=str(body.get("reason") or "bridge"))
            if path == "/restart":
                return self.run_on_gui(lambda: self._gui_restart(body))
            if path == "/pane/open":
                return self.run_on_gui(lambda: self._gui_pane_open(body))
            if path == "/pane/close":
                return self.run_on_gui(lambda: self._gui_pane_close(body))
            if path == "/disable":
                self.disable(str(body.get("reason") or "client_request"))
                return {"enabled": False}
            raise BridgeError(404, "not_found", "unknown POST path: {}".format(path))
        raise BridgeError(405, "method_not_allowed", method)

    # ------------------------------------------------------------------ input
    def run_input(self, steps, body, label, target=None):
        target = target if target is not None else self.main_target()
        job = BridgeInputJob(self, steps, pause_command=bool(body.get("pause_command")),
                             label=label, target=target)
        self._submit(job)
        result = job.result()
        result["pane"] = target.name
        result["steps"] = [step.describe() for step in steps]
        if job.status != "completed":
            raise BridgeError(job.http_status or 500, job.status, job.error or job.status)
        return result

    def _submit(self, job, wait=None):
        """Queue the job on its pane's sender worker and wait for it to finish."""
        key = job.target.name if job.target is not None else MAIN_PANE
        if key == COMPANION_PANE:
            sender_queue = self._companion_sender_queue()
        else:
            sender_queue = getattr(self.app, "_software_controller_queue", None)
            if sender_queue is None:
                raise BridgeError(503, "no_sender", "software controller worker is not available")
        with self._lock:
            self._active_jobs[key] = job
        try:
            try:
                sender_queue.put(job, timeout=QUEUE_TIMEOUT_SECONDS)
            except queue.Full:
                job.cancel("busy")
                raise BridgeError(503, "busy", "another manual input is still being sent")
            budget = wait if wait is not None else (
                sum(step.seconds for step in job.steps) + QUEUE_TIMEOUT_SECONDS + 5.0)
            if not job.done.wait(budget):
                job.cancel("timeout")
                raise BridgeError(504, "timeout", "the sender worker did not finish in time")
        finally:
            with self._lock:
                if self._active_jobs.get(key) is job:
                    del self._active_jobs[key]
        return job

    # ----------------------------------------------------------------- status
    def status(self, pane=None):
        """Bridge state plus the Serial / Command / camera state of ``pane`` (default main)."""
        target = self.target_for(pane)
        holds = target.holds if target.holds is not None else self
        app = self.app
        keys = target.keys
        sender = target.sender
        command = target.command
        camera = target.camera
        info = {"enabled": self._enabled, "version": BRIDGE_VERSION, "pid": os.getpid(),
                "profile": str(getattr(app, "profile", "") or ""), "port": self._port,
                "request_count": self.request_count, "enabled_by": self.enabled_by,
                "idle_seconds_left": self.idle_seconds_left(),
                "pane": target.name, "pane_label": target.label,
                "held": [control_name(control) for control in holds.held],
                "last_error": self.last_error}
        try:
            info["serial_open"] = bool(sender is not None and sender.isOpened())
        except Exception:
            info["serial_open"] = False
        info["serial_format"] = str(getattr(keys, "serial_data_format_name", "") or "")
        try:
            info["wire_holds"] = [control_name(control) for control in getattr(keys, "holdButton", ())]
        except Exception:
            info["wire_holds"] = []
        # 2026-11-05: what can keep bridge input from reaching the Switch, so a
        # client can see it and clear it with ``neutral --reset``.
        try:
            info["on_screen_controls"] = [control_name(control) for control in target.base_controls()]
        except Exception:
            info["on_screen_controls"] = []
        info["manual_override"] = {
            "sender": bool(getattr(sender, "_manual_override", False)),
            "on_screen": bool(target.override_active()),
            "bridge": bool(holds._override_owned)}
        port = getattr(getattr(sender, "ser", None), "port", None)
        info["serial_port"] = str(port) if port else ""
        info["command"] = {"name": str(getattr(command, "NAME", "") or "") if command is not None else "",
                           "running": command_running(command),
                           "pause_requested": bool(getattr(command, "pause_requested", False))}
        camera_info = {"opened": False, "fps": 0.0, "fresh": False}
        if camera is not None:
            for key, name in (("opened", "isOpened"), ("fps", "measuredFps"), ("fresh", "hasFreshFrame")):
                try:
                    camera_info[key] = getattr(camera, name)()
                except Exception:
                    pass
            try:
                frame = camera.readFrame(allow_stale=True)
                if frame is not None:
                    camera_info["height"], camera_info["width"] = int(frame.shape[0]), int(frame.shape[1])
            except Exception:
                pass
        info["camera"] = camera_info
        owner = getattr(app, "_current_process_owns_manual_input", None)
        if callable(owner):
            try:
                info["manual_input_owner"] = bool(owner())
            except Exception:
                info["manual_input_owner"] = None
        # 2026-11-18: PCゲームパッド・キーボードの送り先（"main" / "companion"）。
        manual_input = getattr(app, "manual_input", None)
        if manual_input is not None:
            try:
                info["manual_input_target"] = str(manual_input.target)
            except Exception:
                info["manual_input_target"] = None
        info["panes"] = self.panes()
        # "pending" turns False when an accepted restart was dropped (「いいえ」, or a Command started).
        info["restart"] = dict(self.restart_state, pending=getattr(
            self.app, "_command_debug_restart_request", None) is not None) if self.restart_state else None
        info["start_preview"] = self.start_preview_flags()
        return info

    def panes(self):
        """Every pane a client may address, with the Serial / camera / Command state of each."""
        summary = {MAIN_PANE: self._pane_summary(self.main_target(), self)}
        target = self.companion_target(required=False)
        if target is None:
            pane = getattr(self.app, "companion_pane", None)
            summary[COMPANION_PANE] = {"available": False, "label": PANE_LABELS[COMPANION_PANE],
                                       "reason": "closing" if pane is not None else "not_open"}
        else:
            summary[COMPANION_PANE] = self._pane_summary(target, target.holds)
            summary[COMPANION_PANE]["connected"] = bool(getattr(target.pane, "connected", False))
        return summary

    @staticmethod
    def _pane_summary(target, holds):
        info = {"available": True, "label": target.label}
        sender = target.sender
        try:
            info["serial_open"] = bool(sender is not None and sender.isOpened())
        except Exception:
            info["serial_open"] = False
        camera = target.camera
        camera_info = {"opened": False, "fps": 0.0}
        if camera is not None:
            for key, name in (("opened", "isOpened"), ("fps", "measuredFps")):
                try:
                    camera_info[key] = getattr(camera, name)()
                except Exception:
                    pass
        info["camera"] = camera_info
        command = target.command
        info["command"] = {"name": str(getattr(command, "NAME", "") or "") if command is not None else "",
                           "running": command_running(command)}
        info["held"] = [control_name(control) for control in holds.held]
        return info

    # ------------------------------------------------------------------ frame
    def frame(self, query, target=None):
        target = target if target is not None else self.main_target()
        camera = target.camera
        if camera is None:
            raise BridgeError(503, "no_camera", "camera is not initialised ({} pane)".format(target.label))
        frame = camera.readFrame()
        if frame is None and callable(getattr(camera, "readFreshFrame", None)):
            frame = camera.readFreshFrame(timeout=0.5)
        if frame is None and str(query.get("allow_stale", "")).lower() in ("1", "true", "yes"):
            frame = camera.readFrame(allow_stale=True)
        if frame is None:
            raise BridgeError(503, "no_fresh_frame",
                              "camera has no fresh frame ({} pane)".format(target.label))
        import cv2
        import numpy
        image = numpy.ascontiguousarray(frame)
        headers = {"X-Frame-Pane": target.name}
        if query.get("crop"):
            image, headers["X-Frame-Crop"] = crop_image(image, query.get("crop"))
        try:
            scale = float(query.get("scale", 1.0))
        except (TypeError, ValueError):
            scale = 1.0
        if 0.05 <= scale < 1.0:
            image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        image = numpy.ascontiguousarray(image)
        fmt = str(query.get("format", "png")).lower()
        if fmt in ("jpg", "jpeg"):
            try:
                quality = int(query.get("quality", 85))
            except (TypeError, ValueError):
                quality = 85
            ok, buffer = cv2.imencode(".jpg", image,
                                      [int(cv2.IMWRITE_JPEG_QUALITY), max(1, min(100, quality))])
            content_type = "image/jpeg"
        else:
            ok, buffer = cv2.imencode(".png", image)
            content_type = "image/png"
        if not ok:
            raise BridgeError(500, "encode_failed", "could not encode the frame")
        headers["X-Frame-Width"] = str(image.shape[1])
        headers["X-Frame-Height"] = str(image.shape[0])
        return _Binary(buffer.tobytes(), content_type, headers)

    # -------------------------------------------------------------- Tk thread
    def start_gui_pump(self, root, interval_ms=GUI_PUMP_INTERVAL_MS):
        """Call on the Tk thread.  From now on bridge GUI work runs on this ``after`` loop.

        Window.py starts it at the top of ``__init__`` so bridge requests reach
        the Tk thread even while a startup popup (``wait_window`` or a native
        message box) keeps ``__init__`` from scheduling its own drains.
        """
        if root is None or self._gui_queue is not None:
            return False
        self._gui_root = root
        self._gui_queue = queue.Queue()
        interval = max(10, int(interval_ms))

        def pump():
            self._gui_pump_id = None
            for _ in range(20):
                try:
                    callback = self._gui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    callback()
                except Exception:
                    pass
            try:
                self._gui_pump_id = root.after(interval, pump)
            except Exception:
                self._gui_queue = None   # the root is gone; fall back to the app queue
                self._gui_root = None

        self._gui_pump_id = root.after(interval, pump)
        return True

    def gui_pump_active(self):
        return self._gui_queue is not None

    def run_on_gui(self, function, timeout=GUI_TIMEOUT_SECONDS):
        gui_queue = self._gui_queue
        if gui_queue is None:
            gui_queue = getattr(self.app, "_gui_action_queue", None)
        if gui_queue is None:
            raise BridgeError(503, "no_gui", "GUI action queue is not available")
        finished = threading.Event()
        box = {}

        def wrapper():
            try:
                box["value"] = function()
            except Exception as error:
                box["error"] = error
            finally:
                finished.set()

        gui_queue.put(wrapper)
        if not finished.wait(timeout):
            raise BridgeError(504, "gui_timeout", "the GUI thread did not respond")
        error = box.get("error")
        if isinstance(error, BridgeError):
            raise error
        if error is not None:
            raise BridgeError(500, "gui_error", repr(error))
        return box.get("value")

    _COMMAND_TABS = (("Python Command", "py_cb", "py_f"),
                     ("Python Sample Command", "sample_py_cb", "sample_py_f"),
                     ("Mcu Command", "mcu_cb", "mcu_f"))

    def _gui_commands(self, target=None):
        if target is not None and target.name == COMPANION_PANE:
            return self._companion_commands(target)
        app = self.app
        tabs = {}
        for text, box_name, _frame in self._COMMAND_TABS:
            box = getattr(app, box_name, None)
            if box is None:
                continue
            try:
                tabs[text] = {"commands": list(box["values"]), "selected": str(box.get())}
            except Exception:
                continue
        notebook = getattr(app, "command_nb", None)
        selected_tab = ""
        if notebook is not None:
            try:
                selected_tab = str(notebook.tab(notebook.select(), "text"))
            except Exception:
                pass
        return {"tabs": tabs, "selected_tab": selected_tab, "start_button": self._start_text(),
                "loaded": bool(getattr(app, "_commands_loaded", True)),
                "running": command_running(getattr(app, "cur_command", None))}

    def _gui_select_command(self, body, target=None):
        if target is not None and target.name == COMPANION_PANE:
            return self._companion_select(body, target)
        app = self.app
        name = str(body.get("name", "") or "")
        wanted_tab = str(body.get("tab", "") or "")
        if not name:
            raise BridgeError(400, "bad_command", "name is required")
        order = sorted(self._COMMAND_TABS, key=lambda item: item[0] != wanted_tab)
        for text, box_name, frame_name in order:
            box = getattr(app, box_name, None)
            frame = getattr(app, frame_name, None)
            if box is None:
                continue
            try:
                values = list(box["values"])
            except Exception:
                continue
            if name in values:
                notebook = getattr(app, "command_nb", None)
                if notebook is not None and frame is not None:
                    notebook.select(frame)
                box.set(name)
                return {"tab": text, "name": name}
        revealed = self._reveal_hidden_command(name, order)
        if revealed is not None:
            return revealed
        raise BridgeError(404, "command_not_found", "no loaded command named {!r}".format(name))

    # 2026-11-21 ユーザー: 主画面の Commands の Filter（タグの絞り込み）や Samples 非表示で一覧に
    # 出ていないコマンドも、ブリッジの select / start で選べるようにする。Start は一覧に見えている
    # コマンドしか使わない（Window.assignCommand）ため、Filter を「-」（全部）にして一覧へ出してから選ぶ。
    _COMMAND_FILTERS = {
        "Python Command": ("py_classes", "command_filter_py_cb", "applyFilterPy"),
        "Python Sample Command": ("sample_py_classes", "command_filter_sample_py_cb", "applyFilterSamplePy"),
        "Mcu Command": ("mcu_classes", "command_filter_mcu_cb", "applyFilterMcu"),
    }

    def _reveal_hidden_command(self, name, order):
        app = self.app
        for text, box_name, frame_name in order:
            classes_name, filter_name, apply_name = self._COMMAND_FILTERS.get(text, (None, None, None))
            classes = getattr(app, classes_name, None) if classes_name else None
            box = getattr(app, box_name, None)
            if not classes or box is None:
                continue
            command_class = next((item for item in classes if getattr(item, "NAME", None) == name), None)
            if command_class is None:
                continue
            tags = list(getattr(command_class, "TAGS", None) or [])
            changes = {}
            samples = getattr(app, "show_python_samples", None)
            if (text == "Python Command" and "@Samples" in tags and samples is not None
                    and not samples.get()):
                samples.set(True)
                changes["show_samples"] = True
            combo = getattr(app, filter_name, None)
            if combo is not None:
                previous = str(combo.get())
                if previous != "-" and previous not in tags:
                    combo.set("-")
                    changes["filter"] = "-"
                    changes["filter_before"] = previous
            apply = getattr(app, apply_name, None)
            if callable(apply):
                apply()
            try:
                values = list(box["values"])
            except Exception:
                values = []
            if name not in values:
                continue
            notebook = getattr(app, "command_nb", None)
            frame = getattr(app, frame_name, None)
            if notebook is not None and frame is not None:
                notebook.select(frame)
            box.set(name)
            result = {"tab": text, "name": name}
            if changes:
                result["revealed"] = changes
            return result
        return None

    def _start_text(self):
        button = getattr(self.app, "start_button", None)
        try:
            return str(button["text"]) if button is not None else ""
        except Exception:
            return ""

    def _gui_start(self, body, target=None):
        if target is not None and target.name == COMPANION_PANE:
            return self._companion_start(body, target)
        app = self.app
        self._main_start_checks(body)
        # Start may open confirmation dialogs; schedule it so this request returns.
        app._gui_action_queue.put(app.startPlay)
        return {"requested": True}

    def _refuse_start_behind_restart(self):
        """Start goes through the queue that waits for the answer to this bridge's own restart question."""
        if self.restart_state is not None and self.restart_state["finished_at"] is None:
            raise BridgeError(409, "restart_pending", "the restart confirmation is still open and Start would wait "
                                                      "behind it; answer it first (/dialogs + /dialog/answer)")

    def _main_start_checks(self, body, consume_restart=True):
        """Tk thread: refuse (BridgeError) where the main Start would silently do nothing; selects ``name``."""
        app = self.app
        self._refuse_start_behind_restart()
        self._refuse_start()
        # startPlay returns silently while its start confirmation (embedded
        # 開始画面の確認 or the Step 実行設定 dialog) is pending; say so instead.
        if getattr(app, "_command_start_preview_pending", False):
            raise BridgeError(409, "start_preview_pending",
                              "a start confirmation is pending; use /start-preview (start-preview --confirm / --cancel)")
        if getattr(app, "_command_run_dialog", None) is not None:
            raise BridgeError(409, "run_dialog_pending",
                              "the Commands Step 実行設定 dialog is open; answer it with /run-dialog "
                              "(run-dialog --step / --debug / --confirm / --cancel) or /dialogs + /dialog/answer")
        if getattr(app, "_restart_needs_start_confirmation", False):
            # startPlay would only show 「再起動後の現在選択中Commandsを実行します」 in the
            # Commands tab and return; do not answer requested: true for that.
            if not _flag(body.get("confirm_restart")):
                raise BridgeError(409, "restart_confirmation",
                                  "the first Start after a PokeCon restart needs confirmation: "
                                  "start --confirm-restart (or run-dialog --confirm if its panel is shown)")
            if consume_restart:
                app._restart_needs_start_confirmation = False
        if body.get("name"):
            self._gui_select_command(body)
        text = self._start_text()
        if text != "Start":
            raise BridgeError(409, "not_idle", "Start is not available now: {!r}".format(text))
        if not callable(getattr(app, "startPlay", None)):
            raise BridgeError(503, "no_start", "startPlay is not available")

    def _gui_stop(self, target=None):
        if target is not None and target.name == COMPANION_PANE:
            return self._companion_stop(target)
        app = self.app
        text = self._start_text()
        if text != "Stop":
            return {"requested": False, "reason": "not_running", "start_button": text}
        app._gui_action_queue.put(app.stopPlay)
        return {"requested": True}

    def _gui_reload(self, target=None):
        # Each pane reloads only its own Commands.  The main window re-executes
        # its modules in place (Window.reloadCommands); the companion pane starts
        # a new private copy (CompanionPane.reload_commands / PaneCommandLoader),
        # so the other pane may keep running its Command either way.
        if target is not None and target.name == COMPANION_PANE:
            return self._companion_reload(target)
        app = self.app
        # reloadCommands returns silently in these states; report them instead.
        if getattr(app, "_command_run_dialog", None) is not None:
            raise BridgeError(409, "run_dialog_pending",
                              "the Commands Step 実行設定 dialog is pending; use /run-dialog (run-dialog --cancel)")
        if getattr(app, "_command_start_preview_pending", False):
            raise BridgeError(409, "start_preview_pending",
                              "a start confirmation (開始画面の確認) is pending; use /start-preview "
                              "(start-preview --confirm / --cancel) before Reload")
        if not getattr(app, "_commands_loaded", True):
            raise BridgeError(409, "commands_loading", "Commands are still loading; retry after they finish")
        if command_running(getattr(app, "cur_command", None)):
            raise BridgeError(409, "command_running", "stop the Command before Reload")
        only_modules = []
        pane = getattr(app, "companion_pane", None)
        if pane is not None and command_running(getattr(pane, "command", None)):
            # An older pane without private copies shares the modules: refuse.
            check = getattr(pane, "main_reload_blocker", None)
            blocker = check() if callable(check) else "stop the companion pane Command before Reload"
            if blocker:
                # 共有部品を使う副画面の実行中は、選択中の Command のファイルだけ読み直す
                only = getattr(app, "main_reload_only_modules", None)
                only_modules = only(pane) if callable(only) else []
                if not only_modules:
                    raise BridgeError(409, "command_running", blocker)
        if not callable(getattr(app, "reloadCommands", None)):
            raise BridgeError(503, "no_reload", "reloadCommands is not available")
        # Only the main pane's Commands; the companion pane keeps its own copy.
        app._gui_action_queue.put(app.reloadCommands)
        result = {"requested": True}
        if only_modules:
            result["only_modules"] = list(only_modules)
        return result

    def _gui_output(self, query, target=None):
        if target is not None and target.name == COMPANION_PANE:
            return self._companion_output(query, target)
        app = self.app
        panel = str(query.get("panel", "2"))
        first = panel in ("1", "Output#1")
        widget = getattr(app, "text_area_1" if first else "text_area_2", None)
        if widget is None:
            raise BridgeError(503, "no_output", "output panel is not available")
        try:
            tail = max(1, min(2000, int(query.get("tail", 50))))
        except (TypeError, ValueError):
            tail = 50
        lines = widget.get("1.0", "end-1c").splitlines()
        return {"panel": "Output#1" if first else "Output#2",
                "total_lines": len(lines), "lines": lines[-tail:]}

    # ------------------------------------------------------- restart (Tk thread)
    def _restart_blockers(self):
        """Panes whose Command still runs (paused / stopping included): no restart then (user rule 2026-12-23)."""
        app = self.app
        check = getattr(app, "_restart_blocking_commands", None)
        if callable(check):
            return list(check())
        panes = ((PANE_LABELS[MAIN_PANE], getattr(app, "cur_command", None)),
                 (PANE_LABELS[COMPANION_PANE], getattr(getattr(app, "companion_pane", None), "command", None)))
        return ["{}: {}".format(label, getattr(command, "NAME", "") or "Commands")
                for label, command in panes if command_running(command)]

    def _gui_restart(self, body):
        """Hand the request to Window.restart_pokecon_same_settings; its popups stay explicit.

        The function blocks in askyesno("このPokeConの再起動許可") and later
        exit() asks again, so it is queued like Start and this request returns
        at once.  ``/status`` → ``restart.result`` reports its return value.
        """
        app = self.app
        restart = getattr(app, "restart_pokecon_same_settings", None)
        if not callable(restart):
            raise BridgeError(503, "no_restart", "restart_pokecon_same_settings is not available")
        if getattr(app, "_command_debug_restart_request", None) is not None:
            raise BridgeError(409, "restart_pending", "a restart is already waiting for the recording to be closed")
        if getattr(app, "_preview_shutdown_mode", False):
            raise BridgeError(409, "exiting", "PokeCon is already shutting down")
        running = self._restart_blockers()
        if running:
            raise BridgeError(409, "command_running",
                              "PokeCon does not restart while Commands run (stop them in both panes first): "
                              + ", ".join(running), {"running": running})
        if not str(getattr(app, "_active_input_set_name", "") or "").strip():
            raise BridgeError(409, "no_input_set", "the current InputSet is unknown; PokeCon will not restart")
        state = {"requested_at": datetime.datetime.now().isoformat(timespec="seconds"),
                 "result": None, "finished_at": None, "source": str(body.get("source") or "bridge")}
        self.restart_state = state

        def run():
            # Same Tk thread as restart(), so a Command cannot start in between:
            # one started since the request is refused here without a popup.
            running = self._restart_blockers()
            if running:
                result, state["reason"] = False, "command_running: " + ", ".join(running)
            else:
                try:
                    result = restart()
                except Exception as error:   # the GUI drain logs it too
                    result = "error: {!r}".format(error)
            state["result"] = result if isinstance(result, str) else bool(result)
            state["finished_at"] = datetime.datetime.now().isoformat(timespec="seconds")

        app._gui_action_queue.put(run)
        return {"requested": True, "input_set": str(getattr(app, "_active_input_set_name", "") or ""),
                "confirm_dialog_title": "このPokeConの再起動許可",
                "note": "answer the confirmation with /dialogs + /dialog/answer (button yes); "
                        "exit() then asks 「確認」 once more; the bridge is OFF after the restart"}

    # -------------------------------------------- companion pane open/close (Tk thread)
    def _input_set_names(self):
        reader = getattr(self.app, "_read_input_sets", None)
        if not callable(reader):
            return []
        try:
            return list((reader() or {}).get("input_sets", {}) or {})
        except Exception:
            return []

    def _pane_state_dict(self, pane):
        if pane is None:
            return {"open": False, "input_sets": self._input_set_names()}
        recorder = getattr(pane, "recorder", None)
        command = getattr(pane, "command", None)
        return {"open": True, "connected": bool(getattr(pane, "connected", False)),
                "busy": bool(getattr(pane, "busy", False)), "closing": bool(getattr(pane, "closing", False)),
                "input_set": self._var_text(pane, "name"), "status_text": self._var_text(pane, "status"),
                "command": {"name": str(getattr(command, "NAME", "") or "") if command is not None else "",
                            "running": command_running(command)},
                "recording": bool(getattr(recorder, "active", False)),
                "input_sets": self._input_set_names()}

    def _gui_pane_state(self):
        return self._pane_state_dict(getattr(self.app, "companion_pane", None))

    def _gui_pane_open(self, body):
        """Open the companion pane (「2画面」) and, with ``input_set``, connect it like the GUI's 接続."""
        app = self.app
        input_set = str(body.get("input_set", "") or "").strip()
        names = self._input_set_names()
        if input_set and input_set not in names:
            raise BridgeError(404, "input_set_not_found",
                              "no saved InputSet named {!r}; available: {}".format(input_set, names))
        pane = getattr(app, "companion_pane", None)
        opened = False
        if pane is not None and getattr(pane, "closing", False):
            raise BridgeError(409, "pane_closing", "the companion pane is still closing; retry shortly")
        if pane is None:
            opener = getattr(app, "open_companion_pane", None)
            if not callable(opener):
                from CompanionPane import open_companion
                opener = lambda: open_companion(app)  # noqa: E731
            opener()
            pane = getattr(app, "companion_pane", None)
            if pane is None:
                raise BridgeError(500, "pane_open_failed", "the companion pane did not open")
            opened = True
        result = {"opened": opened}
        if input_set:
            if getattr(pane, "connected", False) and self._var_text(pane, "name") != input_set:
                raise BridgeError(409, "pane_connected",
                                  "the companion pane is connected to {!r}; close it before switching".format(
                                      self._var_text(pane, "name")))
            if not getattr(pane, "connected", False) and not getattr(pane, "busy", False):
                pane.name.set(input_set)
                connect = getattr(pane, "connect", None)
                if not callable(connect):
                    raise BridgeError(503, "no_connect", "the companion pane cannot connect")
                connect()   # validation errors land in pane.status at once; devices open in a thread
                result["connect_requested"] = True
        result.update(self._pane_state_dict(pane))
        return result

    def _gui_pane_close(self, body):
        pane = getattr(self.app, "companion_pane", None)
        if pane is None:
            return {"requested": False, "reason": "not_open", "open": False}
        if getattr(pane, "closing", False):
            return {"requested": False, "reason": "already_closing", "open": True, "closing": True}
        if getattr(pane, "busy", False):
            raise BridgeError(409, "pane_busy", "the companion pane is connecting or saving a recording")
        if command_running(getattr(pane, "command", None)) and not _flag(body.get("force")):
            raise BridgeError(409, "command_running",
                              "a Command is running in the companion pane; stop it first or pass force")
        pane.close()
        result = {"requested": True}
        result.update(self._pane_state_dict(getattr(self.app, "companion_pane", None)))
        return result

    # ------------------------------------------------- companion pane (Tk thread)
    @staticmethod
    def _companion_pane(target):
        if not target.alive():
            raise BridgeError(409, "no_pane", "the companion pane is closed")
        return target.pane

    @staticmethod
    def _var_text(pane, name):
        var = getattr(pane, name, None)
        try:
            return str(var.get()) if var is not None else ""
        except Exception:
            return ""

    @staticmethod
    def _companion_classes(pane):
        refresh = getattr(pane, "refresh_commands", None)
        if callable(refresh):
            try:
                refresh()
            except Exception:
                pass
        return list(getattr(pane, "classes", {}) or {})

    def _companion_commands(self, target):
        pane = self._companion_pane(target)
        running = command_running(getattr(pane, "command", None))
        loading = getattr(pane, "loading_commands", None)
        loading = bool(callable(loading) and loading())
        loader = getattr(pane, "loader", None)
        state = getattr(loader, "state", None)
        reload_state = dict(state()) if callable(state) else None
        if reload_state is not None:
            isolated = getattr(pane, "command_isolated", None)
            reload_state["loading"] = getattr(pane, "_loading", None)
            reload_state["running_private_copy"] = bool(running and callable(isolated) and isolated())
        return {"pane": COMPANION_PANE,
                "tabs": {target.label: {"commands": self._companion_classes(pane),
                                        "selected": self._var_text(pane, "command_name")}},
                "selected_tab": target.label, "start_button": "Stop" if running else "Start",
                "loaded": not loading, "running": running, "reload": reload_state,
                "connected": bool(getattr(pane, "connected", False)),
                "input_set": self._var_text(pane, "name")}

    def _companion_select(self, body, target):
        pane = self._companion_pane(target)
        name = str(body.get("name", "") or "")
        if not name:
            raise BridgeError(400, "bad_command", "name is required")
        if name not in self._companion_classes(pane):
            raise BridgeError(404, "command_not_found",
                              "no loaded command named {!r} for the companion pane".format(name))
        pane.command_name.set(name)
        return {"pane": COMPANION_PANE, "tab": target.label, "name": name}

    def _companion_start(self, body, target):
        pane = self._companion_pane(target)
        self._refuse_start_behind_restart()
        selection = None
        if runsel.selection_requested(body):
            # The companion pane has no start dialog: its Start applies the chosen Step /
            # debug items itself (CompanionPane.start_run_config); ``mode`` is its 「実行内容」
            # (the COMMAND_RUN_MODES entries marked "companion", 2026-12-06 F134).  Validate before anything.
            step, debug, mode, confirm = self._selection_request(body)
            name = str(body.get("name", "") or "").strip() or self._var_text(pane, "command_name")
            if name and name not in self._companion_classes(pane):
                raise BridgeError(404, "command_not_found",
                                  "no loaded command named {!r} for the companion pane".format(name))
            modes = (runsel.run_modes([(getattr(pane, "classes", {}) or {}).get(name)], companion_only=True)
                     if mode is not None else [])
            source = runsel.SourceOptions(name, self._main_run_options(name), source="companion_pane", run_modes=modes)
            plan = self._gui_guard(lambda: source.plan(step, debug, mode))
            selection = (source, plan, confirm)
        if body.get("name"):
            self._companion_select(body, target)
        if command_running(getattr(pane, "command", None)):
            raise BridgeError(409, "not_idle", "a Command is already running in the companion pane")
        if getattr(pane, "busy", False):
            raise BridgeError(409, "pane_busy", "the companion pane is connecting or saving a recording")
        sender = getattr(pane, "sender", None)
        opened = getattr(sender, "isOpened", None)
        if not getattr(pane, "connected", False) or not callable(opened) or not opened():
            raise BridgeError(409, "serial_closed", "connect the companion pane (映像とSerial) first")
        if not self._var_text(pane, "command_name"):
            raise BridgeError(400, "bad_command", "select a Command for the companion pane first")
        if not callable(getattr(pane, "start_command", None)):
            raise BridgeError(503, "no_start", "the companion pane cannot start Commands")
        if getattr(pane, "_start_confirm_pending", False):
            raise BridgeError(409, "not_idle", "the companion pane is already asking its start confirmation")
        loading = getattr(pane, "loading_commands", None)
        if callable(loading) and loading():
            raise BridgeError(409, "commands_loading",
                              "the companion pane is still loading its Commands; retry after it finishes")
        result = {"pane": COMPANION_PANE, "requested": True}
        if selection is not None:
            source, plan, confirm = selection
            snapshot = source.snapshot(plan)
            result.update({"source": source.source, "command": snapshot["command"], "start": snapshot["start"],
                           "choice": None if snapshot["start"] else "Commands既定", "debug": snapshot["debug"],
                           "run_mode": snapshot["run_mode"], "tab": snapshot["tab"],
                           "debug_specified": sorted(plan["debug"]), "confirmed": confirm, "start_pressed": confirm,
                           "dialog": None})
            if not confirm:
                result["requested"] = False
                result["note"] = ("Start was not pressed (no confirm). Debug items not given keep the Command's own "
                                  "initial value (shown: COMMAND_DEBUG_OPTIONS default); add --confirm to start")
                return result
            if not hasattr(pane, "start_run_config"):
                raise BridgeError(503, "no_run_config", "this companion pane cannot take a start Step "
                                  "(PokeCon was started before 2026-11-10); restart PokeCon")
            pane.start_run_config = (source.run_config(plan) if (plan["step"] or plan["debug"] or plan["mode"])
                                     else None)
        # Like the main Start: the pane's Start may open the Command's start
        # confirmation dialog, so schedule it and return at once.  Poll
        # /commands?pane=2 (running) and /pane/state (status_text); answer a
        # confirmation with /dialogs + /dialog/answer.
        self.app._gui_action_queue.put(pane.start_command)
        return result

    def _companion_step_listing(self, target, name, text, limit):
        pane = self._companion_pane(target)
        name = str(name or "").strip() or self._var_text(pane, "command_name")
        listing = runsel.step_listing(runsel.SourceOptions(name, self._main_run_options(name),
                                                           source="companion_pane"), text, limit)
        listing["pane"] = COMPANION_PANE
        return listing

    def _companion_reload(self, target):
        pane = self._companion_pane(target)
        reload = getattr(pane, "reload_commands", None)
        if not callable(reload):
            raise BridgeError(503, "no_reload",
                              "this PokeCon's companion pane cannot reload its own Commands (restart PokeCon)")
        if command_running(getattr(pane, "command", None)):
            raise BridgeError(409, "command_running", "stop the companion pane Command before its Reload")
        if getattr(pane, "_start_confirm_pending", False):
            raise BridgeError(409, "not_idle", "the companion pane is asking its start confirmation")
        loading = getattr(pane, "loading_commands", None)
        if callable(loading) and loading():
            raise BridgeError(409, "commands_loading",
                              "the companion pane is still loading its Commands; retry after it finishes")
        if getattr(pane, "closing", False):
            raise BridgeError(409, "no_pane", "the companion pane is closing")
        if not reload():
            raise BridgeError(409, "not_idle", self._var_text(pane, "status") or "the companion pane refused Reload")
        loader = getattr(pane, "loader", None)
        return {"requested": True, "pane": COMPANION_PANE,
                "generation": getattr(loader, "generation", None),
                "loading": getattr(pane, "_loading", None),
                "note": "only the companion pane's Commands are reloaded; the main pane is untouched"}

    def _companion_stop(self, target):
        pane = self._companion_pane(target)
        if not command_running(getattr(pane, "command", None)):
            return {"pane": COMPANION_PANE, "requested": False, "reason": "not_running", "start_button": "Start"}
        pane.stop_command()
        return {"pane": COMPANION_PANE, "requested": True}

    def _companion_output(self, query, target):
        pane = self._companion_pane(target)
        widget = getattr(pane, "log", None)
        if widget is None:
            raise BridgeError(503, "no_output", "the companion pane log is not available")
        try:
            tail = max(1, min(2000, int(query.get("tail", 50))))
        except (TypeError, ValueError):
            tail = 50
        lines = widget.get("1.0", "end-1c").splitlines()
        return {"pane": COMPANION_PANE, "panel": target.label,
                "total_lines": len(lines), "lines": lines[-tail:]}


class _BridgeServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 8

    def __init__(self, address, handler, bridge):
        self.bridge = bridge
        super().__init__(address, handler)


class _BridgeHandler(http.server.BaseHTTPRequestHandler):
    server_version = "PokeConBridge/{}".format(BRIDGE_VERSION)
    sys_version = ""
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # noqa: A002 - signature fixed by the base class
        return

    def _send(self, status, data, content_type, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status, payload):
        self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _read_json(self):
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise BridgeError(400, "bad_request", "invalid Content-Length")
        if length > MAX_BODY_BYTES:
            raise BridgeError(413, "too_large", "request body is too large")
        raw = self.rfile.read(length) if length > 0 else b""
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise BridgeError(400, "bad_json", "request body must be JSON")
        if not isinstance(data, dict):
            raise BridgeError(400, "bad_json", "request body must be a JSON object")
        return data

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def _dispatch(self, method):
        bridge = self.server.bridge
        try:
            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            bridge.authorize(self.client_address, self.headers.get(TOKEN_HEADER))
            query = {key: values[-1] for key, values in parse_qs(parsed.query).items()}
            body = self._read_json() if method == "POST" else {}
            result = bridge.dispatch(method, path, query, body)
            if isinstance(result, _Binary):
                self._send(200, result.data, result.content_type, result.headers)
            else:
                self._json(200, result if result is not None else {})
        except BridgeError as error:
            payload = dict(getattr(error, "details", None) or {})
            payload.update({"error": error.code, "message": error.message})
            self._json(error.status, payload)
        except Exception as error:  # report, never crash the server thread
            bridge.last_error = repr(error)
            try:
                self._json(500, {"error": "internal", "message": repr(error)})
            except Exception:
                pass
