#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations
from typing import TYPE_CHECKING

import math
import time
from collections import OrderedDict
from enum import Enum, IntEnum, IntFlag, auto
import queue
from logging import getLogger, DEBUG, NullHandler

if TYPE_CHECKING:
    from Commands.Sender import Sender


class Button(IntFlag):
    Y = auto()  # 1
    B = auto()  # 2
    A = auto()  # 3
    X = auto()  # 4
    L = auto()  # 5
    R = auto()  # 6
    ZL = auto()  # 7
    ZR = auto()  # 8
    MINUS = auto()  # 9
    PLUS = auto()  # 10
    LCLICK = auto()  # 11
    RCLICK = auto()  # 12
    HOME = auto()  # 13
    CAPTURE = auto()  # 14
    SELECT = MINUS  # for 3DS, 9
    START = PLUS  # for 3DS, 10
    POWER = LCLICK  # for 3DS, 11
    WIRELESS = RCLICK  # for 3DS, 12


# 3DS Controller用にビット位置を並び替えるためのdict
conversion_default_button = {
    Button.Y: Button.Y,
    Button.B: Button.B,
    Button.A: Button.A,
    Button.X: Button.X,
    Button.L: Button.L,
    Button.R: Button.R,
    Button.ZL: Button.ZL,
    Button.ZR: Button.ZR,
    Button.MINUS: Button.MINUS,
    Button.PLUS: Button.PLUS,
    Button.LCLICK: Button.LCLICK,
    Button.RCLICK: Button.RCLICK,
    Button.HOME: Button.HOME,
    Button.CAPTURE: Button.CAPTURE,
    Button.SELECT: Button.SELECT,
    Button.START: Button.START,
    Button.POWER: Button.POWER,
    Button.WIRELESS: Button.WIRELESS,
}

conversion_3ds_controller_button = {
    Button.A: 1,
    Button.B: 2,
    Button.X: 4,
    Button.Y: 8,
    Button.L: 16,
    Button.R: 32,
    Button.HOME: 64,
    Button.START: 128,
    Button.SELECT: 256,
    Button.POWER: 512,
    Button.MINUS: 256,
    Button.PLUS: 128,
    Button.LCLICK: 512,
    Button.RCLICK: 0,
    Button.ZL: 0,
    Button.ZR: 0,
    Button.CAPTURE: 0,
    Button.WIRELESS: 0,
}


SERIAL_FORMAT_3DS_LEGACY = "3DS Controller(FW:-x.3)"
SERIAL_FORMAT_3DS_CURRENT = "3DS Controller(FW:x.4-)"
_SERIAL_FORMAT_3DS_017 = "3DS Controller"


def normalize_serial_data_format_name(name):
    """Keep saved 0.1.7 3DS settings on the legacy FW protocol."""
    name = str(name or "Default")
    if name == _SERIAL_FORMAT_3DS_017:
        return SERIAL_FORMAT_3DS_LEGACY
    return name


def controller_3ds_mode(name):
    """Return 0 for FW <=x.3, 1 for FW x.4+, or None for other formats."""
    name = normalize_serial_data_format_name(name)
    if "3DS Controller" not in name:
        return None
    return 0 if "x.3" in name else 1


def is_3ds_controller_format(name):
    return controller_3ds_mode(name) is not None


class Hat(IntEnum):
    TOP = 0  # 8
    TOP_RIGHT = 1
    RIGHT = 2  # 4
    BTM_RIGHT = 3
    BTM = 4  # 2
    BTM_LEFT = 5
    LEFT = 6  # 1
    TOP_LEFT = 7
    CENTER = 8  # 0


convert_hat_default = range(0, 9)
convert_hat_3ds_controller = [8, 0, 4, 0, 2, 0, 1, 0, 0]


class Stick(Enum):
    LEFT = auto()
    RIGHT = auto()


class Tilt(Enum):
    UP = auto()
    RIGHT = auto()
    DOWN = auto()
    LEFT = auto()
    R_UP = auto()
    R_RIGHT = auto()
    R_DOWN = auto()
    R_LEFT = auto()


# direction value definitions
min = 0
center = 128
max = 255


# serial format
class SendFormat:
    def __init__(self):
        self._logger = getLogger(__name__)
        self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        # This format structure needs to be the same as the one written in Joystick.c
        self.format = OrderedDict(
            [
                ("btn", 0),  # send bit array for buttons
                ("hat", Hat.CENTER),
                ("lx", center),
                ("ly", center),
                ("rx", center),
                ("ry", center),
                ("sx", 0),
                ("sy", 0),
            ]
        )

        self.L_stick_changed = False
        self.R_stick_changed = False
        self.Hat_pos = Hat.CENTER

    def setButton(self, btns, convert=conversion_default_button):
        for btn in btns:
            self.format["btn"] |= convert[btn]

    def unsetButton(self, btns, convert=conversion_default_button):
        for btn in btns:
            self.format["btn"] &= ~convert[btn]

    def resetAllButtons(self):
        self.format["btn"] = 0

    def setHat(self, btns, convert=convert_hat_default):
        # self._logger.debug(btns)
        if not btns:
            self.format["hat"] = self.Hat_pos
        else:
            self.Hat_pos = convert[btns[0]]
            self.format["hat"] = convert[btns[0]]  # takes only first element

    def unsetHat(self, convert=convert_hat_default):
        # if self.Hat_pos is not Hat.CENTER:
        self.Hat_pos = convert[Hat.CENTER]
        self.format["hat"] = self.Hat_pos

    def setAnyDirection(self, dirs, x_reverse=False, y_reverse=False):
        for dir in dirs:
            if dir.stick == Stick.LEFT:
                if self.format["lx"] != dir.x or self.format["ly"] != 255 - dir.y:
                    self.L_stick_changed = True

                self.format["lx"] = dir.x if not x_reverse else 255 - dir.x
                self.format["ly"] = 255 - dir.y if not y_reverse else dir.y  # NOTE: y axis directs under
            elif dir.stick == Stick.RIGHT:
                if self.format["rx"] != dir.x or self.format["ry"] != 255 - dir.y:
                    self.R_stick_changed = True

                self.format["rx"] = dir.x if not x_reverse else 255 - dir.x
                self.format["ry"] = 255 - dir.y if not y_reverse else dir.y

    def unsetDirection(self, dirs):
        if Tilt.UP in dirs or Tilt.DOWN in dirs:
            self.format["ly"] = center
            self.format["lx"] = self.fixOtherAxis(self.format["lx"])
            self.L_stick_changed = True
        if Tilt.RIGHT in dirs or Tilt.LEFT in dirs:
            self.format["lx"] = center
            self.format["ly"] = self.fixOtherAxis(self.format["ly"])
            self.L_stick_changed = True
        if Tilt.R_UP in dirs or Tilt.R_DOWN in dirs:
            self.format["ry"] = center
            self.format["rx"] = self.fixOtherAxis(self.format["rx"])
            self.R_stick_changed = True
        if Tilt.R_RIGHT in dirs or Tilt.R_LEFT in dirs:
            self.format["rx"] = center
            self.format["ry"] = self.fixOtherAxis(self.format["ry"])
            self.R_stick_changed = True

    # Use this to fix an either tilt to max when the other axis sets to 0
    def fixOtherAxis(self, fix_target):
        if fix_target == center:
            return center
        else:
            return 0 if fix_target < center else 255

    def resetAllDirections(self):
        self.format["lx"] = center
        self.format["ly"] = center
        self.format["rx"] = center
        self.format["ry"] = center
        self.L_stick_changed = True
        self.R_stick_changed = True
        self.Hat_pos = Hat.CENTER

    def setTouchscreen(self, dirs):
        if not dirs:
            pass
        else:
            self.format["sx"] = dirs[0].x  # takes only first element
            self.format["sy"] = dirs[0].y  # takes only first element

    def unsetTouchscreen(self):
        self.format["sx"] = 0
        self.format["sy"] = 0

    def convert2str(self):
        str_format = ""
        str_L = ""
        str_R = ""
        str_Hat = ""
        space = " "

        # set bits array with stick flags
        send_btn = int(self.format["btn"]) << 2
        # send_btn |= 0x3
        if self.L_stick_changed:
            send_btn |= 0x2
            str_L = format(self.format["lx"], "x") + space + format(self.format["ly"], "x")
        if self.R_stick_changed:
            send_btn |= 0x1
            str_R = format(self.format["rx"], "x") + space + format(self.format["ry"], "x")
        # if self.Hat_changed:
        str_Hat = str(int(self.format["hat"]))
        # format(send_btn, 'x') + \
        # print(hex(send_btn))
        str_format = (
            format(send_btn, "#06x")
            + (space + str_Hat)
            + (space + str_L if self.L_stick_changed else "")
            + (space + str_R if self.R_stick_changed else "")
        )

        self.L_stick_changed = False
        self.R_stick_changed = False

        # print(str_format)
        return str_format  # the last space is not needed

    def convert2list(self):
        """
        For Qingpi
        """
        header = 0xAB  # fixed value
        send_btn = int(self.format["btn"])
        send_hat = int(self.format["hat"])
        send_lstick_x = self.format["lx"]
        send_lstick_y = self.format["ly"]
        send_touch_x = int(self.format["sx"])
        send_touch_y = int(self.format["sy"])

        state = [
            header,
            send_btn & 0xFF,
            (send_btn >> 8) & 0xFF,
            send_hat,
            send_lstick_x,
            send_lstick_y,
            center,
            center,
            send_touch_x & 0xFF,
            (send_touch_x >> 8) & 0xFF,
            send_touch_y,
        ]

        return state

    def convert2list2(self, mode=0):
        """
        For 3DS Controller
        mode: 0(FW:-x.3), 1(FW:x.4-)
        """
        header = 0xA1  # fixed value
        send_btn = int(self.format["btn"])
        send_hat = convert_hat_3ds_controller[int(self.format["hat"])]

        header2 = 0xA2  # fixed value
        if mode == 0:
            send_lx = self.format["lx"] if self.format["lx"] >= 128 else 127 - self.format["lx"]
            send_ly = self.format["ly"] if self.format["ly"] >= 128 else 127 - self.format["ly"]
        else:
            send_lx = 255 - self.format["lx"]
            send_ly = 255 - self.format["ly"]

        header3 = 0xB2
        send_touch_x = int(self.format["sx"])
        send_touch_y = int(self.format["sy"])
        touchon = int(send_touch_x != 0 or send_touch_y != 0)

        state = [
            header,
            ((send_btn & 0xF) << 4) | send_hat,
            (send_btn >> 4) & 0x3F,
            header2,
            send_lx,
            send_ly,
            header3,
            touchon,
            (send_touch_x >> 8) & 0xFF,
            send_touch_x & 0xFF,
            send_touch_y,
        ]

        return state


# This class handle L stick and R stick at any angles
class Direction:
    def __init__(self, stick, angle, magnification=1.0, isDegree=True, showName=None):
        self._logger = getLogger(__name__)
        if not any(isinstance(handler, NullHandler)
                   for handler in self._logger.handlers):
            self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        self.stick = stick
        self.angle_for_show = angle
        self.showName = showName
        if magnification > 1.0:
            self.mag = 1.0
        elif magnification < 0:
            self.mag = 0.0
        else:
            self.mag = magnification

        if isinstance(angle, tuple):
            # assuming (X, Y)
            self.x = angle[0]
            self.y = angle[1]
            self.showName = "(" + str(self.x) + ", " + str(self.y) + ")"
            self._logger.debug("Stick position: %s", self.showName)
        else:
            angle = math.radians(angle) if isDegree else angle

            # We set stick X and Y from 0 to 255, so they are calculated as below.
            # X = 127.5*cos(theta) + 127.5
            # Y = 127.5*sin(theta) + 127.5
            self.x = math.ceil(127.5 * math.cos(angle) * self.mag + 127.5)
            self.y = math.floor(127.5 * math.sin(angle) * self.mag + 127.5)

    def __repr__(self):
        if self.showName:
            return "<{}, {}>".format(self.stick, self.showName)
        else:
            return "<{}, {}[deg]>".format(self.stick, self.angle_for_show)

    def __eq__(self, other):
        if not isinstance(other, Direction):
            return False

        if self.stick == other.stick and self.angle_for_show == other.angle_for_show:
            return True
        else:
            return False

    def getTilting(self):
        tilting = []
        if self.stick == Stick.LEFT:
            if self.x < center:
                tilting.append(Tilt.LEFT)
            elif self.x > center:
                tilting.append(Tilt.RIGHT)

            if self.y < center - 1:
                tilting.append(Tilt.DOWN)
            elif self.y > center - 1:
                tilting.append(Tilt.UP)
        elif self.stick == Stick.RIGHT:
            if self.x < center:
                tilting.append(Tilt.R_LEFT)
            elif self.x > center:
                tilting.append(Tilt.R_RIGHT)

            if self.y < center - 1:
                tilting.append(Tilt.R_DOWN)
            elif self.y > center - 1:
                tilting.append(Tilt.R_UP)
        return tilting


NEUTRAL = (128, 127)
"""
スティックが中心にあることを表します。
丸め誤差の関係で"80 80"になるのは`(128, 127)`です。
"""

# Left stick for ease of use
Direction.UP = Direction(Stick.LEFT, 90, showName="UP")
Direction.RIGHT = Direction(Stick.LEFT, 0, showName="RIGHT")
Direction.DOWN = Direction(Stick.LEFT, -90, showName="DOWN")
Direction.LEFT = Direction(Stick.LEFT, -180, showName="LEFT")
Direction.UP_RIGHT = Direction(Stick.LEFT, 45, showName="UP_RIGHT")
Direction.DOWN_RIGHT = Direction(Stick.LEFT, -45, showName="DOWN_RIGHT")
Direction.DOWN_LEFT = Direction(Stick.LEFT, -135, showName="DOWN_LEFT")
Direction.UP_LEFT = Direction(Stick.LEFT, 135, showName="UP_LEFT")
# Right stick for ease of use
Direction.R_UP = Direction(Stick.RIGHT, 90, showName="UP")
Direction.R_RIGHT = Direction(Stick.RIGHT, 0, showName="RIGHT")
Direction.R_DOWN = Direction(Stick.RIGHT, -90, showName="DOWN")
Direction.R_LEFT = Direction(Stick.RIGHT, -180, showName="LEFT")
Direction.R_UP_RIGHT = Direction(Stick.RIGHT, 45, showName="UP_RIGHT")
Direction.R_DOWN_RIGHT = Direction(Stick.RIGHT, -45, showName="DOWN_RIGHT")
Direction.R_DOWN_LEFT = Direction(Stick.RIGHT, -135, showName="DOWN_LEFT")
Direction.R_UP_LEFT = Direction(Stick.RIGHT, 135, showName="UP_LEFT")


class Touchscreen:
    def __init__(self, x, y):
        self._logger = getLogger(__name__)
        if not any(isinstance(handler, NullHandler)
                   for handler in self._logger.handlers):
            self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        self.x = x
        self.y = y


# handles serial input to Joystick.c


class KeyPress:
    serial_data_format_name = "Default"

    def __init__(self, ser: Sender, priority: bool = False):
        self._logger = getLogger(__name__)
        self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        self.q = queue.Queue()
        self.ser = ser
        # Extra panes can use another protocol without changing the primary
        # window's process-wide legacy default.
        if getattr(ser, "serial_data_format_name", None) is not None:
            self.serial_data_format_name = ser.serial_data_format_name
        self.priority = bool(priority)
        self.format = SendFormat()
        self.holdButton = []
        self.btn_name2 = ["LEFT", "RIGHT", "UP", "DOWN", "UP_LEFT", "UP_RIGHT", "DOWN_LEFT", "DOWN_RIGHT"]

        self.pushing_to_show = None
        self.pushing = None
        self.pushing2 = None
        self._pushing = None
        self._chk_neutral = None
        self.NEUTRAL = dict(self.format.format)

        self.input_time_0 = time.perf_counter()
        self.input_time_1 = time.perf_counter()
        self.inputEnd_time_0 = time.perf_counter()
        self.was_neutral = True

    def init_hat(self):
        pass

    def input(self, btns: Button | Hat | Stick | Direction, ifPrint=True):
        self._pushing = dict(self.format.format)
        if not isinstance(btns, list):
            btns = [btns]
        else:
            # input() adds held controls to the working collection.  Keep the
            # caller's list immutable because press() passes that same list to
            # inputEnd(); otherwise held sticks/Hats are accidentally released
            # after a simultaneous multi-button pulse.
            btns = list(btns)

        for btn in self.holdButton:
            if not any(type(active) is type(btn) and active == btn for active in btns):
                btns.append(btn)
        mode = controller_3ds_mode(self.serial_data_format_name)
        if mode is not None:
            self.format.setButton(
                [btn for btn in btns if type(btn) is Button], convert=conversion_3ds_controller_button
            )
            self.format.setHat([btn for btn in btns if type(btn) is Hat])
            self.format.setAnyDirection([btn for btn in btns if type(btn) is Direction])
            self.format.setTouchscreen([btn for btn in btns if type(btn) is Touchscreen])
            self.ser.writeList(
                self.format.convert2list2(mode=mode), priority=self.priority)
        else:
            self.format.setButton([btn for btn in btns if type(btn) is Button])
            self.format.setHat([btn for btn in btns if type(btn) is Hat])
            self.format.setAnyDirection([btn for btn in btns if type(btn) is Direction])
            if self.serial_data_format_name == "Qingpi":
                self.format.setTouchscreen([btn for btn in btns if type(btn) is Touchscreen])
                self.ser.writeList(self.format.convert2list(), priority=self.priority)
            else:
                self.ser.writeRow(self.format.convert2str(), priority=self.priority)
        self.input_time_0 = time.perf_counter()

        # self._logger.debug(f": {list(map(str,self.format.format.values()))}")

    def inputEnd(self, btns: Button | Hat | Stick | Direction, ifPrint=True, unset_hat=True, unset_Touchscreen=True):
        # self._logger.debug(f"input end: {btns}")
        self.pushing2 = dict(self.format.format)

        self.ed = time.perf_counter()
        if not isinstance(btns, list):
            btns = [btns]
        # Releasing an unrelated Button/Direction must not clear a Hat which
        # is still registered as held.  Readable operation recordings use
        # hold(Hat...) together with press()/holdEnd() for overlapping input.
        if unset_hat and not any(type(btn) is Hat for btn in btns) \
                and any(type(held) is Hat for held in self.holdButton):
            unset_hat = False
        # self._logger.debug(btns)

        # get tilting direction from angles
        tilts = []
        for dir in [btn for btn in btns if type(btn) is Direction]:
            tiltings = dir.getTilting()
            for tilting in tiltings:
                tilts.append(tilting)
        # self._logger.debug(tilts)

        mode = controller_3ds_mode(self.serial_data_format_name)
        if mode is not None:
            self.format.unsetButton(
                [btn for btn in btns if type(btn) is Button], convert=conversion_3ds_controller_button
            )
            if unset_hat:
                self.format.unsetHat()
            self.format.unsetDirection(tilts)
            if unset_Touchscreen or any(
                    type(btn) is Touchscreen for btn in btns):
                self.format.unsetTouchscreen()
            self.ser.writeList(
                self.format.convert2list2(mode=mode), priority=self.priority)
        else:
            self.format.unsetButton([btn for btn in btns if type(btn) is Button])
            if unset_hat:
                self.format.unsetHat()
            self.format.unsetDirection(tilts)
            if self.serial_data_format_name == "Qingpi":
                if unset_Touchscreen or (True in [btn for btn in btns if type(btn) is Touchscreen]):
                    self.format.unsetTouchscreen()
                self.ser.writeList(self.format.convert2list(), priority=self.priority)
            else:
                self.ser.writeRow(self.format.convert2str(), priority=self.priority)

    def hold(self, btns: Button | Hat | Stick | Direction):
        if not isinstance(btns, list):
            btns = [btns]

        # Normalize the requested batch first.  This keeps the update
        # transactional even if a caller includes a control which is already
        # held, or more than one value for the same physical stick/D-pad.
        normalized = []
        for btn in btns:
            if type(btn) is Direction:
                normalized = [
                    held for held in normalized
                    if not (type(held) is Direction
                            and held.stick == btn.stick)
                ]
            elif type(btn) is Hat:
                normalized = [
                    held for held in normalized if type(held) is not Hat
                ]
            elif type(btn) is Touchscreen:
                normalized = [
                    held for held in normalized
                    if type(held) is not Touchscreen
                ]
            elif any(type(held) is type(btn) and held == btn
                     for held in normalized):
                continue
            normalized.append(btn)

        if not normalized:
            self.input([])
            return

        updated = list(self.holdButton)
        changed = False
        for btn in normalized:
            # A controller can have only one direction per physical stick and
            # one D-pad/touch position.  Replacing it before a single input()
            # call avoids an intermediate neutral packet.  Do not use
            # Direction.__eq__ here: it intentionally ignores magnitude, so
            # an equal-angle strength change must still replace the old value.
            if type(btn) is Direction:
                updated = [
                    held for held in updated
                    if not (type(held) is Direction
                            and held.stick == btn.stick)
                ]
            elif type(btn) is Hat:
                updated = [
                    held for held in updated if type(held) is not Hat
                ]
            elif type(btn) is Touchscreen:
                updated = [
                    held for held in updated
                    if type(held) is not Touchscreen
                ]
            elif any(type(held) is type(btn) and held == btn
                     for held in updated):
                name = getattr(btn, "name", repr(btn))
                print("Warning: " + name + " is already in holding state")
                self._logger.warning(
                    f"Warning: {name} is already in holding state")
                continue
            updated.append(btn)
            changed = True

        if not changed:
            return
        self.holdButton = updated
        self.input([])

    def holdEnd(self, btns: Button | Hat | Stick | Direction):
        if not isinstance(btns, list):
            btns = [btns]

        flag_isTouchscreen = False
        for btn in btns:
            if type(btn) is not Touchscreen:
                self.holdButton = [
                    held for held in self.holdButton
                    if not (type(held) is type(btn) and held == btn)
                ]
            else:
                flag_isTouchscreen = True
        if flag_isTouchscreen:
            for btn in self.holdButton:
                if type(btn) is Touchscreen:
                    self.holdButton.remove(btn)

        self.inputEnd(btns)

    def replace_hold(self, btns):
        """Send one packet representing the complete current manual state."""
        if btns is None:
            btns = []
        elif not isinstance(btns, (list, tuple)):
            btns = [btns]
        unique = []
        for btn in btns:
            if not any(type(held) is type(btn) and held == btn for held in unique):
                unique.append(btn)
        self.holdButton = unique
        self.format.resetAllButtons()
        self.format.unsetHat()
        # スティックも中央へ戻してから、holdButton の分だけ傾け直す。
        # 2026-11-11: ブリッジの stick 入力を離した後も前回の傾きが残り、主人公が
        # 走り続けたり、ゲーム再起動中の HOME でカーソルが下段へ動き続けたりした。
        self.format.resetAllDirections()
        self.input([])

    def neutral(self):
        btns = self.holdButton
        self.holdButton = []
        self.inputEnd(btns, unset_hat=True, unset_Touchscreen=True)

    def begin_manual_override(self):
        self.ser.begin_manual_override()

    def end_manual_override(self):
        self.ser.end_manual_override()

    def end(self):
        if (self.serial_data_format_name == "Qingpi"
                or is_3ds_controller_format(self.serial_data_format_name)):
            pass
        else:
            self.ser.writeRow("end", priority=self.priority)

    def serialcommand_direct_send(self, serialcommands: list, waittime: list):
        for wtime, row in zip(waittime, serialcommands):
            time.sleep(wtime)
            self.ser.writeRow_wo_perf_counter(
                row, is_show=False, priority=self.priority)
