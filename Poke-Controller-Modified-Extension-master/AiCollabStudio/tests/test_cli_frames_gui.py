import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest

from helpers import make_workspace

import aicollab
from plugin_api import GamePlugin, load_plugin


def run_cli(ws_dir, *args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = aicollab.main(["--ws", ws_dir] + list(args))
    return code, out.getvalue(), err.getvalue()


class CliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        make_workspace(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_next_show_and_collapsed_greens(self):
        code, out, _ = run_cli(self.tmp, "next", "--colors", "赤")
        self.assertEqual(code, 0)
        self.assertIn("S003", out)
        self.assertIn("…緑 1 区間", out)
        self.assertIn("長い・折れの多い移動", out)

    def test_write_commands_and_report(self):
        run_cli(self.tmp, "set", "S003", "--status", "方針あり", "--policy", "角から押す")
        for _ in range(3):
            code, out, _ = run_cli(self.tmp, "attempt", "S003", "--result", "fail")
        self.assertIn("要ユーザー録画", out)
        run_cli(self.tmp, "ask", "S001", "ここはどこ？", "--frame", "12.5")
        code, out, _ = run_cli(self.tmp, "report")
        self.assertIn("要ユーザー録画: S003", out)
        self.assertIn("未回答 S001 q1", out)

    def test_unknown_scene_is_an_error(self):
        code, _, err = run_cli(self.tmp, "show", "S999")
        self.assertEqual(code, 2)
        self.assertIn("場面が見つかりません", err)


class PluginTest(unittest.TestCase):
    def test_frame_times_prefer_hard_segments(self):
        from helpers import SCENES
        times = GamePlugin("", {}).scene_frame_times(SCENES[0], n=3)
        self.assertEqual(times, [0.5, 25.0, 39.5])

    def test_load_plugin_from_workspace(self):
        tmp = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmp, "p.py"), "w", encoding="utf-8") as f:
                f.write("from plugin_api import GamePlugin\nclass P(GamePlugin):\n    name = 'x'\n")
            plugin = load_plugin(tmp, {"plugin": {"path": "p.py", "class": "P"}})
            self.assertEqual(plugin.name, "x")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class FramesTest(unittest.TestCase):
    def test_reader_and_scene_frames(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("cv2 がありません")
        from frames import VideoReader, extract_scene_frames
        tmp = tempfile.mkdtemp()
        try:
            video = os.path.join(tmp, "v.avi")
            writer = cv2.VideoWriter(video, cv2.VideoWriter_fourcc(*"MJPG"), 10.0, (64, 36))
            for i in range(50):
                writer.write(np.full((36, 64, 3), i * 5, dtype=np.uint8))
            writer.release()
            reader = VideoReader(video)
            self.assertAlmostEqual(float(reader.frame_at(2.0).mean()), 100.0, delta=4.0)
            reader.close()
            ws = make_workspace(os.path.join(tmp, "ws"), config={"video": video})
            scene = dict(ws.resolve("S001"), end=4.0, segments=[])
            paths = extract_scene_frames(ws, GamePlugin(ws.dir, ws.config), scene, n=2, width=32)
            self.assertEqual([round(t, 1) for t, _ in paths], [0.5, 3.5])
            self.assertTrue(all(os.path.getsize(p) > 0 for _, p in paths))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class GuiSmokeTest(unittest.TestCase):
    def test_app_lists_jumps_and_saves(self):
        import tkinter as tk
        try:
            import studio
            tmp = tempfile.mkdtemp()
            make_workspace(tmp)
            app = studio.App(tmp)
        except tk.TclError as exc:
            self.skipTest("Tk が使えません: %s" % exc)
        try:
            app.withdraw()
            app.update()
            self.assertEqual(len(app.tree.get_children()), 3)
            self.assertEqual(app.current, "S001")
            app.color_vars["green"].set(False)
            app.refresh_list()
            app.jump(1)
            self.assertEqual(app.current, "S003")
            app.status_box.set("方針あり")
            app.policy_text.insert("1.0", "角から押す")
            app.save_policy()
            with open(os.path.join(tmp, "workbook.json"), encoding="utf-8") as f:
                entry = json.load(f)["scenes"]["blank@70.0"]
            self.assertEqual((entry["status"], entry["policy"]), ("方針あり", "角から押す"))
            self.assertIn("方針あり", app.tree.item("S003", "values"))
        finally:
            app.on_close()
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
