import json
import os
import shutil
import tempfile
import types
import unittest

from helpers import make_workspace

import patches
import replay_core
from plugin_api import GamePlugin

try:
    import cv2
    import numpy as np
except ImportError:  # pragma: no cover
    cv2 = np = None


def write_session(path, packets, video_frames=None):
    os.makedirs(path, exist_ok=True)
    outputs = {}
    if video_frames is not None:
        video = os.path.join(path, "clean.avi")
        writer = cv2.VideoWriter(video, cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (128, 72))
        for frame in video_frames:
            writer.write(frame)
        writer.release()
        outputs["clean"] = "clean.avi"
    with open(os.path.join(path, "session.json"), "w", encoding="utf-8") as f:
        json.dump({"session_id": "rec1", "active_duration": 8.0, "outputs": outputs}, f)
    with open(os.path.join(path, "inputs.jsonl"), "w", encoding="utf-8") as f:
        for i, (t, buttons, hat) in enumerate(packets):
            f.write(json.dumps({"kind": "input", "line": i + 1, "time": t, "buttons": buttons, "hat": hat,
                                "left_stick": None, "right_stick": None}) + "\n")


def pattern(seed):
    rng = np.random.RandomState(seed)
    return cv2.resize(rng.randint(0, 255, (9, 16, 3)).astype(np.uint8), (128, 72), interpolation=cv2.INTER_NEAREST)


PACKETS = [(1.0, ["A"], "CENTER"), (2.0, [], "UP"), (3.0, ["HOME", "B"], "CENTER"), (4.0, [], "CENTER"), (6.0, ["A"], "CENTER")]


class SessionAndCompositionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ws = make_workspace(os.path.join(self.tmp, "ws"))
        self.session = os.path.join(self.tmp, "rec")
        write_session(self.session, PACKETS)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_packets_carry_state_and_drop_home(self):
        got = patches.RecordingSession(self.session).packets(1.5, 4.5)
        self.assertEqual([(p["t"], p["buttons"], p["hat"]) for p in got],
                         [(0.0, ["A"], "CENTER"), (0.5, [], "UP"), (1.5, ["B"], "CENTER"), (2.5, [], "CENTER")])

    def test_add_ranges_and_adoption(self):
        pid = patches.add_patch(self.ws, "S003", self.session)
        p = patches.get_patch(self.ws, pid)
        self.assertEqual((pid, p["base_range"], p["patch"]["range"], p["status"]), ("p1", [70.0, 200.0], [0.0, 8.0], "確認待ち"))
        self.assertEqual(self.ws.entry(self.ws.resolve("S003"))["patches"], ["p1"])
        patches.record_replay(self.ws, pid, {"ok": True, "status": "ok", "start_score": 0.9, "end_score": 0.9})
        patches.set_ranges(self.ws, pid, base_range=[72.0, 190.0])
        self.assertEqual(patches.get_patch(self.ws, pid)["replays"], [])  # 区間を変えたらやり直し
        self.assertIsNone(patches.record_replay(self.ws, pid, {"ok": True, "status": "ok"}))
        self.assertIsNone(patches.record_replay(self.ws, pid, {"ok": False, "status": "end_mismatch"}))
        for _ in range(2):
            self.assertIsNone(patches.record_replay(self.ws, pid, {"ok": True, "status": "ok"}))
        self.assertEqual(patches.record_replay(self.ws, pid, {"ok": True, "status": "ok"}), "採用")
        self.assertEqual(self.ws.status(self.ws.resolve("S003")), "実機安定")
        # 場面の試行は区間を変える前の 1 回も残る（差し替えの再生確認の記録だけがやり直しになる）
        self.assertEqual(len(self.ws.entry(self.ws.resolve("S003"))["attempts"]), 6)


class FakeFormat(object):
    def __init__(self, log):
        self.log = log

    def resetAllButtons(self):
        self.log.append("reset")

    def unsetHat(self):
        pass

    def unsetDirection(self, _tilts):
        pass


class FakeKeys(object):
    def __init__(self):
        self.sent = []
        self.format = FakeFormat(self.sent)
        self.holdButton = []

    def input(self, controls):
        self.sent.append(tuple(controls))


KEYS_MODULE = types.SimpleNamespace(
    Button=types.SimpleNamespace(**{n: n for n in replay_core.ALLOWED_BUTTONS}),
    Hat=types.SimpleNamespace(**{v: "HAT_" + v for v in replay_core.HATS.values()}),
    Stick=types.SimpleNamespace(LEFT="LS", RIGHT="RS"), Tilt=[], Direction=lambda s, xy: (s, xy))


class FakeClock(object):
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(seconds, 0.001)


@unittest.skipIf(cv2 is None, "cv2 がありません")
class ReplayerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.start, self.end, self.other = pattern(1), pattern(2), pattern(3)
        for name, img in (("s.jpg", self.start), ("e.jpg", self.end)):
            cv2.imwrite(os.path.join(self.tmp, name), img)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def request(self, packets):
        return {"request_id": "r1", "patch_id": "p1", "packets": packets, "duration": 1.0,
                "start_ref": os.path.join(self.tmp, "s.jpg"), "end_ref": os.path.join(self.tmp, "e.jpg"),
                "region": None, "threshold": 0.8, "end_wait": 1.0, "result_dir": self.tmp}

    def run_replay(self, packets, frames):
        keys, clock = FakeKeys(), FakeClock()
        frames = list(frames)
        r = replay_core.Replayer(self.request(packets), keys, KEYS_MODULE,
                                 read_frame=lambda: frames.pop(0) if len(frames) > 1 else frames[0],
                                 check_alive=lambda: None, clock=clock, sleep=clock.sleep, log=lambda *_: None)
        return r.run(), keys

    def test_sends_states_in_order_then_neutral(self):
        packets = [{"t": 0.0, "buttons": ["A"], "hat": "CENTER"}, {"t": 0.5, "buttons": [], "hat": "UP"}]
        result, keys = self.run_replay(packets, [self.start, self.other, self.end])
        self.assertEqual((result["ok"], result["status"]), (True, "ok"))
        self.assertEqual([s for s in keys.sent if s != "reset"], [("A",), ("HAT_TOP",), ()])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "end_actual.jpg")))

    def test_start_mismatch_sends_nothing(self):
        result, keys = self.run_replay([{"t": 0.0, "buttons": ["A"], "hat": "CENTER"}], [self.other])
        self.assertEqual(result["status"], "start_mismatch")
        self.assertEqual(keys.sent, [])

    def test_end_mismatch(self):
        result, _ = self.run_replay([{"t": 0.0, "buttons": ["B"], "hat": "CENTER"}], [self.start, self.other])
        self.assertEqual((result["ok"], result["status"]), (False, "end_mismatch"))

    def test_home_is_rejected_before_anything(self):
        keys = FakeKeys()
        r = replay_core.Replayer(self.request([{"t": 0.0, "buttons": ["HOME"], "hat": "CENTER"}]), keys, KEYS_MODULE,
                                 read_frame=lambda: self.start, check_alive=lambda: None)
        with self.assertRaises(replay_core.ReplayError):
            r.run()
        self.assertEqual(keys.sent, [])


@unittest.skipIf(cv2 is None, "cv2 がありません")
class RunCheckTest(unittest.TestCase):
    def test_three_passes_adopt_patch(self):
        import replay_check
        tmp = tempfile.mkdtemp()
        try:
            ws = make_workspace(os.path.join(tmp, "ws"))
            session = os.path.join(tmp, "rec")
            write_session(session, PACKETS, [pattern(i % 5) for i in range(80)])
            pid = patches.add_patch(ws, "S001", session, patch_range=[1.0, 5.0])
            calls = []
            bridge = types.SimpleNamespace(ensure_command=lambda: calls.append("ensure"), running=lambda: False,
                                           start=lambda: calls.append("start"), answer_record_dialog=lambda: None)
            old = replay_check.REQUEST
            replay_check.REQUEST = os.path.join(tmp, "replay", "request.json")
            try:
                results = replay_check.run_check(
                    ws, GamePlugin(ws.dir, ws.config), pid, times=3, bridge=bridge, log=lambda *_: None,
                    wait=lambda path, timeout: {"ok": True, "status": "ok", "start_score": 0.95, "end_score": 0.9,
                                                "result_path": path},
                    sleep=lambda _s: None)
                with open(replay_check.REQUEST, encoding="utf-8") as f:
                    request = json.load(f)
            finally:
                replay_check.REQUEST = old
            self.assertEqual(calls, ["ensure", "start", "start", "start"])
            self.assertEqual(len(results), 3)
            self.assertEqual([p["t"] for p in request["packets"]], [0.0, 1.0, 2.0, 3.0])
            self.assertTrue(os.path.exists(request["start_ref"]) and os.path.exists(request["end_ref"]))
            self.assertEqual(patches.get_patch(ws, pid)["status"], "採用")
            self.assertEqual(ws.status(ws.resolve("S001")), "実機安定")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
