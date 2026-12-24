"""知らせや確認の窓が開いている間・表示できない出力が来た後も、Commands の出力の表示が続く（台帳 F154 ほか）。

2026-12-17 の実機: 「Recording: ドライブ容量不足」の知らせが開いている約19分、Output#1 が更新されなかった。
"""
import gc
import os
import queue
import sys
import threading
import time
import tkinter as tk
import types
import unittest
from tkinter import ttk
from unittest import mock

import numpy as np

SERIAL_CONTROLLER = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "SerialController"))
if SERIAL_CONTROLLER not in sys.path:
    sys.path.insert(0, SERIAL_CONTROLLER)

METHODS = ("_drain_gui_actions", "_drain_output_views", "_drain_pending_panel_outputs", "_drain_command_text_output",
           "_queue_command_text_output", "_show_output_now", "display_output_image", "show_output",
           "_area_capture_preview_slot", "_output_slot", "_slot_enabled", "_output_target", "_output_text_widget",
           "_panel_image_size")


class OutputKeepsUpdatingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import Window
        cls.Window, cls.App = Window, Window.PokeControllerApp

    def setUp(self):
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest("Tk is not available: {}".format(error))
        self.addCleanup(gc.collect)     # Tk の変数を、次の試験の別スレッドではなくここで片づける
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        variable = lambda value: tk.StringVar(self.root, value)
        slots = {"left_top": "Log: Output#3", "left_bottom": "Log: Output#4",
                 "right_top": "Log: Output#1", "right_bottom": "Log: Output#2"}
        self.app = app = types.SimpleNamespace(
            root=self.root, _gui_action_queue=queue.Queue(), _view_updates=queue.SimpleQueue(), _logger=mock.Mock(),
            _main_thread=threading.current_thread(), _output_image_error="",
            _pending_panel_output_lock=threading.Lock(), _pending_panel_outputs={},
            _pending_command_text_lock=threading.Lock(), _pending_command_text={},
            _command_text_last_prune=0.0, _command_text_last_scroll={}, _last_results={},
            area_capture_output_target=variable("Disabled"), panel_sides=variable("Both sides"),
            left_panel_count=variable("2"), right_panel_count=variable("2"),
            panel_slots={slot: variable(value) for slot, value in slots.items()}, panel_widgets={})
        for slot in slots:
            frame = ttk.LabelFrame(self.root)
            app.panel_widgets[slot] = (frame, ttk.Label(frame), tk.Text(frame, state="disabled"))
        app.text_area_1 = app.panel_widgets["right_top"][2]
        app.text_area_2 = app.panel_widgets["right_bottom"][2]
        for name in METHODS:
            if hasattr(self.App, name):
                setattr(app, name, types.MethodType(getattr(self.App, name), app))
        app._replace_text = getattr(self.App, "_replace_text", None)
        for name in ("_drain_gui_actions", "_drain_output_views"):
            if hasattr(app, name):
                self.root.after(0, getattr(app, name))

    def from_worker(self, function, *args, **kwargs):
        worker = threading.Thread(target=function, args=args, kwargs=kwargs)
        worker.start()
        worker.join(5)

    def shown(self, text, area=None, seconds=3.0):
        """Run Tk until the text is on the screen; False when it does not come."""
        area = area or self.app.text_area_1
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            if text in area.get("1.0", "end"):
                return True
            time.sleep(0.01)
        return False

    def test_output_goes_on_while_a_queued_callback_waits_for_its_dialog(self):
        seen = []

        def opens_a_dialog():
            self.from_worker(self.app._queue_command_text_output, "Output#1", "w", "STEP_39")
            seen.append(self.shown("STEP_39"))          # ダイアログのイベントループの代わり（閉じるまで戻らない）

        self.app._gui_action_queue.put(opens_a_dialog)
        end = time.monotonic() + 10
        while not seen and time.monotonic() < end:
            self.root.update()
        self.assertEqual(seen, [True])

    def test_the_other_live_displays_go_on_too(self):
        app, shown = self.app, []
        for name in ("_pending_image_detection_value_lock", "_record_detection_events_lock",
                     "_pending_analysis_rule_results_lock", "_pending_image_assist_results_lock"):
            setattr(app, name, threading.Lock())
        app._record_detection_events, app._pending_image_detection_values = {}, {}
        app._pending_image_detection_value_queued = app._pending_analysis_rule_results_queued = False
        app._pending_image_assist_results_queued = False
        app._show_image_detection_value = lambda detail, refresh: shown.append(detail["name"])
        app._show_analysis_rule_results = app._show_image_assist_results = shown.extend
        for name in ("receive_image_detection_event", "_drain_image_detection_value", "_queue_analysis_rule_results",
                     "_drain_analysis_rule_results", "_queue_image_assist_results", "_drain_image_assist_results"):
            setattr(app, name, types.MethodType(getattr(self.App, name), app))
        seen = []

        def opens_a_dialog():
            self.from_worker(app.receive_image_detection_event, {"name": "A.png", "score": 0.9, "show_value": True})
            self.from_worker(app._queue_analysis_rule_results, ["ルール"])
            self.from_worker(app._queue_image_assist_results, ["アシスト"])
            end = time.monotonic() + 3
            while len(shown) < 3 and time.monotonic() < end:
                self.root.update()
                time.sleep(0.01)
            seen.append(sorted(shown))

        app._gui_action_queue.put(opens_a_dialog)
        end = time.monotonic() + 10
        while not seen and time.monotonic() < end:
            self.root.update()
        self.assertEqual(seen, [["A.png", "アシスト", "ルール"]])

    def test_an_image_that_cannot_be_drawn_does_not_stop_the_output(self):
        for number, image in enumerate((np.zeros((0, 0), np.uint8), np.zeros((4, 4, 2), np.uint8), "not an image")):
            with self.subTest(image=type(image).__name__, number=number):
                self.from_worker(self.app.show_output, "Output#1", image=image)
                self.from_worker(self.app.show_output, "Output#2", text="other {}".format(number))
                self.assertTrue(self.shown("other {}".format(number), self.app.text_area_2))
                self.from_worker(self.app._queue_command_text_output, "Output#1", "w", "after {}".format(number))
                self.assertTrue(self.shown("after {}".format(number)))
                done = []
                self.app._gui_action_queue.put(lambda: done.append(True))
                end = time.monotonic() + 3
                while not done and time.monotonic() < end:
                    self.root.update()
                self.assertEqual(done, [True])           # Stop などの待ち行列も動き続ける

    def test_disk_space_notice_does_not_wait_and_is_reused(self):
        violations = [{"label": "録画", "drive": "D:", "free_gb": 40.0, "used_percent": 97.1}]
        snapshot = {"minimum": 5.0, "maximum": 97.0}
        after = []
        with mock.patch.object(self.Window.tkmsg, "showerror", side_effect=AssertionError("modal")):
            for _ in range(2):
                self.app._gui_action_queue.put(lambda: self.App._show_disk_probe_violation(
                    self.app, "recording", snapshot, violations))
            self.app._gui_action_queue.put(lambda: after.append(True))
            end = time.monotonic() + 5
            while not after and time.monotonic() < end:
                self.root.update()
        self.assertEqual(after, [True])
        self.app._logger.warning.assert_not_called()
        windows = [child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel)]
        self.assertEqual([window.title() for window in windows], ["Recording: ドライブ容量不足"])
        self.assertIsNone(windows[0].grab_current())
        label = next(child for child in windows[0].winfo_children() if isinstance(child, ttk.Label))
        self.assertIn("空き 40.00 GB / 使用率 97.1%", str(label.cget("text")))
        self.assertIn("最大使用率 97.0%", str(label.cget("text")))
        self.from_worker(self.app._queue_command_text_output, "Output#1", "w", "STEP_40")
        self.assertTrue(self.shown("STEP_40"))
        buttons = next(child for child in windows[0].winfo_children() if isinstance(child, ttk.Frame))
        buttons.winfo_children()[-1].invoke()
        self.assertEqual([c for c in self.root.winfo_children() if isinstance(c, tk.Toplevel)], [])

    def test_the_monitor_tells_only_when_it_could_not_start(self):
        """台帳 F215: 空き容量の確認を待っているだけで「自動開始できませんでした」と、録画が始まる開始のたびに出ていた。"""
        app, full = self.app, [{"label": "録画", "drive": "D:", "free_gb": 0.1, "used_percent": 99.0}]
        for name in ("_auto_arm_command_monitor_recording", "_arm_command_monitor_recording", "_recording_disk_space_ok",
                     "_tell_monitor_not_armed"):
            if hasattr(self.App, name):
                setattr(app, name, types.MethodType(getattr(self.App, name), app))
        app._record_storage_destination_key, app._youtube_recording_config_snapshot = lambda: "pc", dict
        app._recording_disk_probe_snapshot = lambda: {"key": "D:", "paths": [("録画", "D:/")], "minimum": 1.0, "maximum": 97.0}
        app._command_monitor_visual_detector = app._command_monitor_input_tracker = mock.Mock()
        app._refresh_command_monitor_tree = app._select_recording_mode_page = lambda: None
        app.record_monitor_auto_arm, app.record_mode = tk.BooleanVar(self.root, True), tk.StringVar(self.root, "CommandMonitor")
        app.record_monitor_status, app.recorder = tk.StringVar(self.root), types.SimpleNamespace(active=False)
        for case, violations, told in (("空きがある", [], 0), ("空きが足りない", full, 1), ("映像が無い", [], 1), ("Audio を使わない", [], 1),
                                       ("確認の間に終わった", full, 0), ("確認の間に止めた", full, 0),
                                       ("確認が長い・空きがある", [], 1), ("確認が長い・空きが足りない", full, 2)):
            with self.subTest(case=case):
                checked = threading.Event()
                app._disk_probe_results, app._record_disk_last_ok = {}, True
                app.record_armed, app.show_output, app._command_monitor_begin_session = False, mock.Mock(), mock.Mock()
                app.camera = types.SimpleNamespace(image_bgr=None if case == "映像が無い" else object())
                app._confirm_selected_audio_for_use = lambda show_popup: case != "Audio を使わない"
                app.cur_command = command = types.SimpleNamespace(alive=True, thread=None)
                app.MONITOR_DISK_REMIND_SECONDS = 0.1 if "長い" in case else 15
                with mock.patch.object(self.Window, "disk_space_violations",
                                       side_effect=lambda *_args, **_kwargs: checked.wait(5) and violations):
                    app._auto_arm_command_monitor_recording()
                    command.thread = None if case == "確認の間に終わった" else types.SimpleNamespace(is_alive=lambda: True)
                    command.alive = case not in ("確認の間に終わった", "確認の間に止めた")
                    self.pump(0.3)
                    self.assertEqual(app.show_output.call_count, int(case == "映像が無い" or "長い" in case))     # 確認中は、まだ失敗ではない
                    checked.set()
                    self.pump(0.6)
                self.assertEqual((app.show_output.call_count, app.record_armed), (told, "空きがある" in case))
                texts = [call.kwargs["text"] for call in app.show_output.call_args_list]
                if "長い" in case:
                    self.assertIn("まだ始めていません", texts.pop(0))
                for text in texts:
                    self.assertIn("自動開始できませんでした", text)
                reason = "容量制限" if violations else {"映像が無い": "カメラ映像がありません", "Audio を使わない": "Audio"}.get(case, "監視開始")
                self.assertIn(reason, app.record_monitor_status.get())

    def pump(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            time.sleep(0.01)

    def test_a_reused_notice_is_raised_only_while_this_pokecon_is_in_front(self):
        for front in (True, False):
            with self.subTest(front=front), mock.patch.object(tk.Toplevel, "lift") as lift, mock.patch.object(
                    self.Window, "dialog_owner_attachment_allowed", return_value=front):
                for _ in range(2):
                    self.App._show_notice(self.app, "restart", "再起動しません", "実行中です")
                self.assertEqual(lift.called, front)
                self.App._close_notice(self.app, "restart")


if __name__ == "__main__":
    unittest.main()
