# -*- coding: utf-8 -*-
"""実機なしのテスト。今回失敗した実際の画面と、道を再現した疑似コンソールで確かめる。"""
import json
import math
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import survey_core as core                                                      # noqa: E402
import survey_console                                                             # noqa: E402
from survey_console import BridgeConsole                                        # noqa: E402
from survey_core import rm                                                      # noqa: E402

FIX = HERE / "fixtures"


def load(name):
    image = cv2.imread(str(FIX / name))
    if image is None:
        raise AssertionError("画面がありません: " + name)
    return cv2.resize(image, (1280, 720), interpolation=cv2.INTER_CUBIC) if image.shape[1] != 1280 else image


class Recorder:
    """固定の画面を返し、押されたものを記録する。"""

    def __init__(self, frames):
        self.frames = list(frames)
        self.index = 0
        self.inputs = []
        self.clock = 0.0

    def frame(self):
        image = self.frames[min(self.index, len(self.frames) - 1)]
        return image.copy()

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds

    def press(self, name, ms=150):
        self.inputs.append(name)
        self.clock += ms / 1000.0
        self.index += 1

    def stick(self, side, angle, ms, mag=1.0):
        self.inputs.append("{}@{}".format(side, round(angle)))
        self.clock += ms / 1000.0
        self.index += 1

    def dash(self, angle, ms):
        self.stick("L", angle, ms)

    def neutral(self):
        self.inputs.append("neutral")


class FrameSequence(Recorder):
    """画面を取るたびに次の画面を返す（押さなくても、時間とともに画面が変わる場面）。"""

    def frame(self):
        image = self.frames[min(self.index, len(self.frames) - 1)]
        self.index += 1
        return image.copy()


class RideConsole(Recorder):
    """A を押すまでは Recorder と同じ。A を押した後は、seconds の間 moving を返し、その後 after を返す（時間とともに変わる）。"""

    def __init__(self, frames, moving, seconds, after):
        super().__init__(frames)
        self.moving, self.seconds, self.after, self.pressed_at = moving, seconds, after, None

    def press(self, name, ms=150):
        super().press(name, ms)
        if name == "A":
            self.pressed_at = self.clock

    def frame(self):
        if self.pressed_at is None:
            return super().frame()
        return (self.moving if self.clock - self.pressed_at < self.seconds else self.after).copy()


class ApproachWorld(Recorder):
    """☆へまっすぐ歩く場面の模擬（F042）。前へ押すと近づき、届く範囲で止まってから 0.4 秒たつと
    A の表示が出る（止まってから表示まで少しかかる: 11/28 #68）。通り過ぎると☆は画面から外れる。"""

    def __init__(self, distance=3.0, reach=0.8, delay=0.4, speed=4.0):
        super().__init__([])
        self.d, self.reach, self.delay, self.speed = distance, reach, delay, speed
        self.stopped_at = 0.0
        self.star, self.prompt, self.lost = load("star_near_wall.png"), load("in_range_full.png"), load("lost_20.jpg")

    def frame(self):
        if abs(self.d) <= self.reach and self.clock - self.stopped_at >= self.delay:
            return self.prompt.copy()
        image = (self.star if self.d > -self.reach else self.lost).copy()
        gray = int(max(0, min(255, 100 + 40 * self.d)))       # 歩くと画面が変わる（☆・札・ミニマップから離れた所）
        cv2.rectangle(image, (30, 260), (400, 600), (gray, gray, gray), -1)
        return image

    def stick(self, side, angle, ms, mag=1.0):
        self.inputs.append("{}@{}".format(side, round(angle)))
        self.clock += ms / 1000.0
        if side == "L":
            step = self.speed * ms / 1000.0
            self.d -= step if round(angle) == 90 else (-step if round(angle) == -90 else 0.0)
        self.stopped_at = self.clock


class CircleWorld(Recorder):
    """地点の周りを歩ける模擬（F050）。主人公は地図の座標を持ち、カメラの向きに対するスティックの向きへ動く。
    A の表示は、地点の決まった面（face）の 1.2px 以内で止まって 0.4 秒たった時だけ出る。"""

    def __init__(self, start, face, camera=90.0):
        super().__init__([])
        self.x, self.y = start
        self.face = face
        self.camera = camera
        self.stopped_at = 0.0
        self.plain, self.prompt = load("field_hansam.png"), load("in_range_full.png")

    def frame(self):
        if math.hypot(self.x - self.face[0], self.y - self.face[1]) <= 1.2 and self.clock - self.stopped_at >= 0.4:
            return self.prompt.copy()
        return self.plain.copy()

    def stick(self, side, angle, ms, mag=1.0):
        self.inputs.append("{}@{}".format(side, round(angle)))
        self.clock += ms / 1000.0
        if side == "L":
            bearing = math.radians(self.camera + angle - 90)
            self.x += 4.0 * ms / 1000.0 * math.cos(bearing)
            self.y -= 4.0 * ms / 1000.0 * math.sin(bearing)
        self.stopped_at = self.clock


class PillarWorld(Recorder):
    """柱や足場の前で止まる場面の模擬（F057・本番9回目 #137）。主人公は地図の座標を持ち、カメラの向きに対する
    スティックの向きへ、実機の歩きの速さ（記録の中央値 5.6px/秒）で動く。柱（長方形）へ入る一歩があると、その押しは
    そこで止まる（斜め前へ押すと柱に引っかかって横へ動けない: ユーザー指摘 11/28）。
    ☆はカメラの向きから 35° 以内なら画面に出る（すぐそばなので数字は無い）。A の表示は地点から reach 以内で
    止まって 0.4 秒たった時だけ出る。"""

    def __init__(self, start, rift, walls, camera=90.0, reach=1.5, speed=5.6, accel_ms=0):
        super().__init__([])
        self.x, self.y = start
        self.rift, self.walls, self.camera = rift, list(walls), camera
        self.reach, self.speed = reach, speed
        self.accel_ms = accel_ms                             # 押し始めに動かない時間（実機の加速の遅れの代わり）
        self.stopped_at = 0.0
        self.shifts = []                                     # (押したスティック, 押した時間, 動いた距離)。引っかかったかを見る
        self.plain, self.prompt = load("star_near_wall.png"), load("in_range_full.png")

    def inside(self, x, y):
        return any(x0 <= x <= x1 and y0 <= y <= y1 for x0, y0, x1, y1 in self.walls)

    def frame(self):
        if math.hypot(self.x - self.rift[0], self.y - self.rift[1]) <= self.reach and self.clock - self.stopped_at >= 0.4:
            return self.prompt.copy()
        return self.plain.copy()

    def stick(self, side, angle, ms, mag=1.0):
        self.inputs.append("{}@{}".format(side, round(angle)))
        self.clock += ms / 1000.0
        if side == "L":
            bearing = math.radians(self.camera + angle - 90)
            before = (self.x, self.y)
            for _ in range(int(round(self.speed * max(0, ms - self.accel_ms) / 1000.0 / 0.05))):
                nx, ny = self.x + 0.05 * math.cos(bearing), self.y - 0.05 * math.sin(bearing)
                if self.inside(nx, ny):
                    break                                   # 柱に引っかかり、その押しはそこで止まる
                self.x, self.y = nx, ny
            self.shifts.append((self.inputs[-1], int(ms), math.hypot(self.x - before[0], self.y - before[1])))
        self.stopped_at = self.clock

    def bearing(self):
        return math.degrees(math.atan2(self.y - self.rift[1], self.rift[0] - self.x)) % 360

    def star(self):
        """☆の画面の位置（x, y, 数字なし）。視野の外なら None。"""
        delta = (self.bearing() - self.camera + 180) % 360 - 180
        if abs(delta) > 35:
            return None
        return (int(round(640 - delta * 12)), 300, None)

    def face(self, limit=10):
        self.camera = self.bearing()
        return (640, 300, None)


class SpottedPillarWorld(PillarWorld):
    """柱の前で右後ろへずれた後に、見つかった画面になる場面（F057・確認役の指摘）。
    when="slide" はずれた直後から、"pass" は前へ戻る最初の押しの後から。"""

    def __init__(self, *args, when="slide", **kwargs):
        super().__init__(*args, **kwargs)
        self.spotted, self.when = load("spotted.png"), when
        self.slid, self.after = False, None

    def stick(self, side, angle, ms, mag=1.0):
        super().stick(side, angle, ms, mag)
        name = round(angle) % 360
        if self.after is None and name == 320:
            self.slid = True
            if self.when == "slide":
                self.after = len(self.inputs)
        elif self.after is None and self.slid and name == 90 and self.when == "pass":
            self.after = len(self.inputs)

    def frame(self):
        return self.spotted.copy() if self.after is not None else super().frame()


class StepWorld(PillarWorld):
    """段差・屋根のつなぎ目の前で止まる場面の模擬（F109・ユーザー「段差は長押しじゃないと登れないかも（屋根の段差？」）。
    steps は南（y の大きい側）から北へ登る段（長方形）。climb_ms 以上の1回の押しの時だけ登れ、登るのに climb_cost_ms かかる。
    1回の押しで登れるのは1段まで。短い押しでは、柱と同じくそこで止まる（12/2 E10 の屋上: 0.26秒の押しでは瓦の斜面のふちで止まり、
    1.14秒の押しで登れた）。北から段へ入る（おりる）のは、押す長さによらず通れる。
    A の表示は、upper（地点と同じ段）の中で地点から reach 以内で止まって 0.4 秒たった時だけ出る（段の下からは出ない: 12/3 #146）。
    ☆は地点から hide_px より近いと画面から消える（近づくと印が消える: F050・F108）。"""

    def __init__(self, start, rift, steps, walls=(), climb_ms=1100, climb_cost_ms=400, upper=None, hide_px=0.0, **kwargs):
        super().__init__(start, rift, walls, **kwargs)
        self.steps, self.climb_ms, self.climb_cost_ms = list(steps), climb_ms, climb_cost_ms
        self.upper, self.hide_px = upper, hide_px
        self.climbs = 0
        self.long_at = []                                    # 長く押し始めた時刻（回り込みの時間の上限を確かめる）

    def step_at(self, x, y):
        for box in self.steps:
            if box[0] <= x <= box[2] and box[1] <= y <= box[3]:
                return box
        return None

    def stick(self, side, angle, ms, mag=1.0):
        if side == "L" and int(ms) == core.STEP_UP_MS:
            self.long_at.append(self.clock)
        self.inputs.append("{}@{}".format(side, round(angle)))
        self.clock += ms / 1000.0
        if side == "L":
            bearing = math.radians(self.camera + angle - 90)
            before = (self.x, self.y)
            budget = int(round(self.speed * max(0, ms - self.accel_ms) / 1000.0 / 0.05))
            cost = int(round(self.speed * self.climb_cost_ms / 1000.0 / 0.05))
            climbed, used = False, 0
            while used < budget:
                nx, ny = self.x + 0.05 * math.cos(bearing), self.y - 0.05 * math.sin(bearing)
                if self.inside(nx, ny):
                    break                                   # 壁に引っかかり、その押しはそこで止まる
                box = self.step_at(nx, ny)
                if box is not None and self.step_at(self.x, self.y) is None and self.y > box[3]:   # 下の段から段に当たった
                    if climbed or ms < self.climb_ms or used + cost >= budget:
                        break                               # 短い押しでは登れない。1回の押しで登れるのは1段まで
                    climbed, used = True, used + cost
                    self.climbs += 1
                self.x, self.y = nx, ny
                used += 1
            self.shifts.append((self.inputs[-1], int(ms), math.hypot(self.x - before[0], self.y - before[1])))
        self.stopped_at = self.clock

    def frame(self):
        level = self.upper is None or self.upper(self.x, self.y)
        if level and math.hypot(self.x - self.rift[0], self.y - self.rift[1]) <= self.reach and self.clock - self.stopped_at >= 0.4:
            return self.prompt.copy()
        return self.plain.copy()

    def star(self):
        if math.hypot(self.x - self.rift[0], self.y - self.rift[1]) < self.hide_px:
            return None
        return super().star()

    def look(self):
        """視点を回して☆を探す（look_for_star の代わり。実機と同じく全方向を探す）。地点に近くて☆が消えている時は見つからない。"""
        if math.hypot(self.x - self.rift[0], self.y - self.rift[1]) < self.hide_px:
            return None, None
        return self.face(), 0


def zone_patch(box):
    """a から b へまっすぐ行く線が box（x0, y0, x1, y1）を通れば危ない、とする straight_safe の代わり。"""
    def safe(a, b, mask=None):
        x0, y0, x1, y1 = box
        for i in range(41):
            x, y = a[0] + (b[0] - a[0]) * i / 40.0, a[1] + (b[1] - a[1]) * i / 40.0
            if x0 <= x <= x1 and y0 <= y <= y1:
                return False
        return True
    return safe


class SimWorld:
    """全体図の道の上を歩く疑似コンソール。隠れた壁と NPC を置ける。"""

    def __init__(self, survey_road, start, camera, hidden_walls=(), npc=None):
        self.road = survey_road
        self.x, self.y = float(start[0]), float(start[1])
        self.camera = camera
        self.hidden = list(hidden_walls)
        self.npc = npc
        self.npc_hits = 0
        self.clock = 0.0
        self.trail = [(self.x, self.y)]
        self.inputs = []
        self.moves = []                                      # (スティックの向き, 押した時間)。横へずれた向きを確かめる（F057）
        self.base = cv2.imread(str(core.DATA / "base_map.png"))
        self.big = cv2.copyMakeBorder(self.base, 200, 200, 200, 200, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        field = cv2.imread(str(FIX / "field_hansam.png"))
        self.hud = field[640:720, 0:420].copy()

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds

    def frame(self):
        canvas = np.full((720, 1280, 3), 60, np.uint8)
        px, py = int(round(self.x)) + core.ORIGIN + 200, int(round(self.y)) + core.ORIGIN + 200
        view = self.big[max(0, py - 90):py + 90, max(0, px - 160):px + 160]
        canvas[200:200 + view.shape[0] * 2, 300:300 + view.shape[1] * 2] = cv2.resize(view, None, fx=2, fy=2)
        canvas[640:720, 0:420] = self.hud
        size = core.MINIMAP_RADIUS * 2 + 1
        source = int(round(size / core.MINIMAP_SCALE))
        half = source // 2
        crop = self.big[py - half:py - half + source, px - half:px - half + source]
        mini = cv2.resize(crop, (size, size), interpolation=cv2.INTER_LINEAR)
        cx, cy = core.MINIMAP_CENTER
        circle = np.zeros((size, size), np.uint8)
        cv2.circle(circle, (size // 2, size // 2), size // 2, 255, -1)
        roi = canvas[cy - core.MINIMAP_RADIUS:cy + core.MINIMAP_RADIUS + 1, cx - core.MINIMAP_RADIUS:cx + core.MINIMAP_RADIUS + 1]
        roi[circle > 0] = mini[circle > 0]
        return canvas

    def _free(self, x, y):
        cell = self.road.cell(x, y)
        if not (0 <= cell[0] < self.road.width and 0 <= cell[1] < self.road.height) or not self.road.grid[cell[1], cell[0]]:
            return False
        return all(math.hypot(x - wx, y - wy) > r for wx, wy, r in self.hidden)

    def _move(self, stick_angle, ms, speed):
        bearing = math.radians(stick_angle + self.camera - 90)
        distance = speed * ms / 1000.0
        for _ in range(int(max(1, distance * 2))):
            nx = self.x + 0.5 * math.cos(bearing)
            ny = self.y - 0.5 * math.sin(bearing)
            if self.npc is not None and math.hypot(nx - self.npc[0], ny - self.npc[1]) < 3:
                if self.npc_hits == 0:
                    self.npc_until = self.clock + 2.0        # ぶつかってから2秒で人は立ち去る
                self.npc_hits += 1
                if self.clock < self.npc_until:
                    break
            if not self._free(nx, ny):
                break
            self.x, self.y = nx, ny
        self.trail.append((self.x, self.y))
        self.clock += ms / 1000.0

    def stick(self, side, angle, ms, mag=1.0):
        self.inputs.append((side, angle))
        if side == "L":
            self.moves.append((angle % 360, int(ms)))
            self._move(angle, ms, 5.0)
        else:
            self.clock += ms / 1000.0

    def dash(self, angle, ms):
        self.inputs.append(("dash", angle))
        self.moves.append((angle % 360, int(ms)))
        self._move(angle, ms, 9.0)

    def press(self, name, ms=150):
        self.inputs.append(name)
        self.clock += ms / 1000.0

    def neutral(self):
        pass


class SpottedSimWorld(SimWorld):
    """道に沿って歩く途中で横へずれた直後から、見つかった画面になる場面（F057・確認役の指摘）。"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.spotted_frame = load("spotted.png")
        self.slid = False

    def stick(self, side, angle, ms, mag=1.0):
        super().stick(side, angle, ms, mag)
        if side == "L" and int(ms) in (600, 1200):
            self.slid = True

    def frame(self):
        return self.spotted_frame.copy() if self.slid else super().frame()


class VisionTests(unittest.TestCase):
    def test_a_only_with_green_card_and_prompt(self):
        self.assertTrue(core.in_range(load("in_range_full.png")))
        self.assertTrue(core.in_range(load("in_range_23.jpg")))
        for name in ("card_no_prompt_17.jpg", "star_near_wall.png", "rift_no_pin.png", "field_level.png", "spotted.png"):
            self.assertFalse(core.in_range(load(name)), name)

    @staticmethod
    def pin_at(dx, dy):
        """札の出ている地図（ピンなし）に、実画面のピンの緑を、今のひずみのピンの所から (dx, dy) ずらして置いた画面。"""
        pinned, frame = load("map_card_pin.png"), load("map_card.png").copy()
        x0, y0, x1, y1 = 644, 327, 668, 350
        part = pinned[y0:y1, x0:x1]
        hsv = cv2.cvtColor(part, cv2.COLOR_BGR2HSV)
        green = (hsv[:, :, 0] >= 55) & (hsv[:, :, 0] <= 90) & (hsv[:, :, 1] >= 120) & (hsv[:, :, 2] >= 170)
        place = frame[y0 + dy:y1 + dy, x0 + dx:x1 + dx]
        place[green] = part[green]
        return frame

    def test_pin_of_the_next_rift_is_not_counted(self):
        """地図で、カーソルのひずみのピンだけを数える。隣のひずみに残っている前のピン（判定の範囲に端がかかる所も）・縁の小さな光は数えない（F100）。"""
        self.assertTrue(rm.is_pinned(load("map_card_pin.png")))
        self.assertFalse(rm.is_pinned(None))
        for name in ("map_card.png", "map_day.png", "map_kinds.png", "map_night.png", "map_open_needs_a.png"):
            self.assertFalse(rm.is_pinned(load(name)), name)
        for dx, dy, want in ((0, 0, True), (8, -6, True), (-9, 7, True), (12, 0, True), (42, -24, False), (36, -20, False), (34, 10, False), (24, -14, False),
                             (20, 20, False), (-26, 6, False), (0, 30, False), (0, -26, False)):
            self.assertEqual(rm.is_pinned(self.pin_at(dx, dy)), want, (dx, dy))
        frame = load("map_card.png").copy()
        cv2.rectangle(frame, (650, 332), (658, 340), (110, 230, 60), -1)      # 9x9 の小さな緑
        self.assertFalse(rm.is_pinned(frame))
        for dx, dy in ((0, 0), (8, -6)):                                 # カーソルの輪（太さ3）が、ピンの上を斜めに通る
            frame = self.pin_at(dx, dy)
            cv2.line(frame, (640 + dx, 350 + dy), (668 + dx, 328 + dy), (60, 60, 230), 3)
            self.assertTrue(rm.is_pinned(frame), (dx, dy))

    def test_pin_is_set_again_when_the_old_one_is_next_to_it(self):
        """隣に前のピンが残っていたら、A を1回押して立て直す。もう立っていれば押さない（外れる）。立たなければ2回で終える。"""
        plain, near, pinned = load("map_card.png"), self.pin_at(42, -24), load("map_card_pin.png")
        small = plain.copy()
        small[330:339, 650:659] = pinned[330:339, 650:659]           # 出る途中
        for frames, presses, want in (([near, pinned], 1, True), ([plain, pinned], 1, True), ([pinned], 0, True), ([near, small, small, pinned], 1, True),
                                      ([near] * 4 + [pinned], 2, True), ([near] * 8, 2, False)):
            left = list(frames)
            with mock.patch.object(rm, "_frame", lambda command, left=left: left.pop(0)), mock.patch.object(rm, "_press") as press:
                self.assertEqual([rm.set_pin(mock.Mock()), press.call_count, left], [want, presses, []])

    def test_star_on_real_screens(self):
        self.assertIsNotNone(rm.pin_marker(load("star_on_screen_4.jpg")))     # #4 は映っていたのに逃した
        self.assertEqual(rm.pin_marker(load("star_near_wall.png")), (645, 488))
        for name in ("rift_no_pin.png", "field_level.png", "field_hansam.png"):
            self.assertIsNone(rm.pin_marker(load(name)), name)

    def test_star_seen_on_given_up_screens(self):
        """11/28 本番1回目で、ピンが映ったまま次へ進んだ画面。☆は見えている（原因は流れの側。F038）。"""
        for name, expected in (("given_up_106.jpg", (341, 492)), ("given_up_136.jpg", (404, 262))):
            mark = rm.pin_marker(load(name))
            self.assertIsNotNone(mark, name)
            self.assertLessEqual(math.hypot(mark[0] - expected[0], mark[1] - expected[1]), 6, name)
        for name in ("lost_20.jpg", "lost_118.jpg"):      # 近づく途中で☆が画面から外れて諦めた時の画面
            self.assertIsNone(rm.pin_marker(load(name)), name)

    def test_rift_body_is_found_without_pin(self):
        """☆が消えても、ひずみ本体（紫と赤〜橙の渦）を見つける。紫の旗・赤い垂れ幕・ピンクの柱などは見つけない（F042）。"""
        for name, expected in (("rift_no_pin.png", (642, 271)), ("rift_close_44.jpg", (236, 361))):
            mark = core.rift_marker(load(name))
            self.assertIsNotNone(mark, name)
            self.assertLessEqual(math.hypot(mark[0] - expected[0], mark[1] - expected[1]), 12, name)
        self.assertIsNotNone(core.rift_marker(load("in_range_23.jpg")), "A の表示が出ている時のひずみ")
        for name in ("field_level.png", "field_hansam.png", "purple_banners_75.jpg", "pink_pillar_94.jpg",
                     "red_banner.png", "spotted.png", "lost_20.jpg", "day_shadow.png", "given_up_136.jpg",
                     "card_no_prompt_17.jpg", "lost_118.jpg"):
            self.assertIsNone(core.rift_marker(load(name)), name)

    def test_spotted_and_red_banner(self):
        self.assertTrue(rm.is_spotted(load("spotted.png")))
        self.assertFalse(rm.is_spotted(load("red_banner.png")))

    def test_center_roof_is_not_spotted(self):
        """ポケモンセンターの屋根が上に写る画面を、見つかった時の赤いバーと取り違えない（F064・11/28 22:5x 実機）。
        判定は共通部品 RiftMap にあり、調査プログラムとコマンドで同じものを使う。"""
        self.assertIs(core.is_spotted, rm.is_spotted)
        roof = load("center_roof_f064.png")
        self.assertFalse(core.is_spotted(roof))
        self.assertFalse(rm.is_spotted(roof))
        self.assertTrue(core.is_spotted(load("spotted.png")))
        self.assertFalse(core.is_spotted(load("red_banner.png")))

    def test_attacked_screen_is_spotted(self):
        """攻撃されている時（画面の縁が赤く、バーの上も赤い）は見つかっている（F067・11/29 01:15 実機のラルトス）。"""
        attacked = load("spotted_attacked_f067.png")
        self.assertTrue(core.is_spotted(attacked))
        self.assertTrue(rm.is_spotted(attacked))

    def test_spotted_in_the_dark(self):
        """木の陰の中庭（暗い背景）でも、見つかった印を読む（F094・12/1 15:38 実機）。バーは半透明で帯の色が暗くなり、見つかっていないと読んで、逃げずに倒された。"""
        for name in ("spotted_dark_f094.jpg", "spotted_dark_f094b.jpg"):
            dark = load(name)
            self.assertLess(rm._pink_ratio(dark, rm.SPOTTED_AREA), 0.30, "バー全体の色では読めない画面")
            self.assertTrue(rm.is_spotted(dark), name)
            for boxes, color in ((((620, 60, 664, 94),), (80, 50, 170)),                                   # 目が無い
                                 (((540, 56, 624, 98), (660, 56, 740, 98)), (40, 60, 40)),                # 帯が無い
                                 ((rm.SPOTTED_EYE,), (250, 250, 250))):                                    # 白い四角（目の形ではない）
                other = dark.copy()
                for x0, y0, x1, y1 in boxes:
                    other[y0:y1, x0:x1] = color
                self.assertFalse(rm.is_spotted(other), (name, boxes))
        for path in sorted(FIX.iterdir()):                               # ほかの見本の画面では出ない
            if path.suffix.lower() in (".png", ".jpg") and not path.name.startswith("spotted") and load(path.name).shape == (720, 1280, 3):
                self.assertFalse(rm.is_spotted(load(path.name)), path.name)
        self.assertFalse(rm.is_spotted(None))
        x0, y0, x1, y1 = rm.SPOTTED_EYE                                  # 目が薄い時（印が出入りする途中）は、バー全体の色でも読む
        coming = load("spotted.png")
        coming[y0:y1, x0:(x0 + x1) // 2] = coming[76, 700]
        self.assertEqual([rm._spotted_eye(coming), rm.is_spotted(coming)], [False, True])
        coming[y0:y1, x0:x1] = coming[76, 700]                           # 目が無ければ、街の建物
        self.assertFalse(rm.is_spotted(coming))
        for name in ("roof_rose_f094.jpg", "roof_rose_f094b.jpg"):       # ポケモンセンターの屋根が横切る画面（12/1 17:19 ローズ広場で、走って離れた）
            roof = load(name)
            self.assertGreaterEqual(rm._pink_ratio(roof, rm.SPOTTED_AREA), 0.30, name)
            self.assertLess(rm._pink_ratio(roof, rm.SPOTTED_ABOVE), 0.15, name)
            self.assertFalse(rm.is_spotted(roof), name)

    def test_night_day(self):
        for name in ("night_field_2.png", "map_night.png"):
            self.assertTrue(core.is_night(load(name)), name)
        for name in ("day_shadow.png", "field_hansam.png", "field_level.png", "rift_no_pin.png",
                     "star_near_wall.png", "in_range_full.png", "spotted.png"):      # day_shadow は昼の建物の影
            self.assertFalse(core.is_night(load(name)), name)

    def test_comment_a_only_on_select(self):
        self.assertTrue(rm.needs_a(load("dialog_2select.png")))
        self.assertFalse(rm.needs_a(load("dialog_plain.png")))

    def test_minimap_position(self):
        base = cv2.imread(str(core.DATA / "base_map.png"))
        minimap = core.Minimap(base)
        for name, truth in (("field_hansam.png", (-59, -334)), ("rift_no_pin.png", (-85, -371))):
            _value, x, y = minimap.read(load(name), (truth[0] + 25, truth[1] - 20))
            self.assertLessEqual(math.hypot(x - truth[0], y - truth[1]), 5, name)


class SurveyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    def make(self, console):
        return core.Survey(console, results=Path(tempfile.mkdtemp(dir=self.temp)))

    def sim(self, world):
        survey = self.make(world)
        survey.map_position = lambda: (world.x, world.y)       # 地図での位置確認は本当の位置を返す
        return survey

    def test_only_untested_points(self):
        survey = self.make(Recorder([load("field_level.png")]))
        untested = set(survey.untested())
        self.assertFalse(untested & survey._previously_tried())
        self.assertFalse(untested & survey.zone_points)
        self.assertGreaterEqual(len(untested), 85)
        self.assertLessEqual(len(untested), 98)
        self.assertLessEqual({13, 19, 30, 105}, untested, "ゾーンか危険な場所の中と読み違えていた地点も試す")
        judged = {86, 114, 119, 128, 139, 151}                  # ゾーンの境のうち、ゾーン内として外した地点（F113・12/4 ユーザー「6か所とも外す」）
        self.assertLessEqual(judged, survey.zone_points)
        self.assertFalse(untested & judged, "ゾーン内として外した地点は試さない")

    def test_queue_skips_battle_and_tested(self):
        survey = self.make(Recorder([load("field_level.png")]))
        fresh = survey.untested()[0]
        tested = sorted(survey.surveyed)[0]
        rifts = [{"x": survey.points[fresh]["dx"], "y": survey.points[fresh]["dy"], "kind": rm.KIND_WILD},
                 {"x": survey.points[tested]["dx"], "y": survey.points[tested]["dy"], "kind": rm.KIND_WILD},
                 {"x": survey.points[survey.untested()[1]]["dx"], "y": survey.points[survey.untested()[1]]["dy"], "kind": rm.KIND_BATTLE}]
        self.assertEqual(survey.queue(rifts), [fresh])

    def test_retry_points_are_tried_again(self):
        """起動時に番号を指定した地点は、試し済みでももう一度試す。ワイルドゾーン内は指定しても試さない（F057）。"""
        survey = self.make(Recorder([load("field_level.png")]))
        tested = next(i for i in sorted(survey.surveyed) if i not in survey.zone_points and not
                      survey.road.hazard[int(survey.points[i]["dy"]) + core.ORIGIN, int(survey.points[i]["dx"]) + core.ORIGIN])
        zone = sorted(survey.zone_points)[0]
        again = core.Survey(survey.console, results=survey.results, retry=[tested, zone, 119])
        self.assertIn(tested, again.untested())
        self.assertNotIn(zone, again.untested(), "ワイルドゾーン内は試さない")
        self.assertNotIn(119, again.untested(), "ゾーン内として外した地点（F113）も、指定しても試さない")
        self.assertNotIn(tested, survey.untested(), "指定しなければ試さない")

    def test_star_is_checked_before_any_input(self):
        console = Recorder([load("star_on_screen_4.jpg")])
        survey = self.make(console)
        star, pitch = survey.look_for_star()
        self.assertIsNotNone(star)
        self.assertEqual(pitch, 0)
        self.assertEqual(console.inputs, [], "☆が映っている時は何も押さない")

    def test_look_covers_all_directions_and_pitches(self):
        console = Recorder([load("field_level.png")])
        survey = self.make(console)
        star, _pitch = survey.look_for_star()
        self.assertIsNone(star)
        turns = sum(1 for name in console.inputs if name == "R@0")
        self.assertEqual(turns, 32, "水平・上・もっと上・下を8方向ずつ")
        self.assertIn("R@90", console.inputs)
        self.assertIn("R@-90", console.inputs)

    def test_prompt_appearing_while_looking_is_pressed(self):
        """☆を探して視点を回している間に A の表示が出たら、その場で A を押す（11/28 試運転 #68）。"""
        console = Recorder([load("field_level.png"), load("in_range_full.png"), load("in_range_full.png"),
                            load("field_level.png")])
        survey = self.make(console)
        outcome, _distance, _pitch = survey.finish(survey.untested()[0], (0.0, 0.0))
        self.assertNotEqual(outcome, "no_star")
        self.assertEqual(console.inputs.count("A"), 1)
        self.assertEqual(console.inputs[0], "L", "最初は何も押さずに見て、次に L")

    def test_star_seen_then_lost_is_not_no_star(self):
        """☆が見えたのに向き直れなかった時は「見つからない」ではなく「見失った」で残す（11/28 試運転 #70）。"""
        survey = self.make(Recorder([load("field_level.png")]))
        survey.look_for_star = lambda: ((300, 300, 10), 0)
        survey.face_star = lambda limit=10: None
        outcome, distance, _pitch = survey.finish(survey.untested()[0], (0.0, 0.0))
        self.assertEqual(outcome, "star_lost")
        self.assertEqual(distance, 10)
        self.assertNotIn("star_lost", core.DONE, "見失った地点は再挑戦する")

    def test_looking_up_alone_is_not_above(self):
        """上を向いて見つけただけで「上」にしない。☆の距離と地図の水平距離から高さを求める（F038・11/28 本番 #106）。"""
        survey = self.make(Recorder([load("field_level.png")]))
        self.assertFalse(survey.star_above((341, 492, 42), 1, (95.0, 105.0), {"dx": 137.0, "dy": 107.0}), "#106 42m / 水平 42")
        self.assertTrue(survey.star_above((640, 300, 32), 2, (-217.0, -210.0), {"dx": -228.0, "dy": -203.0}), "#43 屋上")
        self.assertTrue(survey.star_above((640, 300, 34), 1, (200.0, 441.0), {"dx": 191.0, "dy": 418.0}), "#148 建物の上")
        self.assertTrue(survey.star_above((640, 300, None), 1, (0.0, 0.0), {"dx": 5.0, "dy": 5.0}), "数字が読めない時は従来どおり")
        self.assertTrue(survey.star_above((640, 150, 20), 0, (0.0, 0.0), {"dx": 5.0, "dy": 5.0}), "近くて画面の上の方")
        self.assertFalse(survey.star_above((640, 300, 12), 0, (264.0, 215.0), {"dx": 271.0, "dy": 205.0}))
        self.assertFalse(survey.star_above((640, 300, 42), 1, (0.0, 0.0), {"dx": 40.0, "dy": 0.0}),
                         "遠い☆は位置の読みのずれ（数px）で「上」に変わらない")
        self.assertTrue(survey.star_above((640, 300, 20), 1, None, {"dx": 5.0, "dy": 5.0}), "位置が分からない時は従来どおり")

    def test_star_in_the_upper_half_is_not_above_on_a_roof(self):
        """☆が画面の上の方にあるだけで「上」にしない。高さを求めて決める（F062・12/1 #6: E0 の屋上で ☆24m / 水平27。#122・#131 は地上で高さ 0）。"""
        survey = self.make(Recorder([load("field_level.png")]))
        place, point = (-253.0, -426.0), {"dx": -267.8, "dy": -403.4}
        for roof in (False, True):
            survey.on_roof = roof
            self.assertFalse(survey.star_above((640, 150, 24), 0, place, point), roof)
            self.assertFalse(survey.star_above((640, 150, None), 0, (-115.0, 265.0), {"dx": -106.5, "dy": 268.8}), "#123 建物の角の一段高い芝生の上（地上の道で届いた）")
            self.assertFalse(survey.star_above((640, 150, 18), 0, (-236.0, 232.0), {"dx": -247.0, "dy": 240.0}), "#122 高さ 0")
            self.assertFalse(survey.star_above((640, 150, 20), -1, (-144.0, 319.0), {"dx": -159.0, "dy": 305.0}), "#131 高さ 0")
        self.assertTrue(survey.star_above((640, 150, 24), 0, place, {"dx": -257.0, "dy": -426.0}), "同じ屋上ではなく、さらに高い所（高さ約22m）")
        self.assertFalse(survey.star_above((640, 150, 24), 0, None, point), "位置が分からない時は、歩いてみる")
        self.assertFalse(survey.star_above((640, 150, None), 0, place, point), "すぐそば（距離の数字が出ない）")
        self.assertFalse(survey.star_above((640, 150, None, "rift"), 0, place, point))
        self.assertTrue(survey.star_above((640, 300, None), 1, place, point), "上を向いて見つけた☆は、地上と同じ")
        self.assertFalse(survey.star_above((640, 300, 24), 1, place, point))
        self.assertFalse(survey.star_above((640, 300, 24), -1, place, point))
        self.assertFalse(survey.star_above((640, 260, 40), 0, (223.0, -424.0), {"dx": 200.0, "dy": -415.0}), "遠い☆は、位置の読みのずれで高く計算されても「上」にしない")
        self.assertFalse(survey.star_above((640, 260, 24), 0, place, {"dx": -257.0, "dy": -426.0}), "画面の上の方に無い")

    def test_star_lost_while_walking_is_searched_again(self):
        """近づく途中で☆が画面から外れても、すぐ諦めずに探し直して進む（F038・11/28 本番 #20・#118）。"""
        console = Recorder([load("star_near_wall.png"), load("lost_20.jpg"), load("star_near_wall.png"),
                            load("in_range_full.png")])
        survey = self.make(console)
        self.assertEqual(survey.walk_to_star(), "arrived")
        self.assertIn("L", console.inputs, "探し直しは L から")

    def test_star_lost_for_good_is_retried_later(self):
        """探し直しても見えない時は「見つからない（済み）」ではなく「見失った（再挑戦）」にする（F038）。"""
        console = Recorder([load("star_near_wall.png"), load("lost_118.jpg")])
        survey = self.make(console)
        survey.look_for_star = lambda: (None, None)
        self.assertEqual(survey.walk_to_star(), "star_lost")
        survey = self.make(Recorder([load("field_level.png")]))
        index = survey.untested()[0]
        point = survey.points[index]
        survey.look_for_star = lambda: ((645, 488, 12), 0)
        survey.face_star = lambda limit=10: (645, 488, 12)
        survey.read_star = lambda: (645, 488, 12)
        survey.walk_to_star = lambda limit=26, position=None, point=None, pitch=0: "star_lost"
        survey.map_position = lambda: None
        outcome, distance, _pitch = survey.finish(index, (point["dx"], point["dy"]))
        self.assertEqual((outcome, distance), ("star_lost", 12))
        self.assertNotIn(outcome, core.DONE)

    def test_star_found_above_while_walking_keeps_walking(self):
        """探し直して上を向いて見つけても、すぐ「上」にせず近づき続ける（「上」は歩いた後に高さで決める。F038）。"""
        console = Recorder([load("star_near_wall.png"), load("lost_20.jpg"), load("star_near_wall.png"),
                            load("in_range_full.png")])
        survey = self.make(console)

        def look():
            console.press("L")                        # 視点を動かした分だけ画面が進む
            return (645, 488, 10), 1
        survey.look_for_star = look
        self.assertEqual(survey.walk_to_star(), "arrived")
        self.assertEqual(survey.last_star_pitch, 1)

    def test_blocked_after_seen_up_is_judged_by_height(self):
        """歩いて止まった後、上を向いて見つけていた☆は、止まった位置からの高さで「上」か決める（F038）。"""
        survey = self.make(Recorder([load("field_level.png")]))
        survey.map_position = lambda: None
        point = {"dx": 191.0, "dy": 418.0}                   # 本番の #148（建物の上）と同じ位置関係
        for reading, expected in (((640, 300, 34), "above"), ((640, 300, 25), "behind_building"),
                                  ((640, 300, None), "behind_building")):     # 数字が読めない時は高さを決めない
            survey.approach = {}

            def walk(limit=26, position=None, point=None, pitch=0):
                survey.last_position, survey.last_star_pitch = (200.0, 441.0), 1
                return "blocked"
            survey.walk_to_star = walk
            survey.read_star = lambda r=reading: r
            self.assertEqual(survey.try_star(reading, 0, (230.0, 441.0), point), expected, reading)
            self.assertEqual(survey.approach["end"], [200.0, 441.0], "止まった位置を残す")

    def test_walk_to_star_stops_at_push_limit_as_timeout(self):
        """前へ押す回数の上限まで歩いても着かなければ、壁扱い（済み）ではなく時間切れ（再挑戦）にする（F038）。"""
        base = load("star_near_wall.png")
        other = base.copy()
        cv2.rectangle(other, (30, 260), (400, 600), (200, 200, 200), -1)    # ☆・札・ミニマップから離れた所だけ変える
        console = Recorder([base, other] * 8)
        survey = self.make(console)
        self.assertEqual(survey.walk_to_star(limit=5), "timeout")
        self.assertNotIn("timeout", core.DONE)

    def test_star_that_cannot_be_centered_ends_as_lost(self):
        """向き直しても☆が真ん中に来ない時は、押さずに回り続けず、探し直してから「見失った（再挑戦）」で止まる（F038）。"""
        console = Recorder([load("given_up_136.jpg")])        # ☆は左寄り（404, 262）。画面は動かない
        survey = self.make(console)
        self.assertEqual(survey.walk_to_star(), "star_lost")
        self.assertNotIn("L@90", console.inputs, "前へは押していない")

    def test_walk_to_star_stops_before_wild_zone(self):
        """☆へ歩く間も位置を追い、ワイルドゾーン・危険な場所へ入りそうなら下がって止まる（F038）。"""
        console = Recorder([load("star_near_wall.png")])
        survey = self.make(console)
        start, rift = (378.0, 315.0), {"dx": 352.0, "dy": 327.0}        # 本番の #136: まっすぐ行く間にゾーンなし
        a, b = (95.0, 105.0), (137.0, 150.0)                            # 間にワイルドゾーン（ゾーン2の北の縁）
        inside = None
        for t in range(101):
            x = a[0] + (b[0] - a[0]) * t / 100.0
            y = a[1] + (b[1] - a[1]) * t / 100.0
            if survey.road.danger[int(round(y)) + core.ORIGIN, int(round(x)) + core.ORIGIN]:
                inside = (x, y)                                         # ゾーンの中の1点
                break
        self.assertIsNotNone(inside)
        survey.read_position = lambda frame, prior, misses: (inside, 0, 1.0, False)
        survey.map_position = lambda: inside                 # 地図で確かめても、ゾーンへ入る所にいる
        self.assertEqual(survey.walk_to_star(limit=10, position=start, point=rift), "zone")
        self.assertEqual(console.inputs[-1], "L@-90", "ゾーンの手前へ下がって止まる")
        survey.map_position = lambda: start                  # ミニマップの読み違い。地図では安全な所にいる
        self.assertNotIn(survey.walk_to_star(limit=10, position=start, point=rift), ("zone", "unsure"),
                         "ミニマップ1回の読み違いでは止めない")
        survey.map_position = lambda: None                   # 地図でも確かめられない
        self.assertEqual(survey.walk_to_star(limit=10, position=start, point=rift), "unsure")
        self.assertNotIn("zone_unsure", core.DONE, "確かめられない時は再挑戦")
        here, across = (108.0, 107.0), {"dx": 122.0, "dy": 107.0}       # 間にあるのは、塗り分けに写り込んだ幅 2px の線だけ
        survey.road.danger[60 + core.ORIGIN:126 + core.ORIGIN, 115 + core.ORIGIN:117 + core.ORIGIN] = True
        survey.read_position, survey.map_position = (lambda frame, prior, misses: (here, 0, 1.0, False)), (lambda: here)
        self.assertEqual(survey.walk_to_star(limit=10, position=here, point=across), "zone", "地上では今までどおり止まる")
        survey.on_roof = True
        self.assertNotIn(survey.walk_to_star(limit=10, position=here, point=across), ("zone", "unsure"), "屋上では、細い線では止まらない（F062）")
        self.assertEqual(survey.walk_to_star(limit=10, position=here, point={"dx": 122.0, "dy": 150.0}), "zone", "屋上でも、ゾーンそのものの手前では止まる")
        self.assertIn("zone_stop", core.DONE)

    def test_close_star_waits_for_prompt_before_next_step(self):
        """すぐそばでは押すたびに A の表示を待つ。表示が出る前に通り過ぎて見失わない（F042・本番2回目 #120）。"""
        world = ApproachWorld()
        survey = self.make(world)
        survey.look_for_star = lambda: (None, None)            # 通り過ぎた後は、探し直しても見えない
        self.assertEqual(survey.walk_to_star(), "arrived")
        self.assertGreater(world.d, -world.reach, "通り過ぎていない")

    def test_rift_body_guides_only_near_the_point(self):
        """☆が見えない時、地点の近くだけ、ひずみ本体を目印にする（別のひずみと取り違えない。F042・本番3回目 #44）。"""
        frame = load("rift_close_44.jpg")
        survey = self.make(Recorder([frame]))
        survey.rift_ok = False
        self.assertIsNone(survey.sight(frame), "地点から遠い時は目印にしない")
        survey.rift_ok = True
        seen = survey.sight(frame)
        self.assertEqual(seen[2:], (None, "rift"))
        self.assertFalse(survey.star_above((seen[0], 150, None, "rift"), 0, (0.0, 0.0), {"dx": 3.0, "dy": 0.0}),
                         "ひずみ本体は画面の上の方でも「上」にしない")
        survey = self.make(Recorder([load("star_near_wall.png")]))
        survey.sight(load("star_near_wall.png"))
        self.assertFalse(survey.rift_ok, "数字の出ない☆だけでは、ひずみ本体を目印にしない")

    def test_walks_to_rift_body_when_pin_is_gone(self):
        """☆が消えても、目の前のひずみ本体へ向かって短く歩き、A の表示まで進む（F042・本番3回目 #44）。"""
        frame = load("rift_close_44.jpg")
        centered = frame.copy()
        centered[:620, :] = np.roll(frame[:620, :], 640 - 236, axis=1)     # ひずみ本体を画面の真ん中へ
        centered[:215, :215] = frame[:215, :215]                          # ミニマップはそのまま
        console = Recorder([centered, load("in_range_full.png")])
        survey = self.make(console)
        survey.rift_ok = True
        self.assertIsNotNone(core.rift_marker(centered))
        self.assertEqual(survey.walk_to_star(), "arrived")
        self.assertIn("L@90", console.inputs)

    def circle_survey(self, world):
        survey = self.make(world)
        survey.map_position = lambda: (world.x, world.y)
        survey.read_position = lambda frame, prior, misses: ((world.x, world.y), 0, 1.0, False)
        survey.read_star = lambda: None
        return survey

    def test_circles_the_point_when_marker_is_gone(self):
        """☆が地点のすぐそばで消えたら、地点の周りを回り込んで A の表示を探す（F050・本番 #44 の止まり方）。"""
        point = {"dx": -148.0, "dy": -200.0}                       # #44 の地点と止まった位置
        world = CircleWorld(start=(-152.0, -203.0), face=(-145.0, -200.0))   # A の表示は反対側（東の面）
        survey = self.circle_survey(world)
        self.assertEqual(survey.circle_point((world.x, world.y), point, 0), "arrived")
        self.assertLess(world.clock, core.CIRCLE_SECONDS, "回り込みは上限の時間内")

    def test_no_circling_for_other_levels_or_far(self):
        """☆を上を向いて見つけた地点（屋上など。段が違う）と、地点から遠い時は回り込まない（F050）。下を向いて見つけた☆でも、遠い時は回り込まない（F108）。"""
        point = {"dx": -148.0, "dy": -200.0}
        world = CircleWorld(start=(-152.0, -203.0), face=(-145.0, -200.0))
        survey = self.circle_survey(world)
        for pitch in (1, 2):
            self.assertIsNone(survey.circle_point((world.x, world.y), point, pitch), pitch)
        for pitch in (0, -1):
            self.assertIsNone(survey.circle_point((-178.0, -200.0), point, pitch), "30px 離れている")
            self.assertIsNone(survey.circle_point((-148.0 - core.LOCAL_NEAR_PX - 0.5, -200.0), point, pitch), "10m を少し超えている")
        self.assertEqual(world.inputs, [], "何も押していない")

    def test_circling_gives_up_within_limits(self):
        """どこにも A の表示が出ない時は、上限までで止めて従来の理由に戻す（回り続けない。F050）。"""
        point = {"dx": -148.0, "dy": -200.0}
        world = CircleWorld(start=(-152.0, -203.0), face=(500.0, 500.0))     # 表示は出ない
        survey = self.circle_survey(world)
        self.assertIsNone(survey.circle_point((world.x, world.y), point, 0))
        self.assertLess(world.clock, core.CIRCLE_SECONDS + 10)
        self.assertLess(len(world.inputs), 60)

    def test_circling_over_a_thin_line_on_a_roof(self):
        """屋上で回り込む時は、塗り分けに写り込んだ細い線では止まらない。地上では今までどおり止まる（F062）。"""
        point = {"dx": 115.0, "dy": 107.0}                                   # 線（x=114〜116、幅 2px）の上
        for roof, want in ((False, "zone"), (True, "arrived")):
            world = CircleWorld(start=(111.0, 110.0), face=(118.0, 107.0))
            survey = self.circle_survey(world)
            survey.on_roof = roof
            line = (slice(60 + core.ORIGIN, 126 + core.ORIGIN), slice(114 + core.ORIGIN, 116 + core.ORIGIN))
            survey.road.danger[line] = survey.road.keep_out[line] = True
            self.assertEqual(survey.circle_point((world.x, world.y), point, 0), want)

    def test_circling_starts_by_stepping_back_when_wall_ahead(self):
        """回り込みの始めに前が壁で動けない時は、後ろへ下がって向きを知り、回り込みを続ける（F057・本番9回目 #137:
        足場の前で前へ歩けず、回り込みが始まらなかった）。前にも後ろにも動けない時は従来どおり回り込まない。"""
        point = {"dx": 100.0, "dy": 96.0}
        pillar = (99.0, 99.0, 101.0, 99.95)                                  # すぐ前の柱。地点はその向こう
        world = PillarWorld((100.0, 100.0), (100.0, 96.0), walls=[pillar], reach=3.2)
        survey = self.circle_survey(world)
        survey.straight_safe = lambda a, b, mask=None: True
        self.assertEqual(survey.circle_point((world.x, world.y), point, 0), "arrived")
        self.assertIn("L@270", world.inputs, "後ろへ下がった")
        self.assertTrue(survey.approach.get("circle_back"), "後ろへ下がって始めたことを結果に残す")
        boxed = PillarWorld((100.0, 100.0), (100.0, 96.0), walls=[pillar, (99.0, 100.05, 101.0, 101.0)], reach=3.2)
        survey = self.circle_survey(boxed)
        survey.straight_safe = lambda a, b, mask=None: True
        self.assertIsNone(survey.circle_point((boxed.x, boxed.y), point, 0), "前にも後ろにも動けない")

    def test_lost_marker_near_point_leads_to_circling(self):
        """☆を見失った後と、着いた時に☆が初めから見えない時に、地点の近くなら回り込みへ進む（F050）。"""
        survey = self.make(Recorder([load("field_level.png")]))
        point = {"dx": -148.0, "dy": -200.0}
        survey.map_position = lambda: None

        def walk(limit=26, position=None, point=None, pitch=0):
            survey.last_position, survey.last_star_pitch = (-152.0, -203.0), 0
            return "star_lost"
        survey.walk_to_star = walk
        survey.read_star = lambda: None
        survey.circle_point = lambda position, point, pitch: "arrived"
        self.assertEqual(survey.try_star((645, 488, 10), 0, (-160.0, -203.0), point), "arrived")
        index = survey.untested()[0]
        near = survey.points[index]
        survey.look_for_star = lambda: (None, None)
        survey.press_a = lambda: "donut_select"
        outcome, _distance, _pitch = survey.finish(index, (near["dx"] + 4.0, near["dy"]))
        self.assertEqual(outcome, "donut_select")

    def test_circles_when_marker_was_seen_looking_down(self):
        """☆を下を向いて見つけた（足もとに見えた）後、地点のすぐそばで消えた時も、地点の周りを回り込んで A の表示を探す
        （F108・12/3 の巡回で #74・79・109・142・146 の9回は 1〜5m で消えたのに回り込まなかった）。時間は上限まで。"""
        point = {"dx": -148.0, "dy": -200.0}
        world = CircleWorld(start=(-152.0, -203.0), face=(-145.0, -200.0))
        survey = self.circle_survey(world)
        self.assertEqual(survey.circle_point((world.x, world.y), point, -1), "arrived")
        self.assertLess(world.clock, core.CIRCLE_SECONDS, "回り込みは上限の時間内")

    def test_looking_down_circling_keeps_its_limits(self):
        """下向きの☆で回り込んでも、A の表示が出なければ上限までで止める。ゾーンの手前でも止まる（F108。回り続けない・ゾーンへ入らない）。"""
        point = {"dx": -148.0, "dy": -200.0}
        world = CircleWorld(start=(-152.0, -203.0), face=(500.0, 500.0))     # 表示は出ない
        survey = self.circle_survey(world)
        self.assertIsNone(survey.circle_point((world.x, world.y), point, -1))
        self.assertLess(world.clock, core.CIRCLE_SECONDS + 10)
        self.assertLess(len(world.inputs), 60)
        point = {"dx": 115.0, "dy": 107.0}                                   # 塗り分けの線（x=114〜116）の上。地上ではゾーンとして止まる
        world = CircleWorld(start=(111.0, 110.0), face=(118.0, 107.0))
        survey = self.circle_survey(world)
        line = (slice(60 + core.ORIGIN, 126 + core.ORIGIN), slice(114 + core.ORIGIN, 116 + core.ORIGIN))
        survey.road.danger[line] = survey.road.keep_out[line] = True
        self.assertEqual(survey.circle_point((world.x, world.y), point, -1), "zone")

    def test_marker_lost_looking_down_leads_to_circling(self):
        """☆を最後に下向きで見て、見失った・止まった時も、try_star が回り込みへ進む。回り込んでも見つからなければ今までどおり「☆を見失った」。
        上を向いて見つけた☆（屋上など）は今までどおり回り込まない（F108）。"""
        point = {"dx": -148.0, "dy": -200.0}
        cases = ((-1, "star_lost", "arrived", "arrived", [-1]), (-1, "star_lost", None, "star_lost", [-1]),
                 (-1, "blocked", "arrived", "arrived", [-1]),
                 (1, "star_lost", "arrived", "star_lost", []), (2, "star_lost", "arrived", "star_lost", []))
        for seen, step, circled, want, called in cases:
            survey = self.make(Recorder([load("field_level.png")]))
            survey.map_position = lambda: None

            def walk(limit=26, position=None, point=None, pitch=0, survey=survey, seen=seen, step=step):
                survey.last_position, survey.last_star_pitch = (-152.0, -203.0), seen
                return step
            calls = []
            survey.walk_to_star = walk
            survey.read_star = lambda: None
            survey.circle_point = lambda position, point, pitch, calls=calls, circled=circled: calls.append(pitch) or circled
            self.assertEqual(survey.try_star((645, 488, 10), 0, (-160.0, -203.0), point), want, (seen, step, circled))
            self.assertEqual(calls, called, (seen, step, circled))

    def circle_step_world(self, **kwargs):
        """一段高い屋根（y < 96.6）の上の地点の 2.5px 手前で、段の前で☆が消えて止まった場面（#146 の止まり方の形）。
        12/3 の #146 は☆を下向き（足もと）に見ていたので、下向きの時は長く押さない今の決まりのままでは、実機の #146 では長く押さない。
        ここでは☆を高さ 0 で見ていた場合として回り込みを確かめる（下向きの時に押さないことは pitch -1 で確かめる）。"""
        kwargs.setdefault("hide_px", 6.0)
        return StepWorld((100.0, 97.05), (100.0, 94.5), steps=[(80.0, 96.6, 120.0, 97.0)], reach=3.2,
                         upper=lambda x, y: y < 96.6, **kwargs)

    def test_circling_climbs_a_step_with_one_long_push(self):
        """☆が消えて回り込む時も、経由点へ押してもほとんど動けない（段の前）なら、地点の方へ1回長く押して段を登る（F109）。
        段の下からは A の表示が出ない（12/3 #146: 一段高い屋根の前の 2m で止まった）。長く押すのは回り込みの中で1回だけ。"""
        point = {"dx": 100.0, "dy": 94.5}
        world = self.circle_step_world()
        survey = self.circle_survey(world)
        survey.straight_safe = lambda a, b, mask=None: True
        self.assertEqual(survey.circle_point((world.x, world.y), point, 0), "arrived")
        self.assertEqual(world.climbs, 1, "段を登った")
        self.assertEqual(len(self.long_pushes(world)), 1)
        self.assertEqual(len(survey.approach["step_ups"][0]), 4, "押した所と押した後の位置を残す")
        self.assertLess(world.clock, core.CIRCLE_SECONDS, "回り込みは上限の時間内")

    def test_circling_long_push_keeps_its_limits(self):
        """回り込みでも、下向きの☆・押した先にゾーンがある時は長く押さない。長く押しても登れない時は1回でやめ、上限までで止める。
        時間の上限までに押し終わらない時は押さない（F109 の失敗する流れ）。"""
        point = {"dx": 100.0, "dy": 94.5}
        for pitch, zone, why in ((-1, None, "下向きの☆"), (0, (90.0, 80.0, 110.0, 91.5), "押した先にゾーン")):
            world = self.circle_step_world()
            survey = self.circle_survey(world)
            survey.straight_safe = zone_patch(zone) if zone else (lambda a, b, mask=None: True)
            self.assertIsNone(survey.circle_point((world.x, world.y), point, pitch), why)
            self.assertEqual(self.long_pushes(world), [], why)
            self.assertEqual(world.climbs, 0, why)
        world = self.circle_step_world(climb_ms=10 ** 6)
        survey = self.circle_survey(world)
        survey.straight_safe = lambda a, b, mask=None: True
        self.assertIsNone(survey.circle_point((world.x, world.y), point, 0), "登れない")
        self.assertEqual(len(self.long_pushes(world)), 1, "回り込みの中の長押しは1回だけ")
        self.assertLess(world.clock, core.CIRCLE_SECONDS + 10)
        first = self.circle_step_world()
        survey = self.circle_survey(first)
        survey.straight_safe = lambda a, b, mask=None: True
        begin = first.clock
        survey.circle_point((first.x, first.y), point, 0)
        at = first.long_at[0] - begin                                        # 回り込みを始めてから長く押し始めるまで
        for seconds, count in ((at + 1.0, 0), (at + core.STEP_UP_MS / 1000.0 + core.PROMPT_WAIT + 0.2, 1)):
            with mock.patch.object(core, "CIRCLE_SECONDS", seconds):
                world = self.circle_step_world()
                survey = self.circle_survey(world)
                survey.straight_safe = lambda a, b, mask=None: True
                survey.circle_point((world.x, world.y), point, 0)
                self.assertEqual(len(self.long_pushes(world)), count, "上限まで {:.1f} 秒".format(seconds))

    def test_circling_walk_keeps_the_star_pitch_and_time_limit(self):
        """回り込みの中で☆が見えて歩く時も、☆の高さと回り込みの時間の上限を渡す。下向きの☆へは、回り込みの中で歩く時も
        長く押さない（確認役の指摘・F109）。"""
        point = {"dx": 100.0, "dy": 94.5}
        world = self.circle_step_world(hide_px=0.0)                          # 回り込みの経由点から☆が見える
        survey = self.circle_survey(world)
        survey.straight_safe = lambda a, b, mask=None: True
        survey.read_star = world.star
        survey.face_star = world.face
        survey.look_for_star = world.look
        calls, walk = [], survey.walk_to_star

        def spy(*args, **kwargs):
            calls.append((args, kwargs))
            return walk(*args, **kwargs)
        survey.walk_to_star = spy
        begin = world.clock
        survey.circle_point((world.x, world.y), point, -1)
        self.assertTrue(calls, "回り込みの中で☆へ歩いた")
        for args, kwargs in calls:
            self.assertEqual(args[3], -1, "☆の高さを渡す")
            self.assertAlmostEqual(kwargs.get("deadline"), begin + core.CIRCLE_SECONDS, places=3)
        self.assertEqual(self.long_pushes(world), [], "下向きの☆へは長く押さない")
        self.assertEqual(world.climbs, 0)

    def test_circling_after_looking_down_does_not_long_push(self):
        """☆へ歩く間に☆を一度でも下向き（足もと）で見たら、後で水平（高さ 0）に見つけ直していても、その後の回り込みでも長く押さない。
        try_star は回り込みに、最後に見つけた高さ（0）ではなく下向き（-1）を渡す（確認役の指摘・F109。下の段の地点へ長く押すと落ちる）。"""
        point = {"dx": 100.0, "dy": 94.5}
        world = self.circle_step_world()                                     # 段の前で☆が消えて止まった
        survey = self.circle_survey(world)
        survey.straight_safe = lambda a, b, mask=None: True
        survey.face_star = world.face
        queue = [-1, 0]                                                      # 探し直すと、下向きで見つけた後、水平に見つけ直す
        survey.look_for_star = lambda: (world.face(), queue.pop(0) if queue else 0)
        passed, circle = [], survey.circle_point

        def spy(position, point, pitch):
            passed.append(pitch)
            return circle(position, point, pitch)
        survey.circle_point = spy
        result = survey.try_star(world.face(), 0, (world.x, world.y), point)
        self.assertEqual(survey.last_star_pitch, 0, "最後に見つけたのは水平")
        self.assertEqual(passed, [-1], "回り込みへ下向きとして渡す")
        self.assertEqual(self.long_pushes(world), [], "回り込みでも長く押さない")
        self.assertEqual(world.climbs, 0)
        self.assertNotEqual(result, "arrived")

    def test_circling_does_not_long_push_after_walking_to_the_star(self):
        """回り込みの中で☆が見えて☆へ歩いた後は、その回り込みでは長く押さない。☆へ向き直すと視点が回り、回り込みが使うカメラの
        向きが古くなるので、長く押す向きが地点の方からずれる（確認役の指摘・F109）。"""
        point = {"dx": 100.0, "dy": 94.5}
        world = self.circle_step_world()
        survey = self.circle_survey(world)
        survey.straight_safe = lambda a, b, mask=None: True
        survey.read_star = lambda: (640, 300, None)                          # 経由点ごとに☆かひずみ本体が見える
        walks = []

        def walk(limit, position, point, pitch=0, deadline=None):
            walks.append(world.clock)
            world.face()                                                     # ☆へ向き直すと視点が回る
            survey.last_position = (world.x, world.y)
            return "star_lost"                                               # 歩いても☆を見失って、その場に止まった
        survey.walk_to_star = walk
        self.assertIsNone(survey.circle_point((world.x, world.y), point, 0))
        self.assertTrue(walks, "回り込みの中で☆へ歩いた")
        self.assertEqual([at for at in world.long_at if at > walks[0]], [], "歩いた後は長く押さない")

    def test_circling_long_push_with_whole_number_minimap(self):
        """ミニマップの位置の読みは整数で、本当の位置が整数の境目にあると、止まっていても 1px 行き来する。回り込みで経由点へ押しても
        進めない時は、読みが横へ 1px 揺れても動けなかったとみて長く押す（動いた距離だけで見ると、揺れを動けたと数えて押さなかった:
        確認役の指摘・F109）。地図（map_position）は小数で読める。"""
        point = {"dx": 100.0, "dy": 94.5}
        world = self.circle_step_world()
        survey = self.circle_survey(world)
        survey.straight_safe = lambda a, b, mask=None: True
        reads = []

        def whole(frame, prior, misses):
            reads.append(world.clock)
            wobble = 0.5 if len(reads) % 2 else -0.5                         # 境目で読みが 1px 行き来する
            return (float(round(world.x + wobble)), float(round(world.y))), 0, 1.0, False
        survey.read_position = whole
        self.assertEqual(survey.circle_point((world.x, world.y), point, 0), "arrived")
        self.assertEqual(len(self.long_pushes(world)), 1, "読みが揺れても長く押した")
        self.assertEqual(world.climbs, 1)

    def test_night_needs_to_last(self):
        """夜の判定は一瞬の暗いミニマップでは出さない。0.6 秒後も夜の時だけ夜（F043・本番2回目 #41・#123・#36）。"""
        day = load("field_hansam.png")
        dark = day.copy()
        cx, cy = core.MINIMAP_CENTER
        cv2.circle(dark, (cx, cy), core.MINIMAP_RADIUS, (40, 40, 40), -1)     # 描き終わる前の暗いミニマップ
        self.assertTrue(rm.is_field(dark) and core.is_night(dark) and not core.is_night(day))
        survey = self.make(FrameSequence([day, day, day]))
        survey.guard(dark)                                       # 一瞬だけ暗い → 夜にしない
        survey = self.make(FrameSequence([dark, dark, dark]))
        with self.assertRaises(core.NightFell):
            survey.guard(dark)                                   # 暗いまま → 夜

    def test_walking_while_screen_still_counts_progress_by_position(self):
        """上を向いて空ばかり映るなど画面が変わらなくても、地点へ近づけていれば止まった扱いにしない（F038）。"""
        console = Recorder([load("star_near_wall.png")])     # 画面は動かない
        survey = self.make(console)
        start, rift = (378.0, 315.0), {"dx": 352.0, "dy": 327.0}       # 本番の #136（間にゾーンなし）
        step = [0]

        def closer(frame, prior, misses):
            step[0] += 1
            t = min(0.8, 0.1 * step[0])                       # 1回でおよそ 3px 近づく
            return (start[0] + (rift["dx"] - start[0]) * t, start[1] + (rift["dy"] - start[1]) * t), 0, 1.0, False
        survey.read_position = closer
        self.assertEqual(survey.walk_to_star(limit=6, position=start, point=rift), "timeout")
        self.assertNotIn("L@-90", console.inputs, "近づけている間は下がらない")
        self.assertLess(math.hypot(survey.last_position[0] - rift["dx"], survey.last_position[1] - rift["dy"]), 25)

    def test_progress_resets_backing_off(self):
        """途中で人や柵に止められても、その後に近づけたら、下がる・ずれるの回数を戻して進み続ける（F038）。
        段差の前で長く押す（F109）は外す: 長く押した直後に位置を読むので、呼ばれた順に位置を返す筋書きがずれ、
        「下がった後に近づけた」所が「長く押して近づけた」所に替わってしまう。長く押しても動けない時に下がる流れは
        test_long_push_that_does_not_climb_falls_back で見る。"""
        console = Recorder([load("star_near_wall.png")])
        survey = self.make(console)
        survey.step_up_ok = lambda *args, **kwargs: False
        start, rift = (378.0, 315.0), {"dx": 352.0, "dy": 327.0}
        ux, uy = (rift["dx"] - start[0]) / 28.6, (rift["dy"] - start[1]) / 28.6
        steps = [0, 0, 0, 0, 0, 5, 10, 10, 10, 10, 10, 10, 10, 10]   # 止まる（押した長さ STALL_MS 分） → 近づく → また止まる
        calls = [0]

        def scripted(frame, prior, misses):
            k = steps[min(calls[0], len(steps) - 1)]
            calls[0] += 1
            return (start[0] + ux * k, start[1] + uy * k), 0, 1.0, False
        survey.read_position = scripted
        self.assertEqual(survey.walk_to_star(limit=20, position=start, point=rift), "blocked")
        self.assertGreaterEqual(console.inputs.count("L@-90"), 2, "近づけた後は、もう一度下がって待てる")

    def test_try_star_confirms_end_on_map(self):
        """☆へ歩いて止まった位置は、ミニマップの値ではなく地図で確かめた値を残す（F038）。"""
        console = Recorder([load("star_near_wall.png")])
        survey = self.make(console)
        start, rift = (378.0, 315.0), {"dx": 352.0, "dy": 327.0}
        survey.read_position = lambda frame, prior, misses: (start, 0, 1.0, False)   # 近づけない
        survey.map_position = lambda: (370.0, 318.0)
        result = survey.try_star((645, 488, 28), 0, start, rift)
        self.assertIn(result, ("blocked", "behind_building"))
        self.assertEqual(survey.approach["end"], [370.0, 318.0])
        self.assertEqual(survey.approach["step"], "blocked")

    def test_walk_to_star_slides_around_before_giving_up(self):
        """☆へ歩いて進めない時は、下がってから右後ろ・左後ろへずれて回り込み、それでも駄目なら止まる
        （F038。斜め前は柱に引っかかるので斜め後ろへ: F057）。"""
        console = Recorder([load("star_near_wall.png")])
        survey = self.make(console)
        self.assertEqual(survey.walk_to_star(), "blocked")
        for name, why in (("L@-90", "一度下がる"), ("L@320", "右後ろへずれる"), ("L@220", "左後ろへずれる")):
            self.assertIn(name, console.inputs, why)
        for name in ("L@40", "L@140"):
            self.assertNotIn(name, console.inputs, "斜め前へはずれない")

    def pillar_survey(self, world):
        survey = self.make(world)
        survey.map_position = lambda: (world.x, world.y)
        survey.read_position = lambda frame, prior, misses: ((world.x, world.y), 0, 1.0, False)
        survey.read_star = world.star
        survey.face_star = world.face
        survey.look_for_star = lambda: (world.face(), 0)
        survey.straight_safe = lambda a, b, mask=None: True
        return survey

    def test_slides_back_diagonally_past_pillar(self):
        """☆へ歩いて柱に止められたら、斜め後ろへずれ、向きを変えずに前へ戻って柱の横を抜ける。斜め前へはずれない
        （柱に引っかかって横へ動けない。F057・ユーザー指摘 11/28・本番9回目 #137 の足場）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = PillarWorld(start, rift, walls=[(99.0, 96.6, 101.0, 97.0)])      # 地点の手前の細い柱（幅 2px）
        survey = self.pillar_survey(world)
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        self.assertIn("L@320", world.inputs, "右後ろへずれた")
        for name in ("L@40", "L@140"):
            self.assertNotIn(name, world.inputs, "斜め前へはずれない")
        self.assertGreaterEqual(survey.approach.get("sidesteps", 0), 1, "ずれた回数を結果に残す")

    def test_second_slide_reaches_the_other_side(self):
        """1回目にずれた右側にも柵が続く時は、2回目に左後ろへ、反対側まで届く長さでずれて抜ける（F057）。
        ☆が柵のすぐ向こうだと、1回目の後に☆へ大きく向け直す。2回目はその分を差し引き、1回目と同じ向きを基準に
        ずらす（向け直したカメラのままだと後ろ・同じ側へずれて抜けられない: 確認役の指摘）。"""
        for near in (94.0, 95.0, 95.4):                                       # 地点が柵の 2.6 / 1.6 / 1.2px 向こう
            start, rift = (100.0, 100.0), (100.0, near)
            world = PillarWorld(start, rift, walls=[(99.0, 96.6, 108.0, 97.0)])   # 右へ長い柵。左へは 1px だけ
            survey = self.pillar_survey(world)
            self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "arrived", near)
            self.assertEqual(survey.approach.get("sidesteps"), 2, near)

    def test_wide_wall_still_gives_up_as_blocked(self):
        """斜め後ろへずれても抜けられない広い壁では、従来どおり blocked で止め、押し続けない（F057）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = PillarWorld(start, rift, walls=[(80.0, 96.6, 120.0, 97.0)])
        survey = self.pillar_survey(world)
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "blocked")
        self.assertLess(world.clock, 60, "長く押し続けない")
        self.assertLessEqual(survey.approach.get("sidesteps", 0), 2, "ずれるのは2回まで")

    def test_sidestep_toward_zone_stops(self):
        """斜め後ろへずれた先から地点へまっすぐ行くとゾーンを通る時は、来た道を戻ってその側はやめ、反対側を試す。
        ゾーンのせいにして「ゾーンの手前で止めた（済み）」にはしない（F057・確認役の指摘）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = PillarWorld(start, rift, walls=[(80.0, 96.6, 120.0, 97.0)])   # 抜けられない広い壁
        survey = self.pillar_survey(world)
        survey.straight_safe = zone_patch((102.0, 96.0, 130.0, 110.0))       # 右へずれるとゾーンを通る位置になる
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "blocked")
        self.assertIn("L@320", world.inputs, "右後ろへずれた")
        self.assertIn("L@220", world.inputs, "反対側（左後ろ）も試した")
        self.assertLess(world.x, 102.0, "ゾーン側に残らない")

    def test_zone_during_pass_turns_back(self):
        """前へ戻る途中でゾーンへ向かう位置になったら、そこで押すのをやめ、来た道をずれ始めた位置まで戻って反対側を
        試す。押し切らない（F057・確認役の指摘: 前へ戻る押しが壁で止まらない形）。左側から抜けて届く。"""
        start, rift = (100.0, 100.0), (100.0, 90.0)
        world = PillarWorld(start, rift, walls=[(99.0, 96.6, 101.0, 97.0)])   # 細い柱。右へずれると抜けられる
        survey = self.pillar_survey(world)
        survey.straight_safe = zone_patch((101.5, 92.0, 104.0, 94.0))         # 右へずれて前へ戻ると、地点への線がかかる
        seen = []
        original = world.stick

        def stick(side, angle, ms, mag=1.0):
            original(side, angle, ms, mag)
            seen.append(survey.straight_safe((world.x, world.y), rift))
        world.stick = stick
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        self.assertIn("L@270", world.inputs, "前へ戻る途中で1歩戻った")
        self.assertLessEqual(seen.count(False), 1, "ゾーンへ向かう位置で押し続けない")

    def test_sidestep_stops_when_spotted(self):
        """斜め後ろへずれた後や、前へ戻る途中で見つかったら、押し続けずに止める（F057・確認役の指摘）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        for when in ("slide", "pass"):
            world = SpottedPillarWorld(start, rift, walls=[(80.0, 96.6, 120.0, 97.0)], when=when)
            survey = self.pillar_survey(world)
            with self.assertRaises(core.Spotted):
                survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]})
            self.assertIsNotNone(world.after, when)
            self.assertEqual(world.inputs[world.after:], [], "見つかった後は何も押さない: " + when)

    def test_unsure_zone_check_turns_back(self):
        """ずれた先でゾーンへ向かう位置か、地図で確かめられない（unsure）時も、来た道を戻ってその側はやめる
        （F057・確認役の指摘）。抜けられない広い壁では blocked で止め、ゾーン側に残らない。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = PillarWorld(start, rift, walls=[(80.0, 96.6, 120.0, 97.0)])
        survey = self.pillar_survey(world)
        survey.straight_safe = zone_patch((102.0, 96.0, 130.0, 110.0))
        survey.map_position = lambda: None                                    # 地図で確かめられない
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "blocked")
        self.assertIn("L@140", world.inputs, "来た道を戻った")
        self.assertLess(world.x, 102.0, "ゾーン側に残らない")

    def test_two_pillars_slides_stay_back_diagonal(self):
        """1回目で柱の横を抜けた後に別の柱に止められても、2回目は今の柱から見て斜め後ろへずれ、引っかからない。
        1回目の向きを基準にして斜め前へずれることはない（F057・確認役の指摘: 柱が並ぶ足場）。
        2回目は前に抜けた側（右後ろ）から試し、抜けてきた柱Aの方へ寄らずに柱Bの向こうを回って届く。"""
        start, rift = (100.0, 100.0), (100.0, 95.0)
        walls = [(99.0, 96.6, 101.0, 97.0), (101.0, 94.0, 101.8, 96.0)]       # 手前の柱Aと、地点の右の柱B
        world = PillarWorld(start, rift, walls=walls)
        survey = self.pillar_survey(world)
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        self.assertEqual(survey.approach.get("sidesteps"), 2, "柱Aと柱Bで1回ずつずれた")
        for name, _ms, moved in world.shifts:
            if name in ("L@320", "L@220"):
                self.assertGreater(moved, 1.0, "ずれる押しが柱に引っかからない")
        for name in ("L@40", "L@140"):
            self.assertNotIn(name, world.inputs, "斜め前へはずれない")

    def test_stale_read_is_not_taken_as_blocked(self):
        """前へ戻る短い押しの間にミニマップが読めない（前の位置のまま返る）時は、抜けたのに「柱がまだ前にある」と
        取り違えて反対側へ戻らない（F057・確認役の指摘）。細い柱を右後ろで抜けて、そのまま届く。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = PillarWorld(start, rift, walls=[(99.0, 96.6, 101.0, 97.0)])
        survey = self.pillar_survey(world)
        state = {"inside": False}
        sidestep = survey.sidestep

        def wrapped(*args, **kwargs):
            state["inside"] = True
            try:
                return sidestep(*args, **kwargs)
            finally:
                state["inside"] = False

        def read(frame, prior, misses):
            if state["inside"] and world.shifts and world.shifts[-1][:2] == ("L@90", 150):
                return prior, misses + 1, 0.1, False                      # 短い押しの後は読めない
            return (world.x, world.y), 0, 1.0, False
        survey.sidestep = wrapped
        survey.read_position = read
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        self.assertEqual(survey.approach.get("sidesteps"), 1, "読めなかった回で反対側へ戻らない")

    def test_slow_start_pushes_still_judged(self):
        """押し始めが遅く、短い押しで動く距離が小さい実機の形（押すたびに最初の 60ms は動かない）でも、
        抜けた・抜けていないを取り違えない（F057・確認役の指摘）。"""
        start = (100.0, 100.0)
        cases = ((99.0, 101.0, (100.0, 94.0), "arrived", 1),      # 細い柱: 右後ろで抜ける
                 (99.0, 108.0, (100.0, 95.0), "arrived", 2),      # 右へ長い柵: 左後ろで抜ける
                 (80.0, 120.0, (100.0, 94.0), "blocked", 2))      # 広い壁: 両側ともだめ
        for x0, x1, rift, expected, sidesteps in cases:
            world = PillarWorld(start, rift, walls=[(x0, 96.6, x1, 97.0)], accel_ms=60)
            survey = self.pillar_survey(world)
            self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), expected, (x0, x1))
            self.assertEqual(survey.approach.get("sidesteps"), sidesteps, (x0, x1))

    def test_position_bias_keeps_slides_back_diagonal(self):
        """位置の読みが 2px ずれていても、ずれる向きは今の向きを基準にした斜め後ろのまま（向きを位置から見積もらない。
        F057・確認役の指摘）。柵が右へ続く形で、☆へ向き直さずに左後ろへずれて抜け、届く。"""
        start, rift = (100.0, 100.0), (100.0, 95.0)
        world = PillarWorld(start, rift, walls=[(99.0, 96.6, 108.0, 97.0)])
        survey = self.pillar_survey(world)
        survey.read_position = lambda frame, prior, misses: ((world.x + 2.0, world.y - 1.0), 0, 1.0, False)
        biased = (start[0] + 2.0, start[1] - 1.0)
        self.assertEqual(survey.walk_to_star(26, biased, {"dx": rift[0], "dy": rift[1]}), "arrived")
        moves = set(name for name in world.inputs if name not in ("L@90", "L@-90"))
        self.assertLessEqual(moves, {"L@320", "L@220"}, "ずれる向きは右後ろ・左後ろだけ")

    def step_survey(self, world):
        survey = self.pillar_survey(world)
        survey.look_for_star = world.look
        return survey

    @staticmethod
    def long_pushes(world):
        return [name for name, ms, _moved in world.shifts if ms == core.STEP_UP_MS]

    @staticmethod
    def one_step(start=(100.0, 100.0), rift=(100.0, 94.0), **kwargs):
        """地点の手前（y 96.6〜97.0）に段が1つある場面。地点は段の上。"""
        return StepWorld(start, rift, steps=[(80.0, 96.6, 120.0, 97.0)], upper=lambda x, y: y < 96.6, **kwargs)

    def test_long_push_climbs_a_step(self):
        """☆へ歩いて段差（屋根のつなぎ目）の前で止まったら、下がる・横へずれる前に、地点の方へ1回長く押して登る
        （F109・ユーザー「段差は長押しじゃないと登れないかも（屋根の段差？」。12/3 #146 は一段高い屋根の前で止まった）。
        段の下からは A の表示が出ない。登った勢いで地点を少し過ぎても、☆を探し直して届く。押した所と押した後の位置を結果に残す。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = self.one_step(start, rift)
        survey = self.step_survey(world)
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        self.assertEqual(world.climbs, 1, "段を登った")
        self.assertEqual(len(self.long_pushes(world)), 1, "長く押したのは1回")
        self.assertNotIn("L@-90", world.inputs, "下がらずに登れた")
        self.assertFalse(survey.approach.get("sidesteps"), "横へずれずに登れた")
        spots = survey.approach.get("step_ups")
        self.assertEqual(len(spots), 1)
        self.assertEqual(len(spots[0]), 4, "押した所と押した後の位置")
        self.assertGreaterEqual(spots[0][1], 97.0, "段の前で押した")
        self.assertLess(spots[0][3], 96.6, "押した後は段の上")

    def test_long_push_end_is_where_the_prompt_appeared(self):
        """長く押して A が出た時は、押した後（段の上）の位置を止まった位置（end）として残す。押す前（段の下）は A が出ない所なので、
        固定移動の終点に使うと届かない（確認役の指摘）。押した後のミニマップが読めない時は、end を押す前の位置のままにして
        end_unread を立てる（教え込みはその end を使わない: test_rift_routes の test_target_is_where_the_prompt_appeared）（F109）。"""
        start, rift = (100.0, 100.0), (100.0, 91.5)                          # 長く押して登った所で A が出る
        point = {"dx": rift[0], "dy": rift[1]}
        world = self.one_step(start, rift)
        survey = self.step_survey(world)
        self.assertEqual(survey.try_star(world.face(), 0, start, point), "arrived")
        self.assertEqual(world.climbs, 1)
        self.assertEqual(len(self.long_pushes(world)), 1)
        end = survey.approach["end"]
        self.assertLess(end[1], 96.6, "end は押した後（段の上）")
        self.assertEqual(end, survey.approach["step_ups"][0][2:], "押した後に読んだ位置")
        self.assertNotIn("end_unread", survey.approach)
        world = self.one_step(start, rift)
        survey = self.step_survey(world)

        def reading(frame, prior, misses):
            if world.long_at:                                                # 長く押した後はミニマップが読めない
                return prior, misses + 1, 0.0, False
            return (world.x, world.y), 0, 1.0, False
        survey.read_position = reading
        self.assertEqual(survey.try_star(world.face(), 0, start, point), "arrived")
        self.assertTrue(survey.approach.get("end_unread"), "押した後の位置を読めなかったことを残す")
        self.assertEqual(survey.approach["step_ups"][0][2:], [None, None])
        self.assertGreaterEqual(survey.approach["end"][1], 96.6, "end は押す前（段の下）のまま")

    def test_long_push_past_the_point_finds_it_by_circling(self):
        """長く押すと、段を登った勢いで地点を通り過ぎることがある。通り過ぎた先で☆が物陰に隠れて、視点を回しても見つからない時は
        （look_for_star は全方向を探すが、隠れていると見つからない）、☆を見失った（star_lost）として、地点の周りを回り込んで
        A を探して届く（F109・確認役の指摘）。通り過ぎた先でも☆が見える時は、探し直して届く（test_long_push_climbs_a_step）。"""
        start, rift = (100.0, 102.0), (100.0, 96.5)                          # 段のすぐ上の地点。長く押すと 3px 以上過ぎる
        point = {"dx": rift[0], "dy": rift[1]}
        world = StepWorld(start, rift, steps=[(80.0, 98.6, 120.0, 99.0)], upper=lambda x, y: y < 98.6, reach=3.2)
        survey = self.step_survey(world)
        survey.look_for_star = lambda: (None, None) if world.y < rift[1] else world.look()   # 通り過ぎた先では物陰で見つからない
        self.assertEqual(survey.try_star(world.face(), 0, start, point), "arrived")
        self.assertEqual(survey.approach.get("circle"), "arrived", "回り込んで届いた")
        self.assertEqual(len(self.long_pushes(world)), 1)
        self.assertEqual(world.climbs, 1)
        spot = survey.approach["step_ups"][0]
        self.assertLess(spot[3], rift[1] - world.reach, "長く押して地点を A が出ない所まで過ぎた")

    def test_long_push_that_does_not_climb_falls_back(self):
        """長く押しても登れない（高すぎる段・壁）時は、今までどおり下がる→斜め後ろへずれる→「壁や段差で進めない」で止める。
        同じ所で長く押し直さない。長く押すのは下がる前で、長く押しても動けなければ短い押しを繰り返さずにすぐ下がる（F109 の失敗する流れ）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = self.one_step(start, rift, climb_ms=10 ** 6)
        survey = self.step_survey(world)
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "blocked")
        moves = [(name, ms) for name, ms, _moved in world.shifts]
        first_long = next(i for i, (_name, ms) in enumerate(moves) if ms == core.STEP_UP_MS)
        self.assertEqual(moves[first_long + 1], ("L@-90", 300), "長く押しても動けなければ、すぐ下がる")
        self.assertEqual(len(self.long_pushes(world)), 1, "同じ所では1回だけ")
        self.assertGreaterEqual(survey.approach.get("sidesteps", 0), 1, "その後は今までどおり斜め後ろへずれた")
        self.assertEqual(world.climbs, 0)
        self.assertLess(world.clock, 60, "長く押し続けない")

    def test_long_push_is_not_counted_as_a_push(self):
        """長く押したのは、下がる・ずれると同じく押した回数に数えない。押す回数の上限のどこで止まっても、長く押さない時と
        同じ結果・同じ短い押しの数になり、長く押したせいで「壁や段差で進めない」が「時間切れ」に変わらない（確認役の指摘・F109）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        point = {"dx": rift[0], "dy": rift[1]}
        blocked = 0
        for limit in range(4, 27):
            seen = {}
            for allow in (False, True):
                world = self.one_step(start, rift, climb_ms=10 ** 6)
                survey = self.step_survey(world)
                if not allow:
                    survey.step_up_ok = lambda *args, **kwargs: False
                outcome = survey.walk_to_star(limit, start, point)
                short = sum(1 for _name, ms, _moved in world.shifts if ms in (150, 260))
                seen[allow] = (outcome, short, len(self.long_pushes(world)))
            self.assertEqual(seen[True][:2], seen[False][:2], "押す回数の上限 {}".format(limit))
            self.assertLessEqual(seen[True][2], 1, "押す回数の上限 {}".format(limit))
            blocked += seen[True][0] == "blocked"
        self.assertGreater(blocked, 0, "壁で blocked になる上限がある")

    def test_long_push_sliding_sideways_backs_off_at_once(self):
        """長く押して横へ滑っただけ（地点の方へは進めていない）の時も、動けなかったとして、短い押しを繰り返さずにすぐ下がる。
        動いた距離だけで見ると、斜めの段のふちに沿って滑った時に「進めた」と数えてしまう（確認役の指摘・F109）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = self.one_step(start, rift, climb_ms=10 ** 6)
        plain = world.stick

        def slide(side, angle, ms, mag=1.0):
            plain(side, angle, ms, mag)
            if side == "L" and int(ms) == core.STEP_UP_MS:
                world.x += 3.0                                               # 段のふちに沿って横へ 3px 滑った
        world.stick = slide
        survey = self.step_survey(world)
        survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]})
        moves = [(name, ms) for name, ms, _moved in world.shifts]
        first_long = next(i for i, (_name, ms) in enumerate(moves) if ms == core.STEP_UP_MS)
        self.assertEqual(moves[first_long + 1], ("L@-90", 300), "横へ滑っただけなら、すぐ下がる")
        self.assertEqual(len(self.long_pushes(world)), 1, "滑った先で長く押し直さない")

    def test_no_long_push_toward_zone_or_looking_down(self):
        """長く押すと段を登った勢いで地点の先まで進むので、押した先までにワイルドゾーン・危険な場所がある時は長く押さない。
        ☆を下向き（足もと）で見ていた時も長く押さない（下の段の☆へ長く押すと、手すりを越えて落ちる）。どちらも今までどおり止める（F109）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = self.one_step(start, rift)
        survey = self.step_survey(world)
        survey.straight_safe = zone_patch((80.0, 85.0, 120.0, 93.8))         # 地点の先（北）の帯。地点までの線にはかからず、
        #                                                                      段の前のどこ（横へずれた所も）から長く押しても先がかかる
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "blocked")
        self.assertEqual(self.long_pushes(world), [], "ゾーンへ向かう線では長く押さない")
        world = self.one_step(start, rift)
        survey = self.step_survey(world)
        survey.look_for_star = lambda: (world.face(), -1)                   # 横へずれて見失っても、探し直すと下向きで見つかる
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}, pitch=-1), "blocked")
        self.assertEqual(self.long_pushes(world), [], "下向きの☆へは長く押さない")
        self.assertEqual(world.climbs, 0)

    def test_no_long_push_after_looking_down_even_if_found_level_later(self):
        """この歩きで☆を一度でも下向きで見たら、後で水平（高さ 0）に見つけ直しても長く押さない。look_for_star は視点を動かす前に
        ☆が見えると高さ 0 を返すので、下を向いたままでも 0 になる（確認役の指摘・F109）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        point = {"dx": rift[0], "dy": rift[1]}
        for pitch, answers in ((-1, [0]), (0, [-1, 0])):
            world = self.one_step(start, rift)
            survey = self.step_survey(world)
            hidden = {"left": len(answers)}                                  # 始めに☆を見失い、answers の高さで見つけ直す

            def read_star(world=world, hidden=hidden):
                if hidden["left"]:
                    hidden["left"] -= 1
                    return None
                return world.star()
            queue = list(answers)
            survey.read_star = read_star
            survey.look_for_star = lambda world=world, queue=queue: (world.face(), queue.pop(0) if len(queue) > 1 else queue[0])
            result = survey.walk_to_star(26, start, point, pitch=pitch)
            self.assertEqual(self.long_pushes(world), [], "始めの高さ {}・見つけ直した高さ {}".format(pitch, answers))
            self.assertEqual(world.climbs, 0)
            self.assertNotEqual(result, "arrived")

    def test_long_push_again_only_at_the_next_step(self):
        """1段登った先の次の段の前で止まった時は、そこでもう1回長く押す（屋根のつなぎ目が続く: 12/1 #125）。
        同じ所（STEP_UP_SPOT_PX 以内）では押し直さない（F109）。"""
        start, rift = (100.0, 100.0), (100.0, 89.0)
        steps = [(80.0, 96.6, 120.0, 97.0), (80.0, 92.6, 120.0, 93.0)]
        world = StepWorld(start, rift, steps=steps, upper=lambda x, y: y < 92.6)
        survey = self.step_survey(world)
        self.assertEqual(survey.walk_to_star(40, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        self.assertEqual(world.climbs, 2, "2段とも登った")
        spots = survey.approach["step_ups"]
        self.assertEqual(len(spots), 2)
        self.assertGreaterEqual(math.hypot(spots[1][0] - spots[0][0], spots[1][1] - spots[0][1]), core.STEP_UP_SPOT_PX,
                                "2回目は別の段の前")

    def test_long_push_checks_zone_with_margin_and_time(self):
        """長く押してよいかは、段を越えた勢いで進む先まで（押す長さで歩ける距離と地点までの遠い方）、ワイルドゾーン・危険な場所を、
        位置の読みのずれ（POSITION_ERROR_PX）の余白込みで確かめる。押し終わって A を待つまでが、渡された時間の上限
        （回り込みの上限など）と調査全体の上限に収まらない時は押さない（確認役の指摘・F109）。"""
        survey = self.step_survey(StepWorld((100.0, 100.0), (104.0, 100.0), steps=[]))
        del survey.straight_safe                                             # 本当の straight_safe で、作った塗り分けを見る
        here, target = (100.0, 100.0), (104.0, 100.0)                        # 地点まで 4px。長く押すと 7.9px 進む
        reach = max(4.0, core.STEP_UP_MS / core.ROOF_MS_PER_PX)
        for ahead, ok in ((reach + 2.0, False), (reach + core.POSITION_ERROR_PX + 2.0, True)):
            zone = np.zeros_like(survey.road.danger)
            x0 = int(round(here[0] + ahead)) + core.ORIGIN
            y0 = int(here[1]) + core.ORIGIN
            zone[y0 - 10:y0 + 10, x0:x0 + 5] = True
            survey.watched = lambda zone=zone: zone
            self.assertEqual(survey.step_up_ok(here, target, 0), ok, "ゾーンが押した先から {:.1f}px 先".format(ahead - reach))
        del survey.watched
        survey.on_roof = True
        grown = survey.step_up_mask()
        self.assertTrue(grown[survey.road.roof_danger].all(), "屋上は、細い線を除いた屋上の見張りを太らせる")
        self.assertGreater(int(grown.sum()), int(survey.road.roof_danger.sum()))
        survey.on_roof = False
        survey.straight_safe = lambda a, b, mask=None: True
        here, target = (100.0, 97.0), (100.0, 94.0)
        need = core.STEP_UP_MS / 1000.0 + core.PROMPT_WAIT
        now = survey.console.now()
        self.assertFalse(survey.step_up_ok(here, target, 0, now + need - 0.1), "上限までに押し終わらない")
        self.assertTrue(survey.step_up_ok(here, target, 0, now + need + 0.1))
        survey.deadline = now + need - 0.1
        self.assertFalse(survey.step_up_ok(here, target, 0), "調査全体の上限")
        self.assertFalse(survey.step_up_ok(here, target, -1), "下向きの☆")

    def test_long_push_again_after_passing_a_pillar_little_by_little(self):
        """柱の前で長く押しても進めなかった後、横へずれて柱を抜け、少しずつ近づいて段の前で止まった時は、そこでもう1回長く押す。
        地点までの距離が、長く押した時より 3px 縮んだら押せるようにする（少しずつ近づくと最短の記録 best も少しずつ縮むので、
        best からの 3px では戻らず、段の前で押せなかった: 確認役の指摘・F109）。"""
        start, rift = (100.0, 110.0), (100.0, 94.0)
        world = StepWorld(start, rift, steps=[(80.0, 96.6, 120.0, 97.0)], walls=[(99.0, 106.6, 101.0, 107.0)],
                          upper=lambda x, y: y < 96.6)                       # 地点の手前の細い柱と、その先の段
        survey = self.step_survey(world)
        self.assertEqual(survey.walk_to_star(60, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        spots = survey.approach["step_ups"]
        self.assertEqual(len(spots), 2, "柱の前と段の前で1回ずつ")
        self.assertGreater(spots[0][1], 106.0, "1回目は柱の前")
        self.assertLess(spots[1][1], 98.0, "2回目は段の前")
        self.assertEqual(world.climbs, 1, "段を登った")
        self.assertGreaterEqual(survey.approach.get("sidesteps", 0), 1, "柱は横へずれて抜けた")

    def test_end_unread_when_the_prompt_appears_later(self):
        """長く押して段を登った後、A の表示が待つ間（PROMPT_WAIT）には出ず、その後に出た時も、押した後の位置を読めていなければ
        end_unread を立てる。止まった位置（end）は押す前の段の下のままなので、固定移動の終点に使わない（確認役の指摘・F109）。"""
        start, rift = (100.0, 100.0), (100.0, 91.5)                          # 長く押して登った所で A が出る
        point = {"dx": rift[0], "dy": rift[1]}
        world = self.one_step(start, rift)
        survey = self.step_survey(world)

        def reading(frame, prior, misses):
            if world.long_at:                                                # 長く押した後はミニマップが読めない
                return prior, misses + 1, 0.0, False
            return (world.x, world.y), 0, 1.0, False
        survey.read_position = reading
        plain, late = survey.prompt_after_move, []

        def prompt_after_move():
            if world.long_at and not late:                                   # 長く押した直後は、待つ間に A が出ない（遅れて出る）
                late.append(world.clock)
                world.clock += core.PROMPT_WAIT
                return False
            return plain()
        survey.prompt_after_move = prompt_after_move
        self.assertEqual(survey.try_star(world.face(), 0, start, point), "arrived")
        self.assertTrue(late, "長く押した後、待つ間には A が出なかった")
        self.assertEqual(world.climbs, 1)
        self.assertTrue(survey.approach.get("end_unread"), "押した後の位置を読めないまま着いたことを残す")
        self.assertGreaterEqual(survey.approach["end"][1], 96.6, "end は押す前（段の下）のまま")

    def test_long_push_checks_spotted_right_after(self):
        """長く押す間に見つかった時は、押し終わってすぐ guard で抜ける（A の表示を待たない）。押した所は結果に残す
        （確認役の指摘・F109）。押した後の位置は、見つかった画面のミニマップから待たずに1回だけ読み、結果と止まった位置
        （last_position）に入れる。逃げる向きと巡回の来た道を、押す前の位置で決めない（確認役3回目の指摘）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = self.one_step(start, rift)
        spotted, plain = load("spotted.png"), world.frame
        world.frame = lambda: spotted.copy() if world.long_at else plain()   # 長く押した後は、見つかった画面
        survey = self.step_survey(world)
        reads, base = [], survey.read_position

        def reading(frame, prior, misses):
            if world.long_at:
                reads.append(world.clock)
            return base(frame, prior, misses)
        survey.read_position = reading
        with self.assertRaises(core.Spotted):
            survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]})
        self.assertEqual(len(world.long_at), 1)
        self.assertEqual(reads, [world.stopped_at], "見つかった画面から、押した後の位置を待たずに1回だけ読む")
        self.assertLess(world.clock - world.stopped_at, core.PROMPT_WAIT, "A の表示を待たない")
        spots = survey.approach["step_ups"]
        self.assertEqual(len(spots), 1, "押した所は残す")
        self.assertEqual(spots[0][2:], [round(world.x, 1), round(world.y, 1)], "押した後の位置も残す")
        self.assertEqual(survey.last_position, (world.x, world.y), "止まった位置は押した後")
        self.assertLess(world.y, spots[0][1] - 1.0, "長く押して段を登っていた")

    def test_long_push_allows_for_camera_error_only_when_circling(self):
        """回り込みで長く押す向きは推定したカメラの向き（初めに約3px 歩いた向きを整数のミニマップで読む）で決めるので、
        左右へ CIRCLE_TURN_DEG ずれても押した先がゾーンを通らない時だけ押す。☆へ歩く時は☆へ向いた前へ押すので、ずれは
        見込まない（確認役3回目の指摘・F109）。"""
        here, target = (100.0, 100.0), (100.0, 96.0)
        survey = self.step_survey(StepWorld(here, target, steps=[]))
        survey.straight_safe = zone_patch((101.5, 92.0, 103.0, 94.0))      # まっすぐ押す線の横。20° ずれると通る
        self.assertTrue(survey.step_up_ok(here, target, 0), "まっすぐならゾーンを通らない")
        self.assertFalse(survey.step_up_ok(here, target, 0, None, core.CIRCLE_TURN_DEG), "20° ずれるとゾーンを通る")

        def spy(survey):
            seen, plain = [], survey.step_up_ok

            def check(here, target, pitch, deadline=None, spread=0.0):
                seen.append(spread)
                return plain(here, target, pitch, deadline, spread)
            survey.step_up_ok = check
            return seen
        world = self.circle_step_world()
        survey = self.circle_survey(world)
        survey.straight_safe = lambda a, b, mask=None: True
        seen = spy(survey)
        self.assertEqual(survey.circle_point((world.x, world.y), {"dx": 100.0, "dy": 94.5}, 0), "arrived")
        self.assertTrue(seen)
        self.assertEqual(set(seen), {core.CIRCLE_TURN_DEG}, "回り込みは向きのずれを見込む")
        world = self.one_step()
        survey = self.step_survey(world)
        seen = spy(survey)
        self.assertEqual(survey.walk_to_star(26, (world.x, world.y), {"dx": 100.0, "dy": 94.0}), "arrived")
        self.assertTrue(seen)
        self.assertEqual(set(seen), {0.0}, "☆へ歩く時は見込まない")

    def test_long_push_past_a_person_near_the_point_still_reaches(self):
        """☆が 5m 以内（短く押して A を待つ範囲: F042）で人に止められ、長く押す間に人がどいた時は、長く押した分だけ地点を
        通り過ぎる（押す間は A の表示を待たない）。それでも☆を探し直して戻り、今までどおり届く（確認役3回目の指摘・F109）。"""
        start, rift = (100.0, 100.0), (100.0, 96.0)
        world = StepWorld(start, rift, steps=[], walls=[(98.0, 97.6, 102.0, 98.0)])      # 地点の 2m 手前に立つ人
        plain = world.stick

        def stick(side, angle, ms, mag=1.0):
            if side == "L" and int(ms) == core.STEP_UP_MS:
                world.walls = []                                             # 長く押す間に人がどく
            plain(side, angle, ms, mag)
        world.stick = stick
        survey = self.step_survey(world)
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        spot = survey.approach["step_ups"][0]
        self.assertLess(spot[3], rift[1] - world.reach, "長く押して、A が出る所を過ぎた")
        self.assertLess(world.clock, 40)

    def test_long_push_with_whole_number_minimap(self):
        """ミニマップの読みは整数で、止まっていても 1px 揺れる。☆へ歩く時も、その揺れで「近づけた」「長く押して進めた」と
        取り違えず、段の前で1回だけ長く押して登る（確認役3回目の指摘・F109）。"""
        start, rift = (100.0, 100.0), (100.0, 94.0)
        world = self.one_step(start, rift)
        survey = self.step_survey(world)
        flip = [0]

        def reading(frame, prior, misses):
            flip[0] ^= 1                                                     # 読むたびに 0px と 1px を交互に足す
            return (float(math.floor(world.x) + flip[0]), float(math.floor(world.y) + flip[0])), 0, 1.0, False
        survey.read_position = reading
        self.assertEqual(survey.walk_to_star(26, start, {"dx": rift[0], "dy": rift[1]}), "arrived")
        self.assertEqual(len(self.long_pushes(world)), 1, "段の前で1回だけ")
        self.assertEqual(world.climbs, 1)

    def test_straight_line_avoids_wild_zone(self):
        """☆へまっすぐ歩くのは、ワイルドゾーン・危険な場所（余白込み）を通らない時だけ（F038）。"""
        survey = self.make(Recorder([load("field_level.png")]))
        self.assertTrue(survey.straight_safe((378.0, 315.0), (352.0, 327.0)), "#136 店の前から道へ")
        self.assertTrue(survey.straight_safe((223.0, -424.0), (200.0, -415.0)), "#11 建物は挟むがゾーンは無い")
        self.assertTrue(survey.straight_safe((95.0, 105.0), (137.0, 107.0)), "#106 の間にゾーンは無い（前の塗り分けでは「！」の印の輪を取り違えていた）")
        self.assertFalse(survey.straight_safe((95.0, 105.0), (137.0, 150.0)), "間にワイルドゾーン（ゾーン2）")
        self.assertFalse(survey.straight_safe((95.0, 105.0), (137.0, 150.0), survey.road.danger), "ゾーンそのものを通る")
        self.assertEqual(survey.why_not_try((341, 492, 42), (95.0, 105.0), {"dx": 137.0, "dy": 150.0}), "far+zone")
        self.assertIsNone(survey.why_not_try((679, 260, None), (223.0, -424.0), {"dx": 200.0, "dy": -415.0}),
                          "数字が無い☆はすぐそばとして試す")

    def test_close_star_behind_building_is_tried(self):
        """地図で建物を挟んでも、☆が近くに見えていてワイルドゾーンを通らなければ歩いて試す（F038・ユーザー指定 11/28）。"""
        for walked, distance, expected, tried in (("blocked", 16, "behind_building", True),
                                                  ("arrived", 16, "donut_select", True),
                                                  ("arrived", 40, "behind_building", False)):
            survey = self.make(Recorder([load("field_level.png")]))
            calls = []
            survey.look_for_star = lambda d=distance: ((679, 260, d), 0)
            survey.face_star = lambda limit=10, d=distance: (640, 260, d)
            survey.read_star = lambda d=distance: (640, 260, d)

            def walk(limit=26, position=None, point=None, pitch=0, result=walked):
                calls.append(limit)
                return result
            survey.walk_to_star = walk
            survey.press_a = lambda: "donut_select"
            survey.map_position = lambda: None
            outcome, _distance, _pitch = survey.finish(11, (223.0, -424.0))   # #11 は地図で建物の向こう
            self.assertEqual(outcome, expected, (walked, distance))
            self.assertEqual(bool(calls), tried, (walked, distance))

    def test_bench_is_the_same_as_bench_function(self):
        """朝にするベンチは、ZA_story のベンチ関数（ZA_bench_*）と同じプランタンのポケモンセンター（一覧の下2回）。
        ブルー（下1回）は ZA_story のコメントでバトルゾーンに影響ありで、夜に座れず止まった（F046・本番4回目 12:43）。"""
        survey = self.make(Recorder([load("field_level.png")]))
        calls = []
        survey.warp = lambda filter_no, row: calls.append((filter_no, row))
        plantan = survey.origins["CENTER_PLANTAN"]
        self.assertEqual((plantan["filter"], plantan["row"]), (2, 2), "ベンチ関数と同じ: 絞り込み2・下へ2回")
        survey.map_position = lambda: (plantan["dx"] + 3.0, plantan["dy"] - 2.0)
        survey.bench_once = lambda first: "morning"
        survey.to_morning()
        self.assertEqual(calls, [(2, 2)])

    def test_bench_time_cards_on_real_screens(self):
        """ベンチで休んだ後の実際の画面: 夕方→夜は「バトルゾーン 出現」、夜→朝は「バトルゾーン 終了」（F046・11/28 15:2x 実機）。"""
        self.assertEqual(core.time_card(load("bench_zone_start_night.jpg")), "night")
        self.assertEqual(core.time_card(load("bench_zone_end_morning.jpg")), "morning")
        night = load("night_plantan.png")
        self.assertTrue(rm.is_field(night) and core.is_night(night), "夜のプランタンのポケモンセンター前")

    def bench_survey(self, frame, answers):
        survey = self.make(Recorder([frame]))
        calls = []
        survey.warp = lambda filter_no, row: calls.append((filter_no, row))
        plantan = survey.origins["CENTER_PLANTAN"]
        survey.map_position = lambda: (plantan["dx"], plantan["dy"])
        answers = list(answers)
        survey.bench_once = lambda first: answers.pop(0) if answers else None
        return survey, calls

    def test_bench_evening_needs_two_rests(self):
        """夕方からは、休むと夜（出現）、もう一度休むと朝（終了）。2回で朝にする（11/28 15:2x 実機と同じ並び）。"""
        survey, calls = self.bench_survey(load("night_plantan.png"), ["night", "morning"])
        self.assertEqual(survey.to_morning(), "morning")
        self.assertEqual(calls, [(2, 2)])

    def test_bench_without_time_card_in_day_continues(self):
        """休んでも時間の画面を捕まえられない時、昼なら ZA_story のベンチ関数と同じく朝として続ける（止めない。F046・15:17）。"""
        survey, calls = self.bench_survey(load("field_hansam.png"), [None, None])
        self.assertEqual(survey.to_morning(), "day")
        self.assertEqual(calls, [(2, 2)], "昼なら移動し直さない（ひずみの場所を変えない）")

    def test_bench_without_time_card_at_night_retries_then_stops(self):
        """夜に休めない時は、プランタンへ移動し直して休み直す（3回まで）。それでも駄目なら止める（F046）。"""
        survey, calls = self.bench_survey(load("night_plantan.png"), [])
        with self.assertRaises(core.StopSurvey):
            survey.to_morning()
        self.assertEqual(calls, [(2, 2)] * 3)
        survey, calls = self.bench_survey(load("night_plantan.png"), [None, None, "morning"])
        self.assertEqual(survey.to_morning(), "morning", "移動し直した後に朝になれば続ける")
        self.assertEqual(calls, [(2, 2)] * 2)

    def test_a_is_not_pressed_without_prompt(self):
        console = Recorder([load("card_no_prompt_17.jpg")])
        survey = self.make(console)
        self.assertEqual(survey.press_a(), "prompt_lost")
        self.assertNotIn("A", console.inputs)

    def test_a_waits_for_the_card_to_appear(self):
        """着いた直後に札が出かけで透けていても、そろうまで少し待って A を1回だけ押す（12/1 13:24 #6）。見つかった時は待たない。そろわなければ押さない。"""
        before, ready, field = load("field_level.png"), load("in_range_full.png"), load("field_level.png")
        console = FrameSequence([before] * 6 + [ready] + [field] * 80)
        survey = self.make(console)
        self.assertEqual(survey.press_a(), "no_donut_screen")
        self.assertEqual([console.inputs.count("A"), console.inputs[0]], [1, "A"])
        console = FrameSequence([before, before, load("spotted.png")] + [ready] * 40)
        survey = self.make(console)
        with self.assertRaises(core.Spotted):
            survey.press_a()
        self.assertNotIn("A", console.inputs)
        console = Recorder([before])
        survey = self.make(console)
        self.assertEqual(survey.press_a(), "prompt_lost")
        self.assertEqual([console.inputs, core.PRESS_WAIT <= console.clock <= core.PRESS_WAIT + 1.0], [[], True])

    def test_a_is_not_pressed_while_spotted(self):
        """札と A の表示が初めからそろっていても、見つかった・会話・停止の時は A を押さない。"""
        for guard in (core.Spotted(), core.Conversation(), core.StopSurvey("停止の指示")):
            console = Recorder([load("in_range_full.png")])
            survey = self.make(console)

            def stop(frame, guard=guard):
                raise guard
            survey.guard = stop
            with self.assertRaises(type(guard)):
                survey.press_a()
            self.assertEqual(console.inputs, [])

    def test_a_pressed_once_then_only_b(self):
        console = Recorder([load("in_range_full.png"), load("dialog_plain.png"), load("dialog_plain.png"), load("field_level.png")])
        survey = self.make(console)
        survey.press_a()
        self.assertEqual(console.inputs.count("A"), 1)
        self.assertTrue(all(name in ("A", "B") for name in console.inputs))

    def test_zone_result_uses_a_only_there(self):
        self.assertTrue(core.zone_result(load("zone_end.png")))
        for name in ("dialog_plain.png", "dialog_2select.png", "field_level.png", "map_day.png", "map_night.png",
                     "in_range_full.png", "spotted.png"):
            self.assertFalse(core.zone_result(load(name)), name)
            self.assertFalse(core.next_a(load(name)), name)
        console = Recorder([load("zone_end.png"), load("field_level.png")])
        self.make(console).clear_comments()
        self.assertEqual(console.inputs, ["A"])

    def test_open_map_is_closed_with_b_not_a(self):
        """地図が開いたままなら B で閉じてから進める。地図の画面は選択肢の見本に合い、A を押し続けて止まった（F051・16:05）。"""
        map_frame = load("map_open_needs_a.png")
        self.assertTrue(rm.is_map(map_frame) and rm.needs_a(map_frame), "実際の画面での取り違え")
        console = Recorder([map_frame, load("field_hansam.png")])
        survey = self.make(console)
        survey.clear_comments()
        self.assertEqual(console.inputs[:1], ["B"])
        self.assertNotIn("A", console.inputs, "地図の上で A を押さない")

    def test_comment_uses_b_not_a(self):
        console = Recorder([load("dialog_plain.png"), load("dialog_plain.png"), load("field_level.png")])
        survey = self.make(console)
        survey.clear_comments()
        self.assertIn("B", console.inputs)
        self.assertNotIn("A", console.inputs)

    def test_walk_follows_roads_not_through_buildings(self):
        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        world = SimWorld(probe.road, route[0], camera=40.0)
        survey = self.sim(world)
        state, position, _camera, _inputs = survey.walk(route[1], route[0], 40.0)
        self.assertIn(state, ("near", "arrived"))
        self.assertLessEqual(math.hypot(position[0] - route[1][0], position[1] - route[1][1]), core.ARRIVE_PX + 3)
        for x, y in world.trail:
            cell = probe.road.cell(x, y)
            self.assertTrue(probe.road.grid[cell[1], cell[0]], "建物の中を通った")

    def test_walk_waits_for_npc(self):
        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        clean = SimWorld(probe.road, route[0], camera=0.0)
        self.sim(clean).walk(route[1], route[0], 0.0)
        middle = clean.trail[len(clean.trail) // 2]                  # 実際に通る道の途中に人を立たせる
        world = SimWorld(probe.road, route[0], camera=0.0, npc=middle)
        survey = self.sim(world)
        state, _position, _camera, _inputs = survey.walk(route[1], route[0], 0.0)
        self.assertIn(state, ("near", "arrived"))
        self.assertGreaterEqual(world.npc_hits, 1, "人にぶつかる場面になっていない")
        near_npc = [b for b in survey.last_blocks if math.hypot(b[0] - middle[0], b[1] - middle[1]) <= 12]
        self.assertEqual(near_npc, [], "人を壁として記録した")

    def test_walk_goes_around_hidden_wall(self):
        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        middle = ((route[0][0] + route[1][0]) / 2.0, (route[0][1] + route[1][1]) / 2.0)
        cell = probe.road.snap(middle[0], middle[1], 8)
        wall = probe.road.world(*cell)
        world = SimWorld(probe.road, route[0], camera=0.0, hidden_walls=[(wall[0], wall[1], 5.0)])
        survey = self.sim(world)
        state, _position, _camera, _inputs = survey.walk(route[1], route[0], 0.0)
        self.assertIn(state, ("near", "arrived"))
        self.assertLess(world.clock, core.TARGET_SECONDS)

    def test_walk_slides_back_diagonally(self):
        """道に沿って歩く途中で止まった時も、横へずれるのは斜め後ろで、その後は向きを変えずに前へ戻る。
        斜め前へはずれない（F057・ユーザー指摘 11/28）。"""
        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        middle = ((route[0][0] + route[1][0]) / 2.0, (route[0][1] + route[1][1]) / 2.0)
        cell = probe.road.snap(middle[0], middle[1], 8)
        wall = probe.road.world(*cell)
        world = SimWorld(probe.road, route[0], camera=0.0, hidden_walls=[(wall[0], wall[1], 5.0)])
        survey = self.sim(world)
        survey.walk(route[1], route[0], 0.0)
        slides = [(a, b) for a, b in zip(world.moves, world.moves[1:]) if a[1] in (600, 1200)]
        self.assertTrue(slides, "止まって横へずれる場面になっていない")
        for (slide, _ms), (forward, _next_ms) in slides:
            turn = abs((slide - forward + 180) % 360 - 180)
            self.assertAlmostEqual(turn, 130, delta=1, msg="斜め後ろへずれ、向きを変えずに前へ戻る")
        self.assertEqual(survey.approach.get("route_sidesteps"), len(slides), "道を歩く時にずれた回数を結果に残す")

    def test_walk_sidestep_stops_when_spotted(self):
        """道に沿って歩く途中で横へずれた後に見つかったら、前へ戻る押しをせずに止める（F057・確認役の指摘）。"""
        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        middle = ((route[0][0] + route[1][0]) / 2.0, (route[0][1] + route[1][1]) / 2.0)
        cell = probe.road.snap(middle[0], middle[1], 8)
        wall = probe.road.world(*cell)
        world = SpottedSimWorld(probe.road, route[0], camera=0.0, hidden_walls=[(wall[0], wall[1], 5.0)])
        survey = self.sim(world)
        with self.assertRaises(core.Spotted):
            survey.walk(route[1], route[0], 0.0)
        self.assertIn(world.moves[-1][1], (600, 1200), "ずれた後は前へ戻る押しをしない")

    def test_walk_spotted_then_back_toward_the_start(self):
        """実際の歩きで見つかった後、来た道を少し戻る向きへ走る（進んでいた向きへは走らない）。"""
        class SpottedLater(SimWorld):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.spot = load("spotted.png")
                self.start, self.on, self.back_dashes = (self.x, self.y), False, 0

            def dash(self, angle, ms):
                super().dash(angle, ms)
                self.back_dashes += 1 if self.on else 0

            def frame(self):
                if not self.on and math.hypot(self.x - self.start[0], self.y - self.start[1]) >= 50:
                    self.on = True
                if self.on and self.back_dashes < 1:
                    return self.spot.copy()
                return super().frame()

        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        world = SpottedLater(probe.road, route[0], camera=0.0)
        survey = self.sim(world)
        with self.assertRaises(core.Spotted):
            survey.walk(route[1], route[0], 0.0)
        self.assertLessEqual(math.hypot(survey.here[0] - world.x, survey.here[1] - world.y), 15)
        before = math.hypot(world.x - route[0][0], world.y - route[0][1])
        survey.flee(survey.here, survey.here_camera)
        after = math.hypot(world.x - route[0][0], world.y - route[0][1])
        self.assertLess(after, before - 5, "来た道を戻る向きへ走る")

    def test_walk_does_not_take_long_detour(self):
        """道をふさがれたら、遠回りの経路を歩き続けずに中断する（11/28 試運転 #36・#84 は大回りで時間切れ）。"""
        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        clean = SimWorld(probe.road, route[0], camera=0.0)
        self.sim(clean).walk(route[1], route[0], 0.0)
        middle = clean.trail[len(clean.trail) // 2]
        world = SimWorld(probe.road, route[0], camera=0.0, hidden_walls=[(middle[0], middle[1], 22.0)])
        survey = self.sim(world)
        state, _position, _camera, _inputs = survey.walk(route[1], route[0], 0.0)
        self.assertIn(state, ("near", "arrived", "blocked"))
        self.assertLess(world.clock, 70, "遠回りを歩き続けた")

    def test_minimap_misses_are_not_counted_as_stalls(self):
        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        world = SimWorld(probe.road, route[0], camera=0.0)
        survey = self.sim(world)
        original, calls = survey.minimap.read, [0]

        def flaky(frame, prior, window=45):
            calls[0] += 1
            if calls[0] % 2 == 0:
                return 0.1, prior[0], prior[1]           # 1回おきに読めない
            return original(frame, prior, window)
        survey.minimap.read = flaky
        state, _position, _camera, _inputs = survey.walk(route[1], route[0], 0.0)
        self.assertIn(state, ("near", "arrived"))
        self.assertEqual(survey.last_blocks, [], "読めなかった回を壁と数えた")

    def test_walk_gives_up_when_sealed(self):
        probe = self.make(Recorder([load("field_level.png")]))
        route = self._route(probe)
        sealed = [(route[0][0], route[0][1], 200.0)]
        world = SimWorld(probe.road, route[0], camera=0.0)
        world.hidden = [(route[0][0] + 14 * math.cos(a), route[0][1] + 14 * math.sin(a), 6.0)
                        for a in np.linspace(0, 2 * math.pi, 40)]
        survey = self.sim(world)
        state, _position, _camera, _inputs = survey.walk(route[1], route[0], 0.0)
        self.assertEqual(state, "blocked")
        self.assertLess(world.clock, 40, "進めないのに長く回り続けた")
        self.assertTrue(sealed)

    @staticmethod
    def _route(survey):
        """移動先から道でつながる、60〜110px 先の地点を選ぶ。"""
        for origin in survey.origins.values():
            if survey.road.origin_out[int(origin["dy"]) + core.ORIGIN, int(origin["dx"]) + core.ORIGIN]:
                continue
            start = survey.road.snap(origin["dx"], origin["dy"], 4)
            if start is None:
                continue
            dist, _parent = survey.road.flood(start, survey.road.grid)
            for point in survey.points:
                cell = survey.road.snap(point["dx"], point["dy"], 3)
                gap = math.hypot(point["dx"] - origin["dx"], point["dy"] - origin["dy"])
                if cell is not None and 60 <= gap <= 110 and np.isfinite(dist[cell[1], cell[0]]):
                    return survey.road.world(*start), survey.road.world(*cell)
        raise AssertionError("経路が見つかりません")


class FakeClient:
    def __init__(self, png, fail=None):
        self.png = png
        self.fail = fail
        self.posts = []

    def request(self, method, path, query=None, raw=False):
        return self.png, {}

    def post(self, path, body=None, timeout=None):
        if self.fail is not None and path != "/neutral":
            raise self.fail
        self.posts.append((path, body))
        return {}


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.lock = self.dir / "lock"
        _ok, data = cv2.imencode(".png", load("field_level.png"))
        self.png = data.tobytes()

    def console(self, fail=None):
        client = FakeClient(self.png, fail)
        return client, BridgeConsole(client, self.lock, errors=(ValueError,), pause=lambda _seconds: None)

    def test_frame(self):
        _client, console = self.console()
        self.assertEqual(console.frame().shape, (720, 1280, 3))

    def test_rotom_glide_is_sent_as_one_sequence(self):
        """ZA_ROTOM_GLIDE を、そのまま1回の手順にして送る（主画面だけ・横取りしない）。読み出せなければ、何も送らない。実機ロックの時は送らずに止める。"""
        client, console = self.console()
        waits = []
        client.post = lambda path, body=None, timeout=None: waits.append(timeout) or client.posts.append((path, body))
        self.assertIs(console.rotom_glide(90.0, 2, a_duration=0.05, a_interval=0.05, a_wait=1.6), True)
        steps = [{"hold": ["LS@90.0"]}, {"wait": 100.0}, {"press": ["A"], "ms": 50.0}, {"wait": 50.0}, {"press": ["A"], "ms": 50.0}, {"wait": 1600.0}, {"release": ["LS@90.0"]}]
        self.assertEqual(client.posts, [("/sequence", {"steps": steps, "pause_command": False, "allow_long_home": False})])
        self.assertAlmostEqual(waits[0], 15.0 + 1.85)
        self.assertIs(console.can_glide(), True)
        with mock.patch.object(survey_console.RiftRoutes, "load_rotom_glide", lambda: None):
            self.assertEqual([console.rotom_glide(90.0, 2), console.can_glide()], [False, False])
        for broken in (lambda pad, direction: None, lambda pad, *args, **times: pad.no_such_part(), lambda pad, *args, **times: no_such_name):      # 引数・使う部品の違う ZA_story  # noqa: F821
            with mock.patch.object(survey_console.RiftRoutes, "load_rotom_glide", lambda broken=broken: broken):
                self.assertIs(console.rotom_glide(90.0, 2, a_wait=1.0), False)
        self.lock.write_text("x")
        with self.assertRaises(core.StopSurvey):
            console.rotom_glide(90.0, 2)
        self.assertEqual(len(client.posts), 1)

    def test_pad_names(self):
        """倒す向きと強さ・ボタンの名前を、ブリッジの書き方にする。"""
        from Commands.Keys import Button, Direction, Stick
        pad = survey_console.Pad()
        pad.hold(Direction(Stick.RIGHT, 200, 0.5), wait=0.0)
        pad.pressRep(Button.ZL, 1, duration=0.2, interval=9.0, wait=0.0)
        pad.holdEnd(Direction(Stick.LEFT, 45))
        self.assertEqual(pad.steps, [{"hold": ["RS@-160.0x0.50"]}, {"press": ["ZL"], "ms": 200.0}, {"release": ["LS@45.0"]}])

    def test_reset_before_start_and_plain_neutral_at_end(self):
        """開始時は neutral --reset と同じ立て直しを送り、止める時はふだんの neutral（F041）。主画面だけ・横取りしない。"""
        client, console = self.console()
        console.neutral(reset=True)
        console.neutral()
        self.assertEqual(client.posts, [("/neutral", {"reset": True, "pause_command": False}),
                                        ("/neutral", {"reset": False, "pause_command": False})])
        self.assertIn("console.neutral(reset=True)", (HERE / "run_survey.py").read_text(encoding="utf-8"),
                      "起動ファイルが開始時に立て直しを送る")

    def test_inputs_main_pane_without_taking_over(self):
        client, console = self.console()
        console.press("A", 150)
        console.stick("R", 270, 180, mag=0.4)
        console.dash(300, 900)
        self.assertEqual(client.posts[0][1]["controls"], ["A"])
        self.assertEqual(client.posts[1][1]["angle"], -90.0)
        self.assertEqual(client.posts[1][1]["mag"], 0.4)
        steps = client.posts[2][1]["steps"]
        self.assertEqual(steps[0], {"hold": ["LS@-60.0"]})
        self.assertEqual(steps[2], {"hold": ["B"]})
        self.assertEqual(steps[-2:], [{"release": ["B"]}, {"release": ["LS@-60.0"]}])
        for _path, body in client.posts:
            self.assertFalse(body["pause_command"])
            self.assertNotIn("pane", body)

    def test_lock_stops_before_sending(self):
        client, console = self.console()
        self.lock.write_text("locked", encoding="utf-8")
        for action in (lambda: console.press("A"), lambda: console.stick("L", 90, 100), lambda: console.dash(90, 900)):
            with self.assertRaises(core.StopSurvey):
                action()
        self.assertEqual(client.posts, [])
        console.neutral()
        self.assertEqual([path for path, _body in client.posts], ["/neutral"], "止める時は必ず離す")

    def test_input_error_stops(self):
        _client, console = self.console(fail=ValueError("command_running"))
        with self.assertRaises(core.StopSurvey):
            console.press("A")


class MapRecorder(Recorder):
    """PLUS で地図、B でフィールドに戻るだけの画面。"""

    def __init__(self, field, game_map):
        super().__init__([field])
        self.field, self.game_map, self.on_map = field, game_map, False

    def frame(self):
        return (self.game_map if self.on_map else self.field).copy()

    def press(self, name, ms=150):
        super().press(name, ms)
        if name == "PLUS":
            self.on_map = True
        elif name == "B":
            self.on_map = False


class CheckRiftsTests(unittest.TestCase):
    def test_only_looks_at_map_and_returns(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(directory), True)
        for game_map in ("map_day.png", "map_night.png"):
            console = MapRecorder(load("field_level.png"), load(game_map))
            result = core.Survey(console, results=directory).check_rifts()
            self.assertEqual(console.inputs[0], "PLUS", game_map)
            self.assertNotIn("A", console.inputs, "地図を見るだけで A を押さない")
            self.assertTrue(result["back_to_field"], game_map)
            self.assertEqual(console.inputs[-1], "neutral")
            self.assertTrue((directory / "check_map.png").exists())

    def test_does_nothing_off_field(self):
        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(directory), True)
        console = Recorder([load("dialog_plain.png")])
        result = core.Survey(console, results=directory).check_rifts()
        self.assertIn("error", result)
        self.assertEqual(console.inputs, [])


class FlowSurvey(core.Survey):
    """地図・移動・☆の部分だけを台本に置き換えて、全体の流れを確かめる。"""

    script = {}
    offered = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.mornings = 0
        self.visited = []
        self.goals = []
        self.warps = []

    def to_morning(self):
        self.mornings += 1

    def read_rifts(self):
        ids = self.offered if self.offered is not None else self.untested()[:3]
        rifts = [{"x": self.points[i]["dx"], "y": self.points[i]["dy"], "kind": rm.KIND_WILD} for i in ids]
        return rifts

    def set_pin(self, index):
        return True

    def warp(self, filter_no, row):
        self.warps.append((filter_no, row))

    def choose_origin(self, dist):
        return next(iter(self.origins))

    def walk(self, goal, start, camera, arrive=None):
        self.goals.append((tuple(goal), arrive))
        index = self.match_point(goal[0], goal[1])
        self.visited.append(index)
        action = self.script.get(index, "ok")
        if isinstance(action, list):
            action = action.pop(0) if action else "ok"
        if action == "night":
            raise core.NightFell()
        if action == "spotted":
            raise core.Spotted()
        if action == "event":
            raise core.Conversation()
        if action == "blocked":
            return "blocked", (start[0] + 30.0, start[1]), camera, []
        if action == "stuck":
            return "blocked", start, camera, []
        return "near", goal, camera, [[10.0, 900, True]]

    def finish(self, index, position):
        return "donut_select", 12, 0

    def look_for_star(self):
        return (640, 300, 60), 0                     # 遠い☆（30m より遠いので、届かなかった後に☆へは歩かない）

    def map_position(self):
        return None                                  # 地図での位置の確かめは無し（ミニマップの値のまま）

    def flee(self, position, camera):
        pass

    def clear_comments(self):
        pass


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.console = Recorder([load("field_level.png")])

    def make(self, script=None, **kwargs):
        survey = FlowSurvey(self.console, results=self.dir, **kwargs)
        survey.script = script or {}
        return survey

    def stop_after(self, count):
        holder = {}

        def check():
            survey = holder.get("survey")
            return "停止の指示" if survey is not None and survey.count >= count else None
        return holder, check

    def test_only_untested_and_report(self):
        holder, check = self.stop_after(3)
        survey = self.make(should_stop=check)
        holder["survey"] = survey
        before = set(survey.untested())
        self.assertEqual(survey.run(), "停止の指示")
        self.assertEqual(len(survey.visited), 3)
        self.assertTrue(set(survey.visited) <= before)
        report = (self.dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("ドーナツ選択まで確認", report)
        self.assertIn("neutral", self.console.inputs)

    def test_night_returns_to_morning_and_retries_same_point(self):
        first = self.make().untested()[0]
        holder, check = self.stop_after(2)
        survey = self.make({first: ["night", "ok"]}, should_stop=check)
        holder["survey"] = survey
        survey.offered = [first]
        survey.run()
        self.assertGreaterEqual(survey.mornings, 2)
        self.assertEqual(survey.visited[:2], [first, first])
        self.assertIn(first, survey.surveyed)
        self.assertEqual(survey.retries.get(first, 0), 0, "夜は失敗として数えない")

    def test_interruptions_are_counted_per_run(self):
        """中断の回数は1回の実行ごと。前の実行の中断と夜は、今回の「2回中断して打ち切り」に数えない（F039）。"""
        first, second, third = self.make().untested()[:3]
        rows = [{"id": first, "x": 0.0, "y": 0.0, "origin": None, "outcome": "star_lost"},
                {"id": first, "x": 0.0, "y": 0.0, "origin": None, "outcome": "spotted"},
                {"id": second, "x": 0.0, "y": 0.0, "origin": None, "outcome": "night"},
                {"id": third, "x": 0.0, "y": 0.0, "origin": None, "outcome": "no_route"}]
        (self.dir / "results.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                                encoding="utf-8")
        survey = self.make()
        self.assertIn(first, survey.remaining(), "前の実行で2回中断していても、今回はまた試す")
        self.assertIn(second, survey.remaining(), "夜は中断に数えない")
        self.assertNotIn(third, survey.remaining(), "済みの地点は次の実行でも試さない")
        self.assertEqual(survey.retries, {})

    def test_same_way_of_failing_is_set_aside_and_reported(self):
        """前と同じ移動先・同じ止まった位置・同じ結果で終わった地点は一旦外し、場所の情報つきで一覧に出す（F047）。"""
        first, second, third, fourth = self.make().untested()[:4]

        def row(index, outcome, origin, end, at):
            return {"id": index, "x": 10.0, "y": 20.0, "at": at, "outcome": outcome, "origin": origin, "end": end,
                    "star_distance": 12}
        rows = [row(first, "star_lost", "QUASAR", [-152.0, -203.0], "12:10:42"),
                row(first, "star_lost", "QUASAR", [-151.0, -201.0], "13:29:59"),      # 同じ止まり方 → 外す
                row(second, "star_lost", "QUASAR", [-152.0, -203.0], "12:10:42"),
                row(second, "star_lost", "QUASAR", [-120.0, -203.0], "13:29:59"),     # 止まった位置が違う → 再挑戦
                row(third, "night", "QUASAR", [0.0, 0.0], "12:10:42"),
                row(third, "night", "QUASAR", [0.0, 0.0], "13:29:59"),               # 夜は割り込み → 再挑戦
                row(fourth, "star_lost", "QUASAR", [5.0, 5.0], "12:10:42"),
                row(fourth, "star_lost", "CAFE_TWISTER", [5.0, 5.0], "13:29:59")]     # 移動先が違う → 再挑戦
        (self.dir / "results.jsonl").write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                                                encoding="utf-8")
        survey = self.make()
        self.assertNotIn(first, survey.remaining())
        for index in (second, third, fourth):
            self.assertIn(index, survey.remaining(), index)
        survey.write_report()
        report = (self.dir / "report.md").read_text(encoding="utf-8")
        self.assertIn("同じ止まり方で一旦外した地点", report)
        self.assertIn("(-151, -201)", report, "止まった位置")
        self.assertIn("QUASAR", report, "移動先")
        self.assertIn("shots/{}.jpg".format(first), report, "失敗画面")
        again = self.make(include_repeats=True)
        self.assertIn(first, again.remaining(), "指定すればまた試せる")

    def test_same_way_in_this_run_is_set_aside_at_once(self):
        """同じ実行の中で同じ止まり方になった時も、その場で外す（F047）。"""
        first = self.make().untested()[0]
        earlier = {"id": first, "x": 10.0, "y": 20.0, "at": "13:29:59", "outcome": "star_lost", "origin": "QUASAR",
                   "end": [-152.0, -203.0], "star_distance": 12}
        (self.dir / "results.jsonl").write_text(json.dumps(earlier, ensure_ascii=False) + "\n", encoding="utf-8")
        survey = self.make()
        self.assertIn(first, survey.remaining())
        survey.record(dict(earlier, at="14:01:00", end=[-153.0, -204.0]))
        self.assertNotIn(first, survey.remaining())

    def test_resume_skips_finished_points(self):
        holder, check = self.stop_after(2)
        survey = self.make(should_stop=check)
        holder["survey"] = survey
        survey.run()
        finished = set(survey.visited)
        again = self.make()
        self.assertFalse(finished & set(again.untested()))

    def test_interrupted_points_are_retried_at_most_twice(self):
        first = self.make().untested()[0]
        survey = self.make({first: "spotted"}, max_idle=2)
        survey.offered = [first]
        survey.run()
        self.assertEqual(survey.visited.count(first), 2)
        self.assertNotIn(first, survey.remaining())
        self.assertNotIn(first, survey.surveyed)

    def test_blocked_keeps_star_distance(self):
        first = self.make().untested()[0]
        holder, check = self.stop_after(1)
        survey = self.make({first: "blocked"}, should_stop=check)
        holder["survey"] = survey
        survey.offered = [first]
        survey.run()
        row = survey.rows[-1]
        self.assertEqual(row["outcome"], "blocked")
        self.assertEqual(row["star_distance"], 60)

    def test_terrace_origins_without_success_are_avoided(self):
        survey = self.make()
        self.assertEqual(survey.origin_penalty("HANSAM_HOUSE"), 0.0, "届いた実績がある")
        self.assertGreaterEqual(survey.origin_penalty("CAFE_KAWAIGARI"), 80.0)
        self.assertGreaterEqual(survey.origin_penalty("CAFE_NOUVEAU3"), survey.origin_penalty("CAFE_KAWAIGARI"))
        self.assertLess(survey.origin_penalty("CENTER_ROSE_SQUARE"), survey.origin_penalty("CAFE_KAWAIGARI"))
        self.assertEqual(survey.origin_penalty("CAFE_NOUVEAU"), 0.0, "カフェでも届いた実績があれば普通に使う")

    def test_partial_route_walks_to_close_star(self):
        first = self.make().untested()[0]
        holder, check = self.stop_after(1)

        class Partial(FlowSurvey):
            calls = 0

            def choose_origin(self, dist):
                Partial.calls += 1
                return None if Partial.calls == 1 else next(iter(self.origins))

            def nearest_reachable(self, tx, ty, limit=90.0):
                return self.road.snap(tx, ty, 40)

            def face_star(self, limit=10):
                return (640, 300, 20)

            def read_star(self):
                return (640, 300, 20)

            def walk_to_star(self, limit=26, position=None, point=None, pitch=0):
                return "arrived"

            def press_a(self):
                return "donut_select"

            def look_for_star(self):
                return (640, 300, 20), 0

        survey = Partial(self.console, results=self.dir, should_stop=check)
        holder["survey"] = survey
        survey.offered, survey.assists = [first], {}              # 補助の移動先を使わない（道がつながらない時の流れ）
        survey.run()
        row = survey.rows[-1]
        self.assertEqual(row["walk_to_star"], "arrived")
        self.assertEqual(row["outcome"], "donut_select")

    def test_star_level_with_ground_is_not_above(self):
        """上を向いて見つけた☆でも、距離が地図の水平距離とほぼ同じなら「上」で中断しない（F038・11/28 本番 #106）。"""
        first = self.make().untested()[0]
        point = self.make().points[first]
        for distance, expected in ((42, "blocked"), (60, "above")):
            holder, check = self.stop_after(1)

            class LookedUp(FlowSurvey):
                def walk(self, goal, start, camera):
                    self.visited.append(first)
                    return "blocked", (point["dx"] - 42.0, point["dy"]), camera, []

                def look_for_star(self):
                    return (341, 492, distance), 1

            survey = LookedUp(self.console, results=Path(tempfile.mkdtemp(dir=str(self.dir))), should_stop=check)
            holder["survey"] = survey
            survey.offered = [first]
            survey.run()
            self.assertEqual(survey.rows[-1]["outcome"], expected, distance)

    def test_close_star_after_stuck_walk_is_approached(self):
        """移動先から出られなくても、☆が近くに映っていれば次へ進まずに☆へ歩く（F038・11/28 本番 #136）。"""
        first = self.make().untested()[0]
        holder, check = self.stop_after(1)
        mark = rm.pin_marker(load("given_up_136.jpg"))       # 実際の画面に映っていた☆
        calls = []

        class Stuck(FlowSurvey):
            def look_for_star(self):
                return (mark[0], mark[1], 28), 0

            def straight_safe(self, a, b, mask=None):
                return True

            def face_star(self, limit=10):
                calls.append("face")
                return (640, mark[1], 28)

            def read_star(self):
                return (640, mark[1], 28)

            def walk_to_star(self, limit=26, position=None, point=None, pitch=0):
                calls.append("walk")
                return "arrived"

            def press_a(self):
                return "donut_select"

        survey = Stuck(self.console, results=self.dir, should_stop=check)
        survey.script = {first: "stuck"}
        holder["survey"] = survey
        survey.offered = [first]
        survey.run()
        row = survey.rows[-1]
        self.assertEqual(calls, ["face", "walk"])
        self.assertEqual((row["walk_to_star"], row["outcome"]), ("arrived", "donut_select"))

    def test_far_or_unsafe_star_is_not_walked_straight(self):
        """遠い☆や、間にワイルドゾーン・危険な場所がある☆へは、まっすぐ歩かない（F038）。"""
        first = self.make().untested()[0]
        for distance, safe, why in ((40, True, "far"), (28, False, "zone")):
            holder, check = self.stop_after(1)
            calls = []

            class Far(FlowSurvey):
                def look_for_star(self):
                    return (640, 300, distance), 0

                def straight_safe(self, a, b, mask=None):
                    return safe

                def face_star(self, limit=10):
                    return (640, 300, distance)

                def walk_to_star(self, limit=26, position=None, point=None, pitch=0):
                    calls.append("walk")
                    return "arrived"

            survey = Far(self.console, results=Path(tempfile.mkdtemp(dir=str(self.dir))), should_stop=check)
            survey.script = {first: "blocked"}
            holder["survey"] = survey
            survey.offered = [first]
            survey.run()
            row = survey.rows[-1]
            self.assertEqual(calls, [], (distance, safe))
            self.assertEqual(row["outcome"], "blocked", (distance, safe))
            self.assertEqual(row["star_try"], why, "☆は見えていたが歩かなかった理由を残す")
            self.assertIn("☆は見えていた", (survey.results / "report.md").read_text(encoding="utf-8"))

    def test_close_star_behind_building_on_partial_route(self):
        """地図の道が途中までの地点（本番 #11 の形）で、☆へ歩いて建物で止まったら「建物の向こう」と止まった位置を残す（F038）。"""
        holder, check = self.stop_after(1)

        class Partial11(FlowSurvey):
            calls = 0

            def choose_origin(self, dist):
                Partial11.calls += 1
                return None if Partial11.calls == 1 else next(iter(self.origins))

            def nearest_reachable(self, tx, ty, limit=90.0):
                return self.road.snap(223.0, -424.0, 6)

            def walk(self, goal, start, camera):
                self.visited.append(11)
                return "near", (223.0, -424.0), camera, []

            def look_for_star(self):
                return (679, 260, 16), 0

            def face_star(self, limit=10):
                return (640, 260, 16)

            def read_star(self):
                return (640, 260, 15)

            def walk_to_star(self, limit=26, position=None, point=None, pitch=0):
                self.last_position = (219.0, -421.0)
                return "blocked"

        survey = Partial11(self.console, results=self.dir, should_stop=check)
        survey.assists = {}                                  # 手当てが無い時の流れ（#11 は 12/2 から手当てがある）
        holder["survey"] = survey
        row = survey.survey_target(11)
        self.assertEqual(row["outcome"], "behind_building")
        self.assertEqual(row["end"], [219.0, -421.0], "☆へ歩いた後に止まった位置")
        self.assertEqual((row["walk_to_star"], row["star_distance"]), ("blocked", 15))

    def test_approach_from_stuck_origin_records_where_it_stopped(self):
        """移動先から出られず☆へ歩いた時は、歩いた後の位置で「移動先から出られない」かを決める（F038・本番 #136）。"""
        first = self.make().untested()[0]
        for moved, stuck in ((25.0, False), (0.0, True)):
            holder, check = self.stop_after(1)

            class Stuck(FlowSurvey):
                def look_for_star(self):
                    return (404, 262, 28), 0

                def straight_safe(self, a, b, mask=None):
                    return True

                def face_star(self, limit=10):
                    return (640, 262, 28)

                def read_star(self):
                    return (640, 262, 27)

                def walk_to_star(self, limit=26, position=None, point=None, pitch=0):
                    self.last_position = (position[0] + moved, position[1])
                    return "blocked"

            survey = Stuck(self.console, results=Path(tempfile.mkdtemp(dir=str(self.dir))), should_stop=check)
            survey.script = {first: "stuck"}
            holder["survey"] = survey
            survey.offered = [first]
            survey.run()
            row = survey.rows[-1]
            self.assertEqual(row["outcome"] == "origin_stuck", stuck, (moved, row["outcome"]))
            self.assertIn(row["outcome"], ("origin_stuck", "blocked", "behind_building"))

    def test_close_star_that_cannot_be_faced_is_retried(self):
        """届かなかった後に近い☆が見えたのに向き直れない時も、済みにせず「見失った（再挑戦）」にする（F038）。"""
        first = self.make().untested()[0]
        holder, check = self.stop_after(1)

        class NoFace(FlowSurvey):
            def look_for_star(self):
                return (404, 262, 20), 0

            def straight_safe(self, a, b, mask=None):
                return True

            def face_star(self, limit=10):
                return None

        survey = NoFace(self.console, results=self.dir, should_stop=check)
        survey.script = {first: "blocked"}
        holder["survey"] = survey
        survey.offered = [first]
        survey.run()
        self.assertEqual(survey.rows[-1]["outcome"], "star_lost")
        self.assertIn(first, survey.remaining())

    def test_stuck_at_origin_is_retried(self):
        """移動先から出られない時は中断で終わらせず、再挑戦の対象に残す（11/28 試運転 #70）。"""
        first = self.make().untested()[0]
        holder, check = self.stop_after(1)
        survey = self.make({first: "stuck"}, should_stop=check)
        holder["survey"] = survey
        survey.offered = [first]
        survey.run()
        self.assertEqual(survey.rows[-1]["outcome"], "origin_stuck")
        self.assertNotIn(first, survey.surveyed)
        self.assertIn(first, survey.remaining())

    def test_time_limit_stops(self):
        survey = self.make(hours=0)
        self.console.clock = 1.0
        self.assertEqual(survey.run(), "時間の上限")
        self.assertEqual(survey.visited, [])

    def test_assist_origin_and_via_points(self):
        """補助のある地点は、決めた移動先へ移動し、経由点を順に（6m まで寄って）歩いてから地点へ歩く（F061）。"""
        survey = self.make(limit=1)
        index = survey.untested()[0]
        key = list(survey.origins)[-1]
        survey.offered = [index]
        survey.assists = {index: {"origin": key, "via": [[10.0, 20.0], [30.0, 40.0]]}}
        survey.run()
        origin = survey.origins[key]
        self.assertEqual(survey.warps[0], (origin["filter"], origin["row"]))
        point = survey.points[index]
        self.assertEqual(survey.goals[:3], [((10.0, 20.0), core.VIA_PX), ((30.0, 40.0), core.VIA_PX),
                                            ((point["dx"], point["dy"]), None)])
        row = survey.rows[-1]
        self.assertEqual((row["origin"], row["outcome"]), (key, "donut_select"))
        self.assertEqual(row["assist"], {"via": 2, "reached": 2})

    def test_narrow_via_points_are_walked_precisely(self):
        """着いたとする距離が書いてある経由点の続き（狭い階段など）は、最初の点の近くまで道の計算で歩き、そこから地図で位置を読みながら歩く。
        止まったら地点へは歩かない（12/1 16:30 #127 は、手すりの外を滑って、全部着いた扱いになった）。"""
        via = [[10.0, 20.0], [30.0, 40.0, 4], [32.0, 44.0, 2.5], [34.0, 50.0], [36.0, 60.0, 3]]
        for ends, outcome, reached, stopped, walked in (
                ([("near", 2), ("near", 1)], "donut_select", 5, None, [0, 1, 3, 4]), ([("blocked", 1)], "blocked", 2, "blocked", [0, 1]),
                ([("blocked", 0)], "blocked", 1, "blocked", [0, 1]), ([("unknown", 0)], "blocked", 1, "unknown", [0, 1]),
                ([("near", 2), ("blocked", 0)], "blocked", 4, "blocked", [0, 1, 3, 4]), ([("arrived", 1)], "donut_select", 2, None, [0, 1])):
            survey = self.make(limit=1)
            index = survey.untested()[0]
            survey.offered, survey.assists, calls, queue = [index], {index: {"via": via}}, [], list(ends)

            def precise(points, camera):
                state, done = queue.pop(0)
                calls.append([list(p) for p in points])
                return state, (None if state == "unknown" else (7.0, 8.0)), 33.0, [[1.0, 500, False]], [[7, 8, 1, None, 0, 0, 1.0, 1]], done
            survey.walk_precise, starts, walked_by = precise, [], survey.walk
            survey.walk = lambda goal, start, camera, arrive=None: starts.append((tuple(start), camera)) or walked_by(goal, start, camera, arrive)
            survey.run()
            row, finish = survey.rows[-1], [] if stopped or ends[0][0] == "arrived" else [(survey.points[index]["dx"], survey.points[index]["dy"])]
            self.assertEqual([row["outcome"], row["assist"]["reached"], row["assist"].get("stopped")], [outcome, reached, stopped], ends)
            self.assertEqual(calls, [via[1:3], via[4:]][:len(ends)])
            self.assertEqual([goal for goal, _arrive in survey.goals], [tuple(float(v) for v in via[k][:2]) for k in walked] + finish, ends)
            self.assertTrue(all(arrive == core.VIA_PX for _goal, arrive in survey.goals[:len(walked)]), "狭い所の手前までは、今までどおり 6px")
            self.assertEqual([row["inputs"].count([1.0, 500, False]), row["trail"].count([7, 8, 1, None, 0, 0, 1.0, 1])], [len(ends)] * 2)
            if ends[0][0] == "near":
                self.assertEqual(starts[2], ((7.0, 8.0), 33.0), "狭い所を出た位置と視点の向きから、次を歩く")
            else:
                self.assertEqual(row["end"], [30.0, 40.0] if ends[0][0] == "unknown" else [7.0, 8.0])
        survey = self.make(limit=1)                                      # 狭い所の最初の点まで歩けない時
        index = survey.untested()[0]
        survey.offered, survey.assists, survey.walk_precise = [index], {index: {"via": via[1:]}}, mock.Mock()
        survey.walk = lambda goal, start, camera, arrive=None: ("blocked", start, camera, [])
        survey.run()
        self.assertEqual([survey.rows[-1]["assist"], survey.walk_precise.called], [{"via": 4, "reached": 0, "stopped": "blocked"}, False])

    def test_way_so_far_is_kept_at_the_mouth_of_a_narrow_place(self):
        """狭い所の入口で見つかっても来た道を戻れるように、そこまでに歩いた跡（1つ前の経由点がすぐ手前だと短い）をつなげて渡す（12/1 確認役）。"""
        survey, legs, seen = self.make(limit=1), [[[1, 1, 0, 9.0, 0, 0, 1.0, 0], [2, 2, 0, 8.0, 0, 0, 1.0, 0]], [], [[5, 5, 0, 1.0, 0, 0, 1.0, 0]]], []

        def walk(goal, start, camera, arrive=None):
            survey.last_trail = legs.pop(0)
            return "near", goal, camera, []

        def precise(points, camera):
            seen.append([t[:2] for t in survey.last_trail])
            return "near", (4.0, 4.0), camera, [], [[4, 4, 0, None, 0, 0, 1.0, 1]], len(points)
        survey.walk, survey.walk_precise = walk, precise
        result = survey.walk_assisted(6, {"via": [[2, 2], [3, 3, 2.5], [4, 4, 2.5]]}, (5.0, 5.0), (0.0, 0.0), 0.0, {})
        self.assertEqual([seen, result[0], [t[:2] for t in result[4]]], [[[[1, 1], [2, 2]]], "near", [[1, 1], [2, 2], [4, 4], [5, 5]]])

    def test_camera_is_not_kept_after_the_view_was_turned(self):
        """狭い所を歩いて視点を回した後の向きを、出発点の視点の向きとして覚えない（12/1 16:37 #118 は、#127 に届いた時の向きのまま違う方へ歩いた）。"""
        for turned, kept in ((False, 33.0), (True, 12.0)):
            survey = self.make(limit=1)
            index = survey.untested()[0]
            key = next(iter(survey.origins))
            survey.offered, survey.assists, survey.cameras = [index], {index: {"via": [[30.0, 40.0, 4]]}}, {key: 12.0}

            def precise(points, camera):
                survey.turned = turned
                return "near", (7.0, 8.0), 33.0, [], [], 1
            survey.walk_precise = precise
            survey.run()
            self.assertEqual([survey.rows[-1]["outcome"], survey.cameras[key]], ["donut_select", kept])
            self.assertEqual(survey.rows[-1].get("camera"), None if turned else 33.0, "記録にも残さない（教え込みが拾う）")
        survey.assists, survey.script = {}, {}                           # 同じ実行の次の地点では、また覚える
        survey.offered, survey.limit = [survey.untested()[0]], 2
        survey.run()
        self.assertEqual([survey.rows[-1]["outcome"], survey.rows[-1].get("camera") is None], ["donut_select", False])

    def test_walls_are_avoided_only_for_assisted_points(self):
        """地図の濃い線（壁・柵）を避けるのは、手当てのある地点へ行く時だけ。ほかの地点の移動先・道は変えない（F061 条件4）。途中で例外が出ても戻す。"""
        for assisted in (False, True):
            survey = self.make(limit=1)
            index = survey.untested()[0]
            survey.offered, survey.assists, seen = [index], ({index: {"again": True}} if assisted else {}), []
            chosen, walked = survey.choose_origin, survey.walk
            survey.choose_origin = lambda dist: seen.append(bool(survey.road.wall.any())) or chosen(dist)
            survey.walk = lambda goal, start, camera, arrive=None: seen.append(bool(survey.road.wall.any())) or walked(goal, start, camera, arrive)
            self.assertTrue(survey.road.lines.any())
            survey.run()
            self.assertEqual([set(seen), bool(survey.road.wall.any())], [{assisted}, False])
        survey = self.make(limit=1)
        index = survey.untested()[0]
        survey.offered, survey.assists, survey.script = [index], {index: {"again": True}}, {index: "spotted"}
        survey.set_pin = mock.Mock(side_effect=core.NightFell())
        with self.assertRaises(core.NightFell):
            survey.survey_target(index)
        self.assertFalse(survey.road.wall.any())

    def test_assist_via_blocked_stops_before_point(self):
        """経由点で止まったら、地点へは歩かず、止まった状態で残す（同じ所で押し続けない・F061）。"""
        class ViaBlocked(FlowSurvey):
            def walk(self, goal, start, camera, arrive=None):
                self.goals.append((tuple(goal), arrive))
                if len(self.goals) == 2:
                    return "blocked", start, camera, []
                return "near", tuple(goal), camera, []

        survey = ViaBlocked(self.console, results=self.dir, limit=1)
        survey.script = {}
        index = survey.untested()[0]
        survey.offered = [index]
        survey.assists = {index: {"via": [[10.0, 20.0], [30.0, 40.0]]}}
        survey.run()
        self.assertEqual(len(survey.goals), 2)
        row = survey.rows[-1]
        self.assertEqual(row["assist"], {"via": 2, "reached": 1, "stopped": "blocked"})
        self.assertEqual(row["outcome"], "blocked")

    def test_points_without_assist_walk_as_before(self):
        """補助の無い地点は、経由点なしで地点へ歩き、移動先も今までどおり選ぶ（F061）。"""
        survey = self.make(limit=1)
        index = survey.untested()[0]
        survey.offered = [index]
        survey.assists = {}
        survey.run()
        point = survey.points[index]
        self.assertEqual(survey.goals, [((point["dx"], point["dy"]), None)])
        self.assertEqual(survey.rows[-1]["origin"], next(iter(survey.origins)))
        self.assertNotIn("assist", survey.rows[-1])


class FleeTests(unittest.TestCase):
    """見つかった時に離れる（F067）。"""

    def make(self, frames):
        console = Recorder(frames)
        survey = core.Survey(console, results=Path(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, str(survey.results), True)
        survey.cleared = 0

        def clear():
            survey.cleared += 1
        survey.clear_comments = clear
        return survey, console

    def test_turns_every_three_dashes_then_hands_back(self):
        """見つかったままなら3回ごとに 90° 向きを変え、16回走っても離れられなければ Spotted（調査全体は止めない）。"""
        survey, console = self.make([load("spotted.png")])
        survey.last_trail = []
        with self.assertRaises(core.Spotted):
            survey.flee((0.0, 0.0), 90.0)
        angles = [int(i[2:]) for i in console.inputs if i.startswith("L@")]
        self.assertEqual(len(angles), 16)
        self.assertEqual(len(set(angles[0:3])), 1)
        self.assertEqual((angles[3] - angles[0]) % 360, 90)
        self.assertEqual((angles[6] - angles[0]) % 360, 180)

    def test_runs_back_along_the_way_it_came(self):
        """来た道（東へ歩いてきた）を戻る向き（西）へ走る。カメラが北なら左。"""
        survey, console = self.make([load("spotted.png"), load("field_level.png")])
        survey.last_trail = [[x, 0, 0, 0, 0, 0, 0.7, 0] for x in (-40, -30, -20, -10, 0)]
        survey.flee((0.0, 0.0), 90.0)
        self.assertEqual(console.inputs, ["L@180"])

    def test_flee_on_a_roof_does_not_run(self):
        """屋上では、視点の向きも足跡も地上のもので合わないので、走らずにその場で待つ（縁から落ちない・ゾーンの方へ走らない）。離れなければ Spotted。"""
        survey, console = self.make([load("spotted.png")])
        survey.on_roof, survey.last_trail = True, [[x, 0, 0, 0, 0, 0, 0.7, 0] for x in (-40, -30, -20, -10, 0)]
        with self.assertRaises(core.Spotted):
            survey.flee((0.0, 0.0), 90.0)
        self.assertEqual(console.inputs, [])
        self.assertTrue(16.0 <= console.clock <= 24.0, console.clock)
        survey, console = self.make([load("spotted.png")])
        survey.on_roof = True
        left = [load("spotted.png")] * 2 + [load("field_level.png")] * 9
        console.frame = lambda: left.pop(0)
        survey.flee((0.0, 0.0), 90.0)
        self.assertEqual(console.inputs, [])

    def test_blackout_dialog_is_sent_with_b(self):
        """攻撃されて目の前がまっくらになった（会話の画面）時は、会話を送って戻る。"""
        survey, console = self.make([load("spotted.png"), load("map_day.png")])
        survey.last_trail = []
        survey.flee((0.0, 0.0), 90.0)
        self.assertEqual(survey.cleared, 1)

    def test_flee_prefers_directions_away_from_zones(self):
        """来た道が無く、最初の向きがゾーンへ向かう時は、ゾーンへ向かわない向きから試す（F067・確認役の指摘）。"""
        survey, console = self.make([load("spotted.png"), load("field_level.png")])
        survey.last_trail = []
        zone = survey.road.zone
        ys, xs = np.where(zone)
        zone_x, zone_y = float(xs.mean()) - core.ORIGIN, float(ys.mean()) - core.ORIGIN
        edge = None
        for angle in range(0, 360, 10):                  # ゾーンの外周の、すぐ外の場所を1つ探す
            for r in range(1, 400):
                x, y = zone_x + r * math.cos(math.radians(angle)), zone_y - r * math.sin(math.radians(angle))
                cx, cy = int(x) + core.ORIGIN, int(y) + core.ORIGIN
                if 0 <= cx < zone.shape[1] and 0 <= cy < zone.shape[0] and not zone[cy, cx]:
                    edge = (x, y)
                    break
            if edge is not None and not zone[int(edge[1]) + core.ORIGIN, int(edge[0]) + core.ORIGIN]:
                break
        self.assertIsNotNone(edge)
        survey.flee(edge, 90.0)
        first = int(console.inputs[0][2:])
        # 最初に走った向きは、30px 先がゾーンの中にならない（ゾーンの外の場所は、どの向きでもよい）
        stick_world = math.radians(first + 90.0 - 90)       # カメラ 90 の時のスティックの向き → 世界の向き
        end = (edge[0] + 30 * math.cos(stick_world), edge[1] - 30 * math.sin(stick_world))
        blocked = survey.straight_safe(edge, end, survey.road.danger)
        others = [survey.straight_safe(edge, (edge[0] + 30 * math.cos(math.radians(a)), edge[1] - 30 * math.sin(math.radians(a))),
                                       survey.road.danger) for a in (0, 90, 180, 270)]
        self.assertTrue(blocked or not any(others), "安全な向きがあるのに、危険な向きから走った")

    def test_bench_is_on_the_ground(self):
        """屋上の地点の後でも、ベンチのポケモンセンターに着いたら地上の扱いに戻す（着いた所を確かめられない間は、屋上のまま）。"""
        for place, ground in ((True, True), (False, False)):
            survey, _console = self.make([load("field_level.png")])
            survey.on_roof, center = True, survey.bench_center()
            survey.warp = lambda filter_no, row: None
            survey.map_position = lambda place=place, center=center: center if place else None
            if place:
                survey.go_bench_spot()
            else:
                with self.assertRaises(core.StopSurvey):
                    survey.go_bench_spot()
            self.assertEqual(survey.on_roof, not ground)

    def test_broken_rows_are_skipped(self):
        """書いている途中で切れた行があっても、ほかの記録を読んで始める（起動で落ちない）。"""
        place = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(place), True)
        good = [{"id": 3, "outcome": "donut_select"}, {"id": 5, "outcome": "above"}]
        (place / "results.jsonl").write_text(json.dumps(good[0]) + "\n" + '{"id": 4, "outc' + "\n\n" + json.dumps(good[1]) + "\n", encoding="utf-8")
        with mock.patch("builtins.print"):
            survey = core.Survey(Recorder([load("field_level.png")]), results=place)
        self.assertEqual([(row["id"], row["outcome"]) for row in survey.rows], [(3, "donut_select"), (5, "above")])
        with (place / "results.jsonl").open("a", encoding="utf-8") as handle:
            handle.write('{"id": 6, "outc')                          # 最後の行が途中で切れている
        with mock.patch("builtins.print"), mock.patch.object(core.Survey, "write_report", lambda self: None):
            survey.record({"id": 7, "outcome": "above"})
            rows = core.Survey(Recorder([load("field_level.png")]), results=place).rows
        self.assertEqual([row["id"] for row in rows], [3, 5, 7], "切れた行の後に足した行も読める")
        empty = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(empty), True)
        (empty / "results.jsonl").write_bytes(b"")
        with mock.patch("builtins.print"), mock.patch.object(core.Survey, "write_report", lambda self: None):
            core.Survey(Recorder([load("field_level.png")]), results=empty).record({"id": 8, "outcome": "above"})
        self.assertEqual(json.loads((empty / "results.jsonl").read_text(encoding="utf-8"))["id"], 8)
        self.assertFalse((empty / "results.jsonl").read_text(encoding="utf-8").startswith("\n"))

    def test_main_program_reads_the_view_for_roofs(self):
        """調査の起動ファイルも、屋上の経由点を歩くために、視点の向きを読む関数を渡す。"""
        self.assertIn("survey.headings = lambda: fixed_tour.view_headings(survey.console)", (HERE / "run_survey.py").read_text(encoding="utf-8"))

    def test_failed_flee_is_recorded_and_run_continues(self):
        class Trapped(FlowSurvey):
            def flee(self, position, camera):
                raise core.Spotted()

        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(directory), True)
        survey = Trapped(Recorder([load("field_level.png")]), results=directory, limit=1)
        index = survey.untested()[0]
        survey.offered = [index]
        survey.script = {index: "spotted"}
        reason = survey.run()
        self.assertNotIn("離れられない", reason)
        row = survey.rows[-1]
        self.assertEqual((row["id"], row["outcome"], row.get("flee")), (index, "spotted", "failed"))

    def test_spotted_on_the_way_flees_from_where_it_is(self):
        """道の途中で見つかったら、移動先の座標ではなく、今いる所と、その時のカメラで離れる（F067・確認役の指摘）。
        前の地点の歩いた跡は使わない。"""
        class OnTheWay(FlowSurvey):
            def walk(self, goal, start, camera, arrive=None):
                self.trail_at_walk = list(self.last_trail)
                self.here, self.here_camera = (12.0, 34.0), 77.0
                raise core.Spotted()

            def flee(self, position, camera):
                self.fled = (position, camera)

        directory = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(directory), True)
        survey = OnTheWay(Recorder([load("field_level.png")]), results=directory, limit=1)
        survey.script, survey.fled, survey.trail_at_walk = {}, None, None
        survey.last_trail = [[999, 999, 0, 0, 0, 0, 0.7, 0]]          # 前の地点の跡
        index = survey.untested()[0]
        survey.offered = [index]
        survey.run()
        self.assertEqual(survey.fled, ((12.0, 34.0), 77.0))
        self.assertEqual(survey.trail_at_walk, [], "前の地点の跡が残っていない")

class ElevatorTests(unittest.TestCase):
    """エレベーターで屋上へ上がる（F062）。画面は 11/29 の E14 の実機。"""

    def make(self, frames):
        console = frames if isinstance(frames, Recorder) else Recorder(frames)
        survey = core.Survey(console, results=Path(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, str(survey.results), True)
        survey.still_night = lambda: False      # 画面は夜に撮ったもの（本番は朝だけ動く）。エレベーターの動きだけを見る
        return survey, console

    def test_pillar_found_where_it_is(self):
        for name, low, high in (("elevator_far_e14.png", 1180, 1240), ("elevator_near_e14.png", 950, 1150),
                                ("elevator_front_e14.png", 560, 660), ("elevator_roof_e14.png", 280, 380)):
            found = core.elevator_pillar(load(name))
            self.assertIsNotNone(found, name)
            self.assertTrue(low <= found["cx"] <= high, (name, found))
            self.assertFalse(core.on_elevator(found), name)
        for name in ("elevator_examine_e14.png", "elevator_talk_e14.png"):
            self.assertTrue(core.on_elevator(core.elevator_pillar(load(name))), name)
        for name in ("field_level.png", "field_hansam.png", "center_roof_f064.png", "in_range_23.jpg"):
            self.assertIsNone(core.elevator_pillar(load(name)), name)

    def test_ride_turns_walks_and_presses_a_once(self):
        """柱が右なら向き直り、前へ押して台に乗り、柱が掛かって A の表示が出たら A を1回。屋上でフィールドなら pressed。"""
        survey, console = self.make(RideConsole([load("elevator_near_e14.png"), load("elevator_front_e14.png"), load("elevator_examine_e14.png")],
                                                load("map_day.png"), 2.0, load("elevator_roof_e14.png")))
        result, info = survey.ride_elevator()
        self.assertEqual(result, "pressed")
        self.assertEqual(console.inputs, ["R@0", "L@90", "A"])
        self.assertEqual([info["pushes"], info["presses"]], [1, 1])

    def pillar(self, *found):
        """光の柱の読みを、画面の番号ごとに決める（最後のものが続く）。"""
        survey, console = self.make(RideConsole([load("elevator_examine_e14.png")], load("map_day.png"), 2.0, load("elevator_roof_e14.png")))
        left = list(found)

        def read(frame):
            item = left.pop(0) if len(left) > 1 else left[0]
            return None if item is None else {"area": item[0], "cx": item[1], "x0": item[1] - 20, "x1": item[1] + 20, "top": 0, "bottom": 700}
        return survey, console, mock.patch.object(core, "elevator_pillar", read)

    def test_a_is_pressed_beside_the_pillar(self):
        """「調べる」が出ていて、光の柱が近くのほぼ正面なら、その場で押す（11/30 E17: 柱 5793〜19156・中央から 5〜89px で出ていたのに押さずに行き過ぎた）。"""
        for area, cx in ((5793, 680), (11741, 729), (19156, 635), (51206, 640), (core.ELEVATOR_NEAR_AREA, 640 + core.ELEVATOR_NEAR_PX)):
            survey, console, patch = self.pillar((area, cx))
            with patch:
                result, info = survey.ride_elevator()
            self.assertEqual([result, console.inputs, info["pushes"]], ["pressed", ["A"], 0], (area, cx))
            self.assertEqual([info["seen"][0][:2], info["seen"][0][2] >= 0.64], [[area, cx], True])

    def test_a_is_not_pressed_away_from_the_pillar(self):
        """「調べる」が出ていても、光の柱が遠い・横にある時は、別の物かもしれないので押さない。"""
        for area, cx in ((core.ELEVATOR_NEAR_AREA - 1, 640), (51955, 640 + core.ELEVATOR_NEAR_PX + 1), (51955, 640 - core.ELEVATOR_NEAR_PX - 1)):
            survey, console, patch = self.pillar((area, cx))
            with patch, mock.patch.object(survey, "face_pillar", lambda: {"area": area, "cx": cx, "x0": cx, "x1": cx}):
                result, info = survey.ride_elevator()
            self.assertEqual([result, "A" in console.inputs, info["pushes"]], ["no_prompt", False, core.ELEVATOR_PUSHES], (area, cx))
            self.assertEqual(len(info["seen"]), core.ELEVATOR_PUSHES + 1, "押さなかった所の値を残す")

    def test_a_is_not_pressed_while_a_rift_card_is_shown(self):
        """ひずみの札が出ている時の「A 調べる」は、ひずみのもの。光の柱が近くても、エレベーターの操作盤とみなして押さない。"""
        for kind in (rm.KIND_WILD, rm.KIND_BATTLE, rm.KIND_UNKNOWN):
            survey, console, patch = self.pillar((51206, 640))
            with patch, mock.patch.object(core.rm, "card_kind", lambda frame, kind=kind: kind):
                result, info = survey.ride_elevator()
            self.assertEqual([result, "A" in console.inputs, info["pushes"]], ["no_prompt", False, core.ELEVATOR_PUSHES], kind)

    def test_lost_pillar_is_looked_for_again(self):
        """途中で光の柱を見失ったら、視点を回して探し直す（11/30 E17: 12回目の押しの後に見失い、そこで終わっていた）。続けて見失えば終える。"""
        survey, console, patch = self.pillar((2000, 640), (2000, 640), None, None, None, (2000, 640), (9000, 640))
        with patch:
            result, info = survey.ride_elevator()
        self.assertEqual([result, info["turns"], console.inputs[-1]], ["pressed", 2, "A"])
        survey, console, patch = self.pillar((2000, 640), None)
        with patch:
            result, info = survey.ride_elevator()
        self.assertEqual([result, info["turns"], "A" in console.inputs], ["no_pillar", core.ELEVATOR_TURNS, False])
        found = [(2000, 640)]
        for _ in range(9):
            found += [None, None, (2000, 640)]           # 見失う → 1回回して見つかる
        survey, console, patch = self.pillar(*found)
        with patch:
            result, info = survey.ride_elevator()
        self.assertEqual([result, info["turns"]], ["no_pillar", core.ELEVATOR_LOSSES], "見失ってばかりなら、決まった回数で終える")

    def test_panel_is_approached_without_pressing_a(self):
        """操作盤の前まで行くだけの時は A を押さない。押す回数の上限は、続けて呼んでも合わせて数える。"""
        survey, console = self.make([load("elevator_near_e14.png"), load("elevator_front_e14.png"), load("elevator_examine_e14.png")])
        info = {"turns": 0, "pushes": 0, "seen": []}
        self.assertEqual(survey.approach_panel(info), "ready")
        self.assertEqual([console.inputs, info["pushes"], len(info["seen"])], [["R@0", "L@90"], 1, 1])
        survey, console = self.make([load("elevator_front_e14.png")])
        info = {"turns": 0, "pushes": core.ELEVATOR_PUSHES - 2, "seen": []}
        self.assertEqual([survey.approach_panel(info), console.inputs.count("L@90"), survey.approach_panel(info), console.inputs.count("L@90")],
                         ["no_prompt", 2, "no_prompt", 2])
        survey, console = self.make([load("field_level.png")])
        self.assertEqual(survey.approach_panel({"turns": 0, "pushes": 0, "seen": []}), "no_pillar")
        survey, console = self.make([load("field_level.png")])
        states = ["ready", "no_prompt"]
        survey.approach_panel, survey.wait_ride = (lambda info: states.pop(0)), (lambda: "none")
        result, info = survey.ride_elevator()
        self.assertEqual([result, info["presses"], console.inputs], ["no_ride", 1, ["A"]], "1回押したが上がらず、次は表示が出ない")

    def test_ride_that_takes_some_seconds_is_not_a_dialog(self):
        """上がっている間（フィールドではない画面）は、何も押さずに待つ。17回目は 1.5 秒で会話とみなし、上がれた回も失敗にした。"""
        for seconds in (1.0, 4.0, 8.0):
            survey, console = self.make(RideConsole([load("elevator_front_e14.png"), load("elevator_examine_e14.png")],
                                                    load("map_day.png"), seconds, load("elevator_roof_e14.png")))
            self.assertEqual(survey.ride_elevator()[0], "pressed")
            self.assertNotIn("B", console.inputs)

    def test_dialog_after_a_closes_with_b_only(self):
        """A の後に会話・選択肢の画面のままなら B だけで閉じる（話しかけて勝負を受けない）。"""
        survey, console = self.make([load("elevator_front_e14.png"), load("elevator_examine_e14.png"),
                                     load("map_day.png"), load("field_level.png")])
        result, _info = survey.ride_elevator()
        self.assertEqual(result, "dialog")
        self.assertEqual(console.inputs.count("A"), 1)
        self.assertEqual(console.inputs[-1], "B")

    def test_screen_that_does_not_change_after_a(self):
        """「調べる」で A を押しても画面が変わらない時は、決まった回数だけで止める。"""
        survey, console = self.make([load("elevator_front_e14.png"), load("elevator_examine_e14.png")])
        result, info = survey.ride_elevator()
        self.assertEqual([result, console.inputs.count("A"), info["presses"]], ["no_ride", core.ELEVATOR_PRESSES, core.ELEVATOR_PRESSES])
        self.assertEqual(len(info["seen"]), core.ELEVATOR_PRESSES)

    def test_a_person_is_not_talked_to(self):
        """台の上で横の人に向いている時（「A 話しかける」）は押さない。"""
        survey, console = self.make([load("elevator_front_e14.png"), load("elevator_talk_e14.png")])
        result, _info = survey.ride_elevator()
        self.assertEqual(result, "no_prompt")
        self.assertNotIn("A", console.inputs)

    def test_examine_is_told_from_other_prompts(self):
        """「調べる」だけを見分ける（話しかける・座る・ふれあう・A の表示が無い画面では違う）。"""
        for name in ("elevator_examine_e14.png", "in_range_full.png", "in_range_23.jpg", "prompt_roof_101.jpg"):
            self.assertTrue(core.examine_prompt(load(name)), (name, core.examine_score(load(name))))
        for name in ("elevator_talk_e14.png", "prompt_sit_84.jpg", "prompt_pet_131.jpg", "prompt_talk_111.jpg", "field_level.png", "elevator_front_e14.png"):
            self.assertFalse(core.examine_prompt(load(name)), (name, core.examine_score(load(name))))

    def test_no_pillar_gives_up_after_looking_around(self):
        survey, console = self.make([load("field_level.png")])
        result, info = survey.ride_elevator()
        self.assertEqual(result, "no_pillar")
        self.assertEqual(console.inputs, ["R@0"] * 8)
        self.assertNotIn("A", console.inputs)

    def test_no_prompt_does_not_press_a(self):
        """台へ向かって押しても A の表示が出なければ押さない（決まった回数で止める）。"""
        survey, console = self.make([load("elevator_front_e14.png")])
        result, info = survey.ride_elevator()
        self.assertEqual(result, "no_prompt")
        self.assertNotIn("A", console.inputs)
        self.assertEqual(info["pushes"], core.ELEVATOR_PUSHES)


class LadderWorld(Recorder):
    """はしごの模擬（F098）: near 回押して寄ると「のぼる」が出る。A でつかまり（grab）、ups 回上を押すと登り切る。"""

    def __init__(self, near=0, grab=True, ups=5):
        super().__init__([])
        self.near, self.grab, self.ups, self.state = near, grab, ups, "roof"
        self.images = {"roof": load("field_level.png"), "foot": load("climb_e14.jpg"), "climb": load("climb_up_e17.jpg"), "top": load("field_level.png")}

    def frame(self):
        return self.images["foot" if self.state == "roof" and self.near <= 0 else self.state].copy()

    def press(self, name, ms=150):
        super().press(name, ms)
        if name == "A" and self.state == "roof" and self.grab:
            self.state = "climb"

    def stick(self, side, angle, ms, mag=1.0):
        super().stick(side, angle, ms, mag)
        if side == "L" and self.state == "climb":
            self.ups -= 1
            self.state = "climb" if self.ups > 0 else "top"
        elif side == "L":
            self.near -= 1


class LadderTests(unittest.TestCase):
    """屋上のはしごの「A のぼる」（12/1 21:03 ユーザー許可・F098）。"""

    def make(self, **kwargs):
        world = LadderWorld(**kwargs)
        survey = core.Survey(world, results=Path(tempfile.mkdtemp()), limit=1)
        self.addCleanup(shutil.rmtree, str(survey.results), True)
        survey.here_camera, survey.turned = 60.0, False
        return survey, world

    def test_climbs(self):
        """「のぼる」が出ていれば A を1回、出ていなければ、はしごの方へ少し寄って L で視点を合わせる。登り切るまで上を短く押す。登った後の視点は分からないものとする。"""
        for near, start in ((0, []), (1, ["L@120", "L"]), (3, ["L@120", "L", "L@90", "L", "L@90", "L"])):
            survey, world = self.make(near=near)
            self.assertEqual(survey.climb_ladder(90.0), "climbed")
            self.assertEqual([world.inputs, survey.turned], [start + ["A"] + ["L@90"] * 5, True], near)

    def test_does_not_press_a_without_the_prompt(self):
        """「のぼる」が出なければ、決まった回数で終える（A は押さない）。"""
        survey, world = self.make(near=99)
        self.assertEqual(survey.climb_ladder(90.0), "no_ladder")
        self.assertEqual([world.inputs.count("A"), len([i for i in world.inputs if i.startswith("L@")])], [0, core.LADDER_NUDGES])
        self.assertFalse(survey.turned)

    def test_not_grabbed_or_never_at_the_top(self):
        """つかまらなければ、上を押さない（屋根を歩いて落ちる）。登り切らなければ、決まった回数で終える。"""
        survey, world = self.make(grab=False)
        self.assertEqual([survey.climb_ladder(90.0), world.inputs], ["ladder_stuck", ["A"]])
        survey, world = self.make(grab=False)                    # 1枚目だけフィールドではないように見える
        frame, shots = world.frame, []
        world.frame = lambda: shots.append(1) or (world.images["climb"].copy() if world.inputs == ["A"] and len(shots) == 2 else frame())
        self.assertEqual([survey.climb_ladder(90.0), world.inputs], ["ladder_stuck", ["A"]])
        survey, world = self.make(ups=10 ** 6)
        self.assertEqual([survey.climb_ladder(90.0), world.inputs.count("L@90")], ["ladder_stuck", core.LADDER_PUSHES])

    def test_interruptions(self):
        """「のぼる」を待つ間・寄った後の、見つかった・夜はそのまま知らせる（A は押さない）。"""
        for calls, sent in (([core.Spotted()], []), ([None, core.NightFell()], ["L@120"])):
            survey, world = self.make(near=99)
            survey.guard = mock.Mock(side_effect=calls)
            with self.assertRaises(type(calls[-1])):
                survey.climb_ladder(90.0)
            self.assertEqual(world.inputs, sent, "すぐに止まる")


class GlideWorld(Recorder):
    """グライドの模擬（F098）: landing 枚の間はフィールドではない画面。"""

    def __init__(self, landing=0, ready=True, able=True):
        super().__init__([])
        self.landing, self.ready, self.able = landing, ready, able
        self.images = [load("field_level.png"), load("climb_up_e17.jpg")]

    def frame(self):
        if "glide" in [i[0] for i in self.inputs] and self.landing > 0:
            self.landing -= 1
            return self.images[1].copy()
        return self.images[0].copy()

    def can_glide(self):
        return self.able

    def rotom_glide(self, direction, **times):
        self.inputs.append(("glide", direction, times))
        return self.ready


class GlideTests(unittest.TestCase):
    """屋上の縁から、ZA_ROTOM_GLIDE で隣の建物へ渡る（12/1 ユーザー許可・F098）。"""
    LAND = [[0, 0], [10, 0], [10, 10], [0, 10]]
    SENT = ["L@168", "L", ("glide", 90.0, core.GLIDE)]

    def make(self, place=(5.0, 5.0), camera=60.0, **kwargs):
        world = GlideWorld(**kwargs)
        survey = core.Survey(world, results=Path(tempfile.mkdtemp()), limit=1)
        self.addCleanup(shutil.rmtree, str(survey.results), True)
        survey.headings, survey.map_twice, survey.guard, survey.turned = (lambda: (None, camera)), (lambda: place), mock.Mock(), False
        survey.here_camera = 999.0
        return survey, world

    def test_glides_to_the_next_building(self):
        """飛ぶ向きへ少し歩き、L で視点を合わせてから、dir=90 で呼ぶ。範囲の中に着けば landed。視点は飛ぶ向き。"""
        for place, want in (((5.0, 5.0), "landed"), ((10.0, 10.0), "landed"), ((10.5, 5.0), "not_over"), ((5.0, -0.5), "not_over"), (None, "not_over")):
            survey, world = self.make(place=place)
            self.assertEqual(survey.glide_over(138.0, self.LAND), (want, place))
            self.assertEqual([world.inputs, survey.here_camera, survey.turned], [self.SENT, 138.0, True])
        survey, world = self.make()
        survey.glide_over(498.0, [[0, 0], [10, 0], [0, 10]])
        self.assertEqual([world.inputs[0], survey.here_camera], ["L@168", 138.0])
        self.assertEqual([core.GLIDE, core.GLIDE_SETTLE], [{"a_count": 20, "a_duration": 0.05, "a_interval": 0.05, "a_wait": 1.2}, 2.0])

    def test_not_available(self):
        """視点の向きを読めない・関数を読み出せない時は、縁へ歩く前にやめる。人・いすなどの A の表示が出ている時は、連打しない。"""
        for kwargs in ({"camera": None}, {"able": False}):
            survey, world = self.make(**kwargs)
            self.assertEqual([survey.glide_over(138.0, self.LAND), world.inputs], [("no_glide", None), []])
        survey, world = self.make()
        survey.headings = None
        self.assertEqual([survey.glide_over(138.0, self.LAND), world.inputs], [("no_glide", None), []])
        survey, world = self.make()
        with mock.patch.object(GlideWorld, "can_glide", None):
            survey.console = Recorder([load("field_level.png")])               # グライドの無い接続
            self.assertEqual(survey.glide_over(138.0, self.LAND), ("no_glide", None))
        survey, world = self.make()
        reads = [(None, None), (None, 60.0)]                                   # 向きは、1回読めなくてもやり直す
        survey.headings = lambda: reads.pop(0)
        self.assertEqual([survey.glide_over(138.0, self.LAND)[0], world.inputs, reads], ["landed", self.SENT, []])
        survey, world = self.make(ready=False)
        self.assertEqual([survey.glide_over(138.0, self.LAND), world.inputs], [("no_glide", None), self.SENT])
        for value, flown in ((0.85, False), (0.84, True)):
            survey, world = self.make()
            with mock.patch.object(core, "door_score", lambda frame, value=value: value):
                self.assertEqual([survey.glide_over(138.0, self.LAND)[0], world.inputs], ["landed" if flown else "no_glide", self.SENT if flown else self.SENT[:2]])
        self.assertEqual(core.DOOR_SCORE, 0.85)

    def test_area(self):
        """範囲は、縁も中とみる。"""
        for place, inside in (((5, 5), True), ((0, 0), True), ((10, 3.5), True), ((10.2, 5), False), ((-0.1, 5), False)):
            self.assertIs(core.in_area(self.LAND, place), inside, place)

    def test_waits_for_the_landing(self):
        """手順の後、着地して軒からよじ登り終わるまで、決まった長さを待ってから位置を読む（その間もフィールドの画面。12/2 E15）。フィールドの画面でなければ、決まった回数まで待つ。戻らなければ（連打で会話などになった）、B だけで閉じ、それでも戻らなければ会話として知らせる。"""
        for landing in (0, 3):
            survey, world = self.make(landing=landing)
            clock = []
            survey.map_twice = lambda world=world, clock=clock: clock.append(world.clock) or (5.0, 5.0)
            self.assertEqual(survey.glide_over(138.0, self.LAND)[0], "landed")
            self.assertAlmostEqual(clock[0], 0.25 + 0.4 + 0.12 + 0.8 + core.GLIDE_SETTLE + 0.5 * landing)
            self.assertEqual(world.inputs, self.SENT)
        survey, world = self.make(landing=core.GLIDE_WAITS + 3)
        self.assertEqual([survey.glide_over(138.0, self.LAND)[0], world.inputs], ["landed", self.SENT + ["B"] * 3])
        survey, world = self.make(landing=10 ** 6)
        guard, survey.map_twice = core.Survey.guard, mock.Mock(side_effect=AssertionError("位置を読んだ"))
        survey.guard = lambda frame: guard(survey, frame)
        with self.assertRaises(core.Conversation):
            survey.glide_over(138.0, self.LAND)
        self.assertEqual([world.inputs[:3], set(world.inputs[3:])], [self.SENT, {"B"}], "A は押さない")

    def test_interruptions(self):
        """見つかった・夜・会話は、その場ですぐに知らせる（飛ぶ前なら、飛ばない）。"""
        for count, sent in ((0, []), (1, self.SENT[:1]), (2, self.SENT[:2]), (3, self.SENT)):
            survey, world = self.make()
            survey.guard = mock.Mock(side_effect=[None] * count + [core.Spotted()])
            with self.assertRaises(core.Spotted):
                survey.glide_over(138.0, self.LAND)
            self.assertEqual(world.inputs, sent, count)


class ElevatorFlowTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.console = Recorder([load("field_level.png")])

    def make(self, ride):
        class Riding(FlowSurvey):
            def ride_elevator(self):
                self.rides += 1
                return ride, {"turns": 0, "pushes": 1}

            def finish(self, index, position):
                self.finished.append(tuple(position))
                return "donut_select", 12, 0

        survey = Riding(self.console, results=self.dir, limit=1)
        survey.script, survey.rides, survey.finished = {}, 0, []
        return survey

    def test_elevator_then_star_on_roof(self):
        """屋上の地点は、エレベーターまで歩いて（6m まで）上がり、上がった所から☆を探す。地上の道で地点へは歩かない。"""
        survey = self.make("pressed")
        index = survey.untested()[0]
        survey.offered = [index]
        survey.assists = {index: {"via": [[10.0, 20.0]], "elevator": [-104, 276]}}
        survey.run()
        self.assertEqual(survey.goals[0], ((10.0, 20.0), core.VIA_PX))
        self.assertEqual(survey.goals[1][0], (-104.0, 276.0))
        self.assertTrue(core.VIA_PX <= survey.goals[1][1] <= core.ARRIVE_PX, survey.goals[1])
        self.assertEqual(len(survey.goals), 2)
        self.assertEqual(survey.rides, 1)
        self.assertEqual(survey.finished, [(-104.0, 276.0)])
        row = survey.rows[-1]
        self.assertEqual(row["outcome"], "donut_select")
        self.assertEqual(row["elevator"]["result"], "pressed")

    def test_ladder_on_the_roof(self):
        """屋上の経由点 → はしご → 登った上の経由点 → ☆を探す。どこかで行けなければ、☆へは歩かない（落ちる）。途中で A の表示が出たら、そこから。"""
        def run(assist, walks, ladder="climbed", place=(-88.0, 250.0)):
            survey = self.make("pressed")
            index = survey.untested()[0]
            survey.offered, steps = [index], []
            survey.assists = {index: dict({"elevator": [-104, 276]}, **assist)}
            survey.walk_roof = lambda points: steps.append(points) or walks.pop(0)
            survey.climb_ladder = lambda heading: steps.append(heading) or ladder
            survey.map_twice = lambda: place
            survey.run()
            return survey, steps, survey.rows[-1]
        full = {"roof": [[1.0, 2.0]], "ladder": 85, "top": [[3.0, 4.0]]}
        survey, steps, row = run(full, [("near", (1.0, 2.0)), ("near", (3.0, 4.0))])
        self.assertEqual([steps, survey.finished, row["outcome"]], [[[[1.0, 2.0]], 85.0, [[3.0, 4.0]]], [(3.0, 4.0)], "donut_select"])
        self.assertEqual([row["elevator"][key] for key in ("roof", "ladder", "top")], ["near", "climbed", "near"])
        for state in ("near", "arrived"):
            survey, steps, row = run(full, [("near", (1.0, 2.0)), (state, (3.0, 4.0))])
            self.assertEqual([row["walk"], survey.finished, row["outcome"]], [state, [(3.0, 4.0)], "donut_select"])
        survey, steps, row = run({"roof": [[1.0, 2.0]], "ladder": 85}, [("near", (1.0, 2.0))])
        self.assertEqual([steps, survey.finished], [[[[1.0, 2.0]], 85.0], [(-88.0, 250.0)]], "登った所から☆を探す")
        survey, steps, row = run({"roof": [[1.0, 2.0]], "ladder": 85}, [("near", (1.0, 2.0))], place=None)
        self.assertEqual(survey.finished, [(1.0, 2.0)], "登った所を読めなければ、はしごの足元の位置")
        for ladder in ("no_ladder", "ladder_stuck"):
            survey, steps, row = run(full, [("near", (1.0, 2.0))], ladder=ladder)
            self.assertEqual([survey.finished, row["elevator"]["ladder"], row["outcome"]], [[], ladder, "elevator_failed"])
        for state in ("blocked", "unknown"):
            survey, steps, row = run(full, [("near", (1.0, 2.0)), (state, (2.0, 2.0))])
            self.assertEqual([survey.finished, row["elevator"]["top"], row["outcome"]], [[], state, "elevator_failed"])
            survey, steps, row = run(full, [(state, (2.0, 2.0))])
            self.assertEqual([survey.finished, steps], [[], [[[1.0, 2.0]]]], "はしごへ行けなければ、登らない")
        survey, steps, row = run({"roof": [[1.0, 2.0]]}, [("near", (1.0, 2.0))])
        self.assertEqual(steps, [[[1.0, 2.0]]], "はしごの無い地点では登らない")

    def test_glide_on_the_roof(self):
        """屋上の経由点 → グライドで隣の建物 → その先の経由点（→ はしご → 上の経由点）→ ☆を探す。渡れなければ、☆へは歩かない。"""
        def run(assist, walks, glide=("landed", (3.0, 3.0)), ladder="climbed"):
            survey = self.make("pressed")
            index = survey.untested()[0]
            survey.offered, steps = [index], []
            survey.assists = {index: dict({"elevator": [-104, 276], "roof": [[1.0, 2.0]], "glide": 138, "land": [[0, 0], [9, 0], [9, 9]]}, **assist)}
            survey.walk_roof = lambda points: steps.append(points) or walks.pop(0)
            survey.glide_over = lambda heading, land: steps.append((heading, land)) or glide
            survey.climb_ladder = lambda heading: steps.append(heading) or ladder
            survey.map_twice = lambda: None
            survey.run()
            return survey, steps, survey.rows[-1]
        near, flown, over = ("near", (1.0, 2.0)), (138.0, [[0, 0], [9, 0], [9, 9]]), [[4.0, 5.0]]
        survey, steps, row = run({"over": over}, [near, ("near", (4.0, 5.0))])
        self.assertEqual([steps, survey.finished, row["outcome"]], [[[[1.0, 2.0]], flown, over], [(4.0, 5.0)], "donut_select"])
        self.assertEqual([row["elevator"][key] for key in ("roof", "glide", "over")], ["near", "landed", "near"])
        survey, steps, row = run({}, [near])
        self.assertEqual([steps, survey.finished], [[[[1.0, 2.0]], flown], [(3.0, 3.0)]], "その先の点が無ければ、着いた所から")
        survey, steps, row = run({"over": over, "ladder": 59, "top": [[6.0, 7.0]]}, [near, ("near", (4.0, 5.0)), ("near", (6.0, 7.0))])
        self.assertEqual([steps, survey.finished], [[[[1.0, 2.0]], flown, over, 59.0, [[6.0, 7.0]]], [(6.0, 7.0)]], "渡った先のはしご")
        for glide in (("not_over", (2.0, 8.0)), ("not_over", None), ("no_glide", None)):
            survey, steps, row = run({"over": over}, [near], glide=glide)
            self.assertEqual([steps, survey.finished, row["elevator"]["glide"], row["outcome"]], [[[[1.0, 2.0]], flown], [], glide[0], "elevator_failed"])
        survey, steps, row = run({"over": over}, [near, ("arrived", (3.5, 4.0))])
        self.assertEqual([row["walk"], survey.finished, row["outcome"]], ["arrived", [(3.5, 4.0)], "donut_select"])
        for state in ("blocked", "unknown"):
            survey, steps, row = run({"over": over, "ladder": 59}, [near, (state, (3.5, 4.0))])
            self.assertEqual([survey.finished, len(steps), row["elevator"]["over"], row["outcome"]], [[], 3, state, "elevator_failed"])
            survey, steps, row = run({"over": over}, [(state, (1.0, 1.0))])
            self.assertEqual([survey.finished, steps], [[], [[[1.0, 2.0]]]], "飛び出す所へ行けなければ、飛ばない")

    ROOF = [[-20.0, 0.0], [-20.0, -24.0], [4.0, -24.0]]                  # コの字の屋上を、西の棟 → 北の棟へ

    def roof_survey(self, rift=(500.0, 500.0), walls=(), off=0.0, camera=130.0):
        world = PillarWorld((0.0, 0.0), rift, walls, camera=camera, reach=1.5, speed=5.15)
        survey = self.make("pressed")
        survey.console, survey.seen, survey.on_roof = world, [], True

        def map_position():
            survey.seen.append((world.x, world.y))
            return (float(round(world.x)), float(round(world.y)))
        survey.map_position = map_position
        survey.headings = lambda: (None, (world.camera + off) % 360)
        return survey, world

    def test_roof_is_walked_by_way_points(self):
        """屋上の経由点を順に、短く（6px まで）歩く。視点の向きの読みが 9° ずれていても、中庭（コの字の内側）へ入らない。"""
        for off in (0.0, 9.0, -9.0):
            survey, world = self.roof_survey(off=off)
            state, place = survey.walk_roof(self.ROOF)
            self.assertEqual(state, "near", off)
            self.assertLessEqual(math.hypot(place[0] - 4.0, place[1] + 24.0), core.ROOF_NEAR_PX)
            self.assertTrue(all(not (-16.0 < x < 8.0 and -20.0 < y < -4.0) for x, y in survey.seen), off)
            self.assertLessEqual(max(ms for _angle, ms, _px in world.shifts), core.ROOF_STEP_PX * core.ROOF_MS_PER_PX)
            self.assertLessEqual(len(world.shifts), 18)
            self.assertEqual(len(survey.seen), len(world.shifts) + 1, "押すたびに地図で位置を読む")
        for off in (25.0, -25.0):
            survey, _world = self.roof_survey(off=off)
            self.assertEqual(survey.walk_roof([[-30.0, 0.0]])[0], "near")
            self.assertLessEqual(max(abs(y) for _x, y in survey.seen), 4.0, "動いた向きで、視点の向きを直していく（直さないと 5.6px ずれる）")

    def test_roof_walk_ends(self):
        """途中で A の表示が出たらそこで止まる。止められたら・位置や視点の向きを読めなければ、歩き続けない。見つかった時は例外のまま。"""
        survey, world = self.roof_survey(rift=(-20.0, -12.0))
        self.assertEqual(survey.walk_roof(self.ROOF)[0], "arrived")
        self.assertLess(len(world.shifts), 8)
        survey, world = self.roof_survey(walls=[(-12.0, -5.0, -10.0, 5.0)])
        state, place = survey.walk_roof(self.ROOF)
        self.assertEqual(state, "blocked")
        self.assertLessEqual(len(world.shifts), 2 + core.ROOF_IDLE)
        self.assertGreater(place[0], -11.0)
        survey, world = self.roof_survey()
        survey.headings = lambda: (90.0, None)
        self.assertEqual([survey.walk_roof(self.ROOF)[0], world.shifts], ["unknown", []])
        survey, world = self.roof_survey()
        survey.headings = None
        self.assertEqual([survey.walk_roof(self.ROOF)[0], world.shifts], ["unknown", []])
        survey, world = self.roof_survey()
        survey.map_position = lambda: None
        self.assertEqual([survey.walk_roof(self.ROOF), world.shifts], [("unknown", None), []])
        survey, world = self.roof_survey()
        places = [(0.0, 0.0), None, None]
        survey.map_position = lambda: places.pop(0)
        self.assertEqual([survey.walk_roof(self.ROOF), len(world.shifts)], [("unknown", (0.0, 0.0)), 1])
        survey, world = self.roof_survey()                               # 歩いている途中も、1回読めないだけならやり直す
        real, broken = survey.map_position, [False, True]
        survey.map_position = lambda: None if broken and broken.pop(0) else real()
        self.assertEqual([survey.walk_roof(self.ROOF)[0], broken], ["near", []])
        survey, world = self.roof_survey()                               # 歩いている途中に、見つかっていて地図が開かない
        real, opened, survey.guard = survey.map_position, [True, False], lambda frame: None

        def position():
            if not opened.pop(0):
                raise core.Conversation()
            return real()
        survey.map_position = position
        with mock.patch.object(core.rm, "is_spotted", lambda frame: True), self.assertRaises(core.Spotted):
            survey.walk_roof(self.ROOF)
        for calls, count in (([None, core.Spotted()], 1), ([core.Spotted()], 0)):      # 押した後 / 視点を回した後（押す前）
            survey, world = self.roof_survey()
            survey.guard = mock.Mock(side_effect=calls)
            with self.assertRaises(core.Spotted):
                survey.walk_roof(self.ROOF)
            self.assertEqual([len(world.shifts), survey.here is not None, round(survey.here_camera)], [count, True, round(world.camera)])
        survey, world = self.roof_survey()
        world.speed = 0.7                                                # ほとんど進まない（押す回数の上限で止まる）
        with mock.patch.object(core, "ROOF_IDLE", 99):
            self.assertEqual(survey.walk_roof(self.ROOF)[0], "blocked")
        self.assertEqual(len(world.shifts), core.ROOF_PUSHES)

    def test_precise_walk_keeps_the_record(self):
        """狭い所の歩き: 点ごとに書いた距離まで寄り、押した入力・歩いた跡・着いた点の数・視点の向きを返す。"""
        survey, world = self.roof_survey(off=9.0)
        state, place, camera, inputs, trail, done = survey.walk_precise([[-12.0, 0.0, 4.0], [-12.0, -14.0, 2.5]], camera=77.0)
        self.assertEqual([state, done, len(inputs), len(trail)], ["near", 2, len(world.shifts), len(world.shifts)])
        self.assertLessEqual(math.hypot(place[0] + 12.0, place[1] + 14.0), 2.5)
        self.assertEqual(trail[-1][:2], [int(place[0]), int(place[1])])
        self.assertTrue(all(step[1] <= core.ROOF_STEP_PX * core.ROOF_MS_PER_PX and step[2] is False for step in inputs))
        self.assertLess(abs((camera - world.camera + 180) % 360 - 180), 9.0, "動いた向きで直した視点の向き")
        survey, world = self.roof_survey()                               # 着いたとする距離は、点ごとに書いたもの（屋上の 2.5 ではない）
        self.assertEqual([survey.walk_precise([[-5.0, 0.0, 6.0]])[0], world.shifts], ["near", []])
        for point, near in (([-9.0, 0.0], core.ROOF_NEAR_PX), ([-9.0, 0.0, 1.0], 1.0)):      # 屋上の点も、3つ目があれば、それを着いたとする距離にする（はしごの足元）
            survey, world = self.roof_survey()
            seen, walk = [], survey.walk_precise
            survey.walk_precise = lambda points, camera=None, seen=seen, walk=walk: seen.append(points) or walk(points, camera)
            self.assertEqual([survey.walk_roof([point])[0], seen], ["near", [[(-9.0, 0.0, near)]]])
        survey, world = self.roof_survey()
        self.assertEqual([survey.walk_precise([[-2.2, 0.0, 1.5]])[0], len(world.shifts) >= 1], ["near", True])
        survey, world = self.roof_survey(walls=[(-14.0, -9.0, -10.0, -7.0)])          # 2つ目の点の手前に壁
        state, place, camera, inputs, trail, done = survey.walk_precise([[-12.0, 0.0, 4.0], [-12.0, -14.0, 2.5]])
        self.assertEqual([state, done], ["blocked", 1])
        self.assertGreater(place[1], -8.0)
        self.assertTrue(survey.turned)
        survey, world = self.roof_survey()
        survey.headings = lambda: (None, None)
        self.assertEqual(survey.walk_precise([[-12.0, 0.0, 4.0]], camera=77.0)[2:], (77.0, [], [], 0))

    def test_spotted_in_a_narrow_place_uses_the_present_place_and_view(self):
        """狭い所の途中で見つかったら、今の位置・今の視点の向き・来た道（狭い所へ来るまでの跡と、狭い所の跡）で離れる。
        前は、狭い所へ入る前の位置と、回す前の視点の向きで走った（確認役 12/1 18:20・向きが 150° ほどずれる）。"""
        survey, world = self.roof_survey(off=9.0)
        survey.on_roof, survey.here, survey.here_camera, survey.last_trail, calls = False, (99.0, 99.0), 5.0, [[3, 3, 0, 1.0, 0, 0, 1.0, 0]], []
        survey.guard, survey.straight_safe = lambda frame: calls.append(1), lambda a, b, mask=None: True
        self.assertEqual(survey.walk_precise([[-12.0, 0.0, 2.5]], camera=5.0)[0], "near")
        self.assertLessEqual(math.hypot(survey.here[0] + 12.0, survey.here[1]), 2.5)
        self.assertLess(abs((survey.here_camera - world.camera + 180) % 360 - 180), 9.0)
        self.assertEqual(survey.last_trail[0][:2], [3, 3])
        self.assertEqual(len(survey.last_trail), 1 + len(world.shifts))
        survey, world = self.roof_survey()                               # 1回押した所で見つかった
        survey.on_roof, survey.here, survey.here_camera, survey.last_trail = False, (99.0, 99.0), 5.0, []
        survey.guard, survey.straight_safe = mock.Mock(side_effect=[None, None, core.Spotted()]), lambda a, b, mask=None: True
        with self.assertRaises(core.Spotted):
            survey.walk_precise([[-12.0, 0.0, 2.5]], camera=5.0)
        self.assertLessEqual(math.hypot(survey.here[0] + core.ROOF_STEP_PX, survey.here[1]), 2.0, "押した後に読んだ位置")
        self.assertEqual([round(survey.here_camera), len(survey.last_trail)], [round(world.camera), 1])
        survey, world = self.roof_survey()                               # 押す前でも、回した後の向き・地図の位置になっている
        survey.on_roof, survey.here, survey.here_camera = False, (99.0, 99.0), 5.0
        survey.walk_precise([[0.5, 0.0, 2.5]], camera=5.0)
        self.assertEqual([survey.here, round(survey.here_camera), world.shifts], [(0.0, 0.0), round(world.camera), []])

    def test_spotted_while_the_map_is_opened(self):
        """見つかっていて地図が開かない時は、会話ではなく、見つかったとする（離れる）。"""
        for spotted, error in ((True, core.Spotted), (False, core.Conversation)):
            survey, _world = self.roof_survey()
            survey.map_position = mock.Mock(side_effect=core.Conversation())
            with mock.patch.object(core.rm, "is_spotted", lambda frame: spotted), self.assertRaises(error):
                survey.walk_precise([[-12.0, 0.0, 2.5]])
        survey, _world = self.roof_survey()                              # 位置・向きは、1回読めなくてもやり直す
        places, views = [None, (0.0, 0.0)], [(None, None), (None, 130.0)]
        survey.map_position, survey.headings = lambda: places.pop(0), lambda: views.pop(0)
        self.assertEqual([survey.walk_precise([[0.5, 0.0, 2.5]])[0], places, views], ["near", [], []])

    def test_narrow_walk_does_not_go_toward_zones(self):
        """狭い所でも、ゾーン・危険な場所へまっすぐ向かう時や、最初の点から離れた所にいる時は歩かない（屋上は今までどおり）。"""
        for on_roof, safe, start, state in ((False, True, -12.0, "near"), (False, False, -12.0, "blocked"), (True, False, -12.0, "near"),
                                            (False, True, -17.0, "blocked"), (True, True, -17.0, "near")):
            survey, world = self.roof_survey()
            survey.on_roof, asked = on_roof, []
            survey.straight_safe = lambda a, b, mask=None: asked.append((a, b, mask is survey.watched())) or safe
            self.assertEqual(survey.walk_precise([[start, 0.0, 2.5]])[0], state, (on_roof, safe, start))
            self.assertEqual(bool(world.shifts), state == "near")
            self.assertEqual(bool(asked), not on_roof and start == -12.0)
            if asked:
                self.assertEqual(asked[0], ((0.0, 0.0), (-12.0, 0.0), True))
        survey, world = self.roof_survey()                               # 途中からゾーンへ向かうことになった時も、そこで止まる
        survey.on_roof, answers = False, [True, False]
        survey.straight_safe = lambda a, b, mask=None: answers.pop(0)
        self.assertEqual([survey.walk_precise([[-12.0, 0.0, 2.5]])[0], len(world.shifts), answers], ["blocked", 1, []])

    def test_railing_is_vaulted_with_one_push(self):
        """手すりを乗り越える点（4つ目に長さがある）は、距離に関わらず、その長さで1回押す。押した先（点の先）がゾーンのそばなら押さない。越えなければ、決まった回数で止まる。"""
        survey, world = self.roof_survey()
        state, place, _camera, inputs, _trail, done = survey.walk_precise([[-9.0, 0.0, 3.0, 2200], [-9.0, -6.0, 2.5]])
        self.assertEqual([state, done, inputs[0]], ["near", 2, [180.0, 2200, False]])
        self.assertLessEqual(max(step[1] for step in inputs[1:]), core.ROOF_STEP_PX * core.ROOF_MS_PER_PX, "次の点からは、短く歩く")
        survey, world = self.roof_survey()
        survey.on_roof, asked = False, []
        survey.straight_safe = lambda a, b, mask=None: asked.append((a, b)) or False
        self.assertEqual([survey.walk_precise([[-9.0, 0.0, 3.0, 2200]])[0], world.shifts], ["blocked", []])
        self.assertAlmostEqual(asked[0][1][0], -2200 / core.ROOF_MS_PER_PX, delta=0.1, msg="点（-9）の先、押した先まで見る")
        survey, world = self.roof_survey()
        survey.on_roof, asked = False, []
        survey.straight_safe = lambda a, b, mask=None: asked.append((a, b)) or False
        survey.walk_precise([[-9.0, 0.0, 3.0, 1000]])
        self.assertAlmostEqual(asked[0][1][0], -9.0, delta=0.1, msg="短い押しでも、点までは見る")
        survey, world = self.roof_survey(walls=[(-5.0, -5.0, -3.0, 5.0)])
        state, place, _camera, inputs, _trail, done = survey.walk_precise([[-9.0, 0.0, 3.0, 2200]])
        self.assertEqual([state, done, {step[1] for step in inputs}], ["blocked", 0, {2200}])
        self.assertLessEqual(len(inputs), 1 + core.ROOF_IDLE)
        survey, world = self.roof_survey()
        seen, walk = [], survey.walk_precise
        survey.walk_precise = lambda points, camera=None: seen.append(points) or walk(points, camera)
        survey.walk_roof([[-9.0, 0.0, 3.0, 2200]])
        self.assertEqual(seen, [[(-9.0, 0.0, 3.0, 2200)]], "屋上の点でも使える")

    def test_roof_way_points_then_the_star(self):
        """経由点がある屋上の地点は、上がった後に経由点を歩いてから☆を探す。経由点まで行けなければ☆へは歩かない（中庭へ落ちる）。"""
        for state, place, outcome, finished in (("near", (4.0, 5.0), "donut_select", [(4.0, 5.0)]), ("arrived", (6.0, 7.0), "donut_select", [(6.0, 7.0)]),
                                                ("blocked", (8.0, 9.0), "elevator_failed", []), ("unknown", None, "elevator_failed", [])):
            survey = self.make("pressed")
            index = survey.untested()[0]
            survey.offered, survey.assists, calls = [index], {index: {"elevator": [-104, 276], "roof": self.ROOF}}, []
            survey.walk_roof = lambda points: calls.append((points, survey.on_roof)) or (state, place)
            survey.run()
            row = survey.rows[-1]
            self.assertEqual([row["outcome"], survey.finished, row["elevator"]["roof"], calls], [outcome, finished, state, [(self.ROOF, True)]])
            self.assertEqual(row["end"], list(place) if place else [-104.0, 276.0])

    def test_far_star_is_tried_on_a_roof(self):
        """屋上へ上がった後は、☆が ROOF_APPROACH_M 以内なら歩いてみる（地上は APPROACH_M のまま。11/30 #28 は ☆32m で歩かずに終わった）。次の地点では戻す。"""
        survey = self.make("pressed")
        place, point = (223.0, -424.0), {"dx": 200.0, "dy": -415.0}
        for roof, distance, want in ((False, core.APPROACH_M, None), (False, 32, "far"), (True, 32, None), (True, core.ROOF_APPROACH_M, None),
                                     (True, core.ROOF_APPROACH_M + 1, "far"), (True, None, None)):
            survey.on_roof = roof
            self.assertEqual(survey.why_not_try((640, 300, distance), place, point), want, (roof, distance))
        self.assertGreater(core.ROOF_APPROACH_M, core.APPROACH_M)
        survey.on_roof = True
        self.assertIn("zone", survey.why_not_try((341, 492, 42), (95.0, 120.0), {"dx": 137.0, "dy": 160.0}), "ゾーンを通る時は、屋上でも歩かない")
        place, point = (-288.0, 112.0), {"dx": -264.5, "dy": 129.3}         # E13 の屋上 → #101（12/1 00:24）
        line = (slice(100 + core.ORIGIN, 141 + core.ORIGIN), slice(-276 + core.ORIGIN, -274 + core.ORIGIN))      # その時の塗り分けに写り込んでいた線
        survey.road.danger[line] = survey.road.keep_out[line] = True
        self.assertIsNone(survey.why_not_try((640, 300, 25), place, point), "塗り分けに写り込んだ 2px の線では止めない")
        survey.on_roof = False
        self.assertEqual(survey.why_not_try((640, 300, 25), place, point), "zone", "地上では今までどおり")
        for ride, want in (("pressed", True), ("no_prompt", False)):
            survey = self.make(ride)
            index = survey.untested()[0]
            survey.offered, survey.assists = [index], {index: {"elevator": [-104, 276]}}
            survey.on_roof, seen = True, []
            walk = survey.walk

            def noted(*args, **kwargs):
                seen.append(survey.on_roof)
                return walk(*args, **kwargs)
            survey.walk = noted
            survey.run()
            self.assertEqual([seen[0], survey.on_roof], [False, want], "前の地点の分は残さない")

    def test_still_on_the_roof_until_the_warp_is_done(self):
        """屋上の地点の次の地点で、ワープが済む前に見つかった時は、まだ屋上にいるものとして離れる（地上の位置と視点の向きで走り出さない）。ワープが済めば、地上の扱いに戻す。"""
        for error, roof in ((core.Spotted(), True), (None, False)):
            survey = self.make("no_prompt")
            index = survey.untested()[0]
            survey.offered, survey.on_roof, fled, warped = [index], True, [], []

            def warp(filter_no, row, survey=survey, error=error, warped=warped):
                warped.append(survey.on_roof)
                if error is not None:
                    raise error
            survey.warp, survey.flee = warp, lambda position, camera, survey=survey, fled=fled: fled.append(survey.on_roof)
            survey.run()
            self.assertEqual([warped[0], survey.on_roof, fled], [True, roof, [True] if error else []])

    def test_elevator_failure_is_retried_later(self):
        survey = self.make("no_prompt")
        index = survey.untested()[0]
        survey.offered = [index]
        survey.assists = {index: {"elevator": [-104, 276]}}
        survey.run()
        row = survey.rows[-1]
        self.assertEqual(row["outcome"], "elevator_failed")
        self.assertEqual(survey.finished, [])
        self.assertNotIn(index, survey.surveyed)
        self.assertIn(index, survey.untested())


class AssistDataTests(unittest.TestCase):
    """道の地図の直しと地点ごとの補助（F061）。"""

    @classmethod
    def setUpClass(cls):
        cls.base = cv2.imread(str(core.DATA / "base_map.png"))
        cls.zone = cv2.imread(str(core.DATA / "wz_mask.png"), cv2.IMREAD_GRAYSCALE)
        cls.hazards = json.loads((core.DATA / "hazards.json").read_text(encoding="utf-8"))
        cls.fixes = json.loads((core.DATA / "road_fixes.json").read_text(encoding="utf-8"))
        cls.assists = json.loads((core.DATA / "assists.json").read_text(encoding="utf-8"))["points"]
        cls.plain = core.RoadMap(cls.base, cls.zone, cls.hazards)
        cls.fixed = core.RoadMap(cls.base, cls.zone, cls.hazards, cls.fixes)

    def walkable(self, road, x, y):
        cx, cy = road.cell(x, y)
        return bool(road.grid[cy, cx])

    def test_thin_lines_are_ignored_only_on_roofs(self):
        """屋上での見張りは、幅 4px までの線だけを除く（5px 以上のゾーンと危険な場所は残す）。地上での見張りは変えない。"""
        zone = np.zeros(self.zone.shape, np.uint8)
        for left, width in ((100, 2), (200, core.THIN_PX - 1), (300, core.THIN_PX), (400, 40)):
            zone[300:380, left:left + width] = 255
        road = core.RoadMap(self.base, zone, [(352, -358, 80)])
        hazard = (352 + core.ORIGIN, -358 + core.ORIGIN)
        self.assertEqual([bool(road.danger[340, left + 1]) for left in (100, 200, 300, 400)] + [bool(road.danger[hazard[1], hazard[0]])], [True] * 5)
        self.assertEqual([bool(road.roof_danger[340, left + 1]) for left in (100, 200, 300, 400)] + [bool(road.roof_danger[hazard[1], hazard[0]])],
                         [False, False, True, True, True])
        self.assertEqual(core.THIN_PX, 5)
        self.assertFalse((self.plain.roof_danger & ~self.plain.danger).any())

    def test_discarded_points_are_not_tried(self):
        """敵に見つかる箇所は試さない（F107・12/3 ユーザー「敵に見つかる箇所は破棄でよい」）。危険な範囲の #53・58・59・64 は調査の対象外。
        屋上庭園の野生に見つかる #95 は、補助（E11 とグライド）を使わない記録へ移し、巡回の「まだ届いていない地点」（補助に elevator か again のある地点）に入れない。"""
        catalog = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        for index in (53, 58, 59, 64):
            point = catalog[index]
            self.assertTrue(self.plain.hazard[int(point["dy"]) + core.ORIGIN, int(point["dx"]) + core.ORIGIN], index)
        self.assertNotIn("95", self.assists)
        removed = json.loads((core.DATA / "assists.json").read_text(encoding="utf-8"))["_removed"]
        self.assertIn("破棄", removed["95"]["why"])
        self.assertNotIn("95", [i for i, item in self.assists.items() if item.get("elevator") or item.get("again")])

    def test_block_and_open(self):
        self.assertTrue(self.walkable(self.plain, 30, 323), "コートの中は、直す前は歩ける扱い")
        self.assertFalse(self.walkable(self.fixed, 30, 323), "コートの中は通れない")
        self.assertTrue(self.walkable(self.plain, -264, -226))
        self.assertFalse(self.walkable(self.fixed, -264, -226), "フットサルコートの中は通れない")
        self.assertEqual(self.fixed.fixed, 30)                        # 12/4 alley_92（#92 の路地）、12/13 canal_south_54（#54 の階段の前の歩道）を足した
        # 「通れる」に戻すのは通りの色の所だけで、ゾーンの中は戻さない
        lane = np.zeros(self.fixed.zone.shape, np.uint8)
        item = self.fixes["open"][0]
        pts = np.array([[int(x) + core.ORIGIN, int(y) + core.ORIGIN] for x, y in item["line"]], np.int32)
        cv2.polylines(lane, [pts], False, 255, item["width"])
        grid_full = cv2.resize(self.fixed.grid.astype(np.uint8), (lane.shape[1], lane.shape[0]),
                               interpolation=cv2.INTER_NEAREST) > 0
        self.assertFalse((grid_full & self.fixed.zone).any(), "ゾーンの中に歩ける所が無い")

    def test_around_center_iberu(self):
        """イベールのポケモンセンターのまわり（元の地図では、主人公の印で隠れていた所）: 建物の中は通れず、北と東の通りは通れる。
        北東の街区への道は、芝生の間の柵とフットサルコートを通らない（12/1 に実機で止まった所と、09:22〜09:33 に歩けた所）。"""
        for x, y in ((204, -247), (208, -240), (198, -236), (245, -195), (285, -213)):
            self.assertFalse(self.walkable(self.fixed, x, y), (x, y))
        for x, y in ((207, -258), (218, -246), (224, -236), (230, -228), (272, -208)):
            self.assertTrue(self.walkable(self.fixed, x, y), (x, y))
        for x, y in ((178, -252), (182, -246), (184, -270)):                                        # 大通りの真ん中（赤い輪の切れ端が残っていた）
            self.assertTrue(self.walkable(self.fixed, x, y), (x, y))
        for x, y in ((258, -149), (285, -119), (302, -63), (325, -48), (376, -26), (391, 52)):      # 歩けた所（地図の読みは 1〜2px ずれる）
            self.assertIsNotNone(self.fixed.snap(x, y, 2), (x, y))
        seed = self.fixed.snap(391, 52, 4)
        dist, _parent = self.fixed.flood(seed, self.fixed.grid)
        self.assertLess(self.fixed.cost_at(209, -251, dist), float("inf"), "出発点から北東の街区へつながる")
        self.assertIsNone(self.fixed.snap(204, -246, 1), "建物の中に、歩ける所が残っていない")

    def test_zones_are_the_twenty_on_the_map(self):
        """ゾーンの塗り分けは、12/1 に撮り直した地図の 20 のゾーン。「！」の印の輪（前の塗り分けで取り違えた所）は入らない。"""
        count, _labels, stats, centers = cv2.connectedComponentsWithStats((self.zone > 0).astype(np.uint8))
        self.assertEqual(count - 1, 20)
        self.assertGreater(min(stats[1:, 4]), 3000)
        for x, y in ((0, -253), (80, -400), (245, -87), (-238, -77), (-2, -3), (138, 190), (-152, 208), (-100, 120), (-90, 370), (-450, -80), (-440, 80), (-400, 180), (350, -215),
                     (352, -358), (-340, -365), (-130, -480), (370, 100), (490, 30), (300, 310), (40, 475)):
            self.assertTrue(self.zone[y + core.ORIGIN, x + core.ORIGIN], (x, y))
        for x, y in ((338, 26), (278, -36), (226, -17), (97, -67), (130, -60), (-40, -450), (-30, -110), (-80, 221), (-520, 20), (410, 70), (0, -100)):
            self.assertFalse(self.zone[y + core.ORIGIN, x + core.ORIGIN], (x, y))
        self.assertFalse((self.fixed.grid & (cv2.resize(self.fixed.zone.astype(np.uint8), (self.fixed.width, self.fixed.height), interpolation=cv2.INTER_NEAREST) > 0)).any(), "ゾーンの中に歩ける所が無い")
        for x, y in ((266, 350), (260, 347), (258, 346), (272, 366), (280, 332), (-337, -336), (-340, -333), (-326, -330)):      # 印に隠れて読み落としていた所（ゾーン17 の西の角・ゾーン18 の南の門）
            self.assertTrue(self.zone[y + core.ORIGIN, x + core.ORIGIN], (x, y))
        for x, y in ((250, 346), (262, 362), (270, 328), (-350, -330), (-336, -320)):                                            # そのすぐ外
            self.assertFalse(self.zone[y + core.ORIGIN, x + core.ORIGIN], (x, y))
        for x, y in ((450, 105), (456, 112), (500, -38), (-360, -372), (110, 450), (-352, 34)):                                  # 2倍の地図で分かった抜け（ゾーン6 の南と北・18・1・9 の縁）
            self.assertTrue(self.zone[y + core.ORIGIN, x + core.ORIGIN], (x, y))
        for x, y in ((-66, -475), (-80, -470), (480, 95), (282, 310), (310, 335), (350, -322), (-330, 128), (-392, 226)):        # 塗りすぎていた所（ゾーン13・6・17・15・10 の外）
            self.assertFalse(self.zone[y + core.ORIGIN, x + core.ORIGIN], (x, y))

    def test_points_in_zones_match_the_map(self):
        """wz_points.json（中 inside・縁 edge）は、塗り分けと合う（12/1 確認役: 片方の向きしか見ていなかった）。中とした地点は塗りの中、
        塗りの中の地点は中か縁、縁は塗りの境から 8px 以内、境から 8px 以内の地点は中か縁。届いた地点は、中にしない。"""
        points = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        table = json.loads((core.DATA / "wz_points.json").read_text(encoding="utf-8"))
        self.assertFalse(set(table["inside"]) & set(table["edge"]))
        out = cv2.distanceTransform((~self.fixed.zone).astype(np.uint8), cv2.DIST_L2, 5)
        deep = cv2.distanceTransform(self.fixed.zone.astype(np.uint8), cv2.DIST_L2, 5)
        signed = {}
        for index, point in enumerate(points):
            y, x = int(round(point["dy"])) + core.ORIGIN, int(round(point["dx"])) + core.ORIGIN
            signed[index] = float(out[y, x] - deep[y, x])
        for index, value in signed.items():
            if index in table["inside"]:
                self.assertLess(value, 0.0, "中とした地点が塗りの外 #{}".format(index))
            elif index in table["edge"]:
                self.assertLessEqual(abs(value), 8.0, "縁とした地点が境から遠い #{}".format(index))
            else:
                self.assertGreater(value, 8.0, "塗りの中か境のそばなのに、中にも縁にも無い #{}".format(index))
        moves = json.loads((core.DATA / "fixed_moves.json").read_text(encoding="utf-8"))["points"]
        self.assertFalse(set(table["inside"]) & {int(i) for i in moves})

    def test_points_judged_inside_are_edge_points(self):
        """ゾーン内として外した地点（judged_inside。F113・12/4 ユーザー「今の場所はゾーン内」→「6か所とも外す」）は、
        塗り分けでは境の地点（edge）のまま（塗り分けは変えていない。#119 は境の1px外・#86 は4px外）。中（inside）とは重ならず、固定移動も無い。"""
        table = json.loads((core.DATA / "wz_points.json").read_text(encoding="utf-8"))
        judged = table["judged_inside"]
        self.assertEqual(judged, [86, 114, 119, 128, 139, 151])
        self.assertLessEqual(set(judged), set(table["edge"]))
        self.assertFalse(set(judged) & set(table["inside"]))
        moves = json.loads((core.DATA / "fixed_moves.json").read_text(encoding="utf-8"))["points"]
        self.assertFalse(set(judged) & {int(i) for i in moves})

    def test_registered_moves_stay_out_of_the_zones(self):
        """決まっている固定移動の終点と通る道は、作り直したゾーンに入らない。"""
        far = cv2.distanceTransform((~self.fixed.zone).astype(np.uint8), cv2.DIST_L2, 5)
        origins = {o["key"]: o for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None}
        points = json.loads((core.DATA / "fixed_moves.json").read_text(encoding="utf-8"))["points"]
        self.assertGreater(len(points), 50)

        def gap(place):
            return float(far[int(round(place[1])) + core.ORIGIN, int(round(place[0])) + core.ORIGIN])

        def along(places):
            return min(gap(p) for a, b in zip(places, places[1:]) for p in [(a[0] + (b[0] - a[0]) * t / 40.0, a[1] + (b[1] - a[1]) * t / 40.0) for t in range(41)])
        from Commands.PythonCommands.Pokemon_Template.ZA import RiftRoutes
        for index, item in points.items():
            spot = origins[item["origin"]]
            least = 0.9 if index == "91" else 2.0                          # #91 は、ゾーン5 の北の縁のすぐ外（4回の朝に届いている）
            self.assertGreater(gap(item["target"]), least, index)
            self.assertGreater(gap((spot["dx"], spot["dy"])), 2.0, index)
            ground = RiftRoutes.path_of((spot["dx"], spot["dy"]), item["moves"], item["camera"], item["target"])
            self.assertGreater(along(ground + [tuple(item["target"])]), least, "地上の道 #{}".format(index))
            if item.get("lift"):                                            # 屋上の道: 終点（測った所）から逆にたどる
                roof = RiftRoutes.path_of((0.0, 0.0), item["roof"], item["lift"]["camera"])
                shift = (item["roof_target"][0] - roof[-1][0], item["roof_target"][1] - roof[-1][1])
                self.assertGreater(along([(x + shift[0], y + shift[1]) for x, y in roof] + [tuple(item["roof_target"])]), 2.0, "屋上の道 #{}".format(index))

    def test_points_that_were_cut_off_connect(self):
        """塗り分けの取り違えでふさがっていた地点へ、近い移動スポットからの道がつながる。ゾーンの中の地点は、つながらない。"""
        origins = {o["key"]: o for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None}
        points = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        for index in (72, 73, 84, 85, 97, 63, 74, 83, 71, 61, 96, 0, 3, 13, 105, 76, 75, 65, 46, 114, 128, 2, 29, 119, 142, 151):      # 124 は、はしごの上（F098）
            item = self.assists[str(index)]
            self.assertTrue(item.get("again"), index)
            seed = self.fixed.snap(points[index]["dx"], points[index]["dy"], 12)
            dist, _parent = self.fixed.flood(seed, self.fixed.grid)
            spot = origins[item["origin"]]
            self.assertTrue(np.isfinite(self.fixed.cost_at(spot["dx"], spot["dy"], dist)), index)
            self.assertFalse(self.fixed.origin_out[int(spot["dy"]) + core.ORIGIN, int(spot["dx"]) + core.ORIGIN], "ゾーンのそばの移動先は使わない #{}".format(index))
        inside = json.loads((core.DATA / "wz_points.json").read_text(encoding="utf-8"))["inside"]
        for index in inside:
            self.assertTrue(self.fixed.zone[int(points[index]["dy"]) + core.ORIGIN, int(points[index]["dx"]) + core.ORIGIN], index)

    def test_arcade_is_a_way_through(self):
        """地図でピンク色のアーケードは、実機で通り抜けられた（12/1 12:41〜12:43）。直す前は中庭（#129・#138）がどこともつながらない。"""
        origins = {o["key"]: o for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None}
        blue = origins["CENTER_BLUE"]
        for road, expected in ((self.plain, False), (self.fixed, True)):
            seed = road.snap(-266, 311, 2)                  # #129 の目の前（歩けた所）
            dist, _parent = road.flood(seed, road.grid)
            self.assertEqual(bool(np.isfinite(road.cost_at(blue["dx"], blue["dy"], dist))), expected)
            for x, y in ((-260, 290), (-276, 281), (-285, 286), (-297, 300)):      # アーケードの中で、実機で立った所
                self.assertEqual(road.snap(x, y, 1) is not None, expected, (x, y))
        for x, y in ((-230, 262), (-250, 280), (-272, 295)):                       # アーケードの両側の建物の中は通れないまま
            self.assertFalse(self.walkable(self.fixed, x, y), (x, y))
        points = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        for index in (129, 138):
            self.assertTrue(self.assists[str(index)].get("again"))
            seed = self.fixed.snap(points[index]["dx"], points[index]["dy"], 12)
            dist, _parent = self.fixed.flood(seed, self.fixed.grid)
            self.assertTrue(np.isfinite(self.fixed.cost_at(blue["dx"], blue["dy"], dist)), index)

    @staticmethod
    def route(road, start, goal):
        """道の計算どおりに進んだマスの並び（start・goal は世界座標）。"""
        seed = road.snap(goal[0], goal[1], 12)
        _dist, parent = road.flood(seed, road.grid)
        cell, path = road.snap(start[0], start[1], 8), []
        while cell[0] >= 0 and len(path) < 5000:
            path.append(cell)
            cell = tuple(int(t) for t in parent[cell[1], cell[0]])
        return path, seed

    def test_walls_are_crossed_only_when_there_is_no_other_way(self):
        """地図の濃い線（壁・柵）は、道の計算でできるだけ避ける（12/1 14:59 #84 は石の壁へ向かって歩き続けた）。またぐしか無い時は、またぐ道も残る。"""
        road = core.RoadMap.__new__(core.RoadMap)
        road.height, road.width, road.narrow = 40, 60, set()
        road.grid, road.wall = np.ones((40, 60), bool), np.zeros((40, 60), bool)
        road.wall[0:30, 30] = True                                       # 壁。下の 10 マスが開いている
        for closed, rows, crossed in ((False, range(30, 40), 0), (True, range(0, 12), 1)):
            if closed:
                road.wall[:, 30] = True                                  # どこも開いていない
            dist, parent = road.flood((50, 5), road.grid)
            cell, path = (10, 5), []
            while cell[0] >= 0:
                path.append(cell)
                cell = tuple(int(t) for t in parent[cell[1], cell[0]])
            self.assertEqual([path[-1], sum(road.wall[y, x] for x, y in path)], [(50, 5), crossed])
            self.assertTrue(all(y in rows for x, y in path if x == 30), closed)
            here, seen = road.world(10, 5), []                           # 次に向かう点も、壁をまたがない（またぐしか無い時は、少しずつ進む）
            for _ in range(60):
                target = road.next_point(here[0], here[1], dist, parent, road.grid)
                a, b = road.cell(*here), road.cell(*target)
                seen.append(any(road.wall[int(round(a[1] + (b[1] - a[1]) * t / 40.0)), int(round(a[0] + (b[0] - a[0]) * t / 40.0))] for t in range(41)
                                if max(abs(b[0] - a[0]), abs(b[1] - a[1])) * t / 40.0 > 1.5))      # 出る所のすぐ隣（線の端の角）は見ない
                here = target
                if b == (50, 5):
                    break
            self.assertEqual(road.cell(*here), (50, 5))
            if not closed:
                self.assertFalse(any(seen))
                for start in ((22, 20), (24, 24), (26, 18), (27, 24), (20, 22)):     # 壁のそばのどこからでも、壁をまたがず、壁のすぐ隣も通らない
                    end = road.cell(*road.next_point(*(road.world(*start) + (dist, parent, road.grid))))
                    steps = max(abs(end[0] - start[0]), abs(end[1] - start[1]))
                    self.assertGreaterEqual(steps, 1, start)
                    for t in range(2, steps + 1):
                        x, y = (int(round(a + (b - a) * t / float(steps))) for a, b in zip(start, end))
                        self.assertFalse(road.wall[max(0, y - 1):y + 2, x - 1:x + 2].any(), (start, end))

    def test_walls_of_the_map(self):
        """全体図の壁の線。歩ける所は変えない。実機で通れた線（pass・open）の上は壁にしない。遠い地点への道が、壁をほとんどまたがなくなる。"""
        walls = cv2.imread(str(core.DATA / "walls.png"), cv2.IMREAD_GRAYSCALE)
        self.assertEqual(walls.shape, self.zone.shape)
        road = core.RoadMap(self.base, self.zone, self.hazards, self.fixes, walls)
        self.assertTrue((road.grid == self.fixed.grid).all())
        self.assertFalse(self.fixed.wall.any(), "壁の絵を渡さなければ、今までどおり")
        for x, y in ((206, -40), (212, -36), (-301, 303)):               # JUSTICE_DOJO の前の石の壁・アーケードの門のそば
            cx, cy = road.cell(x, y)
            self.assertTrue(core.RoadMap(self.base, self.zone, self.hazards, None, walls).wall[cy - 1:cy + 2, cx - 1:cx + 2].any(), (x, y))
        for item in self.fixes["pass"] + self.fixes["open"]:
            for (ax, ay), (bx, by) in zip(item["line"], item["line"][1:]):
                for t in range(11) if not item.get("stairs") else ():
                    cx, cy = road.cell(ax + (bx - ax) * t / 10.0, ay + (by - ay) * t / 10.0)
                    self.assertFalse(road.wall[cy, cx], item["name"])
            for x, y in item["line"] if item.get("stairs") else ():       # 狭い階段は、線の点のマスだけ
                self.assertFalse(road.wall[(y + core.ORIGIN) // core.SC, (x + core.ORIGIN) // core.SC], item["name"])
        origins = {o["key"]: o for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None}
        points = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        for index, most, least in ((63, 2, 20), (84, 2, 8), (97, 2, 8)):
            spot = origins[self.assists[str(index)]["origin"]]
            counts = []
            for chosen in (road, self.fixed):
                path, seed = self.route(chosen, (spot["dx"], spot["dy"]), (points[index]["dx"], points[index]["dy"]))
                self.assertEqual(path[-1], seed)
                counts.append(sum(bool(road.wall[y, x]) for x, y in path))
            self.assertLessEqual(counts[0], most, index)
            self.assertGreaterEqual(counts[1], least, index)

    def test_stairs_to_the_lower_walks(self):
        """運河沿いの下の段（#79・#118・#127）へは、階段を通る道にする（上の道の手すりや石の壁をまたがない）。
        下の段まで届かないうちは、経由点に着いた扱いにならない（経由点の「着いた」は 6px で、手すりの外にも届く）。"""
        walls = cv2.imread(str(core.DATA / "walls.png"), cv2.IMREAD_GRAYSCALE)
        road = core.RoadMap(self.base, self.zone, self.hazards, self.fixes, walls)
        origins = {o["key"]: o for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None}
        points = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        twister = [((268.0, 212.0), (260.6, 235.5)), ((272.3, 210.0), (264.6, 235.5)), ((260.7, 235.6), (254.6, 243.2)), ((256.5, 245.5), (261.0, 248.5))]
        rails = {79: [((-173.0, -42.6), (-159.0, -31.0))], 118: twister, 127: twister}
        stairs = {79: ((-175, -46.5), (-166, -40)), 118: ((266.5, 214), (271, 230)), 127: ((266.5, 214), (271, 230))}
        for index, lines in rails.items():
            item, spot = self.assists[str(index)], origins[self.assists[str(index)]["origin"]]
            here, trail, inside = (spot["dx"], spot["dy"]), [], False
            for via in item["via"]:
                point = tuple(via[:2])
                if inside and len(via) > 2:                              # 狭い所の続きは、まっすぐ歩く（walk_precise）
                    trail += [here, point]
                else:
                    seed = road.snap(point[0], point[1], 12)
                    self.assertLessEqual(math.hypot(road.world(*seed)[0] - point[0], road.world(*seed)[1] - point[1]), 3.0, (index, point))
                    path, end = self.route(road, here, point)
                    self.assertEqual(path[-1], end, (index, point))
                    trail += [(x + 1.0, y + 1.0) for x, y in (road.world(*cell) for cell in path)]     # マスの真ん中
                    self.assertLess(len(path) * core.SC, 230, (index, point))
                here, inside = point, len(via) > 2
            def side(p, a, b):
                return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])
            for a, b in lines:                                           # 手すり・石の壁の線を横切らない
                for p, q in zip(trail, trail[1:]):
                    crossed = side(p, a, b) * side(q, a, b) < 0 and side(a, p, q) * side(b, p, q) < 0
                    self.assertFalse(crossed, (index, p, q, a, b))
            narrow = [p for p in item["via"] if len(p) > 2]
            self.assertGreaterEqual(len(narrow), 5, index)
            for x, y, near in narrow:                                    # 「着いた」の円が、手すり・石の壁の外へ出ない
                for (ax, ay), (bx, by) in lines:
                    t = max(0.0, min(1.0, ((x - ax) * (bx - ax) + (y - ay) * (by - ay)) / ((bx - ax) ** 2 + (by - ay) ** 2)))
                    self.assertGreaterEqual(math.hypot(x - ax - t * (bx - ax), y - ay - t * (by - ay)), near, (index, x, y, near))
            self.assertTrue(all(math.hypot(a[0] - b[0], a[1] - b[1]) <= core.NARROW_START_PX for a, b in zip(narrow, narrow[1:])), index)
            (x0, y0), (x1, y1) = stairs[index]
            self.assertTrue(any(min(x0, x1) <= x <= max(x0, x1) and min(y0, y1) <= y <= max(y0, y1) for x, y in trail), "階段を通る #{}".format(index))
            self.assertTrue(item.get("again"))
            last = item["via"][-1]
            self.assertLessEqual(math.hypot(last[0] - points[index]["dx"], last[1] - points[index]["dy"]), core.ARRIVE_PX, index)

    def test_survey_uses_the_walls(self):
        survey = FlowSurvey(Recorder([load("field_level.png")]), results=Path(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, str(survey.results), True)
        self.assertEqual([bool(survey.road.lines.any()), bool(survey.road.wall.any())], [True, False])      # 手当てのある地点へ行く時だけ避ける
        survey.use_lines(127)
        self.assertTrue(survey.road.wall.any())
        survey.use_lines(1)
        self.assertNotIn(1, survey.assists)
        self.assertFalse(survey.road.wall.any())

    def test_diagonal_lines_are_not_slipped_through(self):
        """角だけでつながった斜めの壁の線は、マスの間をすり抜けられない（またぐ費用がかかる。直線でも通れないとみる）。"""
        road = core.RoadMap.__new__(core.RoadMap)
        road.height, road.width = 24, 24
        road.grid, road.wall, road.narrow = np.ones((24, 24), bool), np.zeros((24, 24), bool), set()
        for i in range(12):
            road.wall[i, i] = True                                       # 左上から斜めの壁。(12,12) から先は開いている
        dist, parent = road.flood((2, 8), road.grid)
        cell, path = (8, 2), []
        while cell[0] >= 0:
            path.append(cell)
            cell = tuple(int(t) for t in parent[cell[1], cell[0]])
        self.assertTrue(any(x >= 11 and y >= 11 for x, y in path), path)
        target = road.cell(*road.next_point(*(road.world(6, 5) + road.flood((2, 9), road.grid) + (road.grid,))))      # 壁のすぐ隣からでも、向こう側の点へ直接は向かわない
        self.assertGreaterEqual(target[0], target[1])
        free = ~road.wall
        pairs = [((x0, y0), (x1, y1)) for x0 in range(6, 11) for y0 in range(1, 5) for x1 in range(1, 5) for y1 in range(6, 11)]
        slips = [(a, b) for a, b in pairs if road.clear(a, b, free)]     # 壁のマスには当たらずに、斜めの壁の向こうへ抜ける直線
        self.assertTrue(slips)
        self.assertFalse(any(road.clear(a, b, free, corners=True) for a, b in pairs))
        self.assertTrue(road.clear((8, 2), (14, 4), free, corners=True))
        here = road.world(8, 4)
        target = road.cell(*road.next_point(here[0], here[1], dist, parent, road.grid))
        self.assertGreater(target[0], target[1], "斜めの壁の向こうへは、まっすぐ向かわない")

    def test_narrow_diagonal_way_does_not_slip_through(self):
        """斜めの壁にはさまれた狭い所（壁から離れた直線が無い所）でも、角だけでつながった壁のマスの間をすり抜ける点へは向かわない。"""
        road, o = core.RoadMap.__new__(core.RoadMap), 12
        road.height, road.width = 40, 40
        road.grid, road.wall, road.narrow = np.ones((40, 40), bool), np.zeros((40, 40), bool), set()
        road.wall[:o + 7, o + 4] = road.wall[:o + 12, o + 6] = True      # 1マス幅の縦の通路。左の壁は、下の端で斜めに続く
        for x, y in ((3, 7), (2, 8), (1, 9)):
            road.wall[o + y, o + x] = True
        dist, parent = road.flood((o + 1, o + 4), road.grid)
        for x, y, over in ((5, 7, 5), (4, 8, 6)):
            self.assertTrue(road.clear((o + x, o + y), (o + 1, o + over), ~road.wall, skip=1), "壁のマスには当たらずに、壁の間を抜ける直線がある")
            here = road.world(o + x, o + y)
            target = road.cell(*road.next_point(here[0], here[1], dist, parent, road.grid))
            self.assertEqual((target[0] - o, target[1] - o), (1, 10), "斜めの壁の下の端を回る")

    def test_one_pixel_makes_a_line(self):
        """壁の線は、2x2 のマスに1画素でも掛かっていれば線とみる（斜めの細い線が切れない）。"""
        walls = np.zeros(self.zone.shape, np.uint8)
        walls[100 + core.ORIGIN, 50 + core.ORIGIN] = 255
        road = core.RoadMap(self.base, self.zone, self.hazards, None, walls)
        self.assertEqual(sorted(zip(*np.where(road.lines))), [((100 + core.ORIGIN) // core.SC, (50 + core.ORIGIN) // core.SC)])

    def test_north_gate_of_the_garden_is_open(self):
        """ベール9番地の北の門（12/1 16:49 に歩いて通れた）。門の両側の柱は通れないまま。#140 へは、庭の外から門を通る。"""
        for x, y, open_ in ((56, 344, True), (50, 344, False), (64, 344, False)):
            cx, cy = self.fixed.cell(x, y)
            self.assertEqual(bool(self.fixed.grid[cy, cx]), open_, (x, y))
        path, seed = self.route(self.fixed, (56, 336), (36, 366))
        self.assertEqual(path[-1], seed)
        self.assertLess(len(path) * core.SC, 80)
        self.assertEqual([self.assists["140"]["origin"], bool(self.assists["140"].get("again"))], ["CAFE_ALAMODE", True])

    def test_arches_lead_into_the_courts(self):
        """地図に描かれないアーチの通路（12/1 17:53・17:56 に歩いて通れた）から、建物に囲まれた中庭へ入れる。直す前は、外の通りとつながっていない。"""
        points = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        arches = ("arch_42", "arch_145", "arch_etoile", "arcade_etoile", "arch_12", "arch_11")      # 後の4本は 12/2 5〜6時に歩いて通れた
        closed = dict(self.fixes, **{"pass": [item for item in self.fixes["pass"] if item["name"] not in arches]})
        before = core.RoadMap(self.base, self.zone, self.hazards, closed)
        for index, start in ((42, (-340, -137)), (145, (-274, 388)), (36, (89, -205)), (26, (89, -205)), (12, (218, -401)), (11, (215, -394))):      # 通りから入れないまま（つながっていない）なら、ほかの地点の近道にもならない
            goal = (points[index]["dx"], points[index]["dy"])
            for road, joined in ((before, False), (self.fixed, True)):
                path, seed = self.route(road, start, goal)
                self.assertEqual(path[-1] == seed, joined, index)
            self.assertLess(len(path) * core.SC, 160, index)
            item = self.assists[str(index)]
            self.assertTrue(item["again"])
            self.assertLessEqual(math.hypot(item["via"][-1][0] - goal[0], item["via"][-1][1] - goal[1]), 14.0, index)
            narrow = [p for p in item["via"] if len(p) > 2]
            self.assertTrue(all(math.hypot(a[0] - b[0], a[1] - b[1]) <= 9.0 for a, b in zip(narrow, narrow[1:])), "狭い所の点は、続けて歩ける間隔")

    def test_again_points_are_within_the_time(self):
        """もう一度試す地点は、壁の線を避けても、どの区間も 230px（歩き 100 秒で行ける長さ）まで。"""
        walls = cv2.imread(str(core.DATA / "walls.png"), cv2.IMREAD_GRAYSCALE)
        road = core.RoadMap(self.base, self.zone, self.hazards, self.fixes, walls)
        origins = {o["key"]: o for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8"))
                   if o.get("dx") is not None and o["key"] not in self.fixes["disabled_origins"]}
        points = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        for index, item in self.assists.items():
            if not item.get("again") or index in ("122", "123") or (not item.get("via") and not item.get("origin")):      # 122・123 は固定移動がある
                continue
            goals = [tuple(p[:2]) for p in item.get("via", [])]
            goals.append(tuple(item["elevator"]) if item.get("elevator") else (points[int(index)]["dx"], points[int(index)]["dy"]))
            here = None if item.get("origin") is None else (origins[item["origin"]]["dx"], origins[item["origin"]]["dy"])
            for goal in goals:
                if here is not None:
                    path, seed = self.route(road, here, goal)
                    self.assertEqual(path[-1], seed, (index, here, goal))
                    self.assertLess(sum(math.hypot(a[0] - b[0], a[1] - b[1]) for a, b in zip(path, path[1:])) * core.SC, 230.0, (index, here, goal))
                here = goal

    def test_stairs_do_not_open_zones(self):
        """狭い階段として書いた線でも、ゾーンとその余白・危険な場所のマスは通れるようにしない。階段のマスへは、マスの真ん中へ向かう。"""
        zone = np.zeros(self.zone.shape, np.uint8)
        zone[160 + core.ORIGIN - 4:160 + core.ORIGIN + 4, 100 + core.ORIGIN - 4:100 + core.ORIGIN + 4] = 255
        walls = np.full(self.zone.shape, 255, np.uint8)
        fixes = {"pass": [{"line": [[100, 160], [106, 160], [140, 160]], "width": 1, "stairs": True}]}
        road = core.RoadMap(self.base, zone, [(140, 160, 6)], fixes, walls)
        cells = [((x + core.ORIGIN) // core.SC, (160 + core.ORIGIN) // core.SC) for x in (100, 106, 140)]
        self.assertEqual(road.narrow & set(cells), set())
        road = core.RoadMap(self.base, np.zeros_like(zone), [], fixes, walls)
        self.assertEqual(road.narrow, set(cells))
        self.assertTrue(all(road.grid[y, x] and not road.lines[y, x] for x, y in cells))
        self.assertGreater(int(road.lines.sum()), road.lines.size * 0.99, "線を外すのは、書いた点のマスだけ")
        real = core.RoadMap(self.base, self.zone, self.hazards, self.fixes, cv2.imread(str(core.DATA / "walls.png"), cv2.IMREAD_GRAYSCALE))
        top = real.cell(270, 209)
        self.assertLess(real.flood(real.cell(262, 236), real.grid)[0][top[1], top[0]], 45.0, "狭い階段のマスどうしは、斜めでもまたぐ費用がかからない")
        dist, parent = real.flood(real.cell(262, 234), real.grid)
        x, y = real.next_point(268.0, 214.0, dist, parent, real.grid)
        self.assertEqual([x % 2, y % 2], [1, 1], "マスの真ん中")
        self.assertIn(((int(x) + core.ORIGIN) // core.SC, (int(y) + core.ORIGIN) // core.SC), real.narrow)

    def test_pass_does_not_open_zones(self):
        """通り抜けられる所に書いた線でも、ゾーンとその余白・危険な場所は通れるようにしない。"""
        zone = np.zeros(self.zone.shape, np.uint8)
        zone[800:840, 300:340] = 255                        # 世界座標の (-360..-320, 140..180)
        fixes = {"pass": [{"line": [[-400, 160], [-270, 160]], "width": 7}]}
        road = core.RoadMap(self.base, zone, [(-290, 160, 6)], fixes)
        full = cv2.resize(road.grid.astype(np.uint8), (zone.shape[1], zone.shape[0]), interpolation=cv2.INTER_NEAREST) > 0
        self.assertEqual([bool(full[160 + core.ORIGIN, x + core.ORIGIN]) for x in (-390, -364, -340, -316, -306, -290, -276)], [True, False, False, False, True, False, True])
        self.assertEqual(road.fixed, 1)

    def test_roof_points_are_where_the_character_walked(self):
        """屋上の経由点は、実機で歩けた道（#6: 12/1 08:39、#28: 12/1 08:54）。最後の点は地点のすぐそば。"""
        points = json.loads((core.DATA / "catalog.json").read_text(encoding="utf-8"))["points"]
        for index, near in ((6, 3.0), (28, 4.0)):
            x, y = self.assists[str(index)]["roof"][-1]
            self.assertLessEqual(math.hypot(x - points[index]["dx"], y - points[index]["dy"]), near)
        for index, near in ((124, 2.0), (34, 6.0), (146, 4.0)):          # はしごの上（12/1 22 時に歩けた道）
            x, y = self.assists[str(index)]["top"][-1][:2]
            self.assertLessEqual(math.hypot(x - points[index]["dx"], y - points[index]["dy"]), near, index)
        self.assertTrue(all(self.assists[str(i)].get("again") for i in (63, 72, 73, 84, 85, 97)), "北東の街区をもう一度試す")
        self.assertFalse(self.assists["62"].get("again"), "入口が見つかるまで試さない（12/1 20:36 の石の壁）")
        far = cv2.distanceTransform((~self.fixed.roof_danger).astype(np.uint8), cv2.DIST_L2, 5)
        for index, item in self.assists.items():
            for places in (item.get("roof") or [], item.get("over") or [], item.get("top") or []):
                for a, b in zip(places, places[1:]):
                    self.assertGreater(math.hypot(a[0] - b[0], a[1] - b[1]), b[2] if len(b) > 2 else core.ROOF_NEAR_PX, "近すぎる経由点は飛ばされる #{}".format(index))
                for x, y in (place[:2] for place in places):
                    self.assertGreaterEqual(far[int(round(y)) + core.ORIGIN, int(round(x)) + core.ORIGIN], 3.0, "ゾーン・危険な場所に近い経由点は断られる #{}".format(index))
        self.assertTrue(all(self.assists[str(i)].get("again") for i in (32, 45, 52, 66)), "道がつながった地点をもう一度試す")

    def test_ne_block_connects(self):
        """北東の街区（#85）へ、CENTER_IBERU（ゾーン8の北東の縁の通り。余白でふさがれていた）からも、JUSTICE_DOJO（ゾーン8の南の通り）からもつながる。"""
        origins = {o["key"]: o for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8"))
                   if o.get("dx") is not None}
        lane = dict(self.fixes, open=[])
        closed = core.RoadMap(self.base, self.zone, self.hazards, lane)
        for road, key, expected in ((self.fixed, "CENTER_IBERU", True), (self.fixed, "JUSTICE_DOJO", True), (closed, "JUSTICE_DOJO", True)):
            seed = road.snap(origins[key]["dx"], origins[key]["dy"], 8)
            dist, _parent = road.flood(seed, road.grid)
            cell = road.snap(374, -14, 12)                  # #85
            self.assertEqual(bool(np.isfinite(dist[cell[1], cell[0]])), expected, key)
        seed = self.fixed.snap(270, -132, 3)
        self.assertIsNotNone(seed, "ゾーン8の北東の縁の通りが開いている")
        self.assertIsNone(closed.snap(282, -120, 1), "開けなければ、余白でふさがる")
        # 開けた通りは、ゾーンから 1px 以上離れている（余白の 7px だけを開け、ゾーンの縁は開けない）
        far = cv2.distanceTransform((~self.fixed.zone).astype(np.uint8), cv2.DIST_L2, 5)
        opened = cv2.resize((self.fixed.grid & ~closed.grid).astype(np.uint8), (self.fixed.width * core.SC, self.fixed.height * core.SC), interpolation=cv2.INTER_NEAREST) > 0
        self.assertGreater(int(opened.sum()), 0)
        self.assertGreaterEqual(float(far[opened].min()), 1.0)
        self.assertLessEqual(float(far[opened].max()), 14.0, "余白の外の通りは、もともと通れる")
        # 開けた通りを使わない道（JUSTICE_DOJO から）は、開ける前と同じ
        seed = closed.snap(374, -14, 12)
        before, after = closed.flood(seed, closed.grid)[0], self.fixed.flood(seed, self.fixed.grid)[0]
        dojo = origins["JUSTICE_DOJO"]
        self.assertAlmostEqual(closed.cost_at(dojo["dx"], dojo["dy"], before), self.fixed.cost_at(dojo["dx"], dojo["dy"], after), delta=8.0)

    def test_assist_points_are_usable(self):
        origins = {o["key"] for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8"))
                   if o.get("dx") is not None} - set(self.fixes["disabled_origins"])
        for index, assist in self.assists.items():
            if "origin" in assist:
                self.assertIn(assist["origin"], origins, index)
            for point in assist.get("via", []):
                x, y = point[:2]
                self.assertTrue(len(point) == 2 or 1.5 <= point[2] <= 4.0, (index, point))
                self.assertTrue(len(point) < 4 or 1000 <= point[3] <= 3000, (index, point))
                self.assertFalse(self.fixed.zone[int(y) + core.ORIGIN, int(x) + core.ORIGIN], (index, x, y))
                self.assertIsNotNone(self.fixed.snap(x, y, 3), "経由点が道の地図から遠い: {} ({}, {})".format(index, x, y))
            if "elevator" in assist:                    # エレベーターの印のそばに歩ける所がある（F062）
                x, y = assist["elevator"]
                self.assertIsNotNone(self.fixed.snap(x, y, 6), "エレベーターが道の地図から遠い: {}".format(index))
            for point in assist.get("roof", []) + assist.get("over", []) + assist.get("top", []):
                self.assertTrue(len(point) == 2 or 1.0 <= point[2] <= 4.0, (index, point))
                self.assertFalse(self.fixed.zone[int(point[1]) + core.ORIGIN, int(point[0]) + core.ORIGIN], (index, point))
            self.assertTrue("elevator" in assist or not assist.get("roof"), index)
            if "ladder" in assist:                      # はしごは、屋上の経由点の先にある（F098）
                self.assertTrue(0 <= assist["ladder"] < 360 and assist.get("roof"), index)
            self.assertTrue("ladder" in assist or not assist.get("top"), index)
            if "glide" in assist:                       # グライドは、屋上の経由点の先から。着くはずの範囲は、飛ぶ所を含まず、ゾーンに掛からない（F098）
                self.assertTrue(0 <= assist["glide"] < 360 and assist.get("roof") and len(assist["land"]) >= 3, index)
                land = np.array(assist["land"], np.float32)
                start = tuple(float(value) for value in assist["roof"][-1][:2])
                self.assertLess(cv2.pointPolygonTest(land, start, True), -4.0, index)
                radians = math.radians(assist["glide"])
                reach = [tuple((start[0] + px * math.cos(radians), start[1] - px * math.sin(radians))) for px in range(3, 22)]
                self.assertTrue(any(cv2.pointPolygonTest(land, spot, False) > 0 for spot in reach), "飛ぶ向きの先に、着く範囲が無い: {}".format(index))
                for spot in reach + [tuple(corner) for corner in assist["land"]]:
                    self.assertFalse(self.fixed.zone[int(spot[1]) + core.ORIGIN, int(spot[0]) + core.ORIGIN], (index, spot))
            self.assertTrue("glide" in assist or not (assist.get("over") or assist.get("land")), index)

    def test_disabled_origin_is_not_used(self):
        survey = FlowSurvey(Recorder([load("field_level.png")]), results=Path(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, str(survey.results), True)
        self.assertNotIn("CAFE_BATAILLE", survey.origins)
        self.assertIn("CENTER_IBERU", survey.origins)


if __name__ == "__main__":
    unittest.main(verbosity=1)
