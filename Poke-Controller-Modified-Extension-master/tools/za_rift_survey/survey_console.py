# -*- coding: utf-8 -*-
"""調査本体の入出力を、PokeCon への HTTP 要求へ置き換える部品。

主画面だけを操作する（pane を送らない）。Command 実行中の入力は横取りしない（pause_command は常に False）。
ロックのファイルが現れたら、次の入力を送らずに止める。
"""
import time
from pathlib import Path

import cv2
import numpy as np

from survey_core import StopSurvey
from Commands.Keys import Stick
from Commands.PythonCommands.Pokemon_Template.ZA import RiftRoutes


def normal_angle(angle):
    return round((float(angle) + 180.0) % 360.0 - 180.0, 1)


class ConnectionLost(StopSurvey):
    """入力を送れない（シリアルが閉じている・PokeCon が応答しない など）。つながり直せば続けられる。"""


REFUSED = ("command_running", "bad_token", "foreign_window")      # ユーザーが使っている。待たずに止める
#          （ブリッジを切っている間（disabled）は、PokeCon を開き直す途中と見分けられないので、待つ。止める時は stop.flag か Ctrl+C）


def only_one(path):
    """主画面を動かす実行が、ほかに無いことを確かめる。握っているファイルを返す（動いている実行があれば None）。終われば OS が外す。"""
    import msvcrt
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(str(path), "a+b")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def alone(path, work):
    """主画面を動かす実行が、ほかに無い時だけ work() を行う（終われば外す）。"""
    held = only_one(path)
    if held is None:
        print("ほかの実行が主画面を動かしているので、開始しません。", flush=True)
        return 3
    with held:
        return work()


class Pad:
    """ZA_ROTOM_GLIDE から見た Command の代わり。押しっぱなしと連打を、ブリッジの1回の手順（steps）にためる。"""

    def __init__(self):
        self.steps = []

    @staticmethod
    def name(control):
        if hasattr(control, "angle_for_show"):                       # Direction
            text = "{}@{:.1f}".format("LS" if control.stick == Stick.LEFT else "RS", normal_angle(control.angle_for_show))
            return text if control.mag >= 1.0 else text + "x{:.2f}".format(control.mag)
        return control.name

    def wait(self, seconds):
        if seconds > 0:
            self.steps.append({"wait": float(seconds) * 1000.0})

    def hold(self, control, wait=0.1):
        self.steps.append({"hold": [self.name(control)]})
        self.wait(wait)

    def holdEnd(self, control):
        self.steps.append({"release": [self.name(control)]})

    def pressRep(self, control, repeat, duration=0.1, interval=0.1, wait=0.1):
        for number in range(repeat):
            self.steps.append({"press": [self.name(control)], "ms": float(duration) * 1000.0})
            self.wait(0 if number == repeat - 1 else interval)
        self.wait(wait)


class BridgeConsole:
    def __init__(self, client, lock_path, errors=(), clock=time.monotonic, pause=time.sleep):
        self.client = client
        self.lock_path = Path(lock_path)
        self.errors = tuple(errors)
        self.now = clock
        self.sleep = pause

    def _before_input(self):
        if self.lock_path.exists():
            raise StopSurvey("実機ロックが有効になった")

    def _post(self, path, body, total_ms=0):
        self._before_input()
        try:
            return self.client.post(path, body, timeout=15.0 + total_ms / 1000.0)
        except self.errors as exc:
            payload = getattr(exc, "payload", None)
            code = payload.get("error") if isinstance(payload, dict) else None
            refused = code in REFUSED or getattr(exc, "status", None) == 400          # 400 は入力の値の間違い。待っても直らない
            raise (StopSurvey if refused else ConnectionLost)("入力を送れない: {}{}".format(exc, "（{}）".format(code) if code else ""))

    def frame(self):
        last = None
        for _ in range(4):
            try:
                data, _headers = self.client.request("GET", "/frame", query={"format": "png", "scale": 1.0, "quality": 85},
                                                     raw=True)
                image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
                if image is not None:
                    if image.shape[:2] != (720, 1280):
                        raise StopSurvey("映像の大きさが 1280x720 ではない: {}".format(image.shape[:2]))
                    return image
                last = "画像を読めない"
            except self.errors as exc:
                last = exc
            self.sleep(0.3)
        raise StopSurvey("映像を取得できない: {}".format(last))

    def press(self, name, ms=150):
        self._post("/press", {"controls": [name], "ms": float(ms), "repeat": 1, "interval_ms": 0.0,
                              "wait_after_ms": 0.0, "pause_command": False, "allow_long_home": False}, ms)

    def stick(self, side, angle, ms, mag=1.0):
        self._post("/stick", {"stick": side, "angle": normal_angle(angle), "mag": float(mag), "ms": float(ms),
                              "pause_command": False}, ms)

    def dash(self, angle, ms):
        """ZA_story と同じく、倒してから 0.1 秒後に B を押し続ける。"""
        tilt = "LS@{:.1f}".format(normal_angle(angle))
        steps = [{"hold": [tilt]}, {"wait": 100.0}, {"hold": ["B"]}, {"wait": float(max(0, ms - 100))},
                 {"release": ["B"]}, {"release": [tilt]}]
        self._post("/sequence", {"steps": steps, "pause_command": False, "allow_long_home": False}, ms)

    @staticmethod
    def can_glide():
        """ZA_ROTOM_GLIDE を読み出せるか。"""
        return RiftRoutes.load_rotom_glide() is not None

    def rotom_glide(self, direction, a_count, **times):
        """ZA_story の ZA_ROTOM_GLIDE を、そのまま呼ぶ（送る手順は1回にまとめる）。読み出せない・引数や使う部品が違う時は False（何も送らない）。"""
        glide, pad = RiftRoutes.load_rotom_glide(), Pad()
        if glide is None:
            return False
        try:
            glide(pad, direction, a_count, **times)
        except (TypeError, AttributeError, NameError):
            return False
        self._post("/sequence", {"steps": pad.steps, "pause_command": False, "allow_long_home": False},
                   sum(step.get("wait", step.get("ms", 0.0)) for step in pad.steps))
        return True

    def neutral(self, reset=False):
        """止める時は、ロック中でも押しっぱなしを必ず離す。
        reset=True は pokecon_ctl.py neutral --reset と同じ立て直し（画面上コントローラーの保持・手動オーバーライドも消す）。
        前の実行が途中で切れた後に入力が届かなかったので、開始時に1回送る（F041・11/28 08:30）。"""
        try:
            self.client.post("/neutral", {"reset": bool(reset), "pause_command": False}, timeout=10.0)
        except self.errors:
            pass
