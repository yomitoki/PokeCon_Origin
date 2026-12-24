"""両側の枠の図（2026-12-23・台帳 F183）と、出力の置き場所（F186・F187）。

ユーザー「両側でグラフィカルな画面を用意し、コマンドなどの出力に応じて再度画面にグラフィカルな表示などを
行えること」。Commands の出力から図の材料を作る所は Tk なしで、画面は本物の Tk（画面の外に置いた窓）で確かめる。
"""
import os
import sys
import threading
import time
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest import mock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SERIAL_CONTROLLER = ROOT / "SerialController"
if str(SERIAL_CONTROLLER) not in sys.path:
    sys.path.insert(0, str(SERIAL_CONTROLLER))
os.chdir(SERIAL_CONTROLLER)

import Window  # noqa: E402
from Commands.CommandBase import Command  # noqa: E402
from Commands.PythonCommandBase import PythonCommand  # noqa: E402
from CompanionPane import CompanionPane, bind_companion_command  # noqa: E402
from GraphicOutput import (COMPANION, MAIN, PANEL_CONTENTS, CommandFeed, GraphicModel, GraphicView,  # noqa: E402
                           both_sides_layout, panel_content, panel_photo)
from GraphicOutput.model import DETECTION_SECONDS, Graphic  # noqa: E402
from PreviewSizing import PreviewSizing  # noqa: E402

MAIN_SCREEN = """#========================================#
 STATE_MAIN_FUNCTION :: MAIN_2_Y_V_LANK :: {step}
 SKILL_CHANGE_FUNCTION :: COMMON_SKILL_CHANGE_START
#========================================#
"""
SUB_SCREEN = """=================
 ZONECOUNT
[ 4 :0/6][ 7 :1/7]
[ 8 :{zone}/6]
 STATE_MAIN_FUNCTION :: MAIN_6_C_LANK
 battlecount::{battles}
 timechangemiss_count::3/60
 low:4/6 mid:0/0
"""


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


class GraphicModelTests(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        self.model = GraphicModel(self.clock)
        self.model.begin("サンプル")

    def feed(self, text, seconds=0, **options):
        self.model.feed(text, **options)
        self.model.digest()
        self.clock.now += seconds

    def test_rewritten_status_screen_becomes_state_and_history(self):
        for step, seconds in (("STEP_1", 10), ("STEP_1", 20), ("STEP_2", 5), ("STEP_3", 7)):
            self.feed(MAIN_SCREEN.format(step=step), seconds, source="Output#1", clear=True)
        current = self.model.current()
        self.assertEqual((current.text, current.group), ("STEP_3", "MAIN_2_Y_V_LANK"))
        self.assertEqual(current.seconds(self.clock.now), 7)
        self.assertEqual([(step.text, step.seconds(self.clock.now)) for step in self.model.flow()],
                         [("STEP_3", 7), ("STEP_2", 5), ("STEP_1", 30)])
        self.assertEqual([fact.text for fact in self.model.texts()], ["STEP_3", "COMMON_SKILL_CHANGE_START"])
        # 上書きの画面から消えた項目は、図からも消える
        for _ in range(2):
            self.feed(" STATE_MAIN_FUNCTION :: MAIN_2_Y_V_LANK :: STEP_4\n", source="Output#1", clear=True)
        self.assertEqual([fact.text for fact in self.model.texts()], ["STEP_4"])

    def test_counters_ratios_and_grid_cells(self):
        self.feed(SUB_SCREEN.format(zone=2, battles=5))
        self.feed(SUB_SCREEN.format(zone=3, battles=6))
        self.assertEqual({fact.name: fact.text for fact in self.model.ratios()}, {
            "ZONECOUNT 4": "0/6", "ZONECOUNT 7": "1/7", "ZONECOUNT 8": "3/6",
            "timechangemiss_count": "3/60", "low": "4/6"})     # 0/0 は対象なし
        self.assertEqual([(fact.name, fact.value, [value for _at, value in fact.history])
                          for fact in self.model.numbers()], [("battlecount", 6.0, [5.0, 6.0])])

    def test_a_line_that_changes_is_not_the_title_of_the_cells(self):
        """時刻や回数の行を見出しにすると、値が変わるたびに別の項目が増える。"""
        for second in range(3):
            self.feed("経過時間 :: 01:23:0{0}\n[ 1 :{0}/6][ 2 :5/6]\n残り {0} 匹\n[ 3 :{0}/6]\n".format(second), clear=True)
        self.assertEqual([(fact.name, fact.text) for fact in self.model.ratios()], [("1", "2/6"), ("2", "5/6"), ("3", "2/6")])

    def test_plain_sentences_become_flow_and_counts(self):
        for _ in range(3):
            self.feed("おくりものを受け取ります\nリセットします\n", 4)
        self.feed("12回目のリセット\n捕獲数: 7匹\nエンカウント失敗\n")
        self.assertEqual(self.model.repeats(), [("おくりものを受け取ります", 3), ("リセットします", 3)])
        self.assertEqual({fact.name: fact.value for fact in self.model.numbers()}, {"リセット": 12.0, "捕獲数": 7.0})
        self.assertEqual(self.model.current().text, "エンカウント失敗")
        self.assertTrue(self.model.current().trouble)

    def test_a_log_with_the_time_and_a_tag_reads_like_the_others(self):
        """SSR_Story_v3 の実行ログの形（時刻と [v3] が全部の行に付く）。"""
        self.feed("12:34:56 [v3] 場面 2-4 研究所へ行く\n12:35:01 [v3] map_move: もう 研究所 にいます（地図）\n", seconds=74)
        self.feed("12:36:10 [v3] 場面 2-5 の 3 から\n12:36:11 [v3] 戦闘が終わってフィールドに戻りました\n")
        self.assertEqual((self.model.current().text, self.model.current().name), ("2-5 の 3 から", "場面"))
        self.assertEqual(self.model.sentence().text, "戦闘が終わってフィールドに戻りました")     # 場面の途中の様子
        self.feed("12:36:20 [v3] 場面 2-5 の 3 から\n12:36:21 [v3] 場面 2-6 道路\n")
        self.assertIsNone(self.model.sentence())                                            # 前の場面の文は出さない
        self.feed("12:36:22 [v3] 場面 2-5 の 3 から\n")
        self.assertEqual([(step.text, step.seconds(self.clock.now)) for step in self.model.flow()][-1],
                         ("2-4 研究所へ行く", 74.0))
        self.feed("12:36:12 [v3] 状態:探索\n12:36:13 [v3] 捕獲数: 7匹\n12:36:14 [v3] リセット: 3/8\n")
        self.assertEqual({fact.name: fact.text for fact in self.model.facts.values()},
                         {"場面": "2-5 の 3 から", "状態": "探索", "捕獲数": "7匹", "リセット": "3/8"})
        model = GraphicModel(self.clock)
        model.feed("[ 8 :2/6]\n12:34:56 [v3] 押し直します\n12:34:59 [v3] 押し直します\n10:30 開店\n")
        model.digest()
        self.assertEqual(model.repeats(), [("押し直します", 2)])
        self.assertEqual([fact.text for fact in model.ratios()], ["2/6"])
        self.assertIn("10:30 開店", model.counts)

    def test_split_writes_of_one_print_are_one_line(self):
        for part in ("状態:", " ", "探索中", "\n"):
            self.model.feed(part)
        self.model.digest()
        self.assertEqual(self.model.current().text, "探索中")

    def test_detections_from_event_and_printed_value(self):
        self.model.detect({"name": "A.png", "score": 0.91, "threshold": 0.8, "matched": True})
        self.model.feed("Template/B.png ZNCC value: 0.412000 / threshold: 0.700000\n")
        self.model.digest()
        self.assertEqual([(row["name"], row["score"], row["threshold"], row["matched"])
                          for row in self.model.detection_rows()],
                         [("B.png", 0.412, 0.7, False), ("A.png", 0.91, 0.8, True)])
        # 調べなくなった画像は消える。止まった Command は、止まった時の一致度を残す
        self.model.set_running(False)
        self.clock.now += 100
        self.assertEqual(len(self.model.detection_rows()), 2)
        self.model.set_running(True)
        self.assertEqual(self.model.detection_rows(), [])

    def test_new_command_clears_the_previous_figures(self):
        self.feed("捕獲数: 7匹\n")
        self.model.feed("前の Command の残り: 1匹\n")
        self.model.begin("次")
        self.model.feed("捕獲数: 1匹\n")
        self.model.digest()
        self.assertEqual((self.model.command, [fact.text for fact in self.model.numbers()]), ("次", ["1匹"]))

    def test_shape_of_the_value_picks_the_figure(self):
        image = np.zeros((720, 1280, 3), np.uint8)
        for value, kind in ((3, "number"), ("3/8", "progress"), ((3, 8), "progress"), ({"通常": 5, "色違い": 1}, "bars"),
                            ([1, 2, 3], "line"), (np.arange(4), "line"), ([["名前", "Lv"], ["ピカチュウ", 5]], "table"),
                            (image, "image"), ("メモ", "text")):
            self.model.show("図", value)
            self.model.digest()
            self.assertEqual(self.model.graphics["図"].kind, kind)
        self.model.show("図", image)
        image[:] = 255                      # Commands が同じ配列を使い回しても、図は渡した時のまま
        self.model.digest()
        self.assertEqual(self.model.graphics["図"].data.shape, (360, 640, 3))
        self.assertEqual(int(self.model.graphics["図"].data.max()), 0)
        for value in (0.2, 0.5, 0.4):
            self.model.show("HP", value, kind="line")
        self.model.digest()
        self.assertEqual(self.model.graphics["HP"].data, [0.2, 0.5, 0.4])
        self.model.show("HP")
        self.model.digest()
        self.assertEqual(list(self.model.graphics), ["図"])
        for bad in ({"通常": "x"}, np.zeros((9, 16, 2), np.uint8), np.zeros((9, 16, 5), np.uint8), np.zeros((0, 16, 3), np.uint8)):
            with self.assertRaises(ValueError):
                self.model.show("図", bad)
        with self.assertRaises(ValueError):
            self.model.show("図", 3, kind="pie")

    def test_waiting_figures_keep_only_the_newest_of_each_name(self):
        """画面側が止まっている間に送り続けられても、画像がたまらない。最後の図は、順に読んだ時と同じ。"""
        image = np.zeros((90, 160, 3), np.uint8)
        for index in range(300):
            image[:] = index % 256
            self.model.show("画面", image)
            self.model.show("HP", index, kind="line")
            self.model.show("個別 {}".format(index % 30), index)
            self.clock.now += 0.01
        waiting = [graphic for graphics in self.model._shows.values() for graphic in graphics]
        self.assertEqual(sum(graphic.kind == "image" for graphic in waiting), 1)
        self.assertLess(len(waiting), 200)
        self.model.digest()
        self.assertEqual(int(self.model.graphics["画面"].data[0, 0, 0]), 299 % 256)
        self.assertEqual(self.model.graphics["HP"].data, list(range(180, 300)))     # 更新中の図は残る
        self.assertEqual(len(self.model.graphics), 24)
        self.model.show("HP", [1, 2], kind="line")
        self.model.show("HP", 3, kind="line")
        self.model.digest()
        self.assertEqual(self.model.graphics["HP"].data, [1, 2, 3])
        self.model.show("前", 1)
        self.model.show("")                     # 全部消す
        self.model.show("前", 2)
        self.model.digest()
        self.assertEqual([(name, graphic.data) for name, graphic in self.model.graphics.items()], [("前", 2)])

    def test_flood_and_broken_output_stay_bounded_and_quick(self):
        strange = ["", "\x00\x01", "::", ":: ::", "[[[ :1/", "/" * 500, "0/0", "名前 1/0", "あ" * 100000,
                   "%s%d{}", "\r\r\n", "a::b::c::1/0", "NaN: nan", "1e999: 1e999", "x: 9" * 200]
        for text in strange:
            self.model.feed(text + "\n", clear=len(text) % 2 == 0)
            self.model.digest()
        started = time.process_time()
        for index in range(20000):
            self.model.feed("STATE_{0} :: STEP_{0}\nmiss_{0}::{1}/60\nボタンを押しました {0}\n".format(index, index % 60))
        self.model.digest()
        self.assertLess(time.process_time() - started, 2.0)
        self.assertLessEqual(len(self.model.facts), 60)
        self.assertLessEqual(len(self.model.flows), 80)
        self.assertLessEqual(len(self.model.counts), 60)

    def test_many_threads_can_feed_while_the_window_reads(self):
        def work(number):
            for index in range(100):    # 全部で待ち行列の上限より少ない（読み取りが遅れても捨てられない）
                self.model.feed("ACTION_{} :: {}\n".format(number, index))
                self.model.show("図{}".format(number), index)
                self.model.detect({"name": str(number), "score": 0.5})
        workers = [threading.Thread(target=work, args=(number,)) for number in range(6)]
        for worker in workers:
            worker.start()
        while any(worker.is_alive() for worker in workers):
            self.model.digest()
        self.model.digest()
        self.assertEqual({fact.name: fact.value for fact in self.model.numbers()},
                         {"ACTION_{}".format(number): 99.0 for number in range(6)})


class CommandFeedTests(unittest.TestCase):
    def setUp(self):
        self.model = GraphicModel()
        self.seen = []
        self.feed = CommandFeed(self.model, lambda panel, **rest: self.seen.append((panel, rest)),
                                lambda *call: self.seen.append(call), self.seen.append)

    def test_every_output_still_reaches_its_old_destination(self):
        image = np.zeros((40, 60, 3), np.uint8)
        detail = {"name": "A.png", "score": 0.9, "threshold": 0.8, "matched": True}
        self.feed.output("Output#1", text="状態: 探索中", image=image)
        self.feed.text_output("Output#1", "a", "捕獲数: 3匹\n")
        self.feed.text_output("Output#2", "d", None)
        self.feed.detection(detail)
        self.assertEqual(self.seen[0][0], "Output#1")
        self.assertIs(self.seen[0][1]["image"], image)
        self.assertEqual(self.seen[1:], [("Output#1", "a", "捕獲数: 3匹\n"), ("Output#2", "d", None), detail])
        self.model.digest()
        self.assertEqual(self.model.current().text, "探索中")
        self.assertEqual([fact.text for fact in self.model.numbers()], ["3匹"])
        self.assertEqual(self.model.graphics["Output#1"].kind, "image")
        self.assertEqual(len(self.model.detection_rows()), 1)

    def test_output_sent_to_disabled_makes_no_figure(self):
        self.feed.output("Disabled", text="battlecount::3", image=np.zeros((9, 16, 3), np.uint8))
        self.model.digest()
        self.assertEqual((dict(self.model.facts), dict(self.model.graphics)), ({}, {}))
        self.assertEqual([call[0] for call in self.seen], ["Disabled"])

    def test_an_image_that_cannot_be_drawn_is_still_passed_on(self):
        self.feed.output("Output#1", image=np.zeros((0, 0, 3), np.uint8))
        self.assertEqual(len(self.seen), 1)


class CommandApiTests(unittest.TestCase):
    def test_every_print_reaches_a_log_wherever_the_standard_output_goes(self):
        """標準出力の行き先が Output#3・#4 の時、print_t・print_tb などが何も出さなかった（2026-12-24）。"""
        import contextlib
        import io
        for destination, other, same in (("1", "Output#2", "Output#1"), ("2", "Output#1", "Output#2"),
                                         ("3", "Output#1", "Output#3"), ("4", "Output#1", "Output#4")):
            with self.subTest(destination=destination):
                command, got, printed = Command(), [], io.StringIO()
                command.stdout_destination = destination
                command.text_output = lambda panel, mode, text: got.append((panel, mode, text))
                with contextlib.redirect_stdout(printed):
                    command.print_t("a", 1, sep="-", end="|")
                    for mode in "awd":
                        command.print_tb(mode, "b")
                    self.assertEqual((got, printed.getvalue()), ([(other, "a", "a-1|")] + [(other, m, "b\n") for m in "awd"], ""))
                    got.clear()
                    command.print_ts("a", 1, sep="-", end="|")
                    for mode in "awd":
                        command.print_tbs(mode, "b")
                self.assertEqual((got, printed.getvalue()),
                                 ([(same, "a", "a-1|")] + [(same, m, "b\n") for m in "awd"], ""))

    class Sample(PythonCommand):
        NAME = "図の見本"

        def do(self):
            self.show_graphic("捕獲数", 3, unit="匹")
            self.show_graphic("ゾーン8", (2, 6))
            self.show_graphic("だめな値", {"a": object()})

    def setUp(self):
        self.model = GraphicModel()
        patcher = mock.patch.object(Command, "graphic_model", self.model)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_command(self, command):
        command.start(mock.Mock(), None)
        worker = command.thread
        if worker is not None:
            worker.join(10)

    def test_command_draws_figures_and_a_bad_value_does_not_stop_it(self):
        with mock.patch("builtins.print") as printed:
            self.run_command(self.Sample())
        self.model.digest()
        self.assertEqual(self.model.command, "図の見本")
        self.assertEqual([(graphic.name, graphic.kind) for graphic in self.model.graphics.values()],
                         [("捕獲数", "number"), ("ゾーン8", "progress")])
        self.assertTrue(any("だめな値" in str(call) for call in printed.call_args_list))

    def test_companion_command_uses_only_its_own_figures(self):
        companion = GraphicModel()
        feed = CommandFeed(companion, lambda *_args, **_rest: None, lambda *_args: None)
        command = bind_companion_command(self.Sample(), None, None, feed.output, feed.text_output, feed)
        with mock.patch("builtins.print"):
            self.run_command(command)
        command.print_t1("捕獲数: 9匹")
        command.image_detection_event({"name": "A.png", "score": 0.5})
        companion.digest()
        self.model.digest()
        self.assertEqual((companion.command, list(companion.graphics)), ("図の見本", ["捕獲数", "ゾーン8"]))
        self.assertEqual([fact.text for fact in companion.numbers()], ["9匹"])
        self.assertEqual(len(companion.detection_rows()), 1)
        self.assertEqual((self.model.command, list(self.model.graphics), self.model.numbers()), ("", [], []))

    def test_command_without_a_window_ignores_figures(self):
        with mock.patch.object(Command, "graphic_model", None):
            self.run_command(self.Sample())


class TkCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            cls.root = tk.Tk()
        except tk.TclError as error:
            raise unittest.SkipTest(str(error))
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def window(self, width=300, height=700):
        """画面の外に置いた窓（前に出さず、焦点も取らない）。"""
        top = tk.Toplevel(self.root)
        top.overrideredirect(True)
        top.geometry("{}x{}+-6000+0".format(width, height))
        self.addCleanup(top.destroy)
        return top


def shown_texts(view):
    return [view.canvas.itemcget(item, "text") for item in view.canvas.find_all() if view.canvas.type(item) == "text"]


def drawing(view):
    """Canvas の中身（種類・座標・文字・色）。画像は別物になるので大きさだけ。"""
    canvas = view.canvas
    return [(canvas.type(item), [round(value, 1) for value in canvas.coords(item)],
             canvas.itemcget(item, "text") if canvas.type(item) == "text" else "",
             canvas.itemcget(item, "fill") if canvas.type(item) != "image" else canvas.bbox(item)) for item in canvas.find_all()]


class GraphicViewTests(TkCase):
    def view(self, model, part="", running=True, **size):
        view = GraphicView(self.window(**size), model, part, lambda: ("", running))
        view.pack(expand=True, fill="both")
        self.root.update()
        return view

    def filled(self):
        clock = Clock()
        model = GraphicModel(clock)
        model.begin("ZA_story")
        for step in range(8):
            model.feed(MAIN_SCREEN.format(step="STEP_{}".format(step)), "Output#1", clear=True)
            model.feed(SUB_SCREEN.format(zone=step % 6, battles=step))
            model.digest()
            clock.now += 30
        for index in range(8):
            model.detect({"name": "TEMPLATE_{}_WITH_A_VERY_LONG_NAME_THAT_CANNOT_FIT.png".format(index),
                          "score": index / 8, "threshold": 0.6, "matched": index > 5})
        model.show("手持ち", [["名前", "Lv"], ["ピカチュウ", 5]])
        model.show("HP", [0.2, 0.5, 0.4])
        model.show("同じ値", [3, 3, 3])
        model.show("出た数", {"通常": 5, "色違い": 0})
        model.show("画面", np.zeros((72, 128, 3), np.uint8))
        model.digest()
        return model, clock

    def test_everything_is_inside_the_panel(self):
        model, _clock = self.filled()
        for part in ("", "状態", "一致度"):
            for width in (180, 260, 420):
                with self.subTest(part=part, width=width):
                    view = self.view(model, part, width=width)
                    self.assertTrue(view.refresh())
                    self.assertGreater(len(view.canvas.find_all()), 5)
                    for item in view.canvas.find_all():
                        left, _top, right, _bottom = view.canvas.bbox(item)
                        self.assertGreaterEqual(left, 0, view.canvas.type(item))
                        self.assertLessEqual(right, width + 1, shown_texts(view))

    def test_changes_update_in_place_and_removed_figures_disappear(self):
        model, clock = self.filled()
        view = self.view(model)
        view.refresh()
        self.assertIn("STEP_7", shown_texts(view))
        self.assertIn("手持ち", shown_texts(view))
        first = view.canvas.find_all()[0]
        model.feed(" STATE_MAIN_FUNCTION :: X :: STEP_NEXT\n", "Output#1")
        model.show("手持ち")
        clock.now += 1
        model.digest()
        view.refresh()
        self.assertIn("STEP_NEXT", shown_texts(view))
        self.assertNotIn("手持ち", shown_texts(view))
        self.assertEqual(view.canvas.find_all()[0], first)
        items = view.canvas.find_all()
        view.refresh()
        self.assertEqual(view.canvas.find_all(), items)     # 変わっていなければ作り直さない

    def test_an_empty_panel_says_why_even_under_a_long_name(self):
        """名前が枠に入りきらない Command でも、何も無い理由を出す（以前は見出しだけの空の枠になった）。"""
        model = GraphicModel(Clock())
        model.begin("とても長い名前の Command (LocalSamples/ThisNameCannotFitIntoTheNarrowSidePanel)")
        model.digest()
        scores = "この{:.0f}秒に調べた画像はありません。".format(DETECTION_SECONDS)
        hint = "Commands を動かすと、ここに図で出ます。"
        for part, running, wanted in (("一致度", True, [scores]), ("一致度", False, [scores, hint]),
                                      ("", True, ["まだ出力がありません。"]), ("", False, ["まだ出力がありません。", hint])):
            with self.subTest(part=part, running=running):
                view = self.view(model, part, running, width=260)
                view.refresh()
                self.assertEqual([text for text in shown_texts(view) if text in (scores, hint, "まだ出力がありません。")], wanted)

    def test_an_inserted_row_moves_the_old_items_and_keeps_the_overlap_order(self):
        """行が増えても作り直さない（作り直すと、下の図が一瞬消える）。棒の上に縦線、線の上に点、いちばん上が文字。"""
        model, _clock = self.filled()
        view = self.view(model)
        view.refresh()
        old = set(view.canvas.find_all())
        model.show("手持ち", [["名前", "Lv"], ["ピカチュウ", 5], ["リザードン", 50]])
        model.show("新しい棒", {"a": 1, "b": 2})
        model.digest()
        view.refresh()
        items = view.canvas.find_all()
        self.assertLessEqual(old, set(items))
        self.assertIn("リザードン", shown_texts(view))
        kinds = [view.canvas.type(item) for item in items]
        order = ["image", "line", "oval", "text"]
        self.assertEqual(kinds, sorted(kinds, key=order.index))
        fresh = self.view(model)
        fresh.refresh()
        self.assertEqual(drawing(view), drawing(fresh))

    def test_a_refresh_can_be_done_little_by_little(self):
        """1歩で触る図形は少しだけで、離れた所・広い所は分けて塗る。途中で大きさが変われば、新しい方が勝つ。"""
        model, clock = self.filled()
        view = self.view(GraphicModel())
        view.watch(model, status=lambda: ("", True))
        touched = []
        for name in ("coords", "itemconfigure", "create_text", "create_line", "create_oval", "create_image", "delete"):
            real = getattr(view.canvas, name)
            setattr(view.canvas, name, lambda *args, _real=real, **options: (touched.append(1), _real(*args, **options))[1])
        paints, most = 0, 0
        for paint in view.refresh_steps():
            most, paints = max(most, len(touched)), paints + bool(paint)
            touched.clear()
        self.assertLessEqual(most, 3)
        self.assertGreaterEqual(paints, 3)
        self.assertEqual([paint for paint in view.refresh_steps() if paint], [])        # 変わっていなければ塗らない
        clock.now += 1      # 上の「実行中」と、下の「直近の流れ」の時間だけが変わる
        steps = view.refresh_steps()
        for _ in range(8):
            next(steps)
        view.winfo_toplevel().geometry("420x700")
        self.root.update()      # 大きさの変わった知らせで、途中に全部の描き直しが入る
        changed = drawing(view)
        self.assertEqual(list(steps), [])
        self.assertEqual(drawing(view), changed)
        fresh = self.view(model, width=420)
        fresh.refresh()
        self.assertEqual(drawing(view), drawing(fresh))

    def test_a_figure_that_cannot_be_drawn_leaves_the_others(self):
        model, _clock = self.filled()
        model.show("まだ無い", [], kind="line")
        model.digest()
        model.graphics["壊れた図"] = Graphic("壊れた図", "image", object())
        model.show("最後の図", "メモ")
        model.digest()
        view = self.view(model)
        self.assertTrue(view.refresh())
        texts = shown_texts(view)
        for text in ("まだ無い", "まだ値がありません", "壊れた図", "この図は描けません", "最後の図", "メモ", "手持ち"):
            self.assertIn(text, texts)

    def test_stopped_command_freezes_the_time_and_says_so(self):
        model, clock = self.filled()
        view = self.view(model, running=False)
        model.set_running(False)
        view.refresh()
        before = shown_texts(view)
        clock.now += 500
        view.refresh()
        self.assertEqual(shown_texts(view), before)
        self.assertTrue(any(text.startswith("停止") for text in before))

    def test_empty_panel_explains_itself_and_hidden_panel_is_not_drawn(self):
        view = self.view(GraphicModel(), running=False)
        self.assertTrue(view.refresh())
        self.assertIn("まだ出力がありません。", shown_texts(view))
        view.pack_forget()
        self.root.update()
        self.assertFalse(view.refresh())
        view.destroy()
        self.assertFalse(view.refresh())

    def test_wheel_reaches_the_rest_when_the_panel_is_short(self):
        model, _clock = self.filled()
        view = self.view(model, height=160)
        view.refresh()
        self.root.update()
        self.assertTrue(view._thumb.winfo_ismapped())
        for _ in range(60):
            view._wheel(SimpleNamespace(delta=-120))
        bottom = max(view.canvas.bbox(item)[3] for item in view.canvas.find_all())
        self.assertTrue(bottom <= view.canvas.canvasy(160) < bottom + 60)       # 終わりで止まる
        model.begin("短い")       # 中身が短くなったら、見える所まで戻る
        model.feed("捕獲数: 3匹\n")
        model.digest()
        view.refresh()
        self.assertEqual(view.canvas.canvasy(0), 0)
        self.assertEqual(view._thumb.place_info(), {})

    def test_every_image_shape_becomes_a_picture(self):
        from PIL import Image
        for image in (np.zeros((90, 160, 3), np.uint8), np.zeros((90, 160, 4), np.uint8), np.zeros((90, 160), np.uint8),
                      np.zeros((90, 160, 1), np.uint8), np.ones((90, 160), np.float32), Image.new("RGB", (160, 90))):
            photo = panel_photo(image, 80, 80, self.root)
            self.assertEqual((photo.width(), photo.height()), (80, 45))
        colour = np.zeros((90, 160, 3), np.uint8)
        colour[:] = (10, 20, 200)       # OpenCV の並びは青・緑・赤
        for image in (colour, np.dstack([colour, np.full((90, 160), 255, np.uint8)]), colour[::-1, ::2]):
            photo = panel_photo(image, 80, 80, self.root)
            self.assertEqual(self.root.tk.call(str(photo), "get", 5, 5), (200, 20, 10))


class PanelApp:
    """Window の枠の処理だけを、本物の部品で動かす。"""
    METHODS = ("_shown_panel_layout", "apply_panel_assignment", "_main_panel_controls_policy", "_output_slot",
               "_slot_enabled", "_fill_panel",
               "_output_target", "_output_text_widget", "_move_output_texts", "_panel_image_size", "show_output",
               "_show_output_now", "display_output_image", "apply_output_panel_titles", "switchStdoutDestination",
               "update_size_adjuster_controls", "_apply_panel_adjuster_geometry", "_graphic_status", "_graphic_view",
               "_refresh_graphics", "_graphic_work", "_graphic_stdout", "_fit_video_beside_graphics", "companion_graphics_changed",
               "_logs_video_height", "_compact_right_log_height",
               "_record_output_area", "_queue_command_text_output", "_drain_command_text_output",
               "_drain_pending_panel_outputs", "_configured_log_choices", "_ensure_area_capture_inline",
               "display_area_capture_inline", "clearOutputs", "clearTextArea1", "clearTextArea2")

    def __init__(self, case, contents):
        window = Window.PokeControllerApp
        for name in self.METHODS:
            setattr(self, name, getattr(window, name).__get__(self))
        self._replace_text = window._replace_text
        self.GRAPHIC_REFRESH_MS, self.GRAPHIC_SLICE = window.GRAPHIC_REFRESH_MS, window.GRAPHIC_SLICE
        self.root = case.window(1200, 700)
        self.main_frame = ttk.Frame(self.root)
        self.main_frame.pack(expand=True, fill="both")
        self.left_output_area_f, self.output_area_f = ttk.Frame(self.main_frame), ttk.Frame(self.main_frame)
        self.video = tk.Frame(self.main_frame, width=640, height=360)
        self.video.grid(column=1, row=0)
        self.main_frame.rowconfigure(0, weight=1)
        self.panel_widgets, self.panel_slots = {}, {}
        for slot, content in zip(("left_top", "left_bottom", "right_top", "right_bottom"), contents):
            panel = ttk.LabelFrame(self.left_output_area_f if slot.startswith("left") else self.output_area_f)
            self.panel_widgets[slot] = (panel, ttk.Label(panel, text="案内"), tk.Text(panel, height=3, width=28))
            self.panel_slots[slot] = tk.StringVar(self.root, content)
        self.text_scroll_1 = self.panel_widgets["right_top"][0]
        self.text_scroll_2 = self.panel_widgets["right_bottom"][0]
        self.yscroll_1, self.yscroll_2 = tk.Scrollbar(self.text_scroll_1), tk.Scrollbar(self.text_scroll_2)
        self.unassigned_output_texts = {name: tk.Text(self.output_area_f) for name in Window.OUTPUT_NAMES}
        for name, value in (("panel_sides", "Both sides"), ("left_panel_count", "2"), ("right_panel_count", "2"),
                            ("stdout_destination", "1"), ("pos_software_controller", "2")):
            setattr(self, name, tk.StringVar(self.root, value))
        for name, value in (("side_width_balance", 50), ("panel_ratio", 50), ("right_panel_ratio", 50)):
            setattr(self, name, tk.IntVar(self.root, value))
        self.show_software_controller = tk.BooleanVar(self.root, False)
        self.graphic_both_sides = tk.BooleanVar(self.root, False)
        self.area_capture_inline, self.area_capture_inline_zoom = {}, {}
        self.area_capture_background = tk.StringVar(self.root, "#000000")
        self.area_slot = ""
        self._area_capture_preview_slot = lambda: self.area_slot
        self.softcon_frame = ttk.Frame(self.output_area_f)
        self.quick_actions_left_frame, self.quick_actions_right_frame = (
            ttk.Frame(self.left_output_area_f), ttk.Frame(self.output_area_f))
        self.quick_actions_left_position = self.quick_actions_right_position = tk.StringVar(self.root, "非表示")
        for name in ("size_adjuster_label", "panel_split_label", "right_panel_split_label"):
            setattr(self, name, ttk.Label(self.softcon_frame))
        for name in ("size_adjuster_scale", "panel_split_scale", "right_panel_split_scale"):
            setattr(self, name, ttk.Scale(self.softcon_frame))
        self.panel_split_adjuster_lf = ttk.Frame(self.softcon_frame)
        self._render_quick_action_bars = self.refresh_log_controls = self._sync_main_panel_controls_header = lambda: None
        self._main_panel_controls_compact = self._camera_feature_limited_active = lambda: False
        self.preview = SimpleNamespace(show_height=360, show_size=(640, 360))
        self.preview_sizing = mock.Mock(make_room=mock.Mock(return_value=None), fitted_window=(1200, 700),
                                        chosen_by_hand=mock.Mock(return_value=False))
        self._main_thread = threading.current_thread()
        self._pending_panel_output_lock, self._pending_panel_outputs = threading.Lock(), {}
        self._pending_command_text_lock, self._pending_command_text = threading.Lock(), {}
        self._command_text_last_prune, self._command_text_last_scroll = 0.0, {}
        self._logger = mock.Mock()
        self.graphic_models = {MAIN: GraphicModel(), COMPANION: GraphicModel()}
        self.graphic_views, self._graphic_turn, self._graphic_error = {}, 0, ""
        self._graphic_steps, self._graphic_began = None, 0.0
        self._graphic_sides, self._graphic_sizes_before = (False, False), None
        self._logs_height, self._logs_video, self._logs_held = 0, None, False
        self._output_homes, self._last_results, self._shown_contents, self._output_image_error = {}, {}, {}, ""
        self.companion_pane, self.cur_command = None, None
        stdout, destination = sys.stdout, Command.stdout_destination

        def restore():
            if hasattr(sys.stdout, "close_redirect"):
                sys.stdout.close_redirect()
                sys.stdout.text_space.after_cancel(sys.stdout._drain_after_id)
            sys.stdout, Command.stdout_destination = stdout, destination
        case.addCleanup(restore)

    def assign(self, **contents):
        for slot, content in contents.items():
            self.panel_slots[slot].set(content)
        self.apply_panel_assignment()
        self.root.update()

    def refresh_graphics(self, times=1):
        """図の更新を times 回分、最後まで進める。次の予約（ミリ秒）の一覧を返す。"""
        with mock.patch.object(self.root, "after") as after:
            for _ in range(times):
                self._refresh_graphics()
                while self._graphic_steps is not None:
                    self._refresh_graphics()
        return [call.args[0] for call in after.call_args_list]

    def panel_text(self, slot):
        """枠に見えている文字（出していなければ None）。"""
        text = self.panel_widgets[slot][2]
        return text.get("1.0", "end-1c") if text.winfo_ismapped() else None

    def output(self, name):
        return self._output_text_widget(name).get("1.0", "end-1c")


FOUR_LOGS = ("Log: Output#3", "Log: Output#4", "Log: Output#1", "Log: Output#2")


class OutputPlacementTests(TkCase):
    """F187: 割り当てていない Output が、別の Output の枠に混ざらない。F186: Image・HTML・Analysis の枠に出る。"""

    def test_unassigned_output_never_appears_in_another_outputs_panel(self):
        app = PanelApp(self, ("Disabled", "Disabled", "Log: Output#3", "Log: Output#4"))
        app.assign()
        for name in Window.OUTPUT_NAMES:
            app.show_output(name, text="<" + name + ">")
        self.assertEqual((app.panel_text("right_top"), app.panel_text("right_bottom")), ("<Output#3>", "<Output#4>"))
        # 見張りとブリッジが読む Output#1 / #2 の中身は、割り当てが無くても残る
        self.assertEqual((app.text_area_1.get("1.0", "end-1c"), app.text_area_2.get("1.0", "end-1c")),
                         ("<Output#1>", "<Output#2>"))
        self.assertIs(app._record_output_area("Output#1"), app.text_area_1)
        # 割り当て直すと、溜まっていた最新の内容が出る。前の枠の文字は残らない
        app.assign(right_top="Log: Output#1", left_top="Log: Output#3")
        self.assertEqual((app.panel_text("right_top"), app.panel_text("left_top"), app.panel_text("right_bottom")),
                         ("<Output#1>", "<Output#3>", "<Output#4>"))
        app.assign(right_top="Log: Output#4", right_bottom="Log: Output#1")
        self.assertEqual((app.panel_text("right_top"), app.panel_text("right_bottom")), ("<Output#4>", "<Output#1>"))

    def test_queued_text_and_print_follow_the_output_to_its_new_panel(self):
        app = PanelApp(self, FOUR_LOGS)
        app.assign()
        app.switchStdoutDestination(silent=True)
        app._queue_command_text_output("Output#2", "a", "queued\n")
        sys.stdout.write("printed\n")
        app.assign(right_top="Log: Output#3", left_top="Log: Output#1", right_bottom="Disabled")
        app._drain_command_text_output()
        deadline = time.monotonic() + 5
        while "printed" not in app.output("Output#1") and time.monotonic() < deadline:
            self.root.update()
        self.assertEqual(app.output("Output#1"), "printed\n")
        self.assertEqual(app.output("Output#2"), "queued\n")
        self.assertEqual((app.panel_text("right_top"), app.panel_text("left_top")), ("", "printed\n"))

    def test_clear_outputs_still_clears_the_right_panels(self):
        app = PanelApp(self, ("Log: Output#1", "Disabled", "Log: Output#3", "Log: Output#2"))
        app.assign()
        for name in Window.OUTPUT_NAMES:
            app.show_output(name, text=name)
        app.clearOutputs()
        self.assertEqual([app.output(name) for name in Window.OUTPUT_NAMES], ["", "", "Output#3", "Output#4"])
        app.assign(left_top="Disabled")
        app.clearOutputs()
        self.assertEqual(app.panel_text("right_top"), "")

    def test_result_panels_show_their_own_results(self):
        app = PanelApp(self, ("Image", "Analysis", "Log: Output#1", "Log: Output#2"))
        app.assign()
        app.show_output("Output#2", text="log")
        app.show_output("Image", text="説明", image=np.zeros((90, 160, 3), np.uint8))
        app.show_output("Analysis", text="解析の結果")
        label = app.panel_widgets["left_top"][1]
        self.assertTrue(label.winfo_ismapped() and str(label.cget("image")))
        self.assertEqual(str(label.cget("text")), "説明")
        self.assertEqual((app.panel_text("left_bottom"), app.panel_text("right_bottom")), ("解析の結果", "log"))
        # もう一度並べ直しても、画像は消えない。枠を入れ替えると、最後の結果が付いていく
        app.assign()
        self.assertTrue(str(label.cget("image")))
        app.assign(left_top="Analysis", left_bottom="Image")
        moved = app.panel_widgets["left_bottom"][1]
        self.assertTrue(moved.winfo_ismapped() and str(moved.cget("image")))
        self.assertEqual((app.panel_text("left_top"), str(moved.cget("text"))), ("解析の結果", "説明"))
        self.assertFalse(str(label.cget("image")))
        app.assign(left_top="HTML")
        self.assertEqual(app.panel_text("left_top"), "")

    def test_html_panel_shows_the_source_and_still_opens_the_browser(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "結果.html")
            path.write_text("<b>結果</b>", encoding="utf-8")
            app = PanelApp(self, ("HTML", "Disabled", "Log: Output#1", "Log: Output#2"))
            app.assign()
            with mock.patch.object(Window.webbrowser, "open") as opened:
                app.show_output("HTML", html_path=str(path))
        self.assertEqual(app.panel_text("left_top"), "<b>結果</b>")
        opened.assert_called_once()

    def test_a_huge_html_file_is_read_only_as_far_as_it_is_shown(self):
        import tempfile
        import tracemalloc
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "大きい.html")
            path.write_text("<p>行</p>\n" * 1_500_000, encoding="utf-8")
            app = PanelApp(self, ("HTML", "Disabled", "Log: Output#1", "Log: Output#2"))
            app.assign()
            with mock.patch.object(Window.webbrowser, "open"):
                tracemalloc.start()
                try:
                    app.show_output("HTML", html_path=str(path))
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
        self.assertEqual(len(app.panel_text("left_top")), 200000)
        self.assertLess(peak, 4_000_000)

    def test_results_without_their_own_panel_go_to_output_2_as_before(self):
        app = PanelApp(self, FOUR_LOGS)
        app.assign()
        for name in ("Analysis", "HTML", "Image"):
            app.show_output(name, text=name)
            self.assertEqual(app.panel_text("right_bottom"), name)
        app.show_output("Image", image=np.zeros((90, 160, 3), np.uint8))
        self.assertTrue(str(app.panel_widgets["right_bottom"][1].cget("image")))
        # 専用の枠を後から割り当てると、最後の画像がそこに出る
        app.assign(left_bottom="Image")
        self.assertTrue(str(app.panel_widgets["left_bottom"][1].cget("image")))
        app.show_output("left_top", text="枠の名前を直接")
        self.assertEqual(app.panel_text("left_top"), "枠の名前を直接")


    def test_an_image_that_cannot_be_drawn_costs_only_that_image(self):
        app = PanelApp(self, ("Log: Output#3", "Disabled", "Log: Output#1", "Log: Output#2"))
        app.assign()
        good, bad = np.zeros((90, 160, 3), np.uint8), np.zeros((4, 4, 2), np.uint8)
        app.show_output("Output#1", image=good)
        label = app.panel_widgets["right_top"][1]
        before = str(label.cget("image"))
        for _ in range(5):
            app.show_output("Output#1", text="結果", image=bad)          # 一緒に来た文字は出る
        self.assertEqual((app.panel_text("right_top"), str(label.cget("image"))), ("結果", before))
        self.assertEqual(app._logger.warning.call_count, 1)              # 同じ失敗で記録を埋めない
        app.show_output("Output#4", image=good)                         # 割り当てていない間に来た物
        app.show_output("Output#4", image=np.zeros((0, 0, 3), np.uint8))
        app.show_output("Output#2", text="二番")
        app.assign(left_top="Log: Output#4", left_bottom="Log: Output#1", right_top="Log: Output#3",
                   right_bottom="Disabled")
        self.assertTrue(str(app.panel_widgets["left_top"][1].cget("image")))        # 空の画像では上書きしない
        app.assign(right_top="Log: Output#2")
        self.assertEqual((app.panel_text("left_bottom"), app.panel_text("right_top")), ("結果", "二番"))
        self.assertTrue(str(app.panel_widgets["left_bottom"][1].cget("image")))     # 直前の正しい画像が付いていく

    def test_a_result_panel_shows_the_newest_result_when_it_comes_back(self):
        app = PanelApp(self, ("Image", "Analysis", "Log: Output#1", "Log: Output#2"))

        def area(slot):
            app.area_slot = slot
        ways = {     # 名前: (結果の枠を使えなくする, 元へ戻す)
            "図にする": (lambda: app.panel_slots["left_bottom"].set("Graphic: 主画面"),
                         lambda: app.panel_slots["left_bottom"].set("Analysis")),
            "片側だけ": (lambda: app.panel_sides.set("Right side only"), lambda: app.panel_sides.set("Both sides")),
            "枠1つ": (lambda: app.left_panel_count.set("1"), lambda: app.left_panel_count.set("2")),
            "範囲キャプチャ": (lambda: area("left_bottom"), lambda: area(""))}
        for number, (way, (leave, come_back)) in enumerate(ways.items()):
            with self.subTest(way=way):
                app.assign()
                app.show_output("Analysis", text="前")
                self.assertEqual(app.panel_text("left_bottom"), "前")
                leave()
                app.assign()
                app.show_output("Analysis", text="最新 {}".format(number))
                self.assertEqual(app.panel_text("right_bottom"), "最新 {}".format(number))    # 見える所に出す
                come_back()
                app.assign()
                self.assertEqual(app.panel_text("left_bottom"), "最新 {}".format(number))
        app.graphic_both_sides.set(True)                # 重ねている間は、下の枠の中身も最新にしておく
        app.assign()
        app.show_output("Analysis", text="図の下")
        app.panel_slots["left_bottom"].set("HTML")
        app.assign()
        app.show_output("Analysis", text="図の間")
        app.panel_slots["left_bottom"].set("Analysis")
        app.graphic_both_sides.set(False)
        app.assign()
        self.assertEqual(app.panel_text("left_bottom"), "図の間")

    def test_an_image_for_a_panel_lent_to_the_area_capture_is_still_visible(self):
        app = PanelApp(self, ("Image", "Disabled", "Log: Output#1", "Log: Output#2"))
        app.area_slot = "left_top"
        app.assign()
        app.show_output("Image", text="説明", image=np.zeros((90, 160, 3), np.uint8))
        label = app.panel_widgets["right_bottom"][1]
        self.assertTrue(label.winfo_ismapped() and str(label.cget("image")))
        self.assertEqual(app.panel_text("right_bottom"), "説明")
        self.assertFalse(str(app.panel_widgets["left_top"][1].cget("image")))

    def test_the_last_result_is_the_whole_result(self):
        import tempfile
        app = PanelApp(self, ("HTML", "Image", "Log: Output#1", "Log: Output#2"))
        app.assign()
        image = np.zeros((90, 160, 3), np.uint8)
        app.show_output("Image", text="A の説明", image=image)
        app.show_output("Image", image=image)                                       # 次の画像には説明が無い
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(Window.webbrowser, "open") as opened:
            path = Path(folder, "結果.html")
            path.write_text("<b>結果</b>", encoding="utf-8")
            app.show_output("HTML", html_path=str(path))
            app.assign(left_top="Image", left_bottom="HTML")
        self.assertEqual((str(app.panel_widgets["left_top"][1].cget("text")), app.panel_text("left_bottom")),
                         ("", "<b>結果</b>"))
        opened.assert_called_once()                                                 # 並べ直しで、もう一度は開かない

    def with_log_controls(self, contents, stdout="1", area=""):
        """標準出力の行き先と、範囲キャプチャの表示先の選び方も本物で動かす。"""
        app = PanelApp(self, contents)
        for name in ("refresh_log_controls", "select_area_capture_preview", "_area_capture_preview_slot"):
            setattr(app, name, getattr(Window.PokeControllerApp, name).__get__(app))
        app.stdout_log_target_cb = app.clear_log_target_cb = ttk.Combobox(app.root)
        app.area_capture_output_cb = ttk.Combobox(app.root)
        app.stdout_log_target, app.clear_log_target = tk.StringVar(app.root), tk.StringVar(app.root)
        app.area_capture_output_target = tk.StringVar(app.root, area)
        app.preview_area_capture = lambda: app.display_area_capture_inline(
            app._area_capture_preview_slot(), np.zeros((40, 60, 3), np.uint8)) if app._area_capture_preview_slot() else None
        app.stdout_destination.set(stdout)
        app.assign()
        return app

    def test_a_figure_does_not_move_the_standard_output(self):
        """台帳 F183: 標準出力の枠を図にすると print と print_t の行き先が入れ替わり、枠を戻しても直らなかった。"""
        app = self.with_log_controls(("Log: Output#3", "Log: Output#4", "Log: Output#2", "Log: Output#1"), stdout="2")
        for content, label in (("Graphic: 主画面", "Output#2 (図)"), ("Log: Output#2", "Output#2 (right top)")):
            app.assign(right_top=content)
            self.assertEqual((app.stdout_destination.get(), Command.stdout_destination, app.stdout_log_target.get()),
                             ("2", "2", label))
        app.assign(right_top="Image")                   # 図が無ければ、見えている Output へ移る（今までどおり）
        self.assertEqual((app.stdout_destination.get(), app.stdout_log_target.get()), ("1", "Output#1 (right bottom)"))

    def test_loading_an_inputset_keeps_its_standard_output_and_area_capture_panel(self):
        """枠の数を入れた時の並べ直しが、前の InputSet の枠を見て、行き先と表示先を変えていた。"""
        app = self.with_log_controls(("Log: Output#3", "Log: Output#4", "Disabled", "Disabled"), stdout="3")
        for variable in (app.left_panel_count, app.right_panel_count):
            variable.trace_add("write", lambda *_: app.apply_panel_assignment())
        app._resource_main_open_downgraded, app.object_detection_assist_window = False, None
        app.shortcut_command_class, app.shortcut_command_name = {}, {}
        app.camera_feature_limited = tk.BooleanVar(app.root, False)
        app._apply_camera_feature_limited = app._cache_resource_control_config = mock.Mock()
        app._refresh_resource_control_status = mock.Mock()
        app._apply_recording_preset_data = mock.Mock(side_effect=InterruptedError)      # この先は枠に関係しない
        panels = {"left_top": "Image", "left_bottom": "Log: Output#4", "right_top": "Log: Output#2",
                  "right_bottom": "Log: Output#1"}
        with self.assertRaises(InterruptedError):
            Window.PokeControllerApp._apply_all_tabs_snapshot(app, {"recording": {}, "panels": panels, "values": {
                "stdout_destination": "2", "area_capture_output_target": "left_top (Image)",
                "left_panel_count": "2", "right_panel_count": "2"}}, runtime=False)
        app.assign()                                    # 呼び出しの最後の並べ直し
        self.assertEqual((app.stdout_destination.get(), app.area_capture_output_target.get()), ("2", "left_top (Image)"))

    def test_changing_the_area_capture_panel_gives_the_old_one_back(self):
        """台帳 F200: 前の枠に古い切り抜きが残り、その間の Image の結果がどこにも見えなかった。"""
        app = self.with_log_controls(("Image", "Log: Output#4", "Image", "Log: Output#2"), area="left_top (Image)")
        image = np.zeros((90, 160, 3), np.uint8)

        def seen(slot):     # (切り抜き, 結果の画像の文字)。出していなければ None
            crop, label = app.area_capture_inline.get(slot), app.panel_widgets[slot][1]
            return (bool(crop and crop[0].winfo_ismapped()),
                    str(label.cget("text")) if label.winfo_ismapped() and str(label.cget("image")) else None)
        app.select_area_capture_preview()
        app.show_output("Image", text="結果", image=image)
        app.root.update()
        self.assertEqual((seen("left_top"), seen("right_top")), ((True, None), (False, "結果")))
        app.area_capture_output_target.set("right_top (Image)")
        app.select_area_capture_preview()
        app.root.update()
        self.assertEqual((seen("left_top"), seen("right_top")), ((False, "結果"), (True, None)))
        app.show_output("Image", text="次の結果", image=image)
        self.assertEqual(seen("left_top"), (False, "次の結果"))
        app.area_capture_output_target.set("right_bottom (Log: Output#2)")
        with mock.patch.object(Window.tkmsg, "askyesno", return_value=False):       # いいえ: どこにも出さない
            app.select_area_capture_preview()
        app.root.update()
        self.assertEqual((app.area_capture_output_target.get(), app.panel_slots["right_bottom"].get()),
                         ("", "Log: Output#2"))
        self.assertEqual((seen("left_top"), seen("right_top")), ((False, "次の結果"), (False, None)))

    def test_a_page_that_came_while_its_panel_was_away_is_shown_when_it_returns(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(Window.webbrowser, "open"):
            pages = [Path(folder, name + ".html") for name in ("前", "新しい")]
            for page in pages:
                page.write_text("<b>" + page.stem + "</b>", encoding="utf-8")
            app = PanelApp(self, ("HTML", "Disabled", "Log: Output#1", "Log: Output#2"))
            app.assign()
            app.show_output("HTML", html_path=str(pages[0]))
            app.assign(left_top="Graphic: 主画面")
            app.show_output("HTML", html_path=str(pages[1]))
            self.assertEqual(app.panel_text("right_bottom"), "")        # 枠が無い間に出さないのは、今までどおり
            app.assign(left_top="HTML")
            self.assertEqual(app.panel_text("left_top"), "<b>新しい</b>")
            app.show_output("HTML", text="文字の結果")
            app.assign(left_top="Disabled", left_bottom="HTML")
            self.assertEqual(app.panel_text("left_bottom"), "文字の結果")

    def test_the_picture_stays_when_one_of_two_panels_with_the_same_output_is_changed(self):
        app = PanelApp(self, ("Log: Output#1", "Log: Output#1", "Disabled", "Log: Output#2"))
        app.assign()
        app.show_output("Output#1", text="文", image=np.zeros((90, 160, 3), np.uint8))
        app.assign(left_top="Disabled")
        self.assertEqual(app.panel_text("left_bottom"), "文")
        self.assertTrue(str(app.panel_widgets["left_bottom"][1].cget("image")))

    def test_an_output_appears_in_the_panel_that_can_be_seen(self):
        """台帳 F187: 隠した側にも同じ Output があると、見える枠へ割り当てても何も出なかった（標準出力も）。"""
        app = self.with_log_controls(FOUR_LOGS, stdout="3")
        app.panel_sides.set("Right side only")
        app.assign()
        app.show_output("Output#3", text="前", image=np.zeros((90, 160, 3), np.uint8))
        app.assign(right_top="Log: Output#3")
        sys.stdout.write("と次")
        deadline = time.monotonic() + 5
        while "次" not in app.output("Output#3") and time.monotonic() < deadline:
            self.root.update()
        self.assertEqual(app.panel_text("right_top"), "前と次")
        self.assertTrue(str(app.panel_widgets["right_top"][1].cget("image")))
        self.assertEqual(app.stdout_log_target.get(), "Output#3 (right top)")
        app.panel_sides.set("Both sides")               # 両方が見える時は、これまでどおり最初の枠
        app.assign()
        self.assertEqual((app.panel_text("left_top"), app.panel_text("right_top")), ("前と次", ""))
        self.assertEqual([str(app.panel_widgets[slot][0].cget("text")) for slot in ("left_top", "right_top")],
                         ["Output#3 / Stdout (left_top)", "Output#3 (right_top)"])
        app.left_panel_count.set("1")                   # 枠を1つにして隠れた下の枠も同じ
        app.assign(right_bottom="Log: Output#4")
        app.show_output("Output#4", text="四番")
        self.assertEqual(app.panel_text("right_bottom"), "四番")

    def test_the_log_stays_when_the_area_capture_panel_becomes_that_output(self):
        """台帳 F187: 範囲キャプチャの表示先の枠を、ほかの枠にもある Output に変えると、それまでのログが消えた。"""
        for contents, area, sides, number in (
                (("Log: Output#3", "Log: Output#4", "Image", "Log: Output#2"), "Image", "Both sides", "2"),
                (("Log: Output#3", "Disabled", "Image", "Disabled"), "Image", "Right side only", "3"),      # もう片方は隠れている
                (FOUR_LOGS, "Log: Output#1", "Both sides", "2")):                                           # 新しいプロファイルの初めの形
            with self.subTest(contents=contents, sides=sides):
                app, name = self.with_log_controls(contents, stdout=number, area="right_top ({})".format(area)), "Output#" + number
                app.panel_sides.set(sides)
                app.assign()
                app.show_output(name, text="前のログ")
                app.assign(right_top="Log: " + name)
                self.assertEqual((app.output(name), app.panel_text("right_top")), ("前のログ", "前のログ"))
                app.show_output(name, text="次のログ")
                app.assign()
                self.assertEqual((app.output(name), app.panel_text("right_top")), ("次のログ", "次のログ"))
                self.assertIs(app.text_area_2, app._output_text_widget("Output#2"))      # ブリッジの output が読む所

    def test_the_detection_result_goes_to_a_panel_that_can_be_seen(self):
        app = PanelApp(self, FOUR_LOGS)
        app.area_capture_detection_output = tk.StringVar(app.root)
        for output, sides, slot in (("Output#3", "Right side only", "left_top"), ("Output#4", "Both sides hidden", "left_bottom"),
                                    ("Output#2", "Left side only", "right_bottom")):
            with self.subTest(output=output):
                app.panel_sides.set(sides)
                app.left_panel_count.set("1"), app.right_panel_count.set("1")
                app.assign()
                app.area_capture_detection_output.set(output)
                Window.PokeControllerApp.select_area_detection_output(app, "<<ComboboxSelected>>")
                app.show_output(output, text="一致 0.98")
                self.root.update()
                self.assertEqual(app.panel_text(slot), "一致 0.98")
        app.panel_sides.set("Right side only")          # 見えていれば、並びは変えない
        app.assign()
        Window.PokeControllerApp.select_area_detection_output(app, "<<ComboboxSelected>>")
        self.assertEqual(app.panel_sides.get(), "Right side only")
        app.area_capture_detection_output.set("Output#4")
        Window.PokeControllerApp.select_area_detection_output(app)      # 検知テストの開始では変えない
        self.assertEqual(app.panel_sides.get(), "Right side only")

    def test_a_running_detection_test_leaves_the_panels_alone(self):
        """台帳 F187: 検知の出力先がどの枠にも無いと、検知のたび（約0.5秒ごと）に枠の割り当てが書き換わった。"""
        window = Window.PokeControllerApp
        app = PanelApp(self, FOUR_LOGS)
        app.area_capture_detection_output = tk.StringVar(app.root, "Output#4")
        app.area_capture_status, app.area_capture_test_button = tk.StringVar(app.root), mock.Mock()
        app.area_capture_test_after_id, app.area_capture_test_generation = None, 1
        app.area_capture_test_running = app.area_capture_test_worker_running = True
        app.area_capture_test_stats = {"count": 0, "matches": 0, "total": 0.0, "minimum": 1.0, "maximum": 0.0}
        app.area_capture_held_image = np.zeros((10, 10, 3), np.uint8)
        app.area_capture_match_color = app.area_capture_no_match_color = tk.StringVar(app.root, "#00ff00")
        app.preview = mock.Mock(show_height=360, show_size=(640, 360))
        app._run_held_area_capture_test = lambda: None
        app._format_held_area_capture_stats = lambda state, threshold=None: state
        app.select_area_detection_output = window.select_area_detection_output.__get__(app)
        app.assign(left_bottom="Graphic: 主画面")
        before = {slot: value.get() for slot, value in app.panel_slots.items()}
        window._finish_held_area_capture_test(app, 1, 0.98, (0, 0), 0.8, 0, 0, 20, 20)
        self.assertEqual(({slot: value.get() for slot, value in app.panel_slots.items()}, app.output("Output#4")), (before, "検知中"))
        window.stop_held_area_capture_test(app)
        self.assertEqual(({slot: value.get() for slot, value in app.panel_slots.items()}, app.output("Output#4")), (before, "終了"))
        app.select_area_detection_output()                              # 開始の時だけ、どの枠にも無ければ割り当てる
        self.assertEqual(app.panel_slots["left_bottom"].get(), "Log: Output#4")
        app.assign(left_bottom="Image")
        app.area_slot = "left_bottom"                                   # 範囲キャプチャに使っている枠は取らない
        app.select_area_detection_output()
        self.assertEqual(app.panel_slots["left_bottom"].get(), "Image")

    def test_a_second_panel_with_the_same_output_does_not_keep_the_old_text(self):
        """台帳 F187: 前の結果の文字だけが、Output の枠に残っていた。"""
        for content in ("Analysis", "HTML", "Log: Output#3"):
            with self.subTest(content=content):
                app = PanelApp(self, ("Log: Output#1", "Disabled", content, "Log: Output#2"))
                app.assign()
                app.show_output("Output#1", text="一番")
                app.show_output(content.replace("Log: ", ""), text="前の内容")
                self.assertEqual(app.panel_text("right_top"), "前の内容")
                app.assign(right_top="Log: Output#1")
                self.assertEqual((app.panel_text("left_top"), app.panel_text("right_top")), ("一番", ""))

    def test_text_written_in_a_row_stays_in_that_order(self):
        """台帳 F205: 行き先が Output#3・#4 の時、print_tbs("w") の直後の print_ts が消えることがあった。"""
        class Sample(PythonCommand):
            def do(self):
                pass
        for destination in "1234":
            with self.subTest(destination=destination):
                app = PanelApp(self, FOUR_LOGS)
                app.stdout_destination.set(destination)
                app.assign()
                command = Sample()
                command.stdout_destination, command.text_output = destination, app._queue_command_text_output
                command.output = app.show_output

                def write():
                    command.print_tbs("a", "古い")
                    command.print_tbs("w", "見出し")
                    command.print_ts("一行目")
                    command.print_tbs("a", "二行目")
                worker = threading.Thread(target=write)
                worker.start()
                worker.join(5)
                deadline = time.monotonic() + 0.3
                while time.monotonic() < deadline:      # 標準出力（50ms ごと）が先に出る順
                    self.root.update()
                app._drain_pending_panel_outputs()
                app._drain_command_text_output()
                self.assertEqual(app.output("Output#" + destination), "見出し\n一行目\n二行目\n")

    def test_the_wheel_does_not_change_what_a_panel_shows(self):
        """台帳 F183: タブを動かすつもりのホイールが枠の割り当てを変え、標準出力の行き先まで移っていた。"""
        app = self.with_log_controls(("Log: Output#3", "Log: Output#4", "Log: Output#2", "Log: Output#1"), stdout="2")
        app._scroll_tabs_with_wheel = mock.Mock(return_value=None)
        for name in ("open_side_panel_settings", "_panel_content_combobox", "_keep_value_on_wheel"):
            if hasattr(Window.PokeControllerApp, name):
                setattr(app, name, getattr(Window.PokeControllerApp, name).__get__(app))
        app.open_side_panel_settings()
        app.root.update()

        def every(widget):
            return [widget] + [item for child in widget.winfo_children() for item in every(child)]
        dialog = next(child for child in app.root.winfo_children() if isinstance(child, tk.Toplevel))
        kept = dict(app.panel_slots, sides=app.panel_sides, left=app.left_panel_count, right=app.right_panel_count)
        names = {str(value): name for name, value in kept.items()}
        lists = {names[str(widget.cget("textvariable"))]: widget for widget in every(dialog)
                 if isinstance(widget, ttk.Combobox) and str(widget.cget("textvariable")) in names}
        self.assertEqual(sorted(lists), sorted(kept))
        before = {name: value.get() for name, value in kept.items()}
        for widget in lists.values():
            for delta in (-120, -120, 120):
                widget.event_generate("<MouseWheel>", delta=delta)
        app.root.update()
        self.assertEqual({name: value.get() for name, value in kept.items()}, before)
        self.assertEqual(app.stdout_destination.get(), "2")
        self.assertEqual(app._scroll_tabs_with_wheel.call_count, 21)        # タブの方は、今までどおり動く
        lists["right_top"].current(list(lists["right_top"].cget("values")).index("Graphic: 主画面"))
        lists["right_top"].event_generate("<<ComboboxSelected>>")           # 選べば変わる
        app.root.update()
        self.assertTrue(app.graphic_views["right_top"].winfo_ismapped())

    def test_choosing_a_log_panel_for_the_area_capture_works_the_first_time(self):
        """台帳 F200: 「はい」の後、選択が空に戻って切り抜きが出なかった。"""
        for agreed in (True, False):
            with self.subTest(agreed=agreed):
                app = self.with_log_controls(FOUR_LOGS)
                app.area_capture_output_target.set("right_top (Log: Output#1)")
                with mock.patch.object(Window.tkmsg, "askyesno", return_value=agreed):
                    app.select_area_capture_preview()
                app.root.update()
                self.assertEqual([app.area_capture_output_target.get(), app.panel_slots["right_top"].get()],
                                 ["right_top (Image)", "Image"] if agreed else ["", "Log: Output#1"])
                self.assertEqual("right_top" in app.area_capture_inline, agreed)
                if agreed:
                    self.assertTrue(app.area_capture_inline["right_top"][0].winfo_ismapped())
                    app.assign(right_top="Log: Output#1")          # 枠を別の物に使うと、選択は外れる（今までどおり）
                    self.assertEqual(app.area_capture_output_target.get(), "")


class GraphicPanelTests(TkCase):
    def running_command(self, app, name="サンプル"):
        stop = threading.Event()
        worker = threading.Thread(target=stop.wait, daemon=True)
        worker.start()
        self.addCleanup(stop.set)
        app.cur_command = SimpleNamespace(NAME=name, thread=worker)
        return stop, worker

    def test_a_panel_can_show_either_pane(self):
        app = PanelApp(self, ("Graphic: 主画面", "Graphic: 副画面", "Log: Output#1", "Graphic: 主画面 一致度"))
        app.assign()
        app.graphic_models[MAIN].feed("状態: 主の状態\n")
        app.graphic_models[MAIN].detect({"name": "MAIN.png", "score": 0.5})
        app.graphic_models[COMPANION].feed("状態: 副の状態\n")
        app.refresh_graphics(4)
        texts = {slot: shown_texts(view) for slot, view in app.graphic_views.items()}
        self.assertIn("主の状態", texts["left_top"])
        self.assertIn("副の状態", texts["left_bottom"])
        self.assertNotIn("主の状態", texts["left_bottom"])
        self.assertIn("MAIN.png", texts["right_bottom"])
        self.assertNotIn("主の状態", texts["right_bottom"])
        self.assertEqual(str(app.panel_widgets["left_top"][0].cget("text")), "図: 主画面 (left_top)")
        app.assign(left_top="Log: Output#3")
        self.assertFalse(app.graphic_views["left_top"].winfo_ismapped())
        self.assertEqual(app.panel_text("left_top"), "")

    def test_both_sides_button_covers_the_panels_and_gives_them_back(self):
        app = PanelApp(self, ("Log: Output#3", "Log: Output#4", "Log: Output#2", "Log: Output#1"))
        app.panel_sides.set("Right side only")
        app.assign()
        app.switchStdoutDestination(silent=True)
        app.show_output("Output#1", text="前")
        saved = {slot: value.get() for slot, value in app.panel_slots.items()}
        titles = {slot: str(widgets[0].cget("text")) for slot, widgets in app.panel_widgets.items()}
        app.graphic_both_sides.set(True)
        app.apply_panel_assignment()
        self.root.update()
        self.assertEqual({slot: view.winfo_ismapped() for slot, view in app.graphic_views.items()},
                         {"left_top": 1, "right_top": 1})
        self.assertEqual([app.panel_text(slot) for slot in app.panel_widgets], [None] * 4)
        self.assertEqual({slot: value.get() for slot, value in app.panel_slots.items()}, saved)
        self.assertEqual((app.graphic_views["left_top"].part, app.graphic_views["right_top"].part), ("状態", "一致度"))
        self.assertGreaterEqual(app.graphic_views["right_top"].winfo_width(), 250)
        # 図の間も、見張りとブリッジが読む Output は更新が続く
        app.show_output("Output#1", text="後")
        self.assertEqual(app.text_area_1.get("1.0", "end-1c"), "後")
        # 副画面を開くと、右側は副画面の図になる
        app.companion_pane = SimpleNamespace(command=None, graphic_view=None)
        app.companion_graphics_changed()
        self.assertIs(app.graphic_views["left_top"].model, app.graphic_models[MAIN])
        self.assertIs(app.graphic_views["right_top"].model, app.graphic_models[COMPANION])
        app.graphic_both_sides.set(False)
        app.apply_panel_assignment()
        self.root.update()
        self.assertEqual({slot: str(widgets[0].cget("text")) for slot, widgets in app.panel_widgets.items()}, titles)
        self.assertEqual((app.panel_text("right_top"), app.panel_text("right_bottom")), ("", "後"))
        self.assertFalse(app.left_output_area_f.winfo_ismapped())

    def test_a_notice_of_pokecon_is_seen_while_figures_cover_the_outputs(self):
        """図の間、「停止してからReloadしてください」などの本体の知らせがどこにも見えなかった（2026-12-24）。"""
        app = PanelApp(self, ("Log: Output#3", "Log: Output#4", "Log: Output#2", "Log: Output#1"))
        app.assign()
        model = app.graphic_models[MAIN]

        def seen(slot):
            app.refresh_graphics(4)
            return "".join(shown_texts(app.graphic_views[slot]))
        app.show_output("Analysis", text="枠で読めた知らせ")
        self.assertEqual(app.panel_text("right_top"), "枠で読めた知らせ")
        app.graphic_both_sides.set(True)
        app.assign()
        self.assertNotIn("枠で読めた知らせ", seen("left_top"))
        notice = "主画面のCommandsを停止してからReloadしてください。共有部品も読み直す時は、副画面も停止してからもう一度押してください。"
        app.show_output("Analysis", text=notice)
        for slot in ("left_top", "right_top"):
            self.assertIn(notice, seen(slot))               # 長い文は折り返して、全部出す
        app.companion_pane = SimpleNamespace(command=None, graphic_view=None)
        app.assign()
        self.assertEqual([notice in seen(slot) for slot in ("left_top", "right_top")], [True, False])    # 副画面の図には出さない
        later = time.time() + 30
        with mock.patch.object(model, "_clock", lambda: later):
            self.assertNotIn(notice, seen("left_top"))      # しばらくで消える
        app.graphic_both_sides.set(False)
        app.assign(right_top="Graphic: 主画面")             # 一部の枠だけを図にした時も同じ
        app.show_output("Analysis", text="行1\n\n行2\n行3\n行4\n行5\n行6")
        self.assertIn("PokeCon の知らせ行1行2行3行4…", seen("right_top"))
        app.assign(left_top="Analysis")
        app.show_output("Analysis", text="専用の枠")
        self.assertNotIn("専用の枠", seen("right_top"))

    def test_a_notice_is_shown_on_the_companion_figure_when_only_that_is_visible(self):
        app = PanelApp(self, ("Log: Output#3", "Log: Output#4", "Graphic: 副画面", "Graphic: 副画面 状態"))
        app.panel_sides.set("Right side only")
        app.assign()

        def seen(slot):
            app.refresh_graphics(4)
            return "停止してから" in "".join(shown_texts(app.graphic_views[slot]))
        app.show_output("Analysis", text="停止してからReloadしてください")
        self.assertEqual([seen(slot) for slot in ("right_top", "right_bottom")], [True, True])
        app.assign(right_bottom="Graphic: 主画面")
        app.show_output("Analysis", text="もう一度: 停止してからReloadしてください")
        self.assertTrue(seen("right_bottom"))

    def test_repeating_analysis_results_do_not_replace_the_notice_on_the_figure(self):
        """解析ルールの結果は繰り返し届く。本体の知らせではないので、図の上には出さない（枠には今までどおり出る）。"""
        app = PanelApp(self, FOUR_LOGS)
        app.graphic_both_sides.set(True)
        app.assign()
        app.analysis_rules, app.analysis_rule_results = [{"id": 1, "name": "数字"}], {}
        app.analysis_rules_enabled, app.analysis_rule_status = tk.BooleanVar(app.root, True), tk.StringVar(app.root)
        app.analysis_rule_result_text = tk.Text(app.root)
        app.camera = SimpleNamespace(capture_size=(1280, 720))
        app.show_output("Analysis", text="停止してからReloadしてください")
        with mock.patch.object(Window, "Command"), mock.patch.object(app, "preview", mock.Mock(show_size=(640, 360))):
            Window.PokeControllerApp._show_analysis_rule_results(app, [{"id": 1, "name": "数字", "passed": True, "summary": "42", "value": 42}])
        app.refresh_graphics(4)
        shown = "".join(shown_texts(app.graphic_views["left_top"]))
        self.assertIn("停止してからReloadしてください", shown)
        self.assertNotIn("Analysis rules", shown)
        app.graphic_both_sides.set(False)
        app.assign()
        self.assertIn("数字 [実行] 42", app.panel_text("right_bottom"))

    def test_video_is_resized_only_when_it_no_longer_fits(self):
        app = PanelApp(self, FOUR_LOGS)
        app.assign()
        app.preview_sizing.make_room.return_value = None
        for value in (True, False):
            app.graphic_both_sides.set(value)
            app.apply_panel_assignment()
        app.preview_sizing.restore.assert_not_called()
        app.preview_sizing.make_room.return_value = ["前の大きさ"]
        for value in (True, False):
            app.graphic_both_sides.set(value)
            app.apply_panel_assignment()
        app.preview_sizing.restore.assert_called_once_with(["前の大きさ"])

    def test_one_panel_with_a_figure_is_readable_and_fits_the_video_once(self):
        app = PanelApp(self, FOUR_LOGS)
        app.side_width_balance.set(5)       # 左の列を細くしてある
        app.assign()
        narrow = app.panel_widgets["left_top"][0].winfo_width()
        app.preview_sizing.make_room.return_value = ["前の大きさ"]
        app.assign(left_top="Graphic: 主画面")
        self.assertGreaterEqual(app.graphic_views["left_top"].winfo_width(), 250)
        app.assign(right_bottom="Log: Output#1", right_top="Log: Output#2")    # 図の並びに関係ない変更
        self.assertEqual(app.preview_sizing.make_room.call_count, 1)
        app.assign(right_top="Graphic: 副画面")
        self.assertEqual(app.preview_sizing.make_room.call_count, 2)
        app.preview_sizing.restore.assert_not_called()
        app.assign(right_top="Log: Output#2")                                   # まだ左に図がある: 戻してから合わせる
        self.assertEqual((app.preview_sizing.restore.call_count, app.preview_sizing.make_room.call_count), (1, 3))
        app.assign(left_top="Log: Output#3")
        self.assertEqual(app.preview_sizing.restore.call_args_list, [mock.call(["前の大きさ"])] * 2)
        self.assertEqual(app.panel_widgets["left_top"][0].winfo_width(), narrow)

    def test_figures_saved_in_the_settings_leave_the_first_fit_alone(self):
        app = PanelApp(self, FOUR_LOGS)
        app.preview_sizing.fitted_window = None                                 # 起動中。1回目の合わせはこの後
        app.graphic_both_sides.set(True)
        app.assign()
        app.preview_sizing.make_room.assert_not_called()
        app.preview_sizing.fitted_window = (1200, 700)
        app.graphic_both_sides.set(False)
        app.assign()
        app.preview_sizing.restore.assert_called_once_with((None, False, None))     # 選んである大きさから合わせ直す

    def test_the_logs_get_their_height_back_when_the_figures_leave(self):
        def video(height, fitted=True):
            app.preview.show_height, app.preview.show_size = height, (height * 16 // 9, height)
            if fitted:
                app.preview_sizing.fitted_size = app.preview.show_size

        def both_sides(shown):
            app.graphic_both_sides.set(shown)
            app.assign()

        cases = (("そのまま", lambda: None, (360, 360, 360, 360)),
                 ("途中で右の割合を変えた", lambda: app.right_panel_ratio.set(75), (360, 360, 540, 180)),
                 ("途中で「2画面」を開いた", lambda: (video(200), app.companion_graphics_changed()), (360, 360, 360, 360)),
                 ("途中で利用者が映像の大きさを変えた", lambda: video(500, fitted=False), (250, 250, 250, 250)))
        for figures in ("両側に図", "1つの枠だけ"):
            for name, during, expected in cases:
                with self.subTest(figures=figures, case=name):
                    app = PanelApp(self, FOUR_LOGS)
                    video(720)
                    app.assign()
                    video(400)          # 起動直後の合わせ・副画面を開いた時。枠の高さはそのまま
                    app.preview_sizing.make_room.return_value = ["前の大きさ"]
                    app.preview_sizing.restore.side_effect = lambda _before: video(400, fitted=False) or True
                    app.preview_sizing.chosen_by_hand.side_effect = lambda: (
                        app.preview.show_size != app.preview_sizing.fitted_size)
                    for _ in range(2):  # くり返しても同じ
                        both_sides(True) if figures == "両側に図" else app.assign(right_top="Graphic: 主画面")
                        video(300)      # 図のために縮んだ
                        during()
                        both_sides(False) if figures == "両側に図" else app.assign(right_top="Log: Output#1")
                        self.assertEqual(tuple(int(str(app.panel_widgets[slot][0].cget("height"))) for slot in app.panel_slots), expected)
                        if name != "そのまま":
                            break

    def test_logs_hidden_at_the_start_or_shown_later_still_get_a_right_height(self):
        def heights():
            return {int(str(panel.cget("height"))) for panel, _label, _text in app.panel_widgets.values()}

        app = PanelApp(self, FOUR_LOGS)                                         # 図を出したまま起動した
        app.preview_sizing.fitted_window = app.preview_sizing.fitted_size = None
        app.graphic_both_sides.set(True)
        for height in (360, 600):                                               # 起動中に、保存した大きさになる
            app.preview.show_height, app.preview.show_size = height, (height * 16 // 9, height)
            app.assign()
        app.preview_sizing.fitted_window = (1200, 700)
        app.preview.show_height, app.preview.show_size = 300, (533, 300)        # 図の幅だけ縮んだ
        app.preview_sizing.fitted_size = (533, 300)
        app.graphic_both_sides.set(False)
        app.assign()
        self.assertEqual(heights(), {300})                                      # 図なしで起動した時と同じ（600 を2段に）

        app = PanelApp(self, FOUR_LOGS)                                         # 左右1段の時に図を出し、その間に2段にした
        app.left_panel_count.set("1")
        app.right_panel_count.set("1")
        app.preview.show_height, app.preview.show_size = 500, (889, 500)
        app.assign()
        app.graphic_both_sides.set(True)
        app.assign()
        app.left_panel_count.set("2")
        app.right_panel_count.set("2")
        app.graphic_both_sides.set(False)
        app.assign()
        self.assertEqual(heights(), {250})

    def test_the_video_grows_back_even_when_another_figure_stays(self):
        for exact in (True, False):                                             # False: 元の大きさではなく、合わせ直した
            with self.subTest(exact=exact):
                app = PanelApp(self, FOUR_LOGS)
                app.assign()
                sizing = app.preview_sizing
                sizing.restore.return_value = exact     # 副画面を開閉していなければ True
                sizing.make_room.return_value = ["図が1つの時の、前の大きさ"]
                app.assign(right_top="Graphic: 主画面")
                sizing.make_room.return_value = ["両側の時の、前の大きさ"]
                app.graphic_both_sides.set(True)
                app.assign()
                sizing.make_room.return_value = ["戻した大きさ"]
                app.graphic_both_sides.set(False)
                app.assign()
                sizing.restore.assert_called_once_with(["図が1つの時の、前の大きさ"])
                self.assertEqual(sizing.make_room.call_count, 3 if exact else 2)    # 残った図の幅に合わせる（合わせ直した時は済んでいる）
                app.assign(right_top="Log: Output#1")
                self.assertEqual(sizing.restore.call_args.args[0], ["戻した大きさ"] if exact else ["図が1つの時の、前の大きさ"])

    def test_a_pane_opened_beside_the_figures_is_fitted_again_when_they_leave(self):
        for shrunk, by_hand in ((None, False), (["前の大きさ"], False), (["前の大きさ"], True)):
            with self.subTest(shrunk=shrunk, by_hand=by_hand):
                app = PanelApp(self, FOUR_LOGS)
                app.assign()
                app.companion_graphics_changed()                                # 図が無い時の開閉は関係ない
                app.preview_sizing.make_room.return_value = shrunk
                app.graphic_both_sides.set(True)
                app.assign()
                app.preview_sizing.chosen_by_hand.return_value = by_hand
                app.companion_graphics_changed()
                app.preview_sizing.chosen_by_hand.return_value = False          # 開いた後に、1回合わせた
                app.preview.show_size = (300, 169)
                app.preview_sizing.restore.assert_not_called()
                app.graphic_both_sides.set(False)
                app.assign()
                app.preview_sizing.restore.assert_called_once_with(
                    shrunk if shrunk and not by_hand else ((640, 360), False, None))

    def test_a_pane_opened_after_a_start_with_figures(self):
        for fitted, expected in (((1200, 700), (640, 360)), (None, None)):      # None: 1回目の合わせより前に開いた
            with self.subTest(fitted=fitted):
                app = PanelApp(self, FOUR_LOGS)
                app.preview_sizing.fitted_window = None
                app.graphic_both_sides.set(True)
                app.assign()
                app.preview_sizing.fitted_window = fitted
                app.companion_graphics_changed()
                app.preview_sizing.fitted_window = (1200, 700)
                app.graphic_both_sides.set(False)
                app.assign()
                app.preview_sizing.restore.assert_called_once_with((expected, False, None))

    def test_a_size_chosen_beside_the_figures_replaces_the_remembered_one(self):
        app = PanelApp(self, FOUR_LOGS)
        app.assign()
        sizing = app.preview_sizing
        sizing.make_room.return_value = ["前の大きさ"]
        app.assign(right_top="Graphic: 主画面")
        sizing.chosen_by_hand.return_value = True                               # ここで利用者が大きさを変えた
        sizing.make_room.return_value = ["利用者が選んだ大きさ"]
        app.assign(left_top="Graphic: 副画面")
        sizing.chosen_by_hand.return_value = False
        app.assign(left_top="Log: Output#3")
        sizing.restore.assert_called_once_with(["利用者が選んだ大きさ"])
        sizing.chosen_by_hand.return_value = True                               # もう1回変えた: 図が減っても、縮めも戻しもしない
        calls = sizing.make_room.call_count
        app.assign(right_top="Log: Output#1")
        self.assertEqual((sizing.restore.call_count, sizing.make_room.call_count), (1, calls))

    def test_area_capture_does_not_cover_the_figures(self):
        app = PanelApp(self, ("Image", "Log: Output#4", "Log: Output#1", "Log: Output#2"))
        app.area_slot = "left_top"
        app.assign()
        image = np.zeros((40, 60, 3), np.uint8)
        app.display_area_capture_inline("left_top", image)
        self.root.update()
        holder = app.area_capture_inline["left_top"][0]
        self.assertTrue(holder.winfo_ismapped())
        app.graphic_both_sides.set(True)
        app.apply_panel_assignment()
        app.display_area_capture_inline("left_top", image)
        self.root.update()
        self.assertFalse(holder.winfo_ismapped())
        app.graphic_both_sides.set(False)
        app.apply_panel_assignment()
        self.root.update()
        self.assertTrue(holder.winfo_ismapped())

    def test_only_the_commands_own_print_is_drawn(self):
        app = PanelApp(self, FOUR_LOGS)
        app.assign()
        app.switchStdoutDestination(silent=True)
        go, done = threading.Event(), threading.Event()

        def work():
            go.wait(10)
            sys.stdout.write("捕獲数: 3匹\n")
            done.set()
        worker = threading.Thread(target=work)
        app.cur_command = SimpleNamespace(NAME="サンプル", thread=worker)
        worker.start()
        sys.stdout.write("アプリの記録: 9件\n")
        go.set()
        self.assertTrue(done.wait(10))
        worker.join(10)
        app.graphic_models[MAIN].digest()
        self.assertEqual([fact.text for fact in app.graphic_models[MAIN].numbers()], ["3匹"])

    def test_time_runs_only_while_the_command_runs(self):
        app = PanelApp(self, ("Graphic: 主画面", "Disabled", "Log: Output#1", "Log: Output#2"))
        app.assign()
        stop, worker = self.running_command(app)
        app.graphic_models[MAIN].begin("サンプル")
        app.refresh_graphics()
        self.assertIsNone(app.graphic_models[MAIN].stopped)
        self.assertTrue(any(text.startswith("実行中") for text in shown_texts(app.graphic_views["left_top"])))
        stop.set()
        worker.join(10)
        app.refresh_graphics()
        self.assertIsNotNone(app.graphic_models[MAIN].stopped)
        self.assertTrue(any(text.startswith("停止") for text in shown_texts(app.graphic_views["left_top"])))

    def test_a_failure_does_not_end_the_updates_or_flood_the_log(self):
        app = PanelApp(self, ("Graphic: 主画面", "Graphic: 主画面 状態", "Log: Output#1", "Log: Output#2"))
        app.assign()
        broken, healthy = app.graphic_views["left_top"], app.graphic_views["left_bottom"]
        app.graphic_models[MAIN].feed("状態: 続いている\n")
        with mock.patch.object(broken, "refresh_steps", side_effect=RuntimeError("壊れた図")):
            waits = app.refresh_graphics(5)
        self.assertEqual(len([wait for wait in waits if wait >= app.GRAPHIC_REFRESH_MS]), 5)    # 次の回は必ず予約する
        self.assertEqual(app._logger.warning.call_count, 1)
        self.assertIn("続いている", shown_texts(healthy))      # ほかの枠は進む

    def test_much_output_is_handled_in_short_turns(self):
        """1回に続けて使う時間を区切り、間に映像などの処理を通す。結果は一度に描いた時と同じ。"""
        app = PanelApp(self, ("Graphic: 主画面", "Disabled", "Log: Output#1", "Log: Output#2"))
        app.assign()
        model, view = app.graphic_models[MAIN], app.graphic_views["left_top"]
        model._clock = Clock()      # 2つの描画の間に進むと、経過時間の文字だけが変わる
        model.begin("サンプル")
        for index in range(400):
            model.feed("STATE :: MAIN_{} :: STEP_{}\nlow: {}/6 mid: 1/2\n捕獲数: {}匹\n".format(index % 9, index, index % 7, index))
        reads, real = [], model._read_line
        with mock.patch.object(model, "_read_line", side_effect=lambda *args: (reads.append(1), real(*args))):
            app.GRAPHIC_SLICE = 0.0         # いちばん細かく区切った時
            most, turns = 0, 0
            with mock.patch.object(app.root, "after") as after:
                app._refresh_graphics()
                while app._graphic_steps is not None:
                    most, turns = max(most, len(reads)), turns + 1
                    reads.clear()
                    app._refresh_graphics()
        self.assertLessEqual(most, 40)
        self.assertGreater(turns, 40)
        self.assertEqual({call.args[0] for call in after.call_args_list[:-1]}, {1})     # 続きは、ほかの処理の後すぐ
        whole = GraphicView(self.window(), model, "", lambda: ("", False))
        whole.pack(expand=True, fill="both")
        self.root.update()
        whole.refresh()
        self.assertEqual(shown_texts(view)[3:9], shown_texts(whole)[3:9])

    def test_a_busy_window_gets_fewer_figures(self):
        """1回分に時間がかかった時（画面が忙しい時）は、その2倍の間は休む。長くても2秒。"""
        app = PanelApp(self, ("Graphic: 主画面", "Disabled", "Log: Output#1", "Log: Output#2"))
        app.assign()
        for step, expected in ((0.0001, (250, 250)), (0.02, (251, 1999)), (1.0, (2000, 2000))):
            clock = [0.0]

            def tick():
                clock[0] += step
                return clock[0]
            app.graphic_models[MAIN].feed("状態: {}\n捕獲数: 3匹\n".format(step))
            with mock.patch.object(Window.time, "perf_counter", tick):
                wait = app.refresh_graphics()[-1]
            self.assertTrue(expected[0] <= wait <= expected[1], (step, wait))


class PreviewRoomTests(TkCase):
    """映像の表示サイズ: 起動直後の1回の合わせ。図で幅が足りない時だけ小さくし、外すと戻す（自動の微調整はしない）。"""

    def test_the_first_fit_waits_until_the_panel_is_laid_out(self):
        with mock.patch("PreviewSizing.capture_frame_size", return_value=(1280, 720)):
            sizing, app = self.sizing()
            app.camera_lf.grid_remove()         # 窓はもう広いが、Main Panel はまだ配置されていない
            laid_out, app.camera_lf = app.camera_lf, ttk.Frame(app.main_frame)
            self.assertEqual((app.root.winfo_width(), app.camera_lf.winfo_width()), (1200, 1))
            sizing.fit_once()
            deadline = time.monotonic() + 0.4
            while time.monotonic() < deadline:
                self.root.update()
                time.sleep(0.01)
            self.assertEqual(app.preview.show_size, (640, 360))
            app.camera_lf = laid_out
            app.camera_lf.grid(column=1, row=0, sticky="ew")
            self.root.update()
            self.settle(sizing)
        self.assertEqual(app.preview.setShowsize.call_count, 1)
        self.assertGreater(app.preview.show_size[0], 640)

    def sizing(self, video=(640, 360), window=1200, height=700):
        app = SimpleNamespace(root=self.window(window, height), camera=None, companion_pane=None)
        app.main_frame = ttk.Frame(app.root)
        app.main_frame.pack(expand=True, fill="both")
        app.main_frame.columnconfigure(1, weight=3)
        app.camera_lf = ttk.Frame(app.main_frame)
        app.camera_lf.grid(column=1, row=0, sticky="ew")
        app.canvas = tk.Frame(app.camera_lf, width=video[0], height=video[1])
        app.canvas.pack(padx=7, side="left")    # 本物の Main Panel と同じ、枠の線と余白（左右あわせて 14px）
        app.sides, app.logs_on_both_sides = [ttk.Frame(app.main_frame, width=60, height=60) for _ in range(2)], False
        app.show_size = tk.StringVar(app.root, "1280x720")
        app.controller_nb = app.main_panel_header_f = SimpleNamespace(winfo_reqheight=lambda: 30)
        app.changeAreaSize = mock.Mock()

        def show_size(height, width):
            app.preview.show_size = (width, height)
            app.canvas.configure(width=width, height=height)
        app.preview = SimpleNamespace(show_size=video, setShowsize=mock.Mock(side_effect=show_size))
        sizing = PreviewSizing.__new__(PreviewSizing)
        sizing.app, sizing.pending, sizing.pending_force = app, None, False
        sizing.fitted_window = sizing.fitted_size = None
        sizing.enabled, sizing.label = tk.BooleanVar(app.root, False), tk.StringVar(app.root)
        self.root.update()
        return sizing, app

    def sides(self, app, shown):
        for column, side in zip((0, 2), app.sides):
            app.main_frame.columnconfigure(
                column, weight=50 if shown or app.logs_on_both_sides else 0, minsize=285 if shown else 0)
            if shown or app.logs_on_both_sides:
                side.grid(column=column, row=0, sticky="nsew")
            else:
                side.grid_remove()

    def settle(self, sizing):
        deadline = time.monotonic() + 10
        while sizing.pending is not None and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.root.update()

    def run_case(self, video, window=1200, between=None):
        with mock.patch("PreviewSizing.capture_frame_size", return_value=(1280, 720)):
            sizing, app = self.sizing(video, window)
            self.sides(app, True)
            before = sizing.make_room()
            self.settle(sizing)
            narrow = app.preview.show_size
            if between:
                between(sizing, app)
            self.sides(app, False)
            if before is not None and not sizing.chosen_by_hand():
                self.assertIs(sizing.restore(before), not sizing.enabled.get())
            self.settle(sizing)
        return before, narrow, app

    def test_a_video_that_fits_is_never_touched(self):
        for window in (1200, 2 * 285 + 480 + 14):   # 余裕がある時と、ちょうど収まる時
            with self.subTest(window=window):
                before, _narrow, app = self.run_case((480, 270), window)
                self.assertIsNone(before)
                app.preview.setShowsize.assert_not_called()

    def test_a_video_that_does_not_fit_shrinks_once_and_comes_back(self):
        before, narrow, app = self.run_case((960, 540))
        self.assertIsNotNone(before)
        self.assertLessEqual(narrow[0], 1200 - 2 * 285)
        self.assertEqual(app.preview.show_size, (960, 540))
        self.assertEqual(app.preview.setShowsize.call_count, 2)

    def test_a_size_the_user_chose_meanwhile_is_kept(self):
        _before, _narrow, app = self.run_case(
            (960, 540), between=lambda sizing, _app: sizing.manual_size(320, 180))
        self.assertEqual(app.preview.show_size, (320, 180))

    def test_with_the_automatic_fit_on_the_video_fits_a_window_that_became_smaller(self):
        def shrink(sizing, app):
            sizing.enabled.set(True)
            app.root.geometry("900x700")
            app.root.update()
        _before, _narrow, app = self.run_case((960, 540), between=shrink)
        self.assertLessEqual(app.preview.show_size[0], 900)
        self.assertGreater(app.preview.show_size[0], 900 - 2 * 285)     # 図の間より広い

    def test_turning_it_off_before_the_fit_changes_nothing(self):
        with mock.patch("PreviewSizing.capture_frame_size", return_value=(1280, 720)):
            sizing, app = self.sizing((960, 540))
            self.sides(app, True)
            sizing.restore(sizing.make_room())
            self.settle(sizing)
        self.assertEqual(app.preview.show_size, (960, 540))
        self.assertEqual(app.preview.setShowsize.call_count, 1)

    def test_figures_shown_since_the_start_end_as_a_start_without_them(self):
        with mock.patch("PreviewSizing.capture_frame_size", return_value=(1280, 720)):
            for logs in (False, True):
                sizes = []
                for figures in (False, True):
                    sizing, app = self.sizing((1280, 720))
                    app.logs_on_both_sides = logs
                    self.sides(app, figures)
                    sizing.fit_once()           # 起動した時の、1回目の合わせ
                    self.settle(sizing)
                    if figures:
                        self.assertLess(app.preview.show_size[0], sizes[0][0])
                        self.sides(app, False)
                        self.assertFalse(sizing.restore((None, False, None)))
                        self.assertIsNone(sizing.pending)       # もう大きさが決まっている（枠の高さは、これに合わせる）
                    sizes.append(app.preview.show_size)
                with self.subTest(logs_on_both_sides=logs):
                    self.assertEqual(*sizes)

    def test_a_busy_screen_is_laid_out_before_the_fit(self):
        """画面の処理が立て込んでいると、並べ直しより先に合わせの番が来る。副画面を開いた時の映像が小さくなっていた。"""
        with mock.patch("PreviewSizing.capture_frame_size", return_value=(1280, 720)):
            sizes = []
            for busy in (False, True):
                sizing, app = self.sizing((900, 506), 1500)
                app.logs_on_both_sides = True
                self.sides(app, False)
                self.root.update()
                sizing.fitted_window = (1500, 700)
                app.companion_pane = SimpleNamespace(preview=SimpleNamespace(show_size=(480, 270)), fit=mock.Mock())
                tk.Frame(app.camera_lf, width=480, height=270).pack(side="left")
                if not busy:
                    self.root.update()
                sizing.pending_force = True
                sizing.fit()
                sizes.append(app.preview.show_size)
            self.assertEqual(*sizes)

    def companion(self, sizing, app, shown):
        """副画面を開く・閉じる。本物と同じく、その後に1回合わせる。"""
        if shown:
            canvas = tk.Frame(app.camera_lf, width=480, height=270)
            canvas.pack(side="left")

            def show(width):
                pane.preview.show_size = width, width * 9 // 16
                canvas.configure(width=width, height=width * 9 // 16)

            def fit(area):
                pane.fit_area = area
                show(area[0])
            pane = app.companion_pane = SimpleNamespace(
                canvas=canvas, fit_area=None, fit=mock.Mock(side_effect=fit), first_size=lambda: show(480),
                preview=SimpleNamespace(show_size=(480, 270)))
        else:
            app.companion_pane.canvas.destroy()
            app.companion_pane = None
        before = (app.preview.show_size, False, None)
        sizing.fit_once()
        self.settle(sizing)
        return before

    def test_the_other_screen_opened_or_closed_meanwhile_ends_as_without_figures(self):
        with mock.patch("PreviewSizing.capture_frame_size", return_value=(1280, 720)):
            for logs in (False, True):
                for opens in (True, False):
                    results = []
                    for figures in (False, True):
                        sizing, app = self.sizing((900, 506), 1900, 1000)
                        app.logs_on_both_sides = logs
                        self.sides(app, False)
                        if not opens:
                            self.companion(sizing, app, True)
                        if figures:
                            self.sides(app, True)
                            before = sizing.make_room()
                            self.settle(sizing)
                        marker = self.companion(sizing, app, opens)
                        if figures:
                            self.sides(app, False)
                            self.assertFalse(sizing.restore(before or marker))
                        results.append([preview.show_size for preview in sizing._previews()])
                    with self.subTest(logs_on_both_sides=logs, opens=opens):
                        self.assertEqual(*results)

    def test_the_other_screen_comes_back_through_its_own_fit(self):
        with mock.patch("PreviewSizing.capture_frame_size", return_value=(1280, 720)):
            sizing, app = self.sizing((900, 506), 1500)
            self.companion(sizing, app, True)
            pane, area = app.companion_pane, app.companion_pane.fit_area
            self.sides(app, True)
            before = sizing.make_room()
            self.settle(sizing)
            self.assertNotEqual(pane.fit_area, area)
            self.sides(app, False)
            self.assertTrue(sizing.restore(before))
        self.assertEqual((pane.fit.call_args, pane.fit_area), (mock.call(area), area))      # 後の「図で表示」も、この範囲から決まる


class SettingsTests(unittest.TestCase):
    def test_choices_and_saved_state(self):
        for content in PANEL_CONTENTS:
            self.assertIn(content, Window.PANEL_CONTENTS)
        self.assertEqual(Window.PANEL_CONTENTS[:8], ("Disabled", "Log: Output#1", "Log: Output#2", "Log: Output#3",
                                                     "Log: Output#4", "Image", "HTML", "Analysis"))
        self.assertIn("graphic_both_sides", Window.INPUT_SET_VARIABLES)
        self.assertEqual(both_sides_layout(True), {"left_top": panel_content(MAIN), "right_top": panel_content(COMPANION)})


class CompanionLogTests(TkCase):
    """副画面の枠の中: ログの所を図に替え、戻す。"""

    def pane(self):
        pane = CompanionPane.__new__(CompanionPane)
        pane.root = self.window(520, 400)
        pane.frame = ttk.Frame(pane.root)
        pane.frame.pack(fill="both", expand=True)
        pane.log_body = ttk.Frame(pane.frame)
        pane.log_body.pack(fill="x")
        pane.log = tk.Text(pane.log_body, height=3, width=55)
        pane.log.pack(fill="x")
        pane.feed = CommandFeed(GraphicModel(), None, None)
        pane.graphic_view = GraphicView(pane.frame, pane.feed.model)
        pane.show_graphic = tk.BooleanVar(pane.root, False)
        pane.camera = SimpleNamespace(image_bgr=None, capture_size=(1280, 720))
        pane.preview = mock.Mock(show_size=(480, 270))
        pane.fit_area = None
        return pane

    def test_toggle_swaps_the_log_and_the_figure(self):
        pane = self.pane()
        with mock.patch("CompanionPane.capture_frame_size", return_value=(1280, 720)):
            pane.fit((640, 500))
            normal = pane.preview.setShowsize.call_args
            pane.show_graphic.set(True)
            pane.toggle_graphic()
            self.root.update()
            self.assertEqual((pane.graphic_view.winfo_ismapped(), pane.log_body.winfo_ismapped()), (1, 0))
            smaller = pane.preview.setShowsize.call_args
            self.assertLess(smaller[0][0], normal[0][0])    # 図の高さの分だけ映像を譲る
            pane.show_graphic.set(False)
            pane.toggle_graphic()
            self.root.update()
            self.assertEqual((pane.graphic_view.winfo_ismapped(), pane.log_body.winfo_ismapped()), (0, 1))
            self.assertEqual(pane.preview.setShowsize.call_args, normal)


if __name__ == "__main__":
    unittest.main()
