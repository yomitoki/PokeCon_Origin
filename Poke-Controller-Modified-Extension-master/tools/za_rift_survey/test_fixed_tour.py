# -*- coding: utf-8 -*-
"""固定移動の仕上げ（fixed_tour.py: 朝ごとの確かめ・寄せ直し・教え込み）のテスト（F068）。実機は使わない。"""
import json
import math
import os
import shutil
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for path in (str(HERE.parents[1] / "SerialController"), str(HERE.parents[1]), str(HERE)):
    if path not in sys.path:
        sys.path.insert(0, path)

import cv2                                                                           # noqa: E402
import numpy as np                                                                   # noqa: E402

import fixed_tour as tour_tool                                                       # noqa: E402
import make_registry                                                                 # noqa: E402
import replay_registered                                                             # noqa: E402
import run_tour                                                                      # noqa: E402
import survey_console                                                                # noqa: E402
import survey_core as core                                                           # noqa: E402
import teach_fixed as teach                                                          # noqa: E402
import test_rift_routes as base                                                      # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftMap as rm                # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftRoutes                   # noqa: E402

REAL_MAIN = make_registry.main
GREEN = rm.KIND_WILD
FIXTURES = HERE / "fixtures"


def moves(taught="t1", **extra):
    return dict({"origin": "QUASAR", "moves": [[90.0, 900, True]], "final": 90.0, "nudges": 6, "camera": 0.0, "touches": 0, "variant": 1,
                 "errors": [0.0, 0.0], "stability": 1.0, "seconds": 1.0, "prompt_seen": False, "donut": None, "taught": taught}, **extra)


class FakeTeacher:
    def __init__(self, points):
        self.world = base.World()
        self.runner = base.WorldRunner(self.world, points)
        self.console, self.origins, self.cameras = self.world, {"QUASAR": {"dx": 0.0, "dy": 0.0}}, {}
        self.taught, self.refined, self.script, self.refine_script = [], [], {}, {}
        self.hits, self.lines, self.touchy, self.lifted, self.closed, self.drops = [(9.0, 9.0)], [], [], [], [], []

    def teach(self, point, lines, rift_there=False, replan=None, hits=(), facing=None):
        self.taught.append((point["id"], rift_there))
        self.lines.append((lines, list(hits), facing))
        action = self.script.get(point["id"], [])
        step = action.pop(0) if action else moves("new", donut="donut_select" if rift_there else None, prompt_seen=rift_there or None)
        if isinstance(step, Exception):
            raise step
        return step

    def teach_closed(self, point, lines, closing, facing=None, rift_there=False, drop=False):
        self.closed.append((point["id"], lines, closing, facing, rift_there))
        self.drops.append(drop)
        if self.script.get(point["id"]):
            return self.script[point["id"]].pop(0)
        return moves("closed", donut="donut_select" if rift_there else None, prompt_seen=rift_there or None)

    roofs = ()

    ladders = ()

    def teach_lift(self, point, lines, rift_there=False, closing=(), pushes=(), facing=None, roof_view=None, roof_drop=None, ladder=None, top=(), top_view=None, glide=None, land=None):
        self.glides = getattr(self, "glides", ()) + ((glide, land),)
        self.lifted.append((point["id"], lines, rift_there, closing))
        self.roofs += ((pushes, facing, roof_view),) if pushes else ()
        self.ladders += ((roof_drop, ladder, list(top), top_view),) if pushes else ()
        if self.script.get(point["id"]):
            return self.script[point["id"]].pop(0)
        return moves("lift", lift={"final": 10.0, "camera": 120.0}, roof=[], donut="donut_select" if rift_there else None, prompt_seen=rift_there or None)

    def refine(self, point, old, place, facing, why, touchy=False):
        self.refined.append((point["id"], place, facing))
        self.touchy.append(touchy)
        step = self.refine_script.get(point["id"], moves("refined", donut="donut_select", prompt_seen=True, proof="donut_select"))
        if isinstance(step, list):
            step = step.pop(0)
        if isinstance(step, Exception):
            raise step
        if isinstance(step, str):
            why.append(step)
            return None
        return dict(step)


class TourTests(unittest.TestCase):
    def make(self, ids=(1, 2, 3), have=(1, 2), out=(1, 2, 3), outcomes=None, finds=None, only=None):
        points = [base.entry(i, moves=None) for i in ids]
        teacher = FakeTeacher(points)
        runner = teacher.runner
        table = {"points": {str(i): moves() for i in have}, "failed": {}}
        rows_out, outcomes, finds = [], dict(outcomes or {}), dict(finds or {})
        runner.rifts = [{"x": 30.0 * i, "y": 0.0, "kind": GREEN} for i in out]
        gone = []

        def go(entry, stay=False, unconfirmed=False):
            self.assertTrue(unconfirmed)
            gone.append((entry["id"], entry.get("taught")))
            runner.detail = {"attempts": 1, "nudges": 0, "way": RiftRoutes.PROCEDURE}
            action = outcomes.get(entry["id"], "donut_select")
            return action.pop(0) if isinstance(action, list) else action
        runner.go = go

        def record(entry, result):
            row = dict(result, taught=entry["taught"])
            rows_out.append(row)
            return row

        def find(index, old):
            self.found.append(index)
            action = finds.get(index, ("donut_select", (30.0 * index + 3.0, 0.0), 180.0))
            if isinstance(action, list):
                action = action.pop(0)
            if isinstance(action, Exception):
                raise action
            return action

        def history():
            return make_registry.replay_counts(rows_out, {int(k): v["taught"] for k, v in table["points"].items()})

        written, self.found, self.refreshed = [], [], []
        tour = tour_tool.Tour(teacher, table, {i: {"id": i, "dx": 30.0 * i, "dy": 0.0} for i in ids},
                              {i: {"origin": "QUASAR"} for i in ids}, lambda point, row: [("QUASAR", [(10.0, 50.0)])], None,
                              lambda t: written.append(json.dumps(t)), record, find, history, lambda text: None, only=only,
                              refresh=lambda: self.refreshed.append(1))
        return tour, teacher, table, rows_out, gone, written

    def test_visible_points_are_checked_then_the_rest_is_taught(self):
        tour, teacher, table, rows, gone, written = self.make(ids=(1, 2, 3, 4), have=(1, 2), out=(1, 3))
        self.assertEqual(tour.run(1), "指定の朝の回数まで行った")
        self.assertEqual([i for i, _t in gone], [1], "出ていて固定移動がある地点だけ、確かめに行く")
        self.assertEqual(teacher.taught, [(3, True), (4, False)], "教えるのは、出ている地点が先")
        self.assertEqual(rows[0]["morning_seen"], True)
        self.assertIn("3", table["points"])
        self.assertTrue(written)
        self.assertEqual(len(self.refreshed), 1, "登録データは朝ごとに作り直す")

    def test_discarded_points_are_not_visited_or_taught(self):
        """破棄した地点（F107・12/4 ユーザー「破棄する」）は、起動した時に登録の地点から外し、出ていても確かめに行かず、教えない。
        一覧が無い・読めない時は ValueError（巡回を始めない）。破棄が無い時は {"points": {}} を置く。"""
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(folder), True)
        tour, teacher, _table, _rows, gone, _written = self.make(ids=(1, 2, 3, 4), have=(1, 2), out=(1, 2, 3, 4))
        said, path = [], folder / "discarded.json"
        with mock.patch.object(make_registry, "DATA", folder):
            with self.assertRaises(ValueError, msg="一覧が無い"):
                tour_tool.drop_discarded(teacher.runner, said.append)
            path.write_text(json.dumps({"points": {}}), encoding="utf-8")
            self.assertEqual(tour_tool.drop_discarded(teacher.runner, said.append), set())
            self.assertEqual([[p["id"] for p in teacher.runner.points], said], [[1, 2, 3, 4], []], "破棄が無ければ外さない")
            path.write_text("\ufeff" + json.dumps({"points": {"2": {"why": "見つかる"}, "4": {"why": "倒された"}}}), encoding="utf-8")
            self.assertEqual(tour_tool.drop_discarded(teacher.runner, said.append), {2, 4}, "手で直して BOM が付いても読む")
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(ValueError, msg="壊れている"):
                tour_tool.drop_discarded(teacher.runner, said.append)
        self.assertEqual([[p["id"] for p in teacher.runner.points], said], [[1, 3], ["破棄した地点には行かない: [2, 4]"]])
        self.assertEqual(tour.run(1), "指定の朝の回数まで行った")
        self.assertEqual([i for i, _t in gone], [1], "#2 は固定移動があって出ていても行かない")
        self.assertEqual(teacher.taught, [(3, True)], "#4 は出ていても教えない")

    HAND = {"lines": [("CAFE", [(1.0, 2.0), (3.0, 4.0)]), ("QUASAR", [(5.0, 6.0)])], "facing": 162, "mark": 77}

    def test_lines_drawn_by_hand_are_used(self):
        """人が決めた道がある地点は、その道だけで教える（向きも決めてあればそれを使う）。試した印を表に残し、決まらなければ前の固定移動を使う。"""
        tour, teacher, table, _rows, gone, written = self.make(ids=(1,), have=(1,), out=())
        teacher.origins["CAFE"] = {"dx": 9.0, "dy": 9.0}
        tour.by_hand, tour.relearn, tour.make_replan = {1: self.HAND}, {1}, lambda *args: None
        table["seen"] = {"1": {"place": [7.0, 7.0], "facing": 10}}
        seen = []
        original = teacher.teach

        def teach_it(point, lines, rift_there=False, replan=None, hits=(), facing=None):
            seen.append((replan, facing))
            return original(point, lines, rift_there, replan, hits, facing)
        teacher.teach = teach_it
        tour.run(1)
        self.assertEqual([teacher.taught, teacher.lines[0][0], seen], [[(1, False)], self.HAND["lines"], [(None, 162)]])
        self.assertEqual([table["points"]["1"]["taught"], table["by_hand"], tour.relearn], ["new", {"1": 77}, set()])
        self.assertIn('"by_hand"', written[-1])

        tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=())
        teacher.origins["CAFE"] = {"dx": 9.0, "dy": 9.0}
        tour.by_hand, tour.relearn, teacher.script[1] = {1: self.HAND}, {1}, ["進めない (1, 2) 向き 3"]
        tour.run(2)
        self.assertEqual([teacher.taught, table["points"]["1"]["taught"], table["by_hand"], tour.relearn], [[(1, False)], "t1", {"1": 77}, set()])

        tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=())
        teacher.origins["CAFE"] = {"dx": 9.0, "dy": 9.0}
        tour.by_hand, tour.relearn, teacher.script[1] = {1: self.HAND}, {1}, [RiftRoutes.Conversation()]
        tour.run(1)
        self.assertEqual([table.get("by_hand"), tour.relearn], [None, {1}], "途中で切れた時は、試した印を付けない（次の朝にまた試す）")

    def test_closing_moves_drawn_by_hand_are_used(self):
        """人が決めた道に、最後の押し（壁に当てて位置をそろえる）がある地点は、それで教える。"""
        for out, there in (((1,), True), ((), False)):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=out)
            hand = dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[(135.0, 2600)], ground=False)
            tour.by_hand, tour.relearn = {1: hand}, {1}
            tour.run(1)
            self.assertEqual([teacher.closed, teacher.taught], [[(1, hand["lines"], hand["close"], 162, there)], []])
            self.assertEqual([table["points"]["1"]["taught"], table["points"]["1"].get("ground")], ["closed", None])

    def test_lines_drawn_by_hand_near_a_battle_rift_are_put_off(self):
        """人が決めた道でも、ピンク・虹色のひずみの近くを通る朝は使わない。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
        tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])])}, {1}
        teacher.runner.rifts = [{"x": 5.0, "y": 6.0, "kind": rm.KIND_BATTLE}]
        tour.run(1)
        self.assertEqual([teacher.taught, table.get("by_hand"), tour.relearn], [[], None, {1}])

    def test_elevator_points_are_taught_with_the_ride(self):
        """エレベーターで届いた地点は、エレベーターの足元までの道で、乗る固定移動を教える（前に測った屋上の A の位置を、地上の終点にしない）。"""
        for out, there in (((3,), True), ((), False)):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 3), have=(1,), out=out)
            tour.rows[3] = {"origin": "QUASAR", "elevator": {"result": "pressed"}}
            tour.lift_lines = lambda index: [("QUASAR", [(1.0, 2.0 * index)])]
            table["seen"] = {"3": {"place": [7.0, 7.0], "facing": 10}}
            tour.run(1)
            self.assertEqual([teacher.lifted, teacher.taught], [[(3, [("QUASAR", [(1.0, 6.0)])], there, ())], []])
            self.assertEqual(table["points"]["3"]["lift"], {"final": 10.0, "camera": 120.0})
        for close in ([(90.0, 2000)], None):                             # 人が決めた道がある時は、その道と、台へ入る押しで教える
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(3,), have=(), out=())
            tour.rows[3], tour.lift_lines = {"origin": "QUASAR", "elevator": {"result": "pressed"}}, lambda index: [("QUASAR", [(1.0, 2.0)])]
            tour.by_hand = {3: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], **({"close": close} if close else {}))}
            tour.run(1)
            self.assertEqual([teacher.lifted, table["by_hand"]], [[(3, [("QUASAR", [(5.0, 6.0)])], False, close or ())], {"3": 77}])
        for ground, taught, lifted in ((True, [(3, False)], []), (False, [], [(3, [("QUASAR", [(5.0, 6.0)])], False, ())])):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(3,), have=(), out=())
            tour.rows[3], tour.lift_lines = {"origin": "QUASAR", "elevator": {"result": "pressed"}}, lambda index: [("QUASAR", [(1.0, 2.0)])]
            tour.by_hand = {3: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], ground=ground, close=[])}
            tour.run(1)
            self.assertEqual([teacher.taught, teacher.lifted, table["points"]["3"].get("ground")], [taught, lifted, True if ground else None],
                             "人が地上の道と決めた地点は、エレベーターを使わずに教える")
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(3,), have=(), out=())
        tour.rows[3] = {"origin": "QUASAR", "elevator": {"result": "pressed"}}
        tour.lift_lines = lambda index: [("QUASAR", [(1.0, 2.0)])]
        teacher.runner.rifts = [{"x": 1.0, "y": 2.0, "kind": rm.KIND_BATTLE}]
        tour.run(1)
        self.assertEqual(teacher.lifted, [], "ピンクのひずみの近くを通る朝は後回し")

    def test_roof_is_not_gone_around(self):
        """屋上の分を足せない時は、地上の道を引き直さない。"""
        for lift, taught in ((None, 1), ({"final": 10.0, "camera": 120.0}, 0)):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
            table["points"]["1"].update(lift=lift, roof=[], roof_target=[1.0, 2.0])
            teacher.refine_script[1] = "足す所で1回当たる"
            tour.run(1)
            self.assertEqual(len(teacher.taught), taught, lift)
            self.assertEqual(len(teacher.refined), 1 + taught - (1 if taught else 0))

    def test_roof_end_is_drawn_in_with_the_view_on_the_roof(self):
        """前へ何回も出て届いた屋上の地点は、上がった所の視点で向きを出す。"""
        for lift, want in ((None, 0.0), ({"final": 10.0, "camera": 120.0}, 120.0)):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
            table["points"]["1"].update(lift=lift)
            tour.draw_in({"id": 1}, [33.0, 2.0])
            self.assertEqual(teacher.refined, [(1, [33.0, 2.0], want)])

    def test_marks_set_by_hand_are_kept(self):
        """決め直した後も、人が決めた印（地上の道・視点を下へ向ける・壁に当てて終える）を残す。消えると、登録から落ちたり、下を向かなくなったりする。"""
        marks = dict(ground=True, pitch=-1, closed=True, drop=3)
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: ["no_prompt", "donut_select"]})
        table["points"]["1"].update(marks)
        tour.run(2)
        self.assertEqual([table["points"]["1"]["taught"], {k: table["points"]["1"].get(k) for k in marks}], ["refined", marks])
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        table["points"]["1"].update(marks)
        tour.draw_in({"id": 1}, [33.0, 2.0])
        self.assertEqual([table["points"]["1"]["taught"], {k: table["points"]["1"].get(k) for k in marks}], ["refined", marks])
        self.assertEqual(tour.keep({"ground": False, "pitch": 0, "note": "x"}, {"a": 1}), {"a": 1}, "ほかのものは写さない")
        for hand, want, pitch in (({"pitch": -1}, {"ground": None, "pitch": -1}, -1), ({"ground": True, "pitch": 0}, {"ground": True, "pitch": None}, 0)):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(3,), have=(), out=())
            tour.by_hand = {3: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[], **hand)}
            teacher.pitch = 5
            tour.run(1)
            self.assertEqual([{k: table["points"]["3"].get(k) for k in want}, teacher.pitch], [want, pitch], "教える間（A まで確かめる時）も、視点を下へ向ける")
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(3,), have=(), out=())
        teacher.pitch = -1
        tour.run(1)
        self.assertEqual(teacher.pitch, 0, "前の地点の印を残さない")

    def test_point_that_was_reached_without_the_ride_is_taught_on_the_ground(self):
        """エレベーターの補助がある地点でも、エレベーターまで歩けずに地上で届いた回なら、地上の道で教える。"""
        for lift, lifted in (({"walk": "blocked"}, False), ({"result": "pressed"}, True)):
            tour, teacher, _table, _rows, _gone, _written = self.make(ids=(3,), have=(), out=())
            tour.rows[3], tour.lift_lines = {"origin": "QUASAR", "elevator": lift}, lambda index: [("QUASAR", [(1.0, 2.0)])]
            tour.run(1)
            self.assertEqual([bool(teacher.lifted), bool(teacher.taught)], [lifted, not lifted])

    def test_unmarked_moves_of_a_dropped_point_are_not_visited(self):
        """飛び降りる地点なのに印（drop）の無い古い固定移動は、教え直しが決まらなくても使わない（見つかった時に、違う段の道を走ることがある: 12/1 #117）。"""
        for drop, visited in ((None, False), (3, True)):
            tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
            table["points"]["1"].update(closed=True, **({} if drop is None else {"drop": drop}))
            tour.by_hand, tour.drops = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[(90.0, 500)], drop=True)}, {1}
            tour.teacher.teach_closed = lambda *args, **kwargs: "進めない (1, 2)"
            tour.run(2)
            self.assertEqual(bool(gone), visited, drop)
            tour.by_hand = {}                            # 人が決めた道が、ゾーンに近い・移動スポットが無いなどで使えない時も
            self.assertEqual(tour.moves_of(1) is not None, visited, drop)
        tour, _teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,))
        self.assertEqual(tour.moves_of(1)["taught"], "t1")

    def test_pushes_on_the_roof_drawn_by_hand(self):
        """人が決めた屋上の押しと、ひずみの方の向きを、エレベーターの教え方に渡す。押しが無ければ渡さない。地上の地点では使わない。"""
        pushes = [(18.0, 1095, None), (90.0, 4800, (14.0, 276.0))]
        for lifted, roof, seen in ((True, pushes, ((pushes, 17.0, 358.0),)), (True, [], ()), (False, pushes[:1], ())):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
            tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[], roof=roof, facing=17.0, view=358.0)}, {1}
            if lifted:
                tour.rows[1]["elevator"] = {"pressed": True, "result": "pressed"}
                tour.lift_lines = lambda index: [("QUASAR", [(9.0, 9.0)])]
            tour.run(1)
            self.assertEqual([teacher.roofs, len(teacher.lifted)], [seen, int(lifted)], (lifted, roof))
        path = self.dir / "roof.json" if hasattr(self, "dir") else Path(tempfile.mkdtemp()) / "roof.json"
        path.write_text(json.dumps({"points": {"1": {"lines": [], "view": 358, "roof": [[18, 1095.0], [90.5, 4800, 14, 276.5]]}, "2": {"lines": []}}}), encoding="utf-8")
        items = tour_tool.read_by_hand(path)
        self.assertEqual([items[1]["roof"], items[2]["roof"], items[1]["mark"] != items[2]["mark"]], [[(18.0, 1095, None), (90.5, 4800, (14.0, 276.5))], [], True])
        self.assertEqual([items[1]["view"], items[2]["view"]], [358, None])
        self.assertEqual([items[1][key] for key in ("roof_drop", "ladder", "top", "top_view")], [None, None, [], None])
        path.write_text(json.dumps({"points": {"1": {"lines": [], "view": 358, "roof": [[18, 1095.0]], "roof_drop": 0, "ladder": 85, "top": [[18, 500.0], [90, 600, 1, 2.5]], "top_view": 80}}}), encoding="utf-8")
        item = tour_tool.read_by_hand(path)[1]
        self.assertEqual([item[key] for key in ("roof_drop", "ladder", "top", "top_view")], [0, 85, [(18.0, 500, None), (90.0, 600, (1.0, 2.5))], 80])
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
        tour.by_hand, tour.relearn = {1: dict(self.HAND, **dict(item, lines=[("QUASAR", [(5.0, 6.0)])], close=[], facing=17.0))}, {1}
        tour.rows[1]["elevator"] = {"pressed": True, "result": "pressed"}
        tour.lift_lines = lambda index: [("QUASAR", [(9.0, 9.0)])]
        tour.run(1)
        self.assertEqual(teacher.ladders, ((0, 85, item["top"], 80),), "縁・はしご・登った後の押しも渡す")
        for index, item in tour_tool.read_by_hand(core.DATA / "fixed_lines.json").items():
            self.assertTrue(all(0 < ms <= 5000 for _h, ms, _p in item["roof"]), "ブリッジの1回の上限は約5秒 #{}".format(index))
            self.assertEqual(bool(item["roof"]), item["view"] is not None, "屋上の押しには、測った視点の向きを付ける #{}".format(index))
            self.assertTrue(all(place is not None for _h, _ms, place in item["roof"][-1:]), "最後の押しには、着く所を付ける #{}".format(index))
            self.assertTrue(item["roof_drop"] is None or 0 <= item["roof_drop"] < len(item["roof"]), index)
            self.assertTrue(item["ladder"] is None or (item["roof"] and 0 <= item["ladder"] < 360), "はしごは、屋上の押しの先にある #{}".format(index))
            self.assertTrue(item["ladder"] is None or item["roof_drop"] is None, "縁から落ちてから登る地点は、まだ扱えない #{}".format(index))
            self.assertTrue(not item["top"] or (item["ladder"] is not None and item["top_view"] is not None and item["top"][-1][2] is not None), index)
            self.assertTrue(all(0 < ms <= 5000 for _h, ms, _p in item["top"]), index)

    def relearning(self, **kwargs):
        """前の固定移動（ドーナツ選択まで届いたことがある）を、人が決めた道で教え直す地点 1 と、確かめる所。"""
        tour, teacher, table, rows, gone, written = self.make(ids=(1,), have=(1,), **kwargs)
        table["points"]["1"].update(donut="donut_select", taught="old")
        tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[(90.0, 2000)], roof=[], view=None)}, {1}
        return tour, teacher, table, rows, gone

    def test_working_moves_stay_until_the_new_ones_reach(self):
        """届いたことのある前の固定移動は、新しい入力でドーナツ選択まで届くまで消さない（12/1 確認役）。教え直すのは、ひずみが出ている朝だけ。"""
        tour, teacher, table, _rows, _gone = self.relearning(out=())
        tour.run(2)
        self.assertEqual([teacher.closed, table["points"]["1"]["taught"], tour.relearn], [[], "old", {1}], "出ていない朝は教え直さない")
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,))
        tour.run(1)
        self.assertEqual([len(teacher.closed), table["points"]["1"]["taught"], table["by_hand"], tour.relearn], [1, "closed", {"1": 77}, set()], "届けば入れ替える")
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,), finds={1: ("star_lost", None, None)})      # 着いたが A が出ず、寄せても届かない
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt")]
        tour.run(1)
        self.assertEqual([self.found, table["points"]["1"]["taught"], table["by_hand"], tour.relearn], [[1], "old", {"1": 77}, set()], "寄せても届かなければ、前のものに戻す")
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,))                                        # 寄せて届いた
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt")]
        tour.run(1)
        self.assertEqual([table["points"]["1"]["taught"], table["points"]["1"]["donut"], tour.relearn], ["refined", "donut_select", set()])

    def test_cut_short_proof_keeps_the_working_moves(self):
        """新しい入力の確かめが、見つかった・夜・会話などで途中で終わった時は、前のものを残し、次の朝にまた試す（回数は限る）。"""
        for proof in ("spotted", "night", "event", "other_rift"):
            tour, teacher, table, _rows, _gone = self.relearning(out=(1,))
            teacher.script[1] = [moves("closed", donut=None, prompt_seen=None, proof=proof) for _ in range(9)]
            tour.run(1)
            self.assertEqual([table["points"]["1"]["taught"], table.get("by_hand"), tour.relearn, tour.breaks], ["old", None, {1}, {1: 1}], proof)
        tour, teacher, table, _rows, gone = self.relearning(out=(1,))
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=None, proof="other_rift") for _ in range(9)]
        tour.run(tour_tool.TEACH_TRIES + 1)
        self.assertEqual([len(teacher.closed), tour.relearn, table["points"]["1"]["taught"], [t for _i, t in gone]], [tour_tool.TEACH_TRIES - 1, set(), "old", ["old"] * 2], "続けば、今回は前のものを使う")
        tour, teacher, table, _rows, _gone = self.relearning(out=())                                  # 届いたことの無い地点は、今までどおりの回数
        table["points"]["1"].update(donut=None)
        teacher.script[1] = [RiftRoutes.Conversation() for _ in range(9)]
        with mock.patch.object(teacher, "teach_closed", side_effect=RiftRoutes.Conversation()) as asked:
            tour.run(tour_tool.TEACH_TRIES + 2)
        self.assertEqual([asked.call_count, tour.relearn], [tour_tool.TEACH_TRIES, set()])

    def test_refine_that_is_broken_off_is_tried_again(self):
        """教え直した入力の寄せ直しが、見つかった・夜・会話・終点がずれる朝などで途中で切れた時は、前のものに戻したうえで、試した印を消して、次の朝にまた教え直す
        （12/1 確認役: 印が残り、次の朝も起動し直した後も試されなかった）。続けば、この回では前のものを使う。"""
        done = ("donut_select", (33.0, 0.0), 180.0)

        def cut(proof):
            return moves("refined", donut=None, prompt_seen=None, proof=proof)
        cases = [(RiftRoutes.Spotted(), None), (RiftRoutes.NightFell(), None), (RiftRoutes.Conversation(), None), (RiftRoutes.Stuck("x"), None), (("travel_failed", None, None), None),
                 (done, cut("spotted")), (done, cut("night")), (done, cut("event")), (done, cut("shifted"))]
        for find, refined in cases:
            tour, teacher, table, _rows, _gone = self.relearning(out=(1,), finds={1: [find]})
            table["by_hand"] = {"1": 76, "5": 3}
            teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt")]
            if refined is not None:
                teacher.refine_script[1] = refined
            files, log = [], []
            tour.write, tour.log = (lambda t, files=files: files.append(json.loads(json.dumps(t)))), log.append
            tour.run(1)
            at = [k for k, f in enumerate(files) if f["points"]["1"]["taught"] == "closed"][-1]      # 新しい入力を書いた最後
            after = files[at + 1]                                   # その次に書いたもの: 前のものに戻した時に、試した印も消えている（そこで落ちても、次に起動した時にまた試す）
            self.assertEqual([after["points"]["1"]["taught"], after["by_hand"], "kept" in after], ["old", {"5": 3}, False], (find, refined))
            self.assertTrue(any("次の朝にまた教え直す" in text for text in log), (find, refined))
            self.assertEqual([table["points"]["1"]["taught"], table["by_hand"], tour.relearn, tour.breaks, "kept" in table], ["old", {"5": 3}, {1}, {1: 1}, False], (find, refined))
        # 次の朝に、もう一度教え直す。届けば入れ替わる
        tour, teacher, table, _rows, gone = self.relearning(out=(1,), finds={1: [RiftRoutes.Spotted(), done]})
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt") for _ in range(2)]
        tour.run(2)
        self.assertEqual([len(teacher.closed), table["points"]["1"]["taught"], table["by_hand"], tour.relearn, gone], [2, "refined", {"1": 77}, set(), []])
        # 切れることが続けば、この回では前のものを使う（印は付けないので、次に起動した時にまた試す）。見つかって切れた時も、調査の全体が止まる前に前のものへ戻る
        for error in (RiftRoutes.Conversation, RiftRoutes.Spotted):
            tour, teacher, table, _rows, gone = self.relearning(out=(1,), finds={1: [error() for _ in range(9)]})
            teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt") for _ in range(9)]
            reason = tour.run(tour_tool.TEACH_TRIES + 1)
            self.assertEqual([len(teacher.closed), tour.relearn, table["points"]["1"]["taught"], table.get("by_hand"), [t for _i, t in gone], reason],
                             [tour_tool.TEACH_TRIES - 1, set(), "old", {}, ["old"] * 2, "指定の朝の回数まで行った"], error)
        # 朝を切り上げる時（想定外が続いた）も同じ
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,), finds={1: [RiftRoutes.Conversation()]})
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt")]
        tour.troubles = tour_tool.TROUBLE_LIMIT - 1
        tour.run(1)
        self.assertEqual([table["points"]["1"]["taught"], table["by_hand"], tour.relearn, tour.breaks], ["old", {}, {1}, {1: 1}])
        # 寄せ直しをこの回ではもうしない地点（回数を使い切った）は、切れたことにしない
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,))
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt")]
        tour.refined[1] = tour_tool.REFINE_LIMIT
        tour.run(1)
        self.assertEqual([table["points"]["1"]["taught"], table["by_hand"], tour.relearn, tour.breaks], ["old", {"1": 77}, set(), {}])
        # 届いたことの無い地点は、教えた入力を残す（次の朝は、それで行って寄せ直す）
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,), finds={1: [RiftRoutes.Spotted()]})
        table["points"]["1"].update(donut=None)
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt")]
        tour.run(1)
        self.assertEqual([table["points"]["1"]["taught"], table["by_hand"], tour.relearn], ["closed", {"1": 77}, set()])

    def test_put_back_writes_at_once(self):
        """前のものに戻す時は、試した印を消したものを、その場で1回だけ書く。届いていれば、残しておいた前のものだけを消して書く。"""
        tour, _teacher, table, _rows, _gone = self.relearning(out=())
        old, files = table["points"]["1"], []
        tour.write = lambda t: files.append(json.loads(json.dumps(t)))
        table["points"]["1"], table["kept"], table["by_hand"] = moves("closed"), {"1": old}, {"1": 77}
        tour.put_back("1", old, 1)
        self.assertEqual([len(files), files[0]["points"]["1"]["taught"], files[0]["by_hand"], "kept" in files[0], tour.relearn, tour.breaks], [1, "old", {}, False, {1}, {1: 1}])
        del files[:]
        table["points"]["1"], table["kept"], table["by_hand"] = moves("closed"), {"1": old, "2": old}, {"1": 77}
        tour.put_back("1", old)                                          # 寄せ直しは終わったが届かなかった
        self.assertEqual([len(files), files[0]["points"]["1"]["taught"], files[0]["by_hand"], list(files[0]["kept"]), tour.breaks], [1, "old", {"1": 77}, ["2"], {1: 1}])
        del files[:]
        table["points"]["1"], table["kept"] = moves("new", donut="donut_select"), {"1": old}
        tour.put_back("1", old, 1)                                       # 届いた
        self.assertEqual([len(files), files[0]["points"]["1"]["taught"], files[0]["by_hand"], "kept" in files[0], tour.breaks], [1, "new", {"1": 77}, False, {1: 1}])
        del files[:]
        tour.put_back("1", None, 1)                                      # 前のものが無い
        self.assertEqual([files, table["points"]["1"]["taught"], tour.breaks], [[], "new", {1: 1}])

    def test_working_moves_survive_a_crash_in_the_middle(self):
        """教え直した入力の確かめの途中で強制終了しても、届いたことのある前の固定移動が表に残っていて、次に起動した時に戻る（12/1 確認役）。"""
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,))
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt")]
        find, seen = tour.find, []

        def look(index, old):
            seen.append(json.loads(json.dumps(table)))                   # ここで落ちた時に、表に書かれているもの
            return find(index, old)
        tour.find = look
        tour.run(1)
        self.assertEqual([seen[0]["points"]["1"]["taught"], seen[0]["kept"]["1"]["taught"], seen[0]["by_hand"]], ["closed", "old", {"1": 77}])
        self.assertNotIn("kept", table, "届いた後は、残さない")
        self.assertEqual(table["points"]["1"]["taught"], "refined")
        crashed = seen[0]
        self.assertTrue(tour_tool.put_back_kept(crashed))
        self.assertEqual([crashed["points"]["1"]["taught"], crashed["by_hand"], "kept" in crashed], ["old", {}, False])
        self.assertFalse(tour_tool.put_back_kept(crashed))
        reached = {"points": {"1": moves("new", donut="donut_select")}, "by_hand": {"1": 77}, "kept": {"1": moves("old", donut="donut_select")}}      # 届いた後に落ちた
        self.assertTrue(tour_tool.put_back_kept(reached))
        self.assertEqual([reached["points"]["1"]["taught"], reached["by_hand"]], ["new", {"1": 77}])
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,))       # 初めから届いた時・届いたことの無い時は、残さない
        tour.run(1)
        self.assertNotIn("kept", table)
        tour, teacher, table, _rows, _gone = self.relearning(out=(1,))
        table["points"]["1"].update(donut=None)
        teacher.script[1] = [moves("closed", donut=None, prompt_seen=False, proof="no_prompt")]
        tour.find = lambda index, old: seen.append(json.loads(json.dumps(table))) or find(index, old)
        tour.run(1)
        self.assertNotIn("kept", seen[-1])

    def test_moves_that_never_reached_are_taught_again_any_morning(self):
        """届いたことの無い古い固定移動・飛び降りる印の無い古い固定移動は、ひずみが出ていない朝にも教え直して入れ替える。"""
        for change, drops in (({"donut": None}, set()), ({"donut": "donut_select"}, {1})):
            tour, teacher, table, _rows, _gone = self.relearning(out=())
            table["points"]["1"].update(change)
            tour.drops = drops
            if drops:
                tour.by_hand[1]["drop"] = True
            tour.run(1)
            self.assertEqual([len(teacher.closed), table["points"]["1"]["taught"], tour.relearn], [1, "closed", set()], (change, drops))
        tour, teacher, table, rows, _gone = self.relearning(out=())
        table["points"]["1"].update(donut=None)
        rows.append({"id": 1, "outcome": "donut_select", "taught": "old", "way": RiftRoutes.PROCEDURE, "run": "r", "morning": 1, "morning_seen": True, "attempts": 1, "nudges": 0})
        tour.run(1)
        self.assertEqual([teacher.closed, table["points"]["1"]["taught"], tour.relearn], [[], "old", {1}], "再生で届いた朝がある入力も残す")

    def test_undecided_roof_pushes_are_tried_again(self):
        """屋上の押しを決められなかった時（乗れない・途中で違う所に着いた など）は、試した印を付けず、次の朝にまた試す（回数は限る）。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
        tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[], roof=[(18.0, 1095, None)], facing=17.0, view=358.0)}, {1}
        tour.rows[1]["elevator"] = {"pressed": True, "result": "pressed"}
        tour.lift_lines = lambda index: [("QUASAR", [(9.0, 9.0)])]
        teacher.script[1] = ["エレベーターの「調べる」が出ない"] * 9
        tour.run(1)
        self.assertEqual([len(teacher.lifted), table.get("by_hand"), tour.relearn, table["failed"]["1"]["temporary"]], [1, None, {1}, 1])
        tour.run(5)
        self.assertEqual([len(teacher.lifted), tour.relearn, table["points"]["1"]["taught"] != "lift"], [tour_tool.TEACH_TRIES, set(), True])

    def test_points_over_a_glide(self):
        """グライドで渡る地点（F098）は、エレベーターの道でだけ、飛ぶ向きを渡して教える。渡る入力の無い前の固定移動は使わない。"""
        land = [[0, 0], [9, 0], [9, 9]]
        for glides, want in (({1: (138.0, land)}, (138.0, land)), ({}, (None, None))):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
            tour.rows[1]["elevator"], tour.glides = {"pressed": True, "result": "pressed"}, glides
            tour.lift_lines = lambda index: [("QUASAR", [(9.0, 9.0)])]
            teacher.script[1] = [dict(moves("lift"), lift={"final": 1.0, "camera": 2.0}, roof=[], climb={"final": 1.0, "camera": 2.0, "glide": True}, top=[])]
            tour.run(1)
            self.assertEqual([teacher.glides, "1" in table["points"]], [(want,), True])
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())      # エレベーターの記録が無い
        tour.glides = {1: (138.0, land)}
        tour.run(1)
        self.assertEqual([getattr(teacher, "glides", ()), teacher.taught, "グライド" in table["failed"]["1"]["why"]], [(), [], True])
        for climb, used in (({"final": 1.0, "camera": 2.0, "glide": True}, True), ({"final": 1.0, "camera": 2.0}, False), (None, False)):
            table["points"]["1"] = moves("lift", lift={"final": 1.0, "camera": 2.0}, roof=[], **({} if climb is None else {"climb": climb}))
            self.assertEqual(tour.moves_of(1) is not None, used, climb)
        tour.glides = {}
        self.assertIsNotNone(tour.moves_of(1))

    def test_hand_drawn_way_that_never_fits_is_given_up(self):
        """人が決めた道が、同じ中身のまま決まらないことが HAND_LIMIT 回続いたら（起動をまたいで数える）、試した印を付けて、もう教えない。道を直せば（印が変われば）数え直す。決まったら数を消す。"""
        self.assertEqual(tour_tool.HAND_LIMIT, 12)

        def start(table, mark="m1"):
            tour, teacher, fresh, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
            tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[], roof=[(18.0, 1095, None)], facing=17.0, view=358.0, mark=mark)}, {1}
            tour.rows[1]["elevator"] = {"pressed": True, "result": "pressed"}
            tour.lift_lines = lambda index: [("QUASAR", [(9.0, 9.0)])]
            for key in ("hand_tries", "by_hand"):
                if key in table:
                    fresh[key] = table[key]
            teacher.script[1] = ["エレベーターの「調べる」が出ない"] * 9
            tour.run(1)
            return fresh, teacher
        table = {}
        for number in range(1, tour_tool.HAND_LIMIT):
            table, teacher = start(table)
            self.assertEqual([len(teacher.lifted), table["hand_tries"], table.get("by_hand")], [1, {"1": ["m1", number]}, None])
        changed, _teacher = start(dict(table), mark="m2")
        self.assertEqual([changed["hand_tries"], changed.get("by_hand")], [{"1": ["m2", 1]}, None], "道を直したら、数え直す")
        self.assertGreater(table["failed"]["1"]["temporary"], 0)
        self.assertNotIn("given_up", table["failed"]["1"])
        table["hand_tries"] = {"1": ["m1", tour_tool.HAND_LIMIT - 1]}
        table, _teacher = start(table)
        self.assertEqual([table["hand_tries"], table["by_hand"]], [{"1": ["m1", tour_tool.HAND_LIMIT]}, {"1": "m1"}])
        self.assertEqual([table["failed"]["1"].get("temporary"), table["failed"]["1"]["given_up"]], [None, True])
        tour, _teacher, fresh, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())      # 使い切った起動でも、前の固定移動があればそれを使う
        tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[], roof=[(18.0, 1095, None)], facing=17.0, view=358.0, mark="m1")}, {1}
        tour.rows[1]["elevator"], fresh["hand_tries"] = {"pressed": True, "result": "pressed"}, {"1": ["m1", tour_tool.HAND_LIMIT - 1]}
        tour.lift_lines = lambda index: [("QUASAR", [(9.0, 9.0)])]
        _teacher.script[1] = ["エレベーターの「調べる」が出ない"] * 9
        tour.run(1)
        self.assertEqual([tour.relearn, tour.moves_of(1) is not None], [set(), True])
        tour, _teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
        tour.table["failed"]["1"] = table["failed"]["1"]
        self.assertFalse(tour.teachable(1), "固定移動が無い地点でも、もう教えない")
        tour, teacher, fresh, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
        tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[], roof=[(18.0, 1095, None)], facing=17.0, view=358.0, mark="m1")}, {1}
        tour.rows[1]["elevator"], fresh["hand_tries"] = {"pressed": True, "result": "pressed"}, {"1": ["m1", 5], "2": ["x", 1]}
        tour.lift_lines = lambda index: [("QUASAR", [(9.0, 9.0)])]
        tour.run(1)
        self.assertEqual([len(teacher.lifted), fresh["hand_tries"]], [1, {"2": ["x", 1]}], "決まったら、その地点の数を消す")

    def test_ladder_points_wait_for_the_way_drawn_by_hand(self):
        """屋上のはしごを登る地点は、人がはしごまでの入力を決めるまで、教えない・行かない（上がった所から☆の方へ出ると、縁から落ちる）。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=(1,))
        tour.rows[1]["elevator"], tour.ladders = {"pressed": True, "result": "pressed"}, {1}
        tour.lift_lines = lambda index: [("QUASAR", [(9.0, 9.0)])]
        tour.run(1)
        self.assertEqual([teacher.lifted, teacher.taught, tour.teachable(1)], [[], [], False])
        tour.by_hand = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[], roof=[(18.0, 1095, None)], facing=17.0, view=358.0, ladder=85)}
        self.assertTrue(tour.teachable(1))
        table["points"]["1"] = moves("lift", lift={"final": 1.0, "camera": 2.0}, roof=[])
        self.assertIsNone(tour.moves_of(1), "登る入力の無い固定移動は使わない")
        table["points"]["1"]["climb"] = {"final": 1.0, "camera": 2.0}
        self.assertEqual(tour.moves_of(1)["taught"], "lift")
        tour.by_hand[1]["ground"], teacher.lifted = True, []
        table["points"].pop("1")
        tour.run(1)
        self.assertEqual([teacher.lifted, teacher.taught, "はしご" in table["failed"]["1"]["why"]], [[], [], True], "エレベーターを使わない道では教えない")
        table["points"]["1"] = moves("lift", lift={"final": 1.0, "camera": 2.0}, roof=[], climb={"final": 1.0, "camera": 2.0})
        tour.ladders = set()
        table["points"]["1"].pop("climb")
        self.assertEqual(tour.moves_of(1)["taught"], "lift", "はしごの無い地点は、今までどおり")

    def test_dropped_point_is_not_taught_another_way(self):
        """飛び降りる地点の、人が決めた道が使えない時（ゾーンに近い・移動スポットが無いなど）や、エレベーターの地点に書いた時は、ほかの道では教えない
        （決まっても印が付かないので使われず、毎朝くり返す）。決められない理由を残して、次へ進む。人が決めた道が使えれば、それで教える。"""
        close = dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[(90.0, 500)], drop=True)
        for hand, lifted, taught in ((None, False, False), (dict(close, drop=False), False, False), (close, True, False), (close, False, True)):
            tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
            tour.by_hand, tour.drops, tour.relearn = ({1: hand} if hand else {}), {1}, {1}
            if lifted:
                tour.rows[1]["elevator"] = {"pressed": True, "result": "pressed"}
                tour.lift_lines = lambda index: [("QUASAR", [(5.0, 6.0)])]
            asked = []
            tour.teacher.teach_closed = lambda *args, **kwargs: asked.append(kwargs) or moves("new", closed=True, drop=2)
            tour.teacher.teach_lift = lambda *args, **kwargs: asked.append("lift") or moves("new", lift={"final": 0.0, "camera": 0.0})
            reason = tour.run(3)
            self.assertEqual([len(asked), len(teacher.taught)], [int(taught), 0], (hand, lifted))
            self.assertEqual("1" in table["failed"], not taught)
            if not taught:
                self.assertEqual([gone, tour.relearn, "人が決めた道を使えない" in table["failed"]["1"]["why"]], [[], set(), True])
                self.assertEqual(reason, "残りは、固定移動を決められない地点だけ")

    def test_marks_of_the_registry_are_not_used(self):
        """登録の地点に残っている前の固定移動の印（飛び降りる・エレベーター・視点の上下）は、今の固定移動に無ければ使わない。"""
        tour, _teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,))
        point = dict(base.entry(1), drop=2, lift={"final": 1.0, "camera": 2.0}, roof=[[1.0, 2, False]], pitch=-1)
        entry = tour.entry(point)
        self.assertEqual([entry.get(k) for k in ("drop", "lift", "roof", "pitch")], [None] * 4)
        ladder = dict(point, roof_drop=1, climb={"final": 1.0, "camera": 2.0}, top=[[1.0, 2, False]])
        self.assertEqual([tour.entry(ladder).get(k) for k in ("roof_drop", "climb", "top")], [None] * 3)
        self.assertEqual(sorted(tour_tool.MARKS), ["climb", "drop", "lift", "pitch", "roof", "roof_drop", "top"])
        table["points"]["1"].update(drop=5, pitch=1)
        entry = tour.entry(point)
        self.assertEqual([entry["drop"], entry["pitch"], entry["id"], entry["taught"]], [5, 1, 1, "t1"])

    def test_closed_points_are_not_gone_around(self):
        """壁に当てて終える地点・飛び降りる地点は、ほかの道で回り込む形に決め直さない（印と道が合わなくなる）。"""
        for extra, close, taught in (({}, [], 1), ({"closed": True}, [], 0), ({"drop": 2}, [], 0), ({}, [(90.0, 500)], 0)):      # 最後は、前の版の記録（印が無い）
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
            table["points"]["1"].update(extra)
            tour.by_hand = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=close)}
            teacher.refine_script[1] = "足す所で1回当たる"
            tour.run(1)
            self.assertEqual(len(teacher.taught), taught, extra)

    def test_relearning_that_ends_the_morning_is_also_given_up(self):
        """教え直しが会話で切れた3回目が、その朝の切り上げと重なっても、前の固定移動に戻る（その地点が行かれなくならない）。"""
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
        tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[])}, {1}
        tour.breaks[1], tour.troubles = tour_tool.TEACH_TRIES - 1, tour_tool.TROUBLE_LIMIT - 1
        teacher.script[1] = [RiftRoutes.Conversation()]
        tour.run(1)
        self.assertEqual([len(teacher.taught), tour.relearn, tour.breaks[1]], [1, set(), tour_tool.TEACH_TRIES])

    def test_dropped_point_is_taught_with_the_drop(self):
        for drop in (True, False):
            tour, teacher, _table, _rows, _gone, _written = self.make(ids=(3,), have=(), out=())
            tour.by_hand = {3: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[(90.0, 500)], drop=drop)}
            teacher.drop = 7
            tour.run(1)
            self.assertEqual([teacher.drops, teacher.drop], [[drop], None], "前の地点の分を残さない")

    def test_broken_off_relearning_goes_back_to_the_old_moves(self):
        """教え直しが、見つかった・会話などで途中で切れることが TEACH_TRIES 回続いたら、この回では前の固定移動を使う（毎朝繰り返さない・行かれなくならない）。"""
        for error in (RiftRoutes.Spotted(), RiftRoutes.Conversation()):
            tour, teacher, _table, _rows, gone, _written = self.make(ids=(1, 2), have=(1, 2), out=(1, 2))
            tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[])}, {1}
            teacher.script[1] = [error] * 9
            tour.run(tour_tool.TEACH_TRIES + 2)
            self.assertEqual([len(teacher.taught), tour.relearn], [tour_tool.TEACH_TRIES, set()], type(error).__name__)
            self.assertIn((1, "t1"), gone, "前の固定移動で確かめに行く")

    def test_temporary_reason_does_not_use_up_the_way_drawn_by_hand(self):
        """人が決めた道でも、人に止められたなどの一時的な理由で決まらなかった時は、試した印を付けず、次の朝にまた教える（TEACH_TRIES 回まで）。道のせいなら、もう試さない。"""
        for why, tries, marked in ((teach.BUMPED, tour_tool.TEACH_TRIES, False), (teach.OFF_GOAL + " (214, 200) 10px", tour_tool.TEACH_TRIES, False),
                                   (teach.OFF_SIDE + " (265, 203)", tour_tool.TEACH_TRIES, False), (teach.OFF_END + " [8.1, 8.2, 8.1]", tour_tool.TEACH_TRIES, False),
                                   (teach.NEAR_EDGE + "（押した先がゾーンか危険な場所のそば (202, 210)）", tour_tool.TEACH_TRIES, False), ("進めない (1, 2)", 1, True), ("進めない (1, 2) / " + teach.BUMPED, tour_tool.TEACH_TRIES, False)):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
            tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[])}, {1}
            teacher.script[1] = [why] * 9
            tour.run(6)
            self.assertEqual([len(teacher.taught), "1" in (table.get("by_hand") or {}), tour.relearn], [tries, marked, set()], why)
            self.assertEqual(table["points"]["1"]["taught"], "t1", "前の固定移動は残す")
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=())
        tour.by_hand, tour.relearn = {1: dict(self.HAND, lines=[("QUASAR", [(5.0, 6.0)])], close=[])}, {1}
        teacher.script[1] = [teach.BUMPED, moves("new")]
        tour.run(3)
        self.assertEqual([table["points"]["1"]["taught"], table["by_hand"], tour.relearn], ["new", {"1": 77}, set()])

    def test_failed_end_is_final_for_the_ways_made_by_the_program(self):
        """人が決めた道でない時は、終点が合わない・向きが合わないだけでは、次の朝に試さない（今までどおり）。"""
        for why in (teach.OFF_SIDE + " (265, 203)", teach.OFF_END + " [8.1, 8.2, 8.1]"):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
            teacher.script[1] = [why] * 9
            tour.run(5)
            self.assertEqual([len(teacher.taught), "temporary" in table["failed"]["1"]], [1, False], why)

    def extra_tour(self, answers, extras=(6,), more=()):
        """まだ届いていない地点 6（と 7）が緑で出ている朝。answers は explore の結果（例外なら投げる）。"""
        tour, teacher, _table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        for index in (6, 7):
            tour.points[index] = {"id": index, "dx": 300.0 * index, "dy": 0.0}
        teacher.runner.rifts = teacher.runner.rifts + [{"x": 300.0 * i + 2.0, "y": 0.0, "kind": GREEN} for i in extras] + list(more)
        calls, left = [], list(answers)

        def explore(index):
            calls.append((index, len(gone)))
            answer = left.pop(0) if left else "above"
            if isinstance(answer, BaseException):
                raise answer
            return {"outcome": answer}
        tour.explore, tour.extras = explore, [6, 7]
        return tour, teacher, calls

    def test_points_not_reached_yet_are_tried_at_the_end_of_the_day(self):
        """確かめる地点を回った後に、まだ届いていない地点で緑のひずみが出ているものを試す。届いたら、もう試さない。届かなければ決まった回数だけ。"""
        tour, _teacher, calls = self.extra_tour(["donut_select"])
        self.assertEqual(tour.run(3), "指定の朝の回数まで行った")
        self.assertEqual([calls, tour.extras], [[(6, 1)], [7]], "確かめる地点の後。届いたので1回だけ。出ていない #7 は試さない")
        tour, _teacher, calls = self.extra_tour([])
        tour.run(4)
        self.assertEqual([i for i, _n in calls], [6] * tour_tool.EXTRA_TRIES)
        tour, _teacher, calls = self.extra_tour(["above", "above", "donut_select"], extras=(6, 7))
        tour.run(2)
        self.assertEqual([[i for i, _n in calls], tour.extras], [[6, 7, 6, 7], [7]], "試した回数の少ない順")
        tour, _teacher, calls = self.extra_tour([], extras=(6, 7))
        tour.extra_tries = {6: 1}
        tour.run(1)
        self.assertEqual([i for i, _n in calls], [7, 6], "試した回数の少ないものが先")
        tour, _teacher, calls = self.extra_tour([])
        tour.explore = None
        tour.run(1)
        self.assertEqual(calls, [])

    def test_points_outside_the_two_maps_are_looked_for(self):
        """定点2か所の地図に映らない地点（#74 など）が残っている時だけ、それが映る移動スポットでも地図を読み、出ていれば試す。届いた・試し切った後は読まない。"""
        self.assertEqual(sorted(i for _spot, ids in RiftRoutes.MORE_SPOTS for i in ids), [0, 63, 74])
        for tries, kind, want in ((0, GREEN, [74]), (tour_tool.EXTRA_TRIES, GREEN, []), (0, rm.KIND_BATTLE, []), (0, None, [])):
            tour, teacher, calls = self.extra_tour(["donut_select"], extras=())
            tour.points[74] = {"id": 74, "dx": 9000.0, "dy": 0.0}
            tour.extras, tour.extra_tries = [74], {74: tries}
            read = []
            teacher.runner.read_view = lambda kind=kind: read.append(teacher.runner.warps[-1]) or ([] if kind is None else [{"x": 9001.0, "y": 0.0, "kind": kind}])
            tour.run(1)
            self.assertEqual([[i for i, _n in calls], read], [want, [] if tries else ["JUSTICE_DOJO"]], (tries, kind))
        tour, teacher, calls = self.extra_tour([], extras=(6,))              # 定点の地図で読んだひずみも残る
        tour.points[74] = {"id": 74, "dx": 9000.0, "dy": 0.0}
        tour.extras = [6, 74]
        teacher.runner.read_view = lambda: [{"x": 9001.0, "y": 0.0, "kind": GREEN}]
        tour.run(1)
        self.assertEqual(sorted(i for i, _n in calls), [6, 74])
        tour, teacher, calls = self.extra_tour([], extras=(6,))              # ほかの地点だけなら読まない
        teacher.runner.read_view = lambda: self.fail("読まない")
        tour.run(1)
        self.assertEqual([i for i, _n in calls], [6])
        tour, teacher, calls = self.extra_tour([], extras=(6,))              # 移動できない時は、読まずに続ける
        tour.points[0] = {"id": 0, "dx": -900.0, "dy": 0.0}
        tour.extras, travel = [6, 0], teacher.runner.travel
        teacher.runner.travel = lambda spot: travel(spot) and spot != "HANSAM_HOUSE"
        teacher.runner.read_view = lambda: self.fail("読まない")
        tour.run(1)
        self.assertEqual([i for i, _n in calls], [6])
        for error, spotted, troubles, tried in ((RiftRoutes.NightFell(), 0, 0, []), (RiftRoutes.Spotted(), 0, 0, [6]), (RiftRoutes.Conversation(), 0, 0, [6])):
            tour, teacher, calls = self.extra_tour([], extras=(6,))          # 読む時に夜・見つかった・会話
            tour.points[0] = {"id": 0, "dx": -900.0, "dy": 0.0}
            tour.extras = [6, 0]
            asked = []

            def broken(error=error):
                asked.append(1)
                raise error
            teacher.runner.read_view = broken
            tour.run(1)
            self.assertEqual([len(asked), [i for i, _n in calls], tour.spotted, tour.troubles], [1, tried, spotted, troubles], error)
            tour, teacher, calls = self.extra_tour([], extras=())            # 試す地点が出ていなければ、見つかった・会話は数えたまま残る（立て直しもする）
            tour.points[0] = {"id": 0, "dx": -900.0, "dy": 0.0}
            tour.extras = [0]
            teacher.runner.read_view = broken
            recovered, recover = [], teacher.runner._recover
            teacher.runner._recover = lambda: recovered.append(1) or recover()
            tour.run(1)
            kinds = {RiftRoutes.NightFell: (0, 0, False), RiftRoutes.Spotted: (1, 0, True), RiftRoutes.Conversation: (0, 1, True)}[type(error)]
            self.assertEqual([tour.spotted, tour.troubles, bool(recovered)], list(kinds), error)
        tour, teacher, calls = self.extra_tour([], extras=(6,))
        tour.extras, tour.explore = [0], None
        teacher.runner.read_view = lambda: self.fail("読まない")
        tour.run(1)

    def test_finished_points_do_not_end_the_search_for_the_others(self):
        """登録した地点が全部仕上がっても、まだ届いていない地点を決まった回数試すまでは、朝を続ける。"""
        for give, want in (([], tour_tool.EXTRA_TRIES), (["donut_select"], 1)):
            tour, _teacher, calls = self.extra_tour(give)
            tour.extras = [6]
            self.assertEqual([tour.run(20), len(calls)], ["全部仕上がった", want])
        tour, _teacher, calls = self.extra_tour([])
        tour.extras, tour.confirmed = [6], lambda index: True
        self.assertEqual([tour.run(20), len(calls)], ["全部仕上がった", tour_tool.EXTRA_TRIES], "はじめから全部仕上がっている")
        tour, _teacher, calls = self.extra_tour([])
        tour.extras = [6]
        tour.explore = None
        self.assertEqual([tour.run(20), calls], ["全部仕上がった", []])
        tour, teacher, calls = self.extra_tour([])                       # 固定移動を決められない地点だけが残った時も同じ
        tour.extras, tour.only = [6], None
        tour.table["points"].clear()
        tour.table["failed"]["1"] = {"why": "進めない"}
        self.assertEqual([tour.run(20), len(calls)], ["残りは、固定移動を決められない地点だけ", tour_tool.EXTRA_TRIES])

    def test_way_of_the_point_before_is_not_used_while_trying(self):
        """試す前に、前の地点へ歩いて来た道を忘れる（調査プログラムが移動するので、見つかった時に、その道を走ると違う所へ行く）。"""
        tour, teacher, _calls = self.extra_tour([])
        runner, seen = teacher.runner, []
        explore = tour.explore
        go = runner.go

        def walked(entry, stay=False, unconfirmed=False):
            runner.walked, runner.view, runner.facing = [(90.0, 12.0)], 33.0, 90.0
            return go(entry, stay, unconfirmed)
        runner.go = walked
        tour.explore = lambda index: seen.append((list(runner.walked), runner.view, runner.facing)) or explore(index)
        tour.run(1)
        self.assertEqual(seen, [([], 0.0, None)])

    def test_conversation_that_does_not_end_while_trying_goes_on(self):
        """試している間に会話が終わらなかった・ドーナツ選択から戻れなかっただけなら、つまずきに数えて続ける。停止の指示などは止まる。"""
        for text in ("会話が終わらない", "ドーナツ選択から戻れない"):
            tour, _teacher, calls = self.extra_tour([core.StopSurvey(text), "above"], extras=(6, 7))
            self.assertEqual(tour.run(1), "指定の朝の回数まで行った")
            self.assertEqual([[i for i, _n in calls], tour.troubles], [[6, 7], 0], text)
        tour, _teacher, calls = self.extra_tour([core.StopSurvey("停止の指示")], extras=(6, 7))
        self.assertEqual([tour.run(1), [i for i, _n in calls]], ["停止の指示", [6]])

    def test_points_near_a_battle_rift_are_not_tried(self):
        for kind in (rm.KIND_BATTLE, rm.KIND_UNKNOWN):
            tour, _teacher, calls = self.extra_tour([], more=[{"x": 1810.0, "y": 0.0, "kind": kind}])
            tour.run(1)
            self.assertEqual(calls, [])
        for kind in (rm.KIND_BATTLE, rm.KIND_OTHER):
            tour, teacher, calls = self.extra_tour([], extras=())
            teacher.runner.rifts = teacher.runner.rifts + [{"x": 1800.0, "y": 0.0, "kind": kind}]
            tour.run(1)
            self.assertEqual(calls, [], "緑でないひずみの地点は試さない")

    def test_time_for_points_not_reached_yet_is_limited(self):
        tour, teacher, calls = self.extra_tour([], extras=(6, 7))
        explore = tour.explore

        def slow(index):
            teacher.world.clock += tour_tool.EXTRA_SECONDS + 1.0
            return explore(index)
        tour.explore = slow
        tour.run(1)
        self.assertEqual([i for i, _n in calls], [6])

    def test_interruptions_while_trying_points_not_reached_yet(self):
        """夜なら次の朝へ。見つかった・会話・想定外は、確かめる時と同じように数える。停止の指示なら止まる。"""
        for error in (core.NightFell(), RiftRoutes.NightFell()):
            tour, _teacher, calls = self.extra_tour([error], extras=(6, 7))
            tour.run(1)
            self.assertEqual([i for i, _n in calls], [6], "夜になったら、その朝は終わり")
        for answer in (core.Spotted(), RiftRoutes.Spotted(), "spotted"):
            tour, teacher, calls = self.extra_tour([answer], extras=(6,))
            tour.run(1)
            self.assertEqual([tour.spotted, tour.troubles], [1, 0], answer)
        for answer in (core.Conversation(), RiftRoutes.Conversation(), RiftRoutes.Stuck("x"), core.StopSurvey("ドーナツ選択から戻れない"), "event"):
            tour, _teacher, calls = self.extra_tour([answer], extras=(6,))
            tour.run(1)
            self.assertEqual([tour.spotted, tour.troubles], [0, 1], answer)
        tour, _teacher, calls = self.extra_tour([core.StopSurvey("停止の指示")], extras=(6, 7))
        self.assertEqual([tour.run(2), len(calls)], ["停止の指示", 1])
        for first in ("event", "spotted"):
            tour, _teacher, calls = self.extra_tour([first, "above"], extras=(6, 7))
            tour.run(1)
            self.assertEqual([tour.troubles, tour.spotted, len(calls)], [0, 0, 2], "普通に終われば、続けて数えない")

    def test_bad_mornings_that_are_not_in_a_row(self):
        """行く地点が無かった朝をはさめば、切り上げた朝は続いたことにしない。"""
        answers = [tour_tool.NoMorning("朝に戻せない"), ([], True)] * 4

        def fake(runner, log, rest=True):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        tour, _teacher, _table, _rows, _gone, _written = self.make(have=(1, 2, 3), out=())
        with mock.patch.object(tour_tool, "morning", fake):
            self.assertEqual(tour.run(8), "指定の朝の回数まで行った")
        answers += [tour_tool.NoMorning("朝に戻せない")] * 4
        tour, _teacher, _table, _rows, _gone, _written = self.make(have=(1, 2, 3), out=())
        with mock.patch.object(tour_tool, "morning", fake):
            self.assertEqual(tour.run(8), "朝に戻せない", "続いた時は止める")

    def test_number_of_the_point_is_given(self):
        """調査の地図の地点は番号を持っていないので、入れて渡す（画面を地点ごとに残すため）。"""
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1, 2), have=(1,), out=(1, 2), outcomes={1: "no_prompt"})
        tour.points = [{"dx": 0.0, "dy": 0.0}, {"dx": 30.0, "dy": 0.0}, {"dx": 60.0, "dy": 0.0}]
        tour.run(1)
        self.assertEqual([i for i, _place, _facing in teacher.refined], [1])
        self.assertEqual([i for i, _there in teacher.taught], [2])
        self.assertNotIn("id", tour.points[1], "調査の地図の方は変えない")

    def test_unknown_start_is_not_used_when_battle_rifts_are_out(self):
        """移動スポットの位置が分からない地点は、ピンク・虹色・「?」のひずみが出ている朝は行かない。"""
        for kind, want in ((rm.KIND_BATTLE, []), (rm.KIND_UNKNOWN, []), (rm.KIND_WILD, [1])):
            tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
            table["points"]["1"]["origin"] = "NOWHERE"
            teacher.runner.rifts.append({"x": 900.0, "y": 900.0, "kind": kind})
            tour.run(1)
            self.assertEqual([i for i, _t in gone], want, kind)

    def test_battle_rifts_are_not_visited(self):
        tour, teacher, _table, _rows, gone, _written = self.make(out=())
        teacher.runner.rifts = [{"x": 30.0, "y": 0.0, "kind": rm.KIND_BATTLE}]
        tour.run(1)
        self.assertEqual(gone, [])

    def test_battle_rift_near_the_path_or_the_point(self):
        """ピンク・虹色のひずみが、固定移動の道のそばにある朝は行かない。地点のそばにある時は、寄せ直しもしない。"""
        for kind in (rm.KIND_BATTLE, rm.KIND_UNKNOWN):
            tour, teacher, _table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
            teacher.runner.rifts.append({"x": 0.0, "y": -20.0, "kind": kind})      # 移動スポットのそば
            tour.run(1)
            self.assertEqual(gone, [])
            tour, teacher, _table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
            teacher.runner.rifts.append({"x": 50.0, "y": 0.0, "kind": kind})       # 地点のそば（道からは遠い）
            tour.run(1)
            self.assertEqual([len(gone), self.found], [1, []])

    def test_only_finished_after_three_mornings(self):
        tour, _teacher, table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        self.assertEqual(tour.run(10), "全部仕上がった")
        self.assertEqual(len(gone), make_registry.CONFIRM_REPLAYS, "3つの朝に届いたら、それ以上は行かない")

    def test_day_without_the_morning_card_is_not_counted(self):
        tour, teacher, _table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        teacher.runner.morning_kinds = ["day", "day"]
        tour.run(5)
        self.assertEqual(len(gone), 5, "朝の画面を見ていない2回は数えない")
        self.assertEqual([r["morning_seen"] for r in rows], [False, False, True, True, True])

    def test_not_shown_prompt_is_refined_and_counted_anew(self):
        tour, teacher, table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,),
                                                               outcomes={1: ["no_prompt", "donut_select", "donut_select", "donut_select"]})
        self.assertEqual(tour.run(10), "全部仕上がった")
        self.assertEqual(teacher.refined, [(1, (33.0, 0.0), 180.0)])
        self.assertEqual([t for _i, t in gone], ["t1", "refined", "refined", "refined"], "決め直した後の回だけを数える")
        self.assertEqual(table["points"]["1"]["rift_place"], [33.0, 0.0])
        self.assertNotIn("proof", table["points"]["1"])

    def test_same_moves_do_not_forget_the_failures(self):
        """寄せ直しても入力も向きも前のままなら、決め直しとみなさず、届いた回数・届かなかった回数を残す（11/29 #50）。"""
        tour, teacher, table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: ["no_prompt", "donut_select"]})
        teacher.refine_script[1] = moves("t1", donut="donut_select", prompt_seen=True, proof="donut_select")
        tour.run(2)
        self.assertEqual(table["points"]["1"]["taught"], "t1")
        info = tour.history()[1]
        self.assertEqual([info["fails"], len(info["mornings"])], [1, 1])

    def test_refine_that_does_not_reach_keeps_the_old_moves(self):
        for script in ("終点が合わない", moves("x", donut="no_donut_screen", proof="no_donut_screen"), moves("x", proof="no_prompt"),
                       teach.Blocked((0.0, 0.0), 0.0), teach.Unsafe("ゾーン")):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
            teacher.refine_script[1], teacher.script[1] = script, ["進めない"]
            tour.run(1)
            self.assertEqual(table["points"]["1"]["taught"], "t1")
            self.assertIn("refine_note", table["points"]["1"])
            self.assertEqual([table["seen"]["1"]["place"], table["seen"]["1"]["facing"]], [[33.0, 0.0], 180], "測れた A の位置は残す")

    def test_goes_around_when_it_cannot_be_extended_straight(self):
        """A が出た所が壁の反対側（11/29 #7）: 当たった所を避けて、A が出た所まで行く道を教える。ひずみの方の向きも渡す。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1] = teach.Blocked((0.0, 0.0), 0.0)
        tour.run(1)
        self.assertEqual(teacher.taught, [(1, True)])
        self.assertEqual(teacher.lines[0][1:], ([(9.0, 9.0)], 180.0), "歩いて見つけた当たる所と、ひずみの方の向きを渡す")
        self.assertEqual([table["points"]["1"]["taught"], table["points"]["1"]["rift_place"]], ["new", [33.0, 0.0]])

    def test_touchy_extension_is_the_last_choice(self):
        """足す所で当たる時は、避けて行く道を先に試し、無ければ当たりながら足した入力を確かめる（11/29 #7）。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1] = ["足す所で3回当たる", moves("touchy", donut="donut_select", prompt_seen=True, proof="donut_select")]
        teacher.script[1] = ["進めない"]
        tour.run(1)
        self.assertEqual([teacher.taught, teacher.touchy, table["points"]["1"]["taught"]], [[(1, True)], [False, True], "touchy"])
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1], teacher.script[1] = ["足す所で3回当たる", teach.Blocked((0.0, 0.0), 0.0)], ["進めない"]
        tour.run(1)
        self.assertEqual(table["points"]["1"]["taught"], "t1")

    def test_position_is_right_but_the_prompt_does_not_come(self):
        """位置は合っているのに A が出ないだけの時は、道を変えない（11/29 #143: 8通りを歩き直すところだった）。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1] = moves("t1", proof="no_prompt", prompt_seen=False)
        tour.run(1)
        self.assertEqual(teacher.taught, [])
        self.assertIn("no_prompt", table["points"]["1"]["refine_note"])

    def test_star_that_does_not_lead_to_the_prompt(self):
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"},
                                                                 finds={1: ("blocked", None, None)})
        tour.run(tour_tool.REFINE_LIMIT + 3)
        self.assertEqual(teacher.refined, [])
        self.assertIn("blocked", table["points"]["1"]["refine_note"])
        self.assertEqual([tour.refined[1], len(self.found)], [tour_tool.REFINE_LIMIT] * 2, "寄せ直しの回数に上限がある")

    def test_prompt_of_another_rift_is_not_used(self):
        """A が出た所が目的の地点から遠い時は、別のひずみなので、決め直しに使わない。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"},
                                                                 finds={1: ("donut_select", (80.0, 0.0), 0.0)})
        tour.run(1)
        self.assertEqual(teacher.refined, [])
        self.assertIn("別のひずみ", table["points"]["1"]["refine_note"])

    def test_interrupted_refine_is_not_counted(self):
        """夜・見つかった・会話・ピンや移動の失敗で途中になった寄せ直しは、回数に数えない。"""
        for action in (RiftRoutes.NightFell(), RiftRoutes.Spotted(), RiftRoutes.Conversation(), RiftRoutes.Stuck("x"),
                       ("pin_failed", None, None), ("travel_failed", None, None), ("position_unknown", None, None)):
            tour, _teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"}, finds={1: action})
            tour.run(1)
            self.assertEqual(tour.refined.get(1, 0), 0, action)
            self.assertNotIn("refine_note", table["points"]["1"])
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1] = moves("x", proof="night")
        tour.run(1)
        self.assertEqual(tour.refined.get(1, 0), 0)

    def test_interrupted_refines_stop_at_last(self):
        """寄せ直しの割り込みが、地点をまたいで続いたら止まり、同じ地点で続いたらその地点の寄せ直しをやめる（毎朝くり返さない）。"""
        many = (1, 2, 3, 4, 5, 6)
        for action, reason in ((RiftRoutes.Spotted(), "見つかる"), (RiftRoutes.Conversation(), "想定外"), (("pin_failed", None, None), "想定外"),
                               (("travel_failed", None, None), "想定外"), (("position_unknown", None, None), "想定外")):
            tour, teacher, _table, _rows, gone, _written = self.make(ids=many, have=many, out=many, outcomes={i: "no_prompt" for i in many},
                                                                     finds={i: action for i in many})
            self.assertIn(reason, tour.run(60), action)
            self.assertLessEqual(len(gone), tour_tool.TROUBLE_LIMIT * tour_tool.BAD_MORNINGS)
        for action in (RiftRoutes.Spotted(), RiftRoutes.Conversation(), ("pin_failed", None, None)):      # ほかの地点は普通に終わる
            tour, teacher, _table, _rows, gone, _written = self.make(ids=(1, 2), have=(1, 2), out=(1, 2), finds={1: action},
                                                                     outcomes={1: "no_prompt", 2: ["donut_select", "no_donut_screen"] * 50})
            tour.run(40)
            self.assertEqual(len(self.found), tour_tool.TEACH_TRIES, action)
            self.assertLessEqual([i for i, _t in gone].count(1), tour_tool.TEACH_TRIES + tour_tool.MISS_LIMIT)

    def test_points_that_never_reach_do_not_keep_the_bench_going(self):
        """寄せ直しを使い切って届かない地点だけが残ったら、ベンチと移動をくり返さずに終わる。"""
        tour, teacher, _table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"}, finds={1: ("blocked", None, None)})
        self.assertEqual(tour.run(200), "残りは、今回はもう行かない地点だけ [1]", "届いていないのに「全部仕上がった」と言わない")
        self.assertEqual(len(gone), tour_tool.REFINE_LIMIT + tour_tool.MISS_LIMIT)
        tour, teacher, _table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_donut_screen"})
        tour.run(200)
        self.assertEqual(len(gone), tour_tool.MISS_LIMIT)

    def test_point_that_reached_before_is_not_changed_by_one_failure(self):
        """今の入力で別の朝に届いている地点は、1回届かなかっただけでは入力を変えない。続けて届かない時だけ決め直す（11/29 #78）。"""
        tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: ["donut_select", "no_prompt", "donut_select", "no_prompt", "no_prompt"]})
        tour.run(4)
        self.assertEqual([self.found, teacher.refined, len(gone)], [[], [], 4])
        tour.run(1)
        self.assertEqual(len(self.found), 1, "2回続けて届かない")

    def test_shifted_morning_does_not_change_the_moves(self):
        """固定移動の終点が、教えた所からずれる朝は、入力を変えない（その朝だけのずれに合わせない）。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1] = moves("x", proof="shifted", prompt_seen=None)
        tour.run(1)
        self.assertEqual([table["points"]["1"]["taught"], tour.refined.get(1, 0), tour.halted[1], teacher.taught], ["t1", 0, 1, []])

    def test_point_that_needs_many_steps_is_drawn_in(self):
        """前へ4回以上出てやっと A が出た地点は、A が出た所を終点に決め直す（1回だけ試す）。決められなければ前のまま。"""
        def make(nudges, scene="forward", **kwargs):
            tour, teacher, table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), **kwargs)
            record = tour.record
            tour.record = lambda item, result: dict(record(item, dict(result, nudges=nudges)), end=[33.0, 2.0])
            go = teacher.runner.go

            def many(item, stay=False, unconfirmed=False):
                outcome = go(item, stay, unconfirmed)
                teacher.runner.detail.update(nudges=nudges, scene=scene)
                return outcome
            teacher.runner.go = many
            return tour, teacher, table, gone
        tour, teacher, table, gone = make(RiftRoutes.NUDGES + 9, scene="search")
        tour.run(2)
        self.assertEqual([teacher.refined, table["points"]["1"]["taught"], len(gone)], [[], "t1", 2], "まわりを探して届いた回では決め直さない（ひずみの方の向きが分からない）")
        tour, teacher, table, gone = make(5)
        tour.run(2)
        self.assertEqual([teacher.refined, table["points"]["1"]["taught"], self.found], [[(1, [33.0, 2.0], 0.0)], "refined", []])
        tour, teacher, table, gone = make(tour_tool.FAR_NUDGES - 1)
        tour.run(2)
        self.assertEqual([teacher.refined, table["points"]["1"]["taught"]], [[], "t1"])
        for step in ("足す所で1回当たる", moves("x", proof="no_prompt"), moves("x", proof="shifted"), teach.Blocked((0.0, 0.0), 0.0), teach.Unsafe("ゾーン")):
            tour, teacher, table, gone = make(5)
            teacher.refine_script[1] = step
            tour.run(2)
            self.assertEqual([len(teacher.refined), table["points"]["1"]["taught"], teacher.taught, len(gone)], [1, "t1", [], 2], step)
        for step, outcome in ((RiftRoutes.NightFell(), "night"), (moves("x", proof="night"), "night"), (RiftRoutes.Spotted(), "spotted"),
                              (moves("x", proof="spotted"), "spotted"), (RiftRoutes.Conversation(), "trouble"), (teach.Unreadable("x"), "trouble"),
                              (moves("x", proof="stuck"), "trouble")):
            tour, teacher, table, gone = make(5)
            teacher.refine_script[1] = step
            tour.run(1)
            self.assertEqual([tour.spotted, tour.troubles, table["points"]["1"]["taught"]], [int(outcome == "spotted"), int(outcome == "trouble"), "t1"], step)

    def test_point_that_is_good_on_other_mornings_is_not_drawn_in(self):
        """確かめ済みになった地点と、同じ入力でほかの朝は少ない回数で届いた地点は、決め直さない（その朝だけのずれかもしれない）。"""
        def play(counts, outcomes=None, days=None):
            tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes=outcomes)
            record = tour.record
            tour.record = lambda item, result: dict(record(item, result), end=[33.0, 2.0])
            go, left = teacher.runner.go, list(counts)

            def many(item, stay=False, unconfirmed=False):
                outcome = go(item, stay, unconfirmed)
                teacher.runner.detail["nudges"] = left.pop(0)
                return outcome
            teacher.runner.go = many
            tour.run(days or len(counts))
            return teacher.refined, table["points"]["1"]["taught"], gone
        self.assertEqual([len(play([5])[0]), len(play([1, 5])[0]), len(play([0, 0, 6])[0])], [1, 0, 0])
        refined, taught, gone = play([5, 6, 5], outcomes=None)
        self.assertEqual(len(refined), 1, "1回目で決め直す")
        refined, _taught, _gone = play([1, 0, 5], outcomes={1: ["donut_select", "no_prompt", "donut_select"]})
        self.assertEqual(len(refined), 1, "届かない回がある時は、ほかの朝が少ない回数でも決め直す")

    def test_confirmed_point_is_not_drawn_in(self):
        tour, _teacher, _table, rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        for number in range(make_registry.CONFIRM_REPLAYS):
            rows.append({"id": 1, "outcome": "donut_select", "taught": "t1", "way": RiftRoutes.PROCEDURE, "run": "r", "morning": number, "morning_seen": True,
                         "nudges": 5})
        self.assertFalse(tour.far(1, 6), "確かめ済み")
        rows.pop()
        self.assertTrue(tour.far(1, 6))
        self.assertFalse(tour.far(1, tour_tool.FAR_NUDGES - 1))
        tour.drawn_in.add(1)
        self.assertFalse(tour.far(1, 6), "1回だけ試す")

    def test_spotted_right_after_reaching(self):
        """届いた直後に見つかって位置を読めない時は、届かない回ではなく、見つかったとして数える。"""
        tour, teacher, table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        record = tour.record

        def recorded(item, result):
            teacher.world.kind = "spotted"
            return record(item, dict(result, outcome="position_unknown"))
        tour.record = recorded
        teacher.runner.escape = lambda: setattr(teacher.world, "kind", "field") or True
        tour.run(1)
        self.assertEqual([tour.spotted, tour.misses], [1, {}])

    def test_pink_rifts_of_the_morning_are_told_to_the_teacher(self):
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
        teacher.runner.rifts = [{"x": 10.0, "y": 60.0, "kind": rm.KIND_BATTLE}]
        tour.run(1)
        self.assertTrue(teacher.avoid("QUASAR", [(10.0, 50.0)]))
        self.assertFalse(teacher.avoid("QUASAR", [(-60.0, -50.0)]))

    def test_old_moves_are_kept_until_the_new_ones_are_decided(self):
        """教え直す地点は、決まるまで前のものを表に残す。教えられなければ前のものを使う。"""
        tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        tour.relearn = {1}
        teacher.script[1] = [RiftRoutes.NightFell(), moves("new2", donut="donut_select", prompt_seen=True)]
        tour.run(1)
        self.assertEqual([table["points"]["1"]["taught"], gone], ["t1", []])
        tour.run(1)
        self.assertEqual([table["points"]["1"]["taught"], tour.relearn], ["new2", set()])
        tour, teacher, table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        tour.relearn, teacher.script[1] = {1}, ["進めない (1, 2) 向き 3"]
        tour.run(2)
        self.assertEqual([table["points"]["1"]["taught"], len(gone)], ["t1", 1])

    def test_wrong_place_is_not_taken_for_a_success(self):
        """届いた位置が違う（別のひずみの A）・位置を読めない回は、届いたことにせず、続けばもう行かない。"""
        for outcome in ("wrong_place", "position_unknown"):
            tour, teacher, table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
            record = tour.record
            tour.record = lambda item, result, record=record, outcome=outcome: record(item, dict(result, outcome=outcome))
            tour.run(20)
            self.assertEqual([len(gone), self.found], [tour_tool.MISS_LIMIT, []])

    def test_note_is_removed_after_reaching(self):
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        table["points"]["1"]["refine_note"] = "☆へ寄っても A まで届かない（blocked）"
        tour.run(1)
        self.assertNotIn("refine_note", table["points"]["1"])

    def test_position_that_cannot_be_read_is_not_a_bad_way(self):
        """決め直す途中で位置や移動先を読めない時は、8通りの回り道へ進まず、寄せ直しの回数にも数えない。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1] = teach.Unreadable("地図で位置を読めない")
        tour.run(1)
        self.assertEqual([teacher.taught, tour.refined.get(1, 0), tour.troubles], [[], 0, 1])

    def test_other_rift_is_not_refined(self):
        """教えた地点の札がピンク・虹色だった時は、寄せ直さない。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=(1,))
        teacher.script[1] = [moves("new", proof="other_rift", prompt_seen=False)]
        tour.run(1)
        self.assertEqual([self.found, teacher.refined], [[], []])
        self.assertIn("1", table["points"])

    def test_registry_that_cannot_be_written(self):
        """登録データが使われていて書けない時も、周回は続ける。"""
        tour, _teacher, _table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))

        def refresh():
            raise errors.pop()
        errors = [ValueError("人が決めた道の書きかけ"), PermissionError("使用中")]
        tour.refresh = refresh
        self.assertEqual(tour.run(2), "指定の朝の回数まで行った")
        self.assertEqual([len(gone), errors], [2, []])

    def test_pink_near_the_way_is_a_temporary_reason(self):
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(2,), out=(2,))
        teacher.script[1] = ["ピンク・虹色のひずみのそば"]
        tour.run(3)
        self.assertIn("1", table["points"], "次の朝にまた教える")

    def test_night_goes_to_the_next_morning(self):
        tour, teacher, _table, _rows, gone, _written = self.make(outcomes={1: ["night", "donut_select", "donut_select"]})
        tour.run(2)
        self.assertEqual([i for i, _t in gone], [1, 2, 1], "夜になったら、残りへ行かずに朝に戻す（次の朝は回数の少ない順）")
        self.assertEqual(teacher.runner.mornings, 2)

    def test_night_while_refining_or_teaching(self):
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1, 2), have=(1,), out=(1,), outcomes={1: "no_prompt"}, finds={1: RiftRoutes.NightFell()})
        tour.run(1)
        self.assertEqual(teacher.taught, [], "夜になったので、教え込みへ進まない")
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(), out=(1,))
        teacher.script[1] = [RiftRoutes.NightFell()]
        tour.run(2)
        self.assertEqual([i for i, _t in teacher.taught], [1, 1, 2], "夜で途中になった地点は、次の朝にもう一度")
        self.assertEqual(sorted(table["points"]), ["1", "2"])
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(), out=(1,))
        teacher.script[1] = [moves("new", proof="night")]
        tour.run(1)
        self.assertEqual([[i for i, _t in teacher.taught], sorted(table["points"])], [[1], ["1"]], "A を確かめる時に夜になった。決まった入力は残す")

    def test_spotted_is_not_repeated_and_three_in_a_row_stops(self):
        tour, teacher, table, _rows, gone, _written = self.make(ids=(1, 2, 3, 4), have=(1, 2, 3, 4), out=(1, 2, 3, 4), outcomes={i: "spotted" for i in (1, 2, 3, 4)})
        self.assertIn("見つかる", tour.run(5))
        self.assertEqual(len(gone), tour_tool.SPOTTED_LIMIT)
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(), out=())
        teacher.script[1] = [RiftRoutes.Spotted()]
        tour.run(1)
        self.assertEqual([i for i, _t in teacher.taught], [1, 2], "見つかった地点の検証は、その朝は続けない")
        self.assertEqual(table["failed"]["1"]["why"], "見つかった")

    def test_spotted_while_proving_is_not_verified_further(self):
        """A を確かめる時に見つかったら、その地点の検証は続けない（寄せ直し・別の道へ進まない）。見つかった回数に数える。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=(1,))
        teacher.script[1] = [moves("new", proof="spotted")]
        tour.run(1)
        self.assertEqual([self.found, teacher.refined, tour.spotted], [[], [], 1])
        self.assertIn("1", table["points"], "決まった入力は残す")
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1] = moves("x", proof="spotted_stuck")
        tour.run(1)
        self.assertEqual([teacher.taught, tour.spotted, table["points"]["1"]["taught"]], [[], 1, "t1"])
        tour, teacher, _table, _rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: ["spotted", "donut_select"]})
        tour.run(2)
        self.assertEqual(len(gone), 2, "次の朝には、また確かめる")

    def test_spotted_is_forgotten_after_anything_else(self):
        tour, _teacher, _table, _rows, gone, _written = self.make(ids=(1, 2, 3, 4, 5), have=(1, 2, 3, 4, 5), out=(1, 2, 3, 4, 5),
                                                                  outcomes={1: "spotted", 2: "spotted", 3: "no_prompt", 4: "spotted", 5: "spotted"},
                                                                  finds={3: ("blocked", None, None)})
        self.assertEqual(tour.run(1), "指定の朝の回数まで行った")
        self.assertEqual(len(gone), 5)

    def test_one_or_two_troubles_go_on(self):
        tour, teacher, _table, _rows, gone, _written = self.make(outcomes={1: "stuck", 2: "event"})
        self.assertEqual(tour.run(1), "指定の朝の回数まで行った")
        self.assertEqual([i for i, _t in gone], [1, 2])
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=(1,))
        teacher.script[1] = [RiftRoutes.Conversation(), RiftRoutes.Stuck("x")]
        self.assertEqual(tour.run(4), "指定の朝の回数まで行った")
        self.assertIn("1", table["points"], "割り込みで途中になった地点は、また教える")
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(2,), out=(2,), outcomes={2: "no_prompt"}, finds={2: ("blocked", None, None)})
        teacher.script[1] = [RiftRoutes.Conversation()] * 20
        tour.run(8)
        self.assertEqual(len(teacher.taught), tour_tool.TEACH_TRIES, "割り込みが続く地点を、毎朝くり返さない")

    def test_night_screen_is_not_counted_as_a_trouble(self):
        """想定外の画面が、夜になった時の画面だった時は、数えずに次の朝へ進む（11/29 20:47 #135）。"""
        for action in ("event", "stuck"):
            tour, teacher, _table, _rows, gone, _written = self.make(ids=(1, 2), have=(1, 2), out=(1, 2), outcomes={1: [action, "donut_select"]})
            teacher.runner._recover = lambda teacher=teacher: setattr(teacher.world, "kind", "night")
            tour.run(1)
            self.assertEqual([[i for i, _t in gone], tour.troubles], [[1], 0], "夜なので、次の地点へは行かない")
        for error in (RiftRoutes.Conversation(), RiftRoutes.Stuck("x")):
            tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1, 2), have=(), out=())
            teacher.runner._recover = lambda teacher=teacher: setattr(teacher.world, "kind", "night")
            teacher.script[1] = [error]
            tour.run(1)
            self.assertEqual([[i for i, _t in teacher.taught], tour.troubles, tour.breaks], [[1], 0, {}])
            tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1, 2), have=(1, 2), out=(1, 2), outcomes={1: "no_prompt"}, finds={1: error})
            teacher.runner._recover = lambda teacher=teacher: setattr(teacher.world, "kind", "night")
            tour.run(1)
            self.assertEqual([self.found, tour.troubles, tour.halted], [[1], 0, {}])

    def test_troubles_in_a_row_end_the_morning_and_then_the_run(self):
        """想定外の画面・移動できないことが地点をまたいで続いたら、残りの地点で同じことを続けず、朝からやり直す。それでも続けば止める。"""
        for bad in ("stuck", "event", "travel_failed"):
            tour, teacher, _table, _rows, gone, _written = self.make(ids=(1, 2, 3, 4, 5, 6), have=(1, 2, 3, 4, 5, 6), out=(1, 2, 3, 4, 5, 6),
                                                                     outcomes={i: bad for i in range(1, 7)})
            self.assertIn("想定外が続いた", tour.run(50))
            self.assertEqual(len(gone), tour_tool.TROUBLE_LIMIT * tour_tool.BAD_MORNINGS)
            self.assertEqual(teacher.runner.mornings, tour_tool.BAD_MORNINGS)
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=tuple(range(1, 17)), have=(), out=())
        teacher.script = {i: [RiftRoutes.Stuck("会話が終わらない")] * 9 for i in range(1, 17)}
        self.assertIn("想定外が続いた", tour.run(50))
        self.assertEqual(len(teacher.taught), tour_tool.TROUBLE_LIMIT * tour_tool.BAD_MORNINGS, "16か所ぶん待ち続けない")
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=tuple(range(1, 10)), have=(), out=())
        teacher.script = {i: ["移動スポットを確かめられない QUASAR"] * 9 for i in range(1, 10)}
        self.assertIn("想定外が続いた", tour.run(50))

    def test_good_morning_forgets_the_bad_one(self):
        many = tuple(range(1, 5))
        tour, teacher, _table, _rows, gone, _written = self.make(ids=many, have=many, out=many, outcomes={i: ["stuck", "donut_select"] * 9 for i in many})
        tour.run(6)
        self.assertGreater(len(gone), tour_tool.TROUBLE_LIMIT * tour_tool.BAD_MORNINGS)

    def test_taught_without_reaching_is_refined_at_once(self):
        """ひずみが出ている朝に教えたのに A まで届かない地点は、その場で寄せ直す。出ていない朝は寄せ直さない。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=(1,))
        teacher.script[1] = [moves("weak", prompt_seen=False, proof="no_prompt")]
        tour.run(1)
        self.assertEqual([r[0] for r in teacher.refined], [1])
        self.assertEqual(table["points"]["1"]["taught"], "refined")
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
        tour.run(1)
        self.assertEqual(teacher.refined, [])

    def test_reason_why_it_could_not_be_taught_is_kept(self):
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(2,), out=())
        teacher.script[1] = ["進めない (1, 2) 向き 3"]
        tour.run(3)
        self.assertEqual(table["failed"]["1"]["why"], "進めない (1, 2) 向き 3")
        self.assertEqual(len(teacher.taught), 1, "道が無い地点を繰り返さない")

    def test_points_without_a_way_do_not_keep_the_bench_going(self):
        """固定移動を決められない地点だけが残ったら、ベンチだけを回し続けずに終わる。"""
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
        teacher.script[1] = ["進めない (1, 2) 向き 3"]
        self.assertEqual(tour.run(50), "残りは、固定移動を決められない地点だけ")
        self.assertEqual(teacher.runner.mornings, 1)

    def test_temporary_reasons_are_tried_again_some_mornings(self):
        """移動できない・位置を読めない・見つかったなど一時的な理由なら、次の朝にまた教える（回数に上限あり）。道が無い時は教えない。"""
        for why in ("地図で位置を読めない", "移動スポット QUASAR の着いた位置が登録と違う (1, 2)", teach.BUMPED):
            tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(2,), out=(2,))
            teacher.script[1] = [why]
            tour.run(3)
            self.assertIn("1", table["points"], why)
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(2,), out=(2,), outcomes={2: "no_prompt"}, finds={2: ("blocked", None, None)})
        teacher.script[1] = ["地図で位置を読めない"] * 9
        tour.run(8)
        self.assertEqual(len(teacher.taught), tour_tool.TEMPORARY_TRIES)
        self.assertEqual(table["failed"]["1"]["temporary"], tour_tool.TEMPORARY_TRIES)
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1, 2), have=(2,), out=(2,))
        teacher.script[1] = ["進めない (1, 2) 向き 3 / 地図で位置を読めない"]
        tour.run(3)
        self.assertNotIn("temporary", table["failed"]["1"])

    def test_teaching_again_uses_the_place_that_was_measured(self):
        """教え直す時は、前に測った A の位置を終点にして、ひずみの方の向きも使う。"""
        tour, teacher, table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
        table["seen"] = {"1": {"place": [33.0, 4.0], "facing": 75}}
        asked = []
        tour.make_lines = lambda point, row: asked.append((point["dx"], point["dy"], row["origin"], row["end"])) or [("QUASAR", [(33.0, 4.0)])]
        tour.run(1)
        self.assertEqual(asked, [(33.0, 4.0, "QUASAR", [33.0, 4.0])])
        self.assertEqual(teacher.lines[0][2], 75)

    def test_battle_rift_on_the_way_is_left_for_another_morning(self):
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
        teacher.runner.rifts = [{"x": 10.0, "y": 40.0, "kind": rm.KIND_BATTLE}]
        tour.run(1)
        self.assertEqual(teacher.taught, [])
        teacher.runner.rifts = []
        tour.run(1)
        self.assertEqual([i for i, _t in teacher.taught], [1])

    def test_walls_are_chosen_before_the_way_is_made(self):
        """道を作る前に、地点の番号を渡す（手当てのある地点だけ、地図の濃い線を避ける）。教える時も、回り込む時も。"""
        tour, _teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(), out=())
        order, made = [], tour.make_lines
        tour.use_lines = order.append
        tour.make_lines = lambda point, row: order.append("道") or made(point, row)
        tour.run(1)
        self.assertEqual(order[:2], [1, "道"])
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1], teacher.script[1] = teach.Blocked((0.0, 0.0), 0.0), ["試す道が無い"]
        del order[:]
        tour.use_lines, made = order.append, tour.make_lines
        tour.make_lines = lambda point, row: order.append("道") or made(point, row)
        tour.run(1)
        self.assertEqual(order[:2], [1, "道"])

    def test_battle_rift_on_the_way_around(self):
        """壁の反対側へ回る道も、ピンク・虹色のひずみのそばは使わない。"""
        tour, teacher, _table, _rows, _gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "no_prompt"})
        teacher.refine_script[1], teacher.script[1] = teach.Blocked((0.0, 0.0), 0.0), ["試す道が無い"]
        teacher.runner.rifts.append({"x": 10.0, "y": 60.0, "kind": rm.KIND_BATTLE})
        tour.run(1)
        self.assertEqual(teacher.lines[0][0], [])

    def test_stop_and_trouble_in_the_morning(self):
        tour, teacher, _table, _rows, _gone, written = self.make(outcomes={1: "stopped"})
        teacher.runner.reason = "停止の指示"
        self.assertEqual(tour.run(3), "停止の指示")
        self.assertTrue(written)
        tour, teacher, _table, _rows, gone, _written = self.make()
        teacher.runner.morning_kinds = [RiftRoutes.Spotted(), RiftRoutes.Conversation()]
        tour.run(1)
        self.assertEqual(len(gone), 2, "朝に戻す途中でつまずいても、やり直す")
        tour, teacher, _table, _rows, _gone, _written = self.make()
        teacher.runner.morning_kinds = [RiftRoutes.Stuck("x")] * 9
        self.assertIn("朝に戻せない", tour.run(3))
        tour, teacher, _table, _rows, _gone, _written = self.make(finds={1: core.StopSurvey("入力を送れない")}, outcomes={1: "no_prompt"})
        self.assertEqual(tour.run(1), "入力を送れない")

    def test_lost_input_in_the_morning(self):
        """入力が届いていなくて朝に戻せなかった時は、届くまで待って続ける。届いているのに戻せない時は止まる。"""
        tour, teacher, _table, _rows, gone, _written = self.make()
        waits = []
        tour.lost_input = lambda wait: waits.append(wait) or True
        teacher.runner.morning_kinds = [RiftRoutes.Stuck("x")] * 3
        self.assertNotIn("朝に戻せない", tour.run(2))
        self.assertEqual([waits, len(gone)], [[tour_tool.DIM_WAIT], 2])
        tour, teacher, _table, _rows, gone, _written = self.make()
        tour.lost_input = lambda wait: False
        teacher.runner.morning_kinds = [RiftRoutes.Stuck("x")] * 9
        self.assertEqual([tour.run(5), gone], ["朝に戻せない", []])
        tour, teacher, _table, _rows, gone, _written = self.make()
        tour.lost_input = lambda wait: False
        teacher.runner.morning_kinds = [RiftRoutes.Stuck("x")] * 6
        self.assertEqual([tour.run(3), len(gone)], ["指定の朝の回数まで行った", 2], "入力は届くのに戻せない時も、すぐには終わらずにやり直す")
        self.assertEqual(tour.bad_mornings, 0)

    def test_lost_input_on_the_way(self):
        """想定外が続いた時に入力が届いていなかったなら、切り上げた朝に数えない。届いているかは、待たずに今の画面だけで見る。"""
        waits = []
        for lost, reason in ((True, "指定の朝の回数"), (False, "想定外が続いた")):
            tour, _teacher, _table, _rows, _gone, _written = self.make(ids=(1, 2, 3), have=(1, 2, 3), out=(1, 2, 3), outcomes={i: "stuck" for i in (1, 2, 3)})
            tour.lost_input = lambda wait, lost=lost: waits.append(wait) or lost
            self.assertIn(reason, tour.run(tour_tool.BAD_MORNINGS + 1))
        self.assertEqual(set(waits), {0.0})

    def test_connection_that_is_lost(self):
        """入力を送れなくなった時は、そのまま外へ出す（run_tour.py がつなぎ直す）。決まった入力は書いておく。"""
        tour, teacher, _table, _rows, _gone, written = self.make(finds={1: survey_console.ConnectionLost("入力を送れない")}, outcomes={1: "no_prompt"})
        with self.assertRaises(survey_console.ConnectionLost):
            tour.run(1)
        self.assertTrue(written)
        tour, teacher, _table, _rows, _gone, written = self.make(ids=(1,), have=(1,), out=())
        with mock.patch.object(teacher.console, "neutral", side_effect=ValueError("x")), self.assertRaises(ValueError):
            tour.run(1)
        self.assertEqual(len(written), 1, "離すのに失敗しても書く")

    def test_rift_of_another_kind_is_not_a_miss(self):
        """緑でないひずみだった朝は、届かなかった回に数えない。"""
        tour, _teacher, _table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,), outcomes={1: "other_rift"})
        tour.run(tour_tool.MISS_LIMIT + 2)
        self.assertEqual([len(gone), tour.misses], [tour_tool.MISS_LIMIT + 2, {}])
        self.assertEqual([tour.history()[1][k] for k in ("fails", "interrupted")], [0, len(gone)])

    def test_swap_at_a_morning(self):
        """入れ替えの指示は、朝の切れ目で見る（途中では止めない）。"""
        tour, teacher, _table, _rows, gone, written = self.make()
        asked = iter((False, True))
        tour.swap = lambda: next(asked)
        self.assertEqual([tour.run(5), teacher.runner.mornings], [tour_tool.SWAPPED, 1])
        self.assertTrue(gone and written)

    def test_start_with_the_rifts_that_are_out_now(self):
        tour, teacher, _table, rows, gone, _written = self.make(ids=(1,), have=(1,), out=(1,))
        tour.run(2, now=True)
        self.assertEqual([teacher.runner.mornings, [r["morning_seen"] for r in rows]], [1, [False, True]])

    def test_only(self):
        tour, teacher, _table, _rows, gone, _written = self.make(only=[2])
        tour.run(1)
        self.assertEqual([i for i, _t in gone], [2])
        self.assertEqual(teacher.taught, [])


class FanTests(unittest.TestCase):
    """ミニマップの視点の扇。"""

    def test_real_screens(self):
        """実機の画面（11/29 #50・#143）。前: ワープ直後の視点、後: L で主人公の向きに合わせた視点。"""
        for index, before, after in ((50, 150.6, 345.9), (143, 40.8, 302.7)):
            pair = [cv2.imread(str(FIXTURES / "fan_{}_{}.png".format(index, name))) for name in ("before", "after")]
            first, second = tour_tool.fan_headings(*pair)
            self.assertLessEqual(abs(teach.turn(first, before)), 12, "#{} 前 {}".format(index, first))
            self.assertLessEqual(abs(teach.turn(second, after)), 12, "#{} 後 {}".format(index, second))

    def test_same_view_is_not_read(self):
        """視点が回っていない（扇が動かない）時は、読めないことにする。"""
        frame = cv2.imread(str(FIXTURES / "fan_50_before.png"))
        self.assertEqual(tour_tool.fan_headings(frame, frame.copy()), (None, None))

    @staticmethod
    def drawn(heading):
        frame = np.full((240, 240, 3), (227, 248, 254), np.uint8)
        fan = [tour_tool.FAN_CENTER] + [(int(120 + 60 * math.cos(math.radians(a))), int(120 - 60 * math.sin(math.radians(a))))
                                        for a in np.arange(heading - 30, heading + 31, 5)]
        cv2.fillPoly(frame, [np.array(fan, np.int32)], (235, 205, 160))
        return frame

    def test_every_direction(self):
        for heading in range(0, 360, 15):
            first, second = tour_tool.fan_headings(self.drawn(heading), self.drawn(heading - 150))
            self.assertLessEqual(abs(teach.turn(first, heading)), 4)
            self.assertLessEqual(abs(teach.turn(second, heading - 150)), 4)

    def test_direction_uses_where_the_rift_is_on_the_screen(self):
        class Survey:
            reading = (640.0, 300.0, 3)

            def sight(self, frame):
                return self.reading
        survey, world = Survey(), base.World()
        runner = base.WorldRunner(world, [])
        with mock.patch.object(tour_tool, "view_headings", lambda console: (90.0, 300.0)):
            self.assertAlmostEqual(tour_tool.rift_direction(survey, world, runner, 20.0), 90.0)
            self.assertAlmostEqual(runner.view, 280.0, msg="回した後の視点の向きを、runner に残す")
            survey.reading = (640.0 + 10 * tour_tool.PX_PER_DEG, 300.0, None, "rift")
            self.assertAlmostEqual(tour_tool.rift_direction(survey, world, runner, 20.0), 80.0, msg="画面の右に映っていれば、向きは時計回りにずれる")
            survey.reading = None
            self.assertAlmostEqual(tour_tool.rift_direction(survey, world, runner, 20.0), 90.0)
        with mock.patch.object(tour_tool, "view_headings", lambda console: (None, 300.0)):
            self.assertIsNone(tour_tool.rift_direction(survey, world, runner, 20.0))
        with mock.patch.object(tour_tool, "view_headings", lambda console: (90.0, None)):
            tour_tool.rift_direction(survey, world, runner, 20.0)
            self.assertIsNone(runner.view)


class ByHandDataTests(unittest.TestCase):
    """人が決めた道の中身（data/fixed_lines.json）。"""

    def test_lines_and_closing_moves_are_usable(self):
        """移動スポットがあり、ゾーン・危険な場所から離れた道で、台へ入る押しは1回の上限（間に見つかった・会話・夜を確かめる長さ）を超えない。"""
        origins = {o["key"]: o for o in json.loads((core.DATA / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None}
        base_map, zone = cv2.imread(str(core.DATA / "base_map.png")), cv2.imread(str(core.DATA / "wz_mask.png"), cv2.IMREAD_GRAYSCALE)
        safety = teach.Safety(core.RoadMap(base_map, zone, json.loads((core.DATA / "hazards.json").read_text(encoding="utf-8"))))
        items = tour_tool.read_by_hand(tour_tool.BY_HAND)
        self.assertIn(123, items)
        for index, item in items.items():
            self.assertTrue(item["lines"], index)
            for origin, line in item["lines"]:
                start = (float(origins[origin]["dx"]), float(origins[origin]["dy"]))
                self.assertGreaterEqual(safety.path(start, line), teach.SAFE_PX, (index, origin))
            for heading, ms in item["close"]:
                self.assertTrue(abs(heading) <= 360 and 30 <= ms <= teach.MAX_PUSH_MS, (index, heading, ms))


class LocateTests(unittest.TestCase):
    class FakeSurvey:
        def __init__(self, world, pin=True, outcome="donut_select", positions=((1.0, 2.0), (3.0, 4.0)), steps=()):
            self.console, self.pin, self.outcome, self.positions = world, pin, outcome, list(positions)
            self.order, self.steps = [], list(steps)

        def set_pin(self, index):
            self.order.append("pin")
            return self.pin

        def map_position(self):
            self.order.append("read")
            position = self.positions.pop(0)
            if isinstance(position, Exception):
                raise position
            return position

        def finish(self, index, position):
            self.order.append(("finish", index, position))
            for step in self.steps:
                step(self.console)
            if isinstance(self.outcome, Exception):
                raise self.outcome
            return self.outcome, 1, 0

        def sight(self, frame):
            return None

    def setUp(self):
        self.world = base.World(camera=30.0)
        self.runner = base.WorldRunner(self.world, [])

    def find(self, survey, ok=True, heading=(200.0, 50.0), camera=30.0):
        travel = self.runner.travel

        def noted(spot):
            survey.order.append(("travel", spot))
            travel(spot)
            return ok
        self.runner.travel = noted
        self.addCleanup(setattr, self.runner, "travel", travel)
        with mock.patch.object(tour_tool, "view_headings", lambda console: heading):
            return tour_tool.locate(survey, self.runner, 31, moves(camera=camera))

    def test_pin_is_set_before_walking(self):
        survey = self.FakeSurvey(self.world)
        self.assertEqual(self.find(survey), ("donut_select", (3.0, 4.0), 200.0))
        self.assertEqual(survey.order, [("travel", "QUASAR"), "pin", "read", ("finish", 31, (1.0, 2.0)), "read"])
        self.assertIs(survey.console, self.world, "調査プログラムの入力先を元に戻す")
        self.assertAlmostEqual(self.runner.view, 20.0, msg="視点を回した後の向きを覚える")

    def test_path_after_the_approach_ends_at_the_real_place(self):
        """寄せた後（届いた・届かない）の来た道は、地図で読んだ実際の位置で終わる。視点の向きも読み直す。"""
        steps = [lambda c: c.press("L", 120), lambda c: c.stick("R", 0, 900), lambda c: c.stick("L", 90, 3000)]
        for outcome in ("donut_select", "blocked"):
            self.setUp()
            after = [0]

            def block(w):                                     # 固定移動の後の寄せは、何かに当たって 2px しか動かない
                after[0] += 1
                if after[0] == 2:
                    w.position = (2.0 * w.position[0] / math.hypot(*w.position), 2.0 * w.position[1] / math.hypot(*w.position) - 5.0)
            self.world.after_move = block
            survey = self.FakeSurvey(self.world, outcome=outcome, positions=(None, None), steps=steps)
            survey.map_position = lambda: (float(round(self.world.position[0])), float(round(self.world.position[1])))

            def headings(console):
                self.world.camera = (self.world.camera + 33.0) % 360
                return None, self.world.camera
            with mock.patch.object(tour_tool, "view_headings", headings):
                self.assertEqual(tour_tool.locate(survey, self.runner, 31, moves(camera=30.0))[0], outcome)
            self.assertAlmostEqual(self.runner.view, (self.world.camera - 30.0) % 360)
            self.assertEqual(after[0], 2)
            self.world.kind, self.world.after_move = "spotted", None
            with mock.patch.object(RiftRoutes, "ESCAPE_PUSHES", len(RiftRoutes.legs_of(self.runner.walked))):
                self.runner.escape()
            self.assertLessEqual(math.hypot(*self.world.position), 1.5, "ワープした所へ戻る")

    def test_spotted_when_the_map_does_not_open(self):
        """見つかっていると地図は開かない。寄せの途中・届いた直後に地図が開かない時は、見つかったかを確かめる。"""
        for outcome, positions in (("donut_select", ((1.0, 2.0), core.Conversation())), (core.Conversation(), ((1.0, 2.0),))):
            for kind, error in (("spotted", RiftRoutes.Spotted), ("talk", RiftRoutes.Conversation)):
                self.setUp()
                survey = self.FakeSurvey(self.world, outcome=outcome, positions=positions)
                survey.steps = [lambda c, kind=kind: setattr(self.world, "kind", kind)]
                read = []
                with mock.patch.object(tour_tool, "view_headings", lambda console: read.append(1) or (None, 50.0)), self.assertRaises(error):
                    tour_tool.locate(survey, self.runner, 31, moves(camera=30.0))
                self.assertEqual(bool(read), kind == "spotted" or outcome == "donut_select", "見つかった時は視点の向きを読み直す")
                self.assertIs(survey.console, self.world)

    def test_a_is_not_pressed_while_spotted_or_at_night(self):
        """寄せの A の直前にも、見つかった・会話・夜でないことを確かめる。"""
        for kind, error in (("spotted", RiftRoutes.Spotted), ("talk", RiftRoutes.Conversation), ("night", RiftRoutes.NightFell)):
            self.setUp()
            survey = self.FakeSurvey(self.world, steps=[lambda c, kind=kind: setattr(self.world, "kind", kind), lambda c: c.press("A", 150)])
            with mock.patch.object(tour_tool, "view_headings", lambda console: (None, 50.0)), self.assertRaises(error):
                tour_tool.locate(survey, self.runner, 31, moves(camera=30.0))
            self.assertNotIn("A", self.world.inputs)

    def test_screen_before_a_is_kept(self):
        """寄せで A を押す直前の画面を渡す（残すため）。B などでは渡さない。"""
        kept = []
        self.world.rift = self.world.position + (50.0,)
        survey = self.FakeSurvey(self.world, steps=[lambda c: c.press("B", 100), lambda c: c.press("A", 150)])
        with mock.patch.object(tour_tool, "view_headings", lambda console: (None, 50.0)):
            tour_tool.locate(survey, self.runner, 31, moves(camera=30.0), kept.append)
        self.assertEqual([len(kept), self.world.inputs.count("A")], [1, 1])

    def test_a_is_not_sent_when_the_prompt_is_gone(self):
        """寄せで押す直前に A の表示が消えていたら、A を送らない（通り過ぎた時: 11/30 #20）。"""
        kept = []
        survey = self.FakeSurvey(self.world, steps=[lambda c: c.press("A", 150)])
        with mock.patch.object(tour_tool, "view_headings", lambda console: (None, 50.0)):
            tour_tool.locate(survey, self.runner, 31, moves(camera=30.0), kept.append)
        self.assertEqual([kept, self.world.inputs.count("A")], [[], 0])

    def test_traced_inputs(self):
        """寄せの入力は、倒し具合・走りも含めて歩いた道と視点の向きに足し、そのまま送る。"""
        console = tour_tool.Traced(self.world, self.runner)
        self.runner.start_walk()
        console.dash(90, 1000)
        console.stick("L", 90, 1000, mag=0.5)
        console.stick("R", 0, 900)
        console.stick("R", 180, 1000, mag=0.4)
        self.assertAlmostEqual(self.runner.view, (-90.0 + 29.0) % 360)
        self.assertEqual([(a, round(px, 2)) for a, px in self.runner.walked],
                         [(90.0, round(teach.reach_of(1000, True), 2)), (90.0, round(teach.reach_of(1000, False) * 0.5, 2))])
        console.press("L", 120)
        self.assertAlmostEqual(self.runner.view, 0.0)
        console.press("B", 120)
        self.assertEqual(self.world.inputs[-1], "B")
        self.runner.view = None
        console.stick("L", 90, 1000)
        self.assertEqual(len(self.runner.walked), 2, "視点の向きが分からない間は、道に足さない")

    def test_elevator_is_ridden_before_looking_for_the_star(self):
        """エレベーターの地点は、乗って上がってから☆へ寄る。向きは、上がった所の視点で出す。乗れなければ travel_failed。"""
        survey, called = self.FakeSurvey(self.world), []
        self.runner.play_all = lambda item: called.append((item["lift"]["camera"], self.runner.start_walk()))
        with mock.patch.object(tour_tool, "view_headings", lambda console: (200.0, 50.0)):
            found = tour_tool.locate(survey, self.runner, 31, moves(camera=30.0, lift={"final": 10.0, "camera": 120.0}, roof=[]))
        self.assertEqual([found, called, survey.on_roof], [("donut_select", (3.0, 4.0), 200.0), [(120.0, None)], True])
        self.assertAlmostEqual(self.runner.view, (50.0 - 120.0) % 360)

        def miss(item):
            raise RiftRoutes.Missed("乗れない")
        self.runner.play_all = miss
        self.assertEqual(tour_tool.locate(self.FakeSurvey(self.world), self.runner, 31, moves(lift={"final": 1.0, "camera": 2.0}, roof=[])), ("travel_failed", None, None))

    def test_ride_that_is_missed_is_tried_again(self):
        """人に止められるなどで乗れない回は、ワープからやり直す（LIFT_MISSES 回まで。ピンは立て直さない）。"""
        lifted = moves(camera=30.0, lift={"final": 10.0, "camera": 120.0}, roof=[])
        for misses in (1, teach.LIFT_MISSES, teach.LIFT_MISSES + 1):
            self.setUp()
            survey, left = self.FakeSurvey(self.world), [misses]

            def play(item):
                if left[0]:
                    left[0] -= 1
                    raise RiftRoutes.Missed("出ない")
            self.runner.play_all = play
            with mock.patch.object(tour_tool, "view_headings", lambda console: (200.0, 50.0)):
                found = tour_tool.locate(survey, self.runner, 31, lifted)
            good = misses <= teach.LIFT_MISSES
            self.assertEqual(found, ("donut_select", (3.0, 4.0), 200.0) if good else ("travel_failed", None, None))
            self.assertEqual([len(self.runner.warps), survey.order.count("pin")], [min(misses, teach.LIFT_MISSES) + 1, 1])
        self.setUp()
        survey, answers = self.FakeSurvey(self.world), [True, False]
        self.runner.travel = lambda spot: answers.pop(0)
        self.runner.play_all = mock.Mock(side_effect=RiftRoutes.Missed("出ない"))
        self.assertEqual(tour_tool.locate(survey, self.runner, 31, lifted), ("travel_failed", None, None), "やり直しのワープができない")
        self.assertEqual([self.runner.play_all.call_count, survey.on_roof, survey.console is self.world], [1, True, True])

    WIDE = [[-900, -900], [900, -900], [900, 900], [-900, 900]]

    def test_point_over_a_glide_that_was_not_crossed(self):
        """グライドで渡れていない（通りへ落ちた・元の屋上に残った）時は、渡った後の経由点も☆への寄せも歩かない。渡った後の入力がある地点は、教えた終点から離れていれば、渡れていないとみる。"""
        base = moves(camera=30.0, lift={"final": 10.0, "camera": 120.0}, roof=[[90.0, 500, False]], climb={"final": 10.0, "camera": 70.0, "glide": True}, top=[])
        near = self.world.position
        for way, assist, over in ((base, {"glide": 138, "land": self.WIDE}, True), (base, {"glide": 138, "land": [[500, 500], [510, 500], [510, 510]]}, False), (base, {"glide": 138}, False),
                                  (dict(base, top=[[90.0, 500, False]], top_target=None), {"glide": 138, "land": self.WIDE}, None)):
            for off in ((0.0, 5.5, 6.5) if over is None else (0.0,)):
                self.setUp()
                survey = self.FakeSurvey(self.world)
                survey.assists = {31: dict(assist, roof=[[1.0, 2.0]], over=[[7.0, 8.0]])}
                survey.walk_roof = mock.Mock(return_value=("near", near))
                self.runner.play_all = lambda item: self.runner.start_walk()
                place = (12.0, 34.0)
                survey.map_position = lambda place=place: place
                item = way if over is not None else dict(way, top_target=[place[0] + off, place[1]])
                with mock.patch.object(tour_tool, "view_headings", lambda console: (200.0, 50.0)):
                    found = tour_tool.locate(survey, self.runner, 31, item)
                crossed = over if over is not None else off <= 6.0
                self.assertEqual([found[0] != "not_over", survey.walk_roof.called, any(step[0] == "finish" for step in survey.order)],
                                 [crossed, crossed and not item["top"], crossed], (assist, off))

    def test_glide_reasons_are_tried_again(self):
        """渡れなかった・渡った所が合わない・関数を使えない・A の表示が出ていた時は、次の朝にまた教える。"""
        for why in ("渡れない（着いた所 (1, 2)）", "屋上の終点が合わない [3.0, 4.1]", "渡った所か視点の向きが、2回で違う", "渡った所の視点の向きを読めない", "ZA_ROTOM_GLIDE を使えない", "A の表示が出ているので、飛ばない"):
            self.assertTrue(tour_tool.temporary(why), why)

    def test_foot_of_the_elevator_by_hand(self):
        """エレベーターの足元までの道は、人が書いた道（via）があれば、その移動スポットからはそれを使う。"""
        way = {"origin": "QUASAR", "via": [[1, 2], [3, 4, 2.5]], "elevator": [9, 9]}
        asked = []
        for lead, want in (([(0.5, 0.5), (1.0, 2.0)], [(0.5, 0.5), (1.0, 2.0)]), (None, [(1.0, 2.0)]), ([], [(1.0, 2.0)])):      # 初めの点までは、道の計算で
            self.assertEqual(tour_tool.foot_line(way, "QUASAR", [(5.0, 5.0)], (8.0, 8.0), lambda spot, lead=lead: asked.append(spot) or lead), want + [(3.0, 4.0), (8.0, 8.0)])
        self.assertEqual(asked, [(1.0, 2.0)] * 3)
        for assist, name in ((way, "CENTER_BLUE"), ({"elevator": [9, 9]}, "QUASAR"), ({"via": [[1, 2]]}, "QUASAR")):
            self.assertEqual(tour_tool.foot_line(assist, name, [(5.0, 5.0)], (8.0, 8.0), mock.Mock(side_effect=AssertionError)), [(5.0, 5.0)])

    def test_way_points_on_the_roof_are_walked_before_the_star(self):
        """屋上の経由点がある地点は、寄せでも経由点を歩いてから☆へ寄る（コの字の屋上では、まっすぐ寄ると中庭へ落ちる）。歩いた分は来た道に足す。行けなければ☆へは寄らない。"""
        lifted = moves(camera=30.0, lift={"final": 10.0, "camera": 120.0}, roof=[])
        for state, place, outcome, near in (("near", (7.0, 8.0), "donut_select", True), ("arrived", (6.0, 5.0), "donut_select", True),
                                            ("blocked", (5.0, 5.0), "blocked", False), ("unknown", None, "position_unknown", False)):
            self.setUp()
            survey, calls = self.FakeSurvey(self.world), []
            survey.assists = {31: {"roof": [[1.0, 2.0]]}, 32: {"roof": [[9.0, 9.0]]}}
            self.runner.play_all = lambda item: self.runner.start_walk()

            def walk_roof(points, state=state, place=place):
                calls.append((points, type(survey.console).__name__))
                survey.console.stick("L", 90, 1000)
                return state, place
            survey.walk_roof, seen = walk_roof, []
            survey.steps = [lambda c: seen.append(len(self.runner.walked))]
            with mock.patch.object(tour_tool, "view_headings", lambda console: (200.0, 50.0)):
                found = tour_tool.locate(survey, self.runner, 31, lifted)
            self.assertEqual([found[0], calls], [outcome, [([[1.0, 2.0]], "Traced")]], state)
            self.assertEqual([item for item in survey.order if item[0] == "finish"], [("finish", 31, place)] if near else [])
            self.assertEqual([seen, survey.console is self.world], [[1] if near else [], True])
            self.assertEqual(len(self.runner.walked), 2 if near else 1, "経由点を歩いた分と、そこから寄った分")
        self.setUp()                                                 # はしごがあるのに登る入力がまだ無い地点は、ワープもせずに断る
        survey = self.FakeSurvey(self.world)
        survey.assists = {31: {"roof": [[1.0, 2.0]], "ladder": 85, "top": [[3.0, 4.0]]}}
        survey.walk_roof = mock.Mock(side_effect=AssertionError("歩いた"))
        self.runner.travel = mock.Mock(side_effect=AssertionError("ワープした"))
        self.assertEqual(tour_tool.locate(survey, self.runner, 31, lifted), ("no_climb", None, None))
        survey.assists = {31: {"elevator": [1, 2], "roof": [[3, 4]], "glide": 138}}
        self.assertEqual(tour_tool.locate(survey, self.runner, 31, lifted), ("no_climb", None, None), "グライドで渡る地点も、渡る入力が無ければ寄せない")
        for item, way, want in (({}, {"lift": 1}, False), ({"ladder": 0}, {"lift": 1}, True), ({"ladder": 0}, {}, False), ({"ladder": 0}, {"lift": 1, "climb": {"final": 1}}, False),
                                    ({"glide": 0}, {"lift": 1}, True), ({"glide": 0}, {}, False), ({"glide": 0}, {"lift": 1, "climb": {"final": 1}}, True),
                                    ({"glide": 0}, {"lift": 1, "climb": {"final": 1, "glide": True}}, False)):
            self.assertIs(tour_tool.not_crossed(item, way), want, (item, way))
        climbed = dict(lifted, roof=[[90.0, 500, False]], climb={"final": 10.0, "camera": 70.0}, top=[])
        flown = dict(climbed, climb={"final": 10.0, "camera": 70.0, "glide": True})
        for way, top, walked in ((climbed, [[3.0, 4.0]], [[[3.0, 4.0]]]), (climbed, None, []), (dict(climbed, top=[[90.0, 500, False]]), [[3.0, 4.0]], []),
                                 (flown, {"glide": 138, "land": self.WIDE, "over": [[7.0, 8.0]], "top": [[3.0, 4.0]]}, [[[7.0, 8.0]]]), (flown, {"glide": 138, "land": self.WIDE}, [])):      # グライドで渡った先の経由点
            self.setUp()                                          # はしごの上の経由点（登った後の入力がまだ無い時だけ）。屋上の経由点は歩かない
            survey, calls = self.FakeSurvey(self.world), []
            survey.assists = {31: dict({"roof": [[1.0, 2.0]]}, **({} if top is None else top if isinstance(top, dict) else {"top": top}))}
            survey.walk_roof = lambda points, calls=calls: calls.append(points) or ("near", (7.0, 8.0))
            self.runner.play_all = lambda item: self.runner.start_walk()
            with mock.patch.object(tour_tool, "view_headings", lambda console: (200.0, 50.0)):
                self.assertEqual([tour_tool.locate(survey, self.runner, 31, way)[0], calls], ["donut_select", walked])
        for way in (dict(lifted, roof=[[90.0, 500, False]]), moves(camera=30.0), dict(lifted)):
            self.setUp()
            survey = self.FakeSurvey(self.world)
            survey.assists = {31: {"roof": [[1.0, 2.0]]}} if way != lifted else {31: {"elevator": [1, 2]}}
            survey.walk_roof = mock.Mock(side_effect=AssertionError("歩いた"))
            self.runner.play_all = lambda item: self.runner.start_walk()
            with mock.patch.object(tour_tool, "view_headings", lambda console: (200.0, 50.0)):
                self.assertEqual(tour_tool.locate(survey, self.runner, 31, way)[0], "donut_select", "もう決まっている屋上の分・地上の地点・経由点の無い地点")

    def test_spotted_on_the_way_points_becomes_that_of_the_parts(self):
        survey = self.FakeSurvey(self.world)
        survey.assists, survey.walk_roof = {31: {"roof": [[1.0, 2.0]]}}, mock.Mock(side_effect=core.Spotted())
        self.runner.play_all = lambda item: self.runner.start_walk()
        with mock.patch.object(tour_tool, "view_headings", lambda console: (200.0, 50.0)), self.assertRaises(RiftRoutes.Spotted):
            tour_tool.locate(survey, self.runner, 31, moves(camera=30.0, lift={"final": 10.0, "camera": 120.0}, roof=[]))
        self.assertIs(survey.console, self.world)

    def test_way_is_not_remembered_while_approaching_after_a_drop(self):
        """飛び降りる地点では、寄せの間も後も来た道を覚えない（見つかっても走らない）。主人公の向きは覚える。"""
        for outcome in ("donut_select", "blocked", core.Spotted()):
            self.setUp()
            steps = [lambda c: c.press("L", 120), lambda c: c.stick("L", 90, 800), lambda c: c.dash(0, 800)]
            survey = self.FakeSurvey(self.world, outcome=outcome, positions=((1.0, 2.0), (9.0, 4.0)), steps=steps)
            survey.last_position = (5.0, 5.0)
            play_all, seen = self.runner.play_all, []

            def drop(item, play_all=play_all):
                play_all(item)
                self.runner.forget_way()
            self.runner.play_all = drop
            finish = survey.finish

            def finished(index, position, survey=survey, finish=finish):
                survey.last_position = (6.0, 6.0)
                return finish(index, position)
            survey.finish = finished
            survey.steps = steps + [lambda c, seen=seen: seen.append((list(self.runner.walked), self.runner.facing))]
            with mock.patch.object(tour_tool, "view_headings", lambda console: (None, 50.0)):
                if isinstance(outcome, Exception):
                    with self.assertRaises(RiftRoutes.Spotted):
                        tour_tool.locate(survey, self.runner, 31, moves(camera=30.0))
                else:
                    tour_tool.locate(survey, self.runner, 31, moves(camera=30.0))
            self.assertEqual([seen[0][0], seen[0][1] is not None, self.runner.walked], [[], True, []], outcome)
            count = len([i for i in self.world.inputs if isinstance(i, tuple)])
            self.world.kind = "spotted"
            self.runner.escape()
            self.assertEqual(len([i for i in self.world.inputs if isinstance(i, tuple)]), count, "走らずに待つ")

    def test_ground_points_are_not_on_a_roof(self):
        survey = self.FakeSurvey(self.world)
        survey.on_roof = True
        self.find(survey)
        self.assertFalse(survey.on_roof)

    def test_failures(self):
        self.assertEqual(self.find(self.FakeSurvey(self.world, pin=False))[0], "pin_failed")
        self.assertEqual(self.find(self.FakeSurvey(self.world), ok=False)[0], "travel_failed")
        self.assertEqual(self.find(self.FakeSurvey(self.world, positions=(None,)))[0], "position_unknown")
        self.assertEqual(self.find(self.FakeSurvey(self.world, positions=((1.0, 2.0), None)))[0], "position_unknown")
        self.assertEqual(self.find(self.FakeSurvey(self.world, outcome="blocked")), ("blocked", None, None))
        self.assertEqual(self.find(self.FakeSurvey(self.world), heading=(None, None)), ("donut_select", (3.0, 4.0), None))

    def test_interruptions_become_those_of_the_parts(self):
        for error, expected in ((core.Spotted(), RiftRoutes.Spotted), (core.Conversation(), RiftRoutes.Conversation), (core.NightFell(), RiftRoutes.NightFell),
                                (core.StopSurvey("ドーナツ選択から戻れない"), RiftRoutes.Stuck), (core.StopSurvey("入力を送れない"), core.StopSurvey)):
            survey = self.FakeSurvey(self.world, outcome=error)
            with self.assertRaises(expected):
                self.find(survey)
            self.assertIs(survey.console, self.world)
        with self.assertRaises(RiftRoutes.Conversation):
            self.find(self.FakeSurvey(self.world, positions=(core.Conversation(),)))

    def test_spotted_while_approaching_goes_back_the_way_it_came(self):
        """☆へ寄る途中で見つかった時: 寄せで歩いた分と固定移動の道を、視点の向きを読み直してから戻る（11/29 確認役の指摘）。"""
        steps = [lambda c: c.press("L", 120), lambda c: c.stick("R", 0, 900), lambda c: c.stick("L", 90, 800), lambda c: c.stick("L", 90, 800)]
        for turned in (0.0, 12.0):                           # 視点の回る量の見込みがずれていても、読み直した向きで戻る
            self.setUp()
            survey = self.FakeSurvey(self.world, outcome=core.Spotted(), steps=steps)

            def headings(console, turned=turned):
                self.world.camera = (self.world.camera + turned) % 360
                return None, self.world.camera
            with mock.patch.object(tour_tool, "view_headings", headings), self.assertRaises(RiftRoutes.Spotted):
                tour_tool.locate(survey, self.runner, 31, moves(camera=30.0))
            far = math.hypot(*self.world.position)
            self.world.kind, spots = "spotted", []
            self.world.after_move = lambda w, spots=spots: spots.append(w.position)
            with mock.patch.object(RiftRoutes, "ESCAPE_PUSHES", len(RiftRoutes.legs_of(self.runner.walked))):
                self.runner.escape()
            self.assertGreater(far, 8.0)
            self.assertLessEqual(math.hypot(*self.world.position), 2.5, "ワープした所へ戻る")

    def test_spotted_against_a_wall_uses_the_last_place_that_was_read(self):
        """寄せの途中で壁に付いて動かなかった時に見つかったら、寄せの中で最後に読んだ位置から戻る（押した長さだけ戻りすぎない）。"""
        steps = [lambda c: c.stick("L", 90, 3000)]
        self.world.after_move = lambda w: setattr(w, "position", (round(w.position[0], 1), round(w.position[1], 1)))
        self.world.walls = []
        survey = self.FakeSurvey(self.world, outcome=core.Spotted(), steps=steps, positions=((5.0, 0.0),))

        def finish(index, position):
            survey.console.stick("L", 90, 3000)
            survey.last_position = (6.0, 1.0)                    # 壁で、ほとんど動いていない
            raise core.Spotted()
        survey.finish = finish
        with mock.patch.object(tour_tool, "view_headings", lambda console: (None, 30.0)), self.assertRaises(RiftRoutes.Spotted):
            tour_tool.locate(survey, self.runner, 31, moves(camera=30.0))
        self.assertAlmostEqual(self.runner.walked[-1][1], math.hypot(1.0, 1.0), delta=0.1)

    def test_spotted_while_approaching_and_the_view_is_not_read(self):
        """視点の向きを読めない時は、L で主人公の向きに合わせてから戻る。"""
        steps = [lambda c: c.press("L", 120), lambda c: c.stick("R", 0, 900), lambda c: c.stick("L", 90, 800)]
        survey = self.FakeSurvey(self.world, outcome=core.Spotted(), steps=steps)
        with mock.patch.object(tour_tool, "view_headings", lambda console: (None, None)), self.assertRaises(RiftRoutes.Spotted):
            tour_tool.locate(survey, self.runner, 31, moves(camera=30.0))
        self.assertIsNone(self.runner.view)
        self.world.kind = "spotted"
        self.world.inputs.clear()
        with mock.patch.object(RiftRoutes, "ESCAPE_PUSHES", len(RiftRoutes.legs_of(self.runner.walked))):
            self.runner.escape()
        self.assertEqual(self.world.inputs[0], "L")
        self.assertLessEqual(math.hypot(*self.world.position), 2.5)


class RefineTests(base.TeachWalkTests):
    """Teacher.refine（A が出た所までの入力を足して決め直す）。"""

    def first(self, teacher, line=((40.0, 0.0),), **extra):
        return dict(self.teach(teacher, list(line)), **extra)

    def test_moves_are_extended_to_where_the_prompt_appeared(self):
        teacher, world, runner, _survey = self.make()
        first = self.first(teacher, taught="before")
        world.rift, world.needs_view = (40.0, -9.0, 4.0), True         # 実際のひずみは北へずれた所
        why = []
        result = teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, -6.0), 90.0, why)
        self.assertIsInstance(result, dict, why)
        self.assertEqual([result["prompt_seen"], result["donut"], result["proof"]], [True, "donut_select", "donut_select"])
        self.assertEqual(result["way"], RiftRoutes.PROCEDURE, "どの手順で確かめたかを残す")
        self.assertGreater(len(result["moves"]), len(first["moves"]))
        self.assertAlmostEqual(teach.turn((result["final"] + result["camera"] - 90) % 360, 90.0), 0.0, delta=3.0, msg="ひずみの方の向きは北")
        self.assertNotEqual(result["taught"], "before", "入力が変わったので、数え直す")
        world.arrive()
        runner.start_walk()
        runner.play(result["moves"])
        self.assertLessEqual(math.hypot(world.position[0] - 40.0, world.position[1] + 6.0), teach.CHECK_PX)

    def test_only_the_direction_is_changed_when_the_place_is_right(self):
        """位置は合っていて、ひずみの方の向きだけが違う時（11/29 #143）: 入力は変えず、向きだけを直して A まで届く。"""
        teacher, world, runner, _survey = self.make()
        first = self.first(teacher, taught="before")
        world.rift, world.needs_view = (40.0, -4.5, 4.0), True
        entry = dict(first, id=1)
        self.assertEqual(runner.go(entry, unconfirmed=True), "no_prompt", "直す前は出ない")
        result = teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, 0.0), 90.0, [])
        self.assertEqual([result["moves"], result["donut"]], [first["moves"], "donut_select"])
        self.assertNotEqual(result["taught"], "before", "着いた後の向きが変わったので、数え直す")

    def test_extension_that_touches_something(self):
        """足す所で壁に当たる時は決め直さず、当たった所を残す。ほかに無い時（touchy）だけ使う。"""
        for touchy in (False, True):
            teacher, world, _runner, _survey = self.make(walls=[(38.0, -8.0, 46.0, -6.0)])
            first = self.first(teacher)
            world.rift, why = (40.0, -17.0, 4.0), []
            result = teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, -14.0), 90.0, why, touchy)
            self.assertEqual(isinstance(result, dict), touchy, why)
            self.assertTrue(teacher.hits)
            self.assertEqual("当たる" in "".join(why), not touchy)

    def test_nothing_changed(self):
        """位置も向きも合っている時は、決め直しとみなさない（届いた回数・届かなかった回数を残す）。"""
        teacher, world, _runner, _survey = self.make()
        first = self.first(teacher, taught="before")
        world.rift = (43.0, 0.0, 4.0)
        result = teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, 0.0), 4.0, [])
        self.assertEqual([result["moves"], result["taught"], result["donut"]], [first["moves"], "before", "donut_select"])

    def test_end_that_is_shifted_this_morning(self):
        """終点が教えた所からずれる朝（2回とも）は、足さずに「ずれる」と返す。1回だけのずれなら、もう一度行って続ける。"""
        for shifts, changed in (((-12.0, -12.0), False), ((-12.0, 0.0), True)):
            teacher, world, runner, _survey = self.make()
            first = self.first(teacher, taught="before")
            world.rift, world.needs_view = (40.0, -9.0, 4.0), True
            original, left = runner.play, list(shifts)

            def play(items, original=original, left=left, world=world):
                original(items)
                if left:
                    world.position = (world.position[0] + left.pop(0), world.position[1])
            runner.play, why = play, []
            result = teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, -6.0), 90.0, why)
            self.assertEqual(result.get("proof") == "shifted", not changed)
            self.assertEqual(len(result["moves"]) > len(first["moves"]), changed)
            self.assertEqual("ずれる" in "".join(why), not changed)

    def test_small_shift_every_time_is_corrected(self):
        """A が出た位置へ決め直す時は、許し（2.5px）の内でも毎回同じ方へ 2px ほどずれるなら、その分を足す（11/29 #120）。"""
        teacher, world, runner, _survey = self.make()
        first = self.first(teacher)
        world.rift = (40.0, -9.0, 4.0)
        original, calls = runner.play, {"n": 0}

        def play(items, original=original, world=world):
            calls["n"] += 1
            original(items)
            if len(items) == 2:                                  # 足した後の入力だけで行くと、毎回 2px 北へずれる
                world.position = (world.position[0], world.position[1] - 2.0)
        runner.play = play
        result = teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, -6.0), 90.0, [])
        self.assertIsInstance(result, dict)
        self.assertGreater(len(result["moves"]), 2, "ずれた分を足す")
        self.assertLessEqual(result["errors"][-1], 1.5)
        taught = self.make()[0]
        self.assertEqual(len(taught.confirm.__defaults__), 1, "教え込みの時は、許しの内なら足さない")

    def tight(self, shifts, walls=(), safe=True, sideways=False):
        """2px ほどずれる入力を、A が出た位置へ決め直す。shifts(手の数) は、入力だけで行った時のずれ。(結果, 理由)。"""
        teacher, world, runner, _survey = self.make()
        first = self.first(teacher)
        world.rift = (40.0, -9.0, 4.0)
        original, count = runner.play, {"n": 0}

        def play(items, original=original, world=world):
            original(items)
            if len(items) < 2:
                return
            count["n"] += 1
            dx, dy = shifts(len(items), count["n"])
            world.position = (world.position[0] + dx, world.position[1] + dy)
        runner.play = play
        if not safe:
            line = teacher.safety.line
            teacher.safety.line = lambda a, b: 0.0 if b[1] > a[1] + 0.5 and abs(a[1] + 6.0) < 0.6 else line(a, b)
        why = []
        result = teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, -6.0), 90.0, why)
        self.plays = count["n"]
        return result, why

    def test_tight_end_is_kept_when_the_correction_fails(self):
        """許しの内で合っていた入力は、ずれた分を足した後に合わなくなっても捨てない。"""
        result, _why = self.tight(lambda n, c: {2: (0.0, 0.0), 3: (0.0, -2.0)}.get(n, (0.0, -9.0 if c % 2 else 9.0)))
        self.assertIsInstance(result, dict)
        self.assertEqual([len(result["moves"]), result["errors"]], [3, [2.0, 2.0]])
        result, _why = self.tight(lambda n, c: (0.0, -2.0 if n == 3 else 0.0), safe=False)
        self.assertEqual([len(result["moves"]), result["errors"]], [3, [2.0, 2.0]], "足す先が危険でも、合っていたものは使う")

    def test_shifts_in_different_directions_are_not_corrected(self):
        result, _why = self.tight(lambda n, c: (0.0, 0.0) if n == 2 else ((2.0, 0.0) if c % 2 else (0.0, -2.0)))
        self.assertEqual([len(result["moves"]), result["errors"]], [3, [2.0, 2.0]], "毎回違う方へのずれは、足さない")
        self.assertEqual(self.plays, 4, "今の入力・足した入力を2回・A の確かめ（足して試すことはしない）")

    def test_extension_must_not_run_over_into_a_zone(self):
        """足した分が行き過ぎた時（終点が教えた所より手前だった分）の先がゾーンなら、決め直さない。"""
        teacher, world, runner, _survey = self.make()
        first = self.first(teacher)
        first["target"] = [42.0, 0.0]                        # 教えた終点は、今日の終点（40）より 2px 先
        teacher.safety = base.ZoneAt(48.5)
        world.rift = (46.0, 0.0, 4.0)
        with self.assertRaises(teach.Unsafe):
            teacher.refine({"dx": 46.0, "dy": 0.0}, first, (44.0, 0.0), 0.0, [])

    def test_position_that_cannot_be_read_while_confirming(self):
        """足した入力を確かめる途中で位置・移動先を読めない時は、だめな道とみなさずに知らせる（8通りの回り道へ進まない）。教え込みの時は次の道へ。"""
        teacher, world, runner, survey = self.make()
        first = self.first(teacher)
        world.rift = (40.0, -9.0, 4.0)
        teacher.confirm = mock.Mock(side_effect=teach.Unreadable("地図で位置を読めない"))
        with self.assertRaises(teach.Unreadable):
            teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, -6.0), 90.0, [])
        self.assertIn("読めない", self.teach(teacher, [(40.0, 0.0)]))

    def test_hits_of_the_point_before_are_not_carried_over(self):
        """前の地点で当たった所を、次の地点の壁とみなさない。"""
        teacher, world, _runner, _survey = self.make()
        first = self.first(teacher)
        teacher.hits = [(99.0, 99.0)]
        world.rift = (43.0, 0.0, 4.0)
        teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, 0.0), 4.0, [])
        self.assertEqual(teacher.hits, [])

    def test_extension_toward_a_zone_is_refused(self):
        teacher, world, _runner, _survey = self.make()
        first = self.first(teacher)
        teacher.safety = base.ZoneAt(44.0)
        with self.assertRaises(teach.Unsafe):
            teacher.refine({"dx": 43.0, "dy": 0.0}, first, (43.0, 0.0), 0.0, [])

    def test_miss_while_proving_is_told(self):
        """固定移動だけで行って A の表示が出なかった時は、画面を残せるように知らせる。届いた時は知らせない。"""
        teacher, world, runner, _survey = self.make()
        missed = []
        teacher.on_miss = missed.append
        world.rift = (90.0, 0.0, 4.0)
        teacher.teach({"dx": 43.0, "dy": 0.0, "id": 7}, [("QUASAR", [(40.0, 0.0)])], rift_there=True)
        self.assertEqual(missed, [7])
        world.rift = (43.0, 0.0, 4.0)
        teacher.teach({"dx": 43.0, "dy": 0.0, "id": 8}, [("QUASAR", [(40.0, 0.0)])], rift_there=True)
        self.assertEqual(missed, [7])

    def test_nudges_toward_a_zone_are_limited(self):
        """向きだけを直す時も、その向きへ出てよい回数はゾーンまでの距離で決める。"""
        teacher, world, _runner, _survey = self.make()
        first = self.first(teacher)
        teacher.safety = base.ZoneAt(45.5)
        world.rift = (43.0, 0.0, 4.0)
        result = teacher.refine({"dx": 43.0, "dy": 0.0}, first, (40.0, 0.0), 0.0, [])
        self.assertLess(result["nudges"], RiftRoutes.NUDGES)

    def test_spotted_at_the_last_step(self):
        """A を確かめる時に見つかった: 記録は残すが、そこで終える（別の道を試さない）。"""
        teacher, world, runner, _survey = self.make()
        world.rift = (60.0, 0.0, 4.0)
        state = {"seen": False}
        original = runner.approach

        def approach(entry, search=False):
            state["seen"] = True
            world.kind = "spotted"
            return original(entry)
        runner.approach = approach
        lines = [("QUASAR", [(40.0, 0.0)]), ("QUASAR", [(30.0, 20.0), (40.0, 0.0)])]
        for stability in (1.0, 0.8):                             # 終点がばらつく道でも同じ
            original_confirm = teacher.confirm
            teacher.confirm = lambda *args: original_confirm(*args)[:3] + (stability,)
            world.kind = "field"
            result = teacher.teach({"dx": 43.0, "dy": 0.0, "id": 1}, lines, rift_there=True)
            self.assertEqual([state["seen"], result["proof"], result["variant"]], [True, "spotted_stuck", 1])
            teacher.confirm = original_confirm


del base.TeachWalkTests                                      # 親のテストを二重に流さない（RefineTests で流れる）


class WholeTourTests(unittest.TestCase):
    """Tour と本物の Teacher・FixedRunner を、模擬の世界でつないで流す（実機の部分だけを置き換える）。"""

    def make(self, rift, catalog=(43.0, 0.0), needs_view=True, out=True):
        world = base.World(start=(0.0, 0.0), camera=40.0)
        point = {"id": 1, "x": catalog[0], "y": catalog[1], "origin": "QUASAR", "moves": None, "status": "no_moves"}
        runner = base.WorldRunner(world, [point])
        runner.rifts = [{"x": rift[0], "y": rift[1], "kind": GREEN}] if out else []
        world.rift, world.needs_view = rift, needs_view
        origins = {"QUASAR": {"dx": 0.0, "dy": 0.0}}
        teacher = teach.Teacher(runner, base.FakeMap(world), base.NoDanger(), origins, {"QUASAR": 40.0}, log=lambda text: None)
        table, rows = {"points": {}, "failed": {}}, []

        def record(entry, result):
            rows.append(dict(result, taught=entry["taught"]))
            return rows[-1]

        def find(index, old):
            return "donut_select", self.place, self.facing
        tour = tour_tool.Tour(teacher, table, {1: {"id": 1, "dx": catalog[0], "dy": catalog[1]}}, {1: {"origin": "QUASAR"}},
                              lambda p, row: [("QUASAR", [(p["dx"] - 3.0, p["dy"])])], None, lambda t: None, record, find,
                              lambda: make_registry.replay_counts(rows, {int(k): v["taught"] for k, v in table["points"].items()}), lambda text: None)
        return tour, world, runner, table, rows

    def test_rift_where_the_catalog_says(self):
        tour, world, _runner, table, rows = self.make((43.0, 0.0, 4.0))
        self.assertEqual(tour.run(10), "全部仕上がった")
        self.assertEqual([r["outcome"] for r in rows], ["donut_select"] * 3)
        self.assertEqual(world.inputs.count("A"), 4, "教えた朝の1回と、別の3つの朝の1回ずつ")

    def test_rift_to_the_side_is_refined_and_then_confirmed(self):
        """座標の誤差でひずみが横にある（向きが違う）: 教えた朝に寄せ直し、その後の3つの朝で確かめて仕上がる。"""
        self.place, self.facing = (40.0, 0.0), 90.0
        tour, _world, _runner, table, rows = self.make((40.0, -4.5, 4.0))
        self.assertEqual(tour.run(10), "全部仕上がった")
        self.assertEqual([r["outcome"] for r in rows], ["donut_select"] * 3)
        self.assertEqual(table["points"]["1"]["donut"], "donut_select")

    def test_rift_farther_away_is_extended(self):
        self.place, self.facing = (40.0, -7.0), 90.0
        tour, _world, _runner, table, rows = self.make((40.0, -10.0, 4.0))
        self.assertEqual(tour.run(10), "全部仕上がった")
        self.assertGreater(len(table["points"]["1"]["moves"]), 1)

    def test_spotted_near_the_rift_every_time_stops(self):
        """ひずみのそばで毎回見つかる: 同じ朝に同じ地点を続けず、3回続いたら止める。"""
        tour, world, runner, table, rows = self.make((43.0, 0.0, 4.0))
        original = runner.approach

        def approach(entry, search=False):
            world.kind = "spotted"
            return original(entry)
        runner.approach = approach
        escape = runner.escape

        def leave():
            world.kind = "field"
            return escape()
        runner.escape = leave
        self.assertIn("見つかる", tour.run(20))
        self.assertEqual(runner.mornings, tour_tool.SPOTTED_LIMIT, "1つの朝に1回だけ")
        self.assertNotIn("A", world.inputs)

    def test_conversation_that_never_ends_stops(self):
        tour, world, runner, table, rows = self.make((43.0, 0.0, 4.0))
        runner.clear_fails = 99

        def travel(spot):
            raise RiftRoutes.Conversation()
        runner.travel = travel
        self.assertTrue(tour.run(50))
        self.assertLessEqual(runner.mornings, max(tour_tool.BAD_MORNINGS, tour_tool.TEACH_TRIES), "いつまでも続けない")


class PathTests(unittest.TestCase):
    def test_path_points(self):
        item = dict(moves(camera=40.0), moves=[[50.0, 2000, True, 50.0, 10.0], [140.0, 1000, False]])
        points = tour_tool.path_points({"dx": 5.0, "dy": 5.0}, item)
        self.assertEqual([(round(x, 1), round(y, 1)) for x, y in points[:2]], [(5.0, 5.0), (15.0, 5.0)], "動いた距離が分かる手は、それを使う")
        self.assertAlmostEqual(points[2][1], 5.0 - teach.reach_of(1000, False), delta=0.1)


class MorningTests(unittest.TestCase):
    def test_tells_if_the_morning_was_seen(self):
        world = base.World()
        runner = base.WorldRunner(world, [])
        runner.rifts = ["r"]
        self.assertEqual(tour_tool.morning(runner, lambda text: None), (["r"], True))
        runner.morning_kinds = ["day"]
        self.assertEqual(tour_tool.morning(runner, lambda text: None), (["r"], False))
        self.assertEqual([tour_tool.morning(runner, lambda text: None, rest=False), runner.mornings], [(["r"], False), 2], "朝にしない")


class InputTests(unittest.TestCase):
    """入力が届いていない時（USB が付き直して、PokeCon の主画面のつながりが古い時など）の待ち。"""

    class Console:
        """入力が届かなくなってから 300 秒で画面が暗くなる。届けば明るく戻る。"""

        def __init__(self, lost_until=0.0, last=0.0, broken_until=0.0):
            self.clock, self.last, self.lost_until, self.broken_until, self.names = 0.0, last, lost_until, broken_until, []

        def now(self):
            return self.clock

        def sleep(self, seconds):
            self.clock += seconds

        def press(self, name, ms):
            self.names.append(name)
            if self.clock >= self.lost_until:
                self.last = self.clock

        def frame(self):
            if self.clock < self.broken_until:
                raise core.StopSurvey("映像を取得できない: 機器が無い")
            return np.full((72, 128, 3), 75 if self.clock - self.last >= 300.0 else 255, np.uint8)

    def setUp(self):
        patch = mock.patch.object(tour_tool, "SWAP", Path(tempfile.mkdtemp(prefix="input_tests_")) / "swap")
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(shutil.rmtree, str(tour_tool.SWAP.parent), True)

    def wait(self, console, hours=1.0, reason=lambda: None):
        lines = []
        tour_tool.wait_for_input(console, lines.append, reason, hours * 3600.0)
        return lines

    def test_real_screens(self):
        self.assertTrue(tour_tool.dimmed(cv2.imread(str(FIXTURES / "dim_map.jpg"))), "11/30 06:35 の主画面（地図・入力が届かず暗い）")
        for path in sorted(FIXTURES.glob("fan_*.png")) + sorted(FIXTURES.glob("prompt_*.jpg")):
            image = cv2.imread(str(path))
            if image.shape[1] >= 640:
                self.assertFalse(tour_tool.dimmed(image), path.name)

    def test_input_that_arrives(self):
        console = self.Console()
        self.assertEqual([self.wait(console), console.names], [[], ["L"]])
        console = self.Console(last=-900.0)                  # 暗いが、押せば戻る
        self.assertEqual([self.wait(console), console.names], [[], ["L"]])

    def test_waits_until_it_arrives(self):
        console = self.Console(lost_until=1500.0, last=-900.0)
        lines = self.wait(console)
        self.assertEqual([("届いていない" in lines[0]), len(lines), lines[-1]], [True, 4, "入力が届くようになったので続ける"], "10分ごとに知らせる")
        self.assertGreaterEqual(console.clock, 1500.0)
        self.assertLess(console.clock, 1500.0 + 2 * tour_tool.INPUT_WAIT)
        self.assertEqual(set(console.names), {"L"}, "L のほかは押さない")

    def test_stop_and_limit(self):
        console = self.Console(lost_until=9e9, last=-900.0)
        with self.assertRaisesRegex(RiftRoutes.StopRun, "停止の指示"):
            self.wait(console, reason=lambda: "停止の指示" if console.clock > 100 else None)
        with self.assertRaisesRegex(RiftRoutes.StopRun, "入力が届かない"):
            self.wait(self.Console(lost_until=9e9, last=-900.0), hours=0.1)

    def test_picture_that_is_gone(self):
        console = self.Console(broken_until=200.0)
        lines = self.wait(console)
        self.assertIn("映像を取得できない", lines[0])
        self.assertGreaterEqual(console.clock, 200.0)
        console = self.Console()
        with mock.patch.object(console, "press", side_effect=core.StopSurvey("実機ロックが有効になった")), \
                self.assertRaisesRegex(RiftRoutes.StopRun, "実機ロック"):
            self.wait(console)

    def test_port_that_is_being_opened_again(self):
        """シリアルを開き直している間（入力を送れない）は、少し待って続ける。戻らなければ外へ出す。"""
        for seconds, ok in ((30.0, True), (900.0, False)):
            console = self.Console(last=-900.0)
            press = console.press

            def closed(name, ms, console=console, press=press, seconds=seconds):
                if 20.0 <= console.clock < 20.0 + seconds:
                    raise survey_console.ConnectionLost("入力を送れない: HTTP 409（serial_closed）")
                press(name, ms)
            console.press = closed
            console.lost_until = 60.0
            if ok:
                self.assertEqual(self.wait(console)[-1], "入力が届くようになったので続ける")
            else:
                with self.assertRaises(survey_console.ConnectionLost):
                    self.wait(console)
                self.assertLess(console.clock, 20.0 + tour_tool.LOST_LIMIT + 3 * tour_tool.INPUT_WAIT)

    def test_short_cuts_are_not_added_up(self):
        """ときどき送れないだけなら、足し合わせて終わりにしない。"""
        console = self.Console(last=-900.0, lost_until=900.0)
        press, count = console.press, {"n": 0}

        def sometimes(name, ms):
            count["n"] += 1
            if count["n"] % 2:
                raise survey_console.ConnectionLost("入力を送れない")
            press(name, ms)
        console.press = sometimes
        self.assertEqual(self.wait(console)[-1], "入力が届くようになったので続ける")

    def test_swap_while_waiting(self):
        console = self.Console(lost_until=9e9, last=-900.0)
        tour_tool.SWAP.write_text("x", encoding="utf-8")
        with self.assertRaisesRegex(RiftRoutes.StopRun, tour_tool.SWAPPED):
            self.wait(console)

    def test_lost_input(self):
        def lost(console, wait, reason=lambda: None):
            return tour_tool.lost_input(console, lambda text: None, reason, 3600.0, wait)
        console = self.Console()
        dark = iter([True, False])
        with mock.patch.object(tour_tool, "dimmed", lambda frame: next(dark)):
            self.assertFalse(lost(console, 0.0), "暗転の1枚だけでは、入力が届いていないとみなさない")
        console = self.Console()
        self.assertEqual([lost(console, 0.0), console.names], [False, []], "待たない時は、今の画面だけで見る")
        self.assertTrue(lost(self.Console(last=-900.0), 0.0), "暗かった（届くようになっていても）")
        console = self.Console()
        self.assertFalse(lost(console, tour_tool.DIM_WAIT), "届いていれば暗くならない")
        self.assertGreaterEqual(console.clock, tour_tool.DIM_WAIT)
        console = self.Console(lost_until=1000.0)
        self.assertTrue(lost(console, tour_tool.DIM_WAIT))
        self.assertGreaterEqual(console.clock, 1000.0)
        self.assertFalse(lost(self.Console(last=-900.0), 100.0, lambda: "停止の指示"))


class ConsoleTests(unittest.TestCase):
    """入力を送れない時の分け方と、同時に2つ動かさないこと。"""

    class Failed(Exception):
        def __init__(self, error, status):
            super().__init__("HTTP {}".format(status))
            self.payload, self.status = {"error": error}, status

    def test_kinds_of_failure(self):
        for error, status, kind in (("serial_closed", 409, survey_console.ConnectionLost), ("no_controller", 503, survey_console.ConnectionLost),
                                    ("busy", 503, survey_console.ConnectionLost), ("timeout", 504, survey_console.ConnectionLost),
                                    ("cancelled", 409, survey_console.ConnectionLost), ("failed", 500, survey_console.ConnectionLost),
                                    ("disabled", 403, survey_console.ConnectionLost), ("gui_timeout", 504, survey_console.ConnectionLost),
                                    ("command_running", 409, core.StopSurvey), ("bad_token", 403, core.StopSurvey),
                                    ("foreign_window", 409, core.StopSurvey), ("bad_duration", 400, core.StopSurvey)):
            client = mock.Mock()
            client.post.side_effect = self.Failed(error, status)
            console = survey_console.BridgeConsole(client, Path("z:/no/such/file"), errors=(self.Failed,))
            with self.assertRaises(core.StopSurvey) as caught:
                console.press("L", 120)
            self.assertIs(type(caught.exception), kind, error)
            self.assertIn(error, str(caught.exception))
        client = mock.Mock()
        client.post.side_effect = OSError("切れた")
        console = survey_console.BridgeConsole(client, Path("z:/no/such/file"), errors=(self.Failed, OSError))
        with self.assertRaises(survey_console.ConnectionLost):
            console.press("L", 120)

    def test_only_one_at_a_time(self):
        place = Path(tempfile.mkdtemp(prefix="only_one_"))
        self.addCleanup(shutil.rmtree, str(place), True)
        first = survey_console.only_one(place / "sub" / "running.lock")
        self.assertIsNotNone(first)
        self.assertIsNone(survey_console.only_one(place / "sub" / "running.lock"), "動いている間は、もう1つ始めない")
        first.close()
        again = survey_console.only_one(place / "sub" / "running.lock")
        self.assertIsNotNone(again, "終われば、また始められる")
        again.close()


class RowTests(unittest.TestCase):
    """記録の1行。"""

    def test_row_after_a_cut_row(self):
        """前の行が途中で切れていても、次の行は読める。"""
        place = Path(tempfile.mkdtemp(prefix="row_tests_"))
        self.addCleanup(shutil.rmtree, str(place), True)
        path = place / "rows.jsonl"
        for number in (1, 2):
            make_registry.append_row(path, {"id": number, "text": "あ"})
        self.assertEqual([(r["id"], r["text"]) for r in make_registry.rows_of(path)], [(1, "あ"), (2, "あ")])
        self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 2, "空の行を作らない")
        with path.open("a", encoding="utf-8") as handle:
            handle.write('{"id": 3, "te')
        make_registry.append_row(path, {"id": 4, "text": "い"})
        self.assertEqual([r["id"] for r in make_registry.rows_of(path)], [1, 2, 4])


class LauncherTests(unittest.TestCase):
    """run_tour.py: 直した版で始め直す・落ちたら立て直す。"""

    def setUp(self):
        self.stop = Path(tempfile.mkdtemp(prefix="launcher_tests_")) / "stop"
        self.addCleanup(shutil.rmtree, str(self.stop.parent), True)
        patch = mock.patch.object(run_tour, "STOP", self.stop)
        patch.start()
        self.addCleanup(patch.stop)

    class Child:
        def __init__(self, code):
            self.code = code

        def wait(self):
            if isinstance(self.code, list):
                code = self.code.pop(0)
                if code is KeyboardInterrupt:
                    raise KeyboardInterrupt()
                return code
            return self.code

    def launch(self, codes, argv=("--hours", "2"), seconds=60.0, during=None):
        started, clock, waits, said, codes = [], [0.0], [], [], list(codes)

        def pause(wait):
            waits.append(wait)
            clock[0] += wait
            if during is not None:
                during()

        def start(command):
            started.append(command[2:])
            clock[0] += seconds
            return self.Child(codes.pop(0))
        code = run_tour.main(list(argv), start, lambda: clock[0], pause, lambda text, flush: said.append(text))
        return code, started, waits, said

    def test_ends(self):
        for code in (0, 2, 3):
            self.assertEqual(self.launch([code])[:2], (code, [["--hours", "2.00"]]))

    def test_swap(self):
        code, started, waits, _said = self.launch([75, 0], ("--now", "--hours", "2", "--forget", "20,51", "--only", "1"), 1800.0)
        self.assertEqual([code, waits], [0, []])
        self.assertEqual(started, [["--hours", "2.00", "--now", "--forget", "20,51", "--only", "1"], ["--hours", "1.50", "--again", "--only", "1"]],
                         "残りの時間で始め直す。最初の1回だけの指定は渡さない")
        self.assertEqual(run_tour.SWAP_CODE, tour_tool.SWAP_CODE)

    def test_crash(self):
        self.assertEqual(self.launch([1, 0])[0], 0)
        code, started, waits, said = self.launch([1] * 99, ("--hours", "24"))
        self.assertEqual([code, len(started)], [1, run_tour.CRASH_LIMIT + run_tour.CRASH_STOP + 1], "続けて落ちたら長く待って始め直し、それも続けば終わる")
        self.assertAlmostEqual(sum(waits), run_tour.CRASH_LIMIT * run_tour.CRASH_WAIT + run_tour.CRASH_STOP * run_tour.CRASH_SLOW)
        self.assertEqual(waits[:run_tour.CRASH_LIMIT], [run_tour.CRASH_WAIT] * run_tour.CRASH_LIMIT)
        code, started, _waits, _said = self.launch([1] * 6 + [0], ("--hours", "24"))
        self.assertEqual([code, len(started)], [0, 7], "直した版になれば、そのまま続く")
        code, started, waits, _said = self.launch([1] * 20, ("--hours", "12"), 3500.0)
        self.assertEqual(set(waits), {run_tour.CRASH_WAIT}, "1時間より前に落ちた回は数えない")
        self.assertGreater(len(started), run_tour.CRASH_LIMIT + 1)

    def test_connection_that_is_lost(self):
        """つながるまで待つ（長く動いた後に切れた時は、待つ長さを数え直す）。つながらないままなら終わる。"""
        self.assertEqual(run_tour.LOST_CODE, tour_tool.LOST_CODE)
        code, started, waits, _said = self.launch([76, 76, 0], seconds=1.0)
        self.assertEqual([code, len(started), waits], [0, 3, [run_tour.LOST_WAIT] * 2])
        code, started, _waits, said = self.launch([76] * 999, ("--hours", "9"), 1.0)
        self.assertEqual([code, said[-1]], [0, "時間の上限に近いので終わります。"], "つながらないままでも、時間の上限まで待つ")
        quick = run_tour.LOST_LIMIT / (run_tour.LOST_WAIT + 1.0)
        slow = (9 * 3600.0 - run_tour.LOST_LIMIT - 0.2 * 3600.0) / (run_tour.LOST_SLOW + 1.0)
        self.assertAlmostEqual(len(started), quick + slow, delta=4)
        self.assertGreater(slow, 200, "30分を過ぎても試す")
        code, started, waits, _said = self.launch([76] * 50, ("--hours", "9"), run_tour.LOST_RESET + 600.0)
        self.assertGreater(len(started), 30, "動いた後に切れるたびに、数え直す")
        self.assertLessEqual(len(waits), len(started), "数え直した後は、こまめに試す")

    def test_stop_is_seen_soon_while_waiting_slowly(self):
        """試す間隔が長い間も、停止の指示はすぐ見る。"""
        seen = []

        def during():
            seen.append(1)
            if len(seen) == 204:                          # 長い間隔で待っている途中
                self.stop.write_text("x", encoding="utf-8")
        code, started, waits, said = self.launch([76] * 999, ("--hours", "9"), 1.0, during)
        self.assertEqual([code, len(waits), said[-1]], [0, 204, "停止の指示があるので終わります。"])
        self.assertTrue(all(w <= run_tour.LOST_WAIT for w in waits))
        self.assertLess(len(started), 140)
        seen.clear()
        self.stop.unlink()

        def soon():
            seen.append(1)
            if len(seen) == run_tour.CRASH_LIMIT + 2:     # 落ちることが続いて、長く待っている途中
                self.stop.write_text("x", encoding="utf-8")
        code, started, waits, _said = self.launch([1] * 9, ("--hours", "9"), 1.0, soon)
        self.assertEqual([code, len(waits), len(started)], [0, run_tour.CRASH_LIMIT + 2, run_tour.CRASH_LIMIT + 1])

    def test_waiting_is_not_longer_than_asked(self):
        clock, waits = [0.0], []

        def pause(wait):
            waits.append(wait)
            clock[0] += wait
        run_tour.rest_for(50.0, lambda: clock[0], pause)
        self.assertEqual(waits, [20.0, 20.0, 10.0])

    def test_stop_request_between_runs(self):
        """落ちた後・始め直しを待つ間に止める指示が出たら、始め直さない。"""
        for code in (1, 75, 76):
            self.stop.unlink(missing_ok=True)
            result, started, _waits, _said = self.launch([code, 0], during=lambda: self.stop.write_text("x", encoding="utf-8"))
            if code == 75:                               # 待たずに始め直す。終わる前に出ていた指示は見る
                self.assertEqual([result, len(started)], [0, 2])
                self.stop.write_text("x", encoding="utf-8")
                self.assertEqual(len(self.launch([75, 0])[1]), 1)
            else:
                self.assertEqual([result, len(started)], [0, 1], code)

    def test_short_time_still_starts_once(self):
        self.assertEqual(self.launch([0], ("--hours", "0.1"))[1], [["--hours", "0.10"]])

    def test_ctrl_c(self):
        code, started, _waits, _said = self.launch([[KeyboardInterrupt, 0]])
        self.assertEqual([code, len(started)], [130, 1], "子の片付けを待って、始め直さない")

    def test_time_is_up(self):
        code, started, _waits, _said = self.launch([75, 75, 75], ("--hours", "2"), 3600.0)
        self.assertEqual([code, len(started)], [0, 2])


class MainTests(unittest.TestCase):
    """起動ファイル（fixed_tour・teach_fixed・replay_registered の main）。実機・記録の部分は置き換える。"""

    class Console(base.World):
        def __init__(self, *args, **kwargs):
            super().__init__()

    class Survey:
        zone_points = frozenset()                         # ワイルドゾーンの中と、ゾーン内として外した地点（F113）。無し

        def __init__(self, *args, **kwargs):
            self.origins, self.points = {"QUASAR": {"dx": 0.0, "dy": 0.0}}, []
            self.road = mock.Mock(danger=np.zeros((10, 10), bool), roof_danger=np.zeros((10, 10), bool))
            self.assists = {6: {"elevator": [1, 2]}, 7: {"via": [[1, 2]]}, 8: {"elevator": [3, 4]}, 9: {"elevator": [5, 6]}, 12: {"again": True}}
            self.rows = [{"id": 8, "outcome": "donut_select"}, {"id": 9, "outcome": "above"}]

        def survey_target(self, index):
            return {"outcome": "above", "origin": "QUASAR"}

        def use_lines(self, index=None):
            self.lines_for = getattr(self, "lines_for", []) + [index]

        def map_position(self):
            return (0.0, 0.0)

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="main_tests_"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.data = self.dir / "data"                                    # 本物の破棄の一覧（F107）に頼らない。破棄なしから始める
        self.data.mkdir()
        (self.data / "discarded.json").write_text(json.dumps({"points": {}}), encoding="utf-8")
        patch = mock.patch.object(make_registry, "DATA", self.data)
        patch.start()
        self.addCleanup(patch.stop)
        self.made = []
        import pokecon_ctl
        import survey_console
        for patch in (mock.patch.object(pokecon_ctl, "choose_target", lambda args: {"pid": 1, "profile": "default"}), mock.patch.object(pokecon_ctl, "Client", lambda *a, **k: None),
                      mock.patch.object(survey_console, "BridgeConsole", self.Console), mock.patch.object(core, "Survey", self.Survey),
                      mock.patch.object(make_registry, "main", lambda argv: self.made.append(1) or 0),
                      mock.patch.object(replay_registered, "PLACE", self.dir / "replay"),
                      mock.patch.object(teach, "read_moves", lambda: {"points": {}, "failed": {}, "cameras": {}}),
                      mock.patch.object(teach, "write_moves", lambda table: None), mock.patch.object(teach, "sources", lambda: {}),
                      mock.patch.object(teach, "known_cameras", lambda table, rows: {}),
                      mock.patch.object(tour_tool, "EXTRA_TRIES", 0),
                      mock.patch.object(tour_tool, "dimmed", lambda frame: False), mock.patch.object(tour_tool, "SWAP", self.dir / "swap"), mock.patch.object(tour_tool, "BY_HAND", self.dir / "by_hand.json"),
                      mock.patch.object(tour_tool, "RUNNING", self.dir / "running"), mock.patch.object(teach, "RUNNING", self.dir / "running"),
                      mock.patch.object(replay_registered, "RUNNING", self.dir / "running"),
                      mock.patch.object(RiftRoutes, "load", lambda path=None: []), mock.patch("builtins.print")):
            patch.start()
            self.addCleanup(patch.stop)
        self.lock, self.stop = self.dir / "lock", self.dir / "stop"
        for module in (tour_tool, teach, replay_registered):
            for name, path in (("LOCK", self.lock), ("STOP", self.stop)):
                patch = mock.patch.object(module, name, path)
                patch.start()
                self.addCleanup(patch.stop)

    TOOLS = (tour_tool, teach, replay_registered)

    def test_locked_console_is_not_touched(self):
        self.lock.write_text("x", encoding="utf-8")
        with mock.patch.object(self.Console, "neutral", side_effect=AssertionError("触った")):
            for tool in self.TOOLS:
                self.assertEqual(tool.main([]), 3)

    def test_runs_and_makes_the_registry(self):
        for tool in self.TOOLS:
            self.made.clear()
            self.assertEqual(tool.main(["--hours", "0.1"]), 0)
            self.assertTrue(self.made, tool.__name__)

    def test_discarded_points_are_dropped_from_the_registry_read_at_start(self):
        """入れ替えの直後は、前の版が書いた登録（破棄した地点も入っている）を読む。起動した時に外してから回る（F107）。
        調査の動きで試す「まだ届いていない地点」（extras）にも入れない（届いた記録に頼らない）。
        破棄の一覧が無い・読めない時は、回らず、L も押さず、登録も書き直さずに、終了コード 2 で終わる（run_tour.py は始め直さずに終わる）。"""
        path = self.data / "discarded.json"
        path.write_text(json.dumps({"points": {"12": {"why": "見つかる"}, "6": {"why": "見つかる"}}}), encoding="utf-8")
        seen, woke = [], []
        with mock.patch.object(RiftRoutes, "load", lambda path=None: [base.entry(3, moves=None), base.entry(12, moves=None)]), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, *args, **kwargs: seen.append(([p["id"] for p in tour.runner.points], tour.extras)) or "指定の朝の回数まで行った"), \
                mock.patch.object(tour_tool, "wait_for_input", lambda *args: woke.append(1)):
            self.assertEqual(tour_tool.main(["--hours", "0.1"]), 0)
            self.assertEqual(seen, [([3], [9])], "#12 は登録からも、まだ届いていない地点（again）からも外す。#6（エレベーター）も")
            made, pressed = len(self.made), len(woke)
            self.assertEqual([made > 0, pressed > 0], [True, True], "読めた時は、回る前に L で起こし、終わりに登録を書き直す")
            for broken in (None, "{"):
                if broken is None:
                    path.unlink()                                          # 一覧が無い
                else:
                    path.write_text(broken, encoding="utf-8")
                self.assertEqual(tour_tool.main(["--hours", "0.1"]), tour_tool.DATA_CODE, broken)
            self.assertEqual(len(seen), 1, "読めない時は回らない")
            self.assertEqual([len(self.made), len(woke)], [made, pressed], "読めない時は、L も押さず、登録も書き直さない（前の版の登録のまま）")
        self.assertEqual(tour_tool.DATA_CODE, 2)

    def test_stretches_of_discarded_points_are_not_used(self):
        """破棄した地点（F107）の固定移動の道は、何にも当たらず安定していても、ほかの地点の道（trails）に使わない。"""
        seen = []
        for listed in ({}, {"12": {"why": "見つかる"}}):
            table = {"points": {"1": moves(moves=[[90.0, 900, True, 90.0, 10.0]]), "12": moves(moves=[[0.0, 900, True, 0.0, 8.0]])}, "failed": {}, "cameras": {}}
            (self.data / "discarded.json").write_text(json.dumps({"points": listed}), encoding="utf-8")
            with mock.patch.object(teach, "read_moves", lambda table=table: table), \
                    mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: seen.append(sorted(tuple(round(v) for p in edge for v in p) for edge in tour.teacher.trails.edges)) or "終わり"):
                tour_tool.main([])
        self.assertEqual(seen, [[(0, 0, 0, 8), (0, 0, 10, 0)], [(0, 0, 10, 0)]])

    def test_registry_is_made_even_when_it_breaks(self):
        """想定外の例外で終わる時も、そこまでの結果を登録データへ入れる。"""
        with mock.patch.object(tour_tool.Tour, "run", side_effect=ValueError("x")), self.assertRaises(ValueError):
            tour_tool.main([])
        self.assertTrue(self.made)
        with mock.patch.object(tour_tool.Tour, "run", side_effect=KeyboardInterrupt()):
            self.assertEqual(tour_tool.main([]), 0)

    def test_temporary_failures_are_tried_again_after_a_restart(self):
        """移動できない・見つかったなど一時的な理由で決められなかった地点は、起動し直したらまた試す。道が無い地点は試さない。"""
        table = {"points": {}, "failed": {"1": {"why": "見つかった"}, "2": {"why": "地図で位置を読めない", "temporary": 3},
                                          "3": {"why": "進めない (1, 2) / 地図で位置を読めない"}}, "cameras": {}}
        seen = {}

        def run(tour, mornings, now):
            seen.update({i: tour.teachable(i) for i in (1, 2, 3)})
            return "終わり"
        with mock.patch.object(teach, "read_moves", lambda: table), mock.patch.object(tour_tool.Tour, "run", run):
            tour_tool.main([])
        self.assertEqual(seen, {1: True, 2: True, 3: False})

    def test_search_is_kept_in_the_table(self):
        """まわりを探してよいかを、始める時と、表に書くたびに入れる。変わらなければ、始める時には書かない。"""
        table, written = {"points": {"1": moves()}, "failed": {}, "cameras": {}}, []

        def run(tour, mornings, now):
            written.append(("run", len(written)))
            tour.table["points"]["2"] = moves()
            tour.write(tour.table)
            return "終わり"
        with mock.patch.object(teach, "read_moves", lambda: table), mock.patch.object(tour_tool.Tour, "run", run), \
                mock.patch.object(teach, "search_allowed", lambda safety, item: 1), \
                mock.patch.object(teach, "write_moves", lambda t: written.append(sorted((k, v["search"]) for k, v in t["points"].items()))):
            tour_tool.main([])
            self.assertEqual(written, [[("1", 1)], ("run", 1), [("1", 1), ("2", 1)]])
            del written[:]
            table["points"].pop("2")
            tour_tool.main([])
        self.assertEqual(written, [("run", 0), [("1", 1), ("2", 1)]])

    def test_points_whose_lines_were_drawn_by_hand_are_taught_again(self):
        """人が決めた道の中身が変わった地点だけを教え直す。ゾーンの近くを通る道・知らない移動スポットの道は使わない。"""
        path = self.dir / "fixed_lines.json"
        item = {"lines": [["QUASAR", [[1, 2], [3, 4.5]]], ["NO_SUCH", [[1, 2]]]], "facing": 162, "why": "x", "close": [[-25, 3000], [180.5, 725]]}
        path.write_text(json.dumps({"points": {"1": item, "2": dict(item, lines=[["QUASAR", [[900, 900]]]]), "3": item, "4": item, "6": item}}), encoding="utf-8")
        mark = tour_tool.read_by_hand(path)[1]["mark"]
        self.assertNotEqual(mark, tour_tool.read_by_hand(path)[2]["mark"])
        self.assertEqual(tour_tool.read_by_hand(path)[1]["close"], [(-25.0, 3000), (180.5, 725)])
        other = self.dir / "other.json"
        for change, same in (({"why": "説明を直した"}, True), ({"pitch": -1}, False), ({"facing": 10}, False), ({"close": []}, False)):
            other.write_text(json.dumps({"points": {"1": dict(item, **change)}}), encoding="utf-8")
            self.assertEqual(tour_tool.read_by_hand(other)[1]["mark"] == mark, same, "説明文（why）を直しただけでは、教え直さない")
        former = zlib.crc32(json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8"))       # 前の版が付けた、説明文も入れた印
        self.assertNotEqual(former, mark)
        for tried, fresh in ((former, set()), (mark, set()), (mark + 1, {1}), (None, {1})):
            other.write_text(json.dumps({"points": {"1": item}}), encoding="utf-8")
            self.assertEqual(tour_tool.new_ways(tour_tool.read_by_hand(other), {"failed": {}, "by_hand": {"1": tried}}), fresh)
        plain = self.dir / "plain.json"
        plain.write_text(json.dumps({"points": {"1": {"lines": []}}}), encoding="utf-8")
        self.assertEqual([tour_tool.read_by_hand(plain)[1]["close"], tour_tool.read_by_hand(plain)[1]["facing"], tour_tool.read_by_hand(plain)[1]["ground"]], [[], None, False])
        self.assertEqual(tour_tool.read_by_hand(plain)[1]["pitch"], 0)
        plain.write_text(json.dumps({"points": {"1": {"lines": [], "ground": True, "pitch": -1}}}), encoding="utf-8")
        self.assertEqual([tour_tool.read_by_hand(plain)[1][k] for k in ("ground", "pitch", "drop")], [True, -1, False])
        for close, drop in (([[90, 500]], True), ([], False), (None, False)):      # 飛び降りるのは、壁に当てる押し（close）の始め。無ければ書き間違い
            plain.write_text(json.dumps({"points": {"1": {"lines": [], "drop": True, "close": close}}}), encoding="utf-8")
            self.assertIs(tour_tool.read_by_hand(plain)[1]["drop"], drop)
        table, seen = {"points": {"1": moves(), "2": moves(), "3": moves(), "5": moves(), "6": moves()}, "failed": {str(i): {"why": "進めない"} for i in (2, 3, 4, 7)}, "cameras": {},
                       "by_hand": {"3": mark, "6": mark + 1}}, []

        def run(tour, mornings, now):
            seen.append((sorted(tour.by_hand), sorted(tour.relearn), tour.by_hand[1]["lines"], tour.by_hand[1]["facing"]))
            self.assertEqual(sorted(tour.table["failed"]), ["2", "3", "7"], "新しい道を決めた地点（4）だけ、前に決められなかった記録を消す（使えない道・試した道・道が無い地点は残す）")
            self.assertEqual([tour.teachable(4), tour.teachable(7)], [True, False])
            return "終わり"
        with mock.patch.object(tour_tool, "BY_HAND", path), mock.patch.object(teach, "read_moves", lambda: table), mock.patch.object(tour_tool.Tour, "run", run), \
                mock.patch.object(teach.Safety, "path", lambda safety, start, line: 0.0 if line[0][0] > 500 else 50.0):
            tour_tool.main(["--forget", "5,9"])
        self.assertEqual(seen, [([1, 3, 4, 6], [1, 5, 6], [("QUASAR", [(1.0, 2.0), (3.0, 4.5)])], 162)])
        self.assertEqual(tour_tool.read_by_hand(self.dir / "no.json"), {})

    def test_lines_to_the_foot_of_an_elevator(self):
        """エレベーターの足元までの道は、近い移動スポットから短い順に。ゾーンの近くを通る道・遠い移動スポットは使わない。"""
        near = {"A": {"dx": 30.0, "dy": 0.0}, "B": {"dx": 10.0, "dy": 0.0}, "C": {"dx": 20.0, "dy": 0.0}, "D": {"dx": 900.0, "dy": 0.0}, "E": {"dx": 5.0, "dy": 0.0}}
        for spots, want in ((near, ["C", "A"]), (dict(near, F={"dx": 40.0, "dy": 0.0}, G={"dx": 50.0, "dy": 0.0}), ["C", "A", "F"])):
            self.check_lift_lines(spots, want)

    def check_lift_lines(self, spots, want):

        class Survey(self.Survey):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.origins = dict(spots)
                self.road.snap, self.road.world = (lambda x, y, r: (4, 5) if x < 50 else None), (lambda *cell: (1.0, 2.0))
                self.assists[10] = {"elevator": [77, 2]}
        seen = []

        def line(survey, point, origin, row):
            return None if row["origin"] == "B" else [(point["dx"], point["dy"])]
        with mock.patch.object(core, "Survey", Survey), mock.patch.object(teach, "roomy_line", line), \
                mock.patch.object(teach.Safety, "path", lambda safety, start, way: 0.0 if start[0] == 5.0 else 50.0), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: seen.append((tour.lift_lines(6), tour.lift_lines(7), tour.lift_lines(10),
                                                                                                 tour.teacher.headings is not None)) or "終わり"):
            tour_tool.main([])
        self.assertEqual(seen, [([(name, [(1.0, 2.0)]) for name in want], [], [], True)])

    def test_elevator_points_not_reached_yet(self):
        """エレベーターの補助がある地点のうち、まだ届いていないものを、残りの時間に試す対象にする。"""
        seen, looked = [], []
        with mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: seen.append((tour.extras, tour.explore(6), tour.explore.survey.headings())) or "終わり"), \
                mock.patch.object(tour_tool, "around", lambda console, path, read_position: looked.append((path.name, type(console).__name__, callable(read_position)))), \
                mock.patch.object(tour_tool, "view_headings", lambda console: ("視点", type(console).__name__)):
            tour_tool.main([])
        self.assertEqual(seen, [([6, 9, 12], {"outcome": "above", "origin": "QUASAR"}, ("視点", "Console"))],
                         "エレベーターの地点と、見直してもう一度試す地点（again）。屋上の経由点を歩くために、視点の向きを読む関数を渡す")
        self.assertEqual(looked, [("6_extra.png", "Console", True)], "届かなかった所で、まわり一周の画面を残す")

    def test_points_inside_zones_are_not_tried(self):
        """ワイルドゾーンの中の地点と、境のうちゾーン内として外した地点（調査の zone_points。F113・12/4 ユーザー「6か所とも外す」）は、
        補助に again・エレベーターがあっても、調査の動きで試す「まだ届いていない地点」（extras）に入れない。ほかの地点はそのまま。"""
        seen = []
        for zone in (frozenset(), frozenset({12}), frozenset({6, 9})):
            with mock.patch.object(self.Survey, "zone_points", zone), \
                    mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: seen.append(tour.extras) or "終わり"):
                tour_tool.main([])
        self.assertEqual(seen, [[6, 9, 12], [6, 9], [12]])

    def test_no_look_around_when_reached_or_interrupted(self):
        """届いた時・見つかった時・会話・夜では、まわりの画面を残さない（視点を回さない）。移動先を決められず、ワープしていない時も残さない。"""
        for outcome, origin, count in (("donut_select", "QUASAR", 0), ("spotted", "QUASAR", 0), ("event", "QUASAR", 0), ("night", "QUASAR", 0), ("blocked", "QUASAR", 1),
                                       ("star_lost", "QUASAR", 1), ("no_route", "QUASAR", 1), ("no_route", None, 0)):
            class Survey(self.Survey):
                def survey_target(self, index, outcome=outcome, origin=origin):
                    return {"outcome": outcome, "origin": origin}
            looked = []
            with mock.patch.object(core, "Survey", Survey), mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: tour.explore(6) and "終わり"), \
                    mock.patch.object(tour_tool, "around", lambda *args: looked.append(args)), mock.patch.object(tour_tool, "view_headings", lambda console: None):
                tour_tool.main([])
            self.assertEqual(len(looked), count, outcome)

    def test_parts_for_roofs_are_given(self):
        """調査プログラムの寄せで歩いた分を足す入力先・屋上の経由点・視点の向きを読む関数を、教える側と寄せる側に渡す。"""
        class Survey(self.Survey):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.assists[6]["roof"] = [[1.0, 2.0], [3.0, 4.0]]
                self.assists[6]["top"] = [[5.0, 6.0]]
                self.assists[6]["ladder"] = 85
                self.console = args[0]
        seen = []

        def run(tour, mornings, now):
            teacher = tour.teacher
            seen.append((type(teacher.trace()).__name__, teacher.trace()._runner is tour.runner, teacher.roof_lines, teacher.survey.headings(), teacher.top_lines, tour.ladders))
            return "終わり"
        with mock.patch.object(core, "Survey", Survey), mock.patch.object(tour_tool.Tour, "run", run), \
                mock.patch.object(tour_tool, "view_headings", lambda console: ("視点", type(console).__name__)):
            tour_tool.main([])
        self.assertEqual(seen, [("Traced", True, {6: [[1.0, 2.0], [3.0, 4.0]]}, ("視点", "Console"), {6: [[5.0, 6.0]]}, {6})])

    def test_way_that_was_given_up_is_not_taught_after_a_restart(self):
        """使い切った道（given_up）は、起動し直しても、固定移動の無い地点で教えない。道を直せば、また教える。ほかの一時的な理由の地点は、今までどおりまた試す。"""
        for close, taught in (([[90, 500]], False), ([[90, 600]], True)):
            tour_tool.BY_HAND.write_text(json.dumps({"points": {"1": {"lines": [["QUASAR", [[1, 2]]]], "close": [[90, 500]]}}}), encoding="utf-8")
            mark = tour_tool.read_by_hand(tour_tool.BY_HAND)[1]["mark"]
            tour_tool.BY_HAND.write_text(json.dumps({"points": {"1": {"lines": [["QUASAR", [[1, 2]]]], "close": close}}}), encoding="utf-8")
            table = {"points": {}, "failed": {"1": {"why": teach.BUMPED, "given_up": True}, "2": {"why": "x", "temporary": 5}, "3": {"why": teach.BUMPED, "given_up": True}}, "cameras": {}, "by_hand": {"1": mark}}
            seen = []
            with mock.patch.object(teach, "read_moves", lambda table=table: table), mock.patch.object(teach.Safety, "path", lambda safety, start, way: 50.0), \
                    mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now, seen=seen: seen.append((tour.teachable(1), tour.teachable(2), tour.teachable(3))) or "終わり"):
                tour_tool.main([])
            self.assertEqual(seen, [(taught, True, True)], "人が決めた道を消した地点（3）は、ほかの道で、今までどおりまた試す {}".format(close))

    def test_forget(self):
        """--forget の地点は、今の固定移動を使わずに教え直す（ほかは残す）。決まるまで、表からは消さない。"""
        table, left = {"points": {"1": moves(), "2": moves()}, "failed": {"1": {"why": "進めない"}}, "cameras": {}}, []
        with mock.patch.object(teach, "read_moves", lambda: table), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: left.append(
                    (sorted(table["points"]), sorted(table["failed"]), tour.relearn, tour.moves_of(1), bool(tour.moves_of(2)))) or "終わり"):
            tour_tool.main(["--forget", "1,9"])
        self.assertEqual(left, [(["1", "2"], [], {1}, None, True)])

    def test_moves_kept_by_a_crashed_run_are_put_back(self):
        """前の実行が、教え直した入力の確かめの途中で落ちていた時は、始める時に前の固定移動へ戻し、その道をまた試す。"""
        path = self.dir / "fixed_lines.json"
        path.write_text(json.dumps({"points": {"1": {"lines": [["QUASAR", [[1, 2]]]], "close": [[90, 500]]}}}), encoding="utf-8")
        mark = tour_tool.read_by_hand(path)[1]["mark"]
        table = {"points": {"1": moves("new", search=0), "2": moves("two", search=0)}, "failed": {}, "cameras": {}, "by_hand": {"1": mark}, "kept": {"1": moves("old", donut="donut_select", search=0)}}
        seen, written = [], []
        with mock.patch.object(teach, "read_moves", lambda: table), mock.patch.object(tour_tool, "BY_HAND", path), \
                mock.patch.object(teach, "write_moves", lambda t: written.append(json.loads(json.dumps(t)))), \
                mock.patch.object(teach.Safety, "path", lambda safety, start, way: 50.0), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: seen.append((table["points"]["1"]["taught"], tour.relearn, "kept" in table, len(written))) or "終わり"):
            tour_tool.main([])
        self.assertEqual(seen, [("old", {1}, False, 1)], "始める前に、表にも書く")
        self.assertEqual([written[0]["points"]["1"]["taught"], "kept" in written[0], written[0]["points"]["2"]["taught"]], ["old", False, "two"])

    def test_stretches_of_decided_moves_are_used(self):
        """決まった固定移動のうち、何にも当たらず安定した道の区間だけを、ほかの地点の道にも使う。"""
        leg = [[90.0, 900, True, 90.0, 10.0], [0.0, 900, True, 0.0, 8.0]]
        table = {"points": {"1": moves(moves=leg), "2": moves(moves=leg, touches=1), "3": moves(moves=leg, stability=0.8), "4": moves(), "5": moves(moves=leg, closed=True)},
                 "failed": {}, "cameras": {}}
        table["points"]["6"] = moves(moves=leg)                          # 人が「壁に当てて終える」と決めた地点（前の版の記録で、印が無い）
        path = self.dir / "fixed_lines.json"
        path.write_text(json.dumps({"points": {"6": {"lines": [], "close": [[90, 500]], "drop": True}, "1": {"lines": []}}}), encoding="utf-8")
        seen, drops = [], []
        with mock.patch.object(teach, "read_moves", lambda: table), mock.patch.object(tour_tool, "BY_HAND", path), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: seen.extend(tour.teacher.trails.edges) or drops.append((tour.drops, tour.by_hand)) or "終わり"):
            tour_tool.main([])
        self.assertEqual(drops, [({6}, {})], "道が使えなくても、飛び降りる地点だと分かる")
        self.assertEqual([tuple(round(v) for p in edge for v in p) for edge in seen], [(0, 0, 10, 0), (10, 0, 10, 8)])

    def test_stop_request_from_the_run_before_is_cleared(self):
        for tool in self.TOOLS:
            self.stop.write_text("x", encoding="utf-8")
            os.utime(str(self.stop), (1.0, 1.0))
            tool.main(["--hours", "0.1"])
            self.assertFalse(self.stop.exists(), tool.__name__)

    def test_request_placed_while_starting_is_kept(self):
        """この版を読み込んだ後に置かれた停止・入れ替えの指示は、起動の途中で消さない。"""
        for flag in (self.stop, tour_tool.SWAP):
            flag.write_text("x", encoding="utf-8")
        seen = []
        with mock.patch.object(tour_tool, "wait_for_input", lambda console, log, should_stop, until: seen.append(should_stop())), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: seen.append(bool(tour.swap())) or "終わり"):
            tour_tool.main([])
        self.assertEqual(seen, ["停止の指示", True])
        self.assertTrue(self.stop.exists() and tour_tool.SWAP.exists())
        self.stop.unlink()
        os.utime(str(tour_tool.SWAP), (1.0, 1.0))
        tour_tool.main(["--again"])
        self.assertFalse(tour_tool.SWAP.exists(), "入れ替えた後は、その指示を消す")

    def test_connects_to_the_same_pokecon_again(self):
        """始め直した時は、最初につないだ profile の PokeCon にだけつなぐ（pid は、開き直すと変わる）。"""
        import pokecon_ctl
        asked = []

        def choose(args):
            asked.append((args.pid, args.profile))
            return {"pid": 7, "profile": "main"}
        with mock.patch.object(pokecon_ctl, "choose_target", choose), mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: "終わり"):
            tour_tool.main(["--pid", "7"])
            tour_tool.main(["--pid", "7", "--again"])
            tour_tool.main(["--profile", "other"])
            for text in ("壊れた", "[1]"):
                (self.dir / "replay" / "target.json").write_text(text, encoding="utf-8")
                tour_tool.main(["--again"])
        self.assertEqual(asked, [("7", None), (None, "main"), (None, "other"), (None, None), (None, None)])

    def test_failed_registry_does_not_change_the_exit_code(self):
        """登録データを作れない時も、入れ替え・つなぎ直しの終了コードで知らせる。"""
        with mock.patch.object(make_registry, "main", side_effect=ValueError("x")):
            with mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: tour_tool.SWAPPED):
                self.assertEqual(tour_tool.main([]), tour_tool.SWAP_CODE)
            with mock.patch.object(tour_tool.Tour, "run", side_effect=survey_console.ConnectionLost("x")):
                self.assertEqual(tour_tool.main([]), tour_tool.LOST_CODE)

    def test_registry_that_is_being_read_is_written_again(self):
        """登録データが読まれている瞬間は置き換えられない。少し待ってやり直す。"""
        output, real, fails = self.dir / "reached_rifts.json", os.replace, [2]

        def replace(source, target):
            if fails[0]:
                fails[0] -= 1
                raise PermissionError("使用中")
            real(source, target)
        with mock.patch.object(make_registry, "main", REAL_MAIN), mock.patch.object(make_registry.os, "replace", replace), \
                mock.patch.object(make_registry.time, "sleep"), \
                mock.patch.object(make_registry, "build", lambda: {"reached_points": 0, "with_moves": 0, "donut_by_moves": 0, "counts": {}, "points": []}):
            self.assertEqual(make_registry.main(["--output", str(output)]), 0)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["points"], [])

    def test_parts_given_to_the_tour_work(self):
        """main が渡す部品（道を作る・引き直す・回数・位置の確かめ）を、そのまま呼ぶ。"""
        called = {}

        def run(tour, mornings, now):
            called["history"] = tour.history()
            called["lines"] = tour.make_lines({"dx": 1.0, "dy": 2.0}, {"origin": "QUASAR"})
            called["replan"] = tour.make_replan({"dx": 1.0, "dy": 2.0}, {"origin": "QUASAR"}, "QUASAR", [])
            called["find"] = tour.find(1, moves())
            tour.use_lines(5)
            called["walls"] = tour.use_lines.__self__.lines_for
            tour.refresh()
            return "終わり"
        with mock.patch.object(tour_tool.Tour, "run", run), mock.patch.object(teach, "lines_for", lambda *args: ["道"]), \
                mock.patch.object(teach, "roomy_line", lambda *args: [(1.0, 1.0)]), mock.patch.object(teach.Safety, "path", lambda *args: 99.0), \
                mock.patch.object(tour_tool, "locate", lambda survey, runner, index, item, on_a: on_a("画面") or ("donut_select", index, item["taught"])),                 mock.patch.object(cv2, "imwrite") as saved:
            tour_tool.main([])
        self.assertEqual(called, {"history": {}, "lines": ["道"], "replan": [(1.0, 1.0)], "find": ("donut_select", 1, "t1"), "walls": [5]})
        self.assertEqual([(Path(c[0][0]).name, c[0][1]) for c in saved.call_args_list], [("1_A.png", "画面")], "寄せで A が出た時の画面を残す")

    def test_steps_of_a_round_search_are_not_counted_as_forward(self):
        """まわりを一周して届いた回の歩数は、前へ出た歩数に数えない（前へ出てよい歩数を増やしてしまう。12/1 確認役）。"""
        row = {"id": 1, "outcome": "donut_select", "taught": "t1", "way": RiftRoutes.PROCEDURE, "nudges": 2, "scene": "forward"}
        rows = [row, dict(row, nudges=14, scene="search", ring=8), dict(row, nudges=3, scene="search"), dict(row, nudges=0, scene="arrived"),
                dict(row, nudges=RiftRoutes.NUDGES + 1, scene="search"), dict(row, nudges=RiftRoutes.NUDGES, scene="search"), dict(row, nudges=5, scene="search", ring=3),
                dict(row, nudges=6, outcome="no_prompt"), dict(row, nudges=5, taught="t0")]
        info = make_registry.replay_counts(rows, {1: "t1"})[1]
        self.assertEqual([info["nudges"], info["ahead"]], [[2, 14, 3, 0, RiftRoutes.NUDGES + 1, RiftRoutes.NUDGES, 5], [2, 3, 0, RiftRoutes.NUDGES]],
                         "視点を回しただけで届いた回（ring が無い）は、前へ出た歩数に数える。前の版の行（ring が無い）で一周した回は、歩数で分かる")

    def test_walls_are_avoided_when_teaching_alone(self):
        """teach_fixed を単体で動かす時も、手当てのある地点へ行く道だけ、地図の濃い線（壁・柵）を避ける。"""
        seen = []

        def run_teaching(teacher, todo, points, rows, table, make_lines, write, log, make_replan=None):
            seen.extend([make_lines({"dx": 1.0, "dy": 2.0}, {"id": 5, "origin": "QUASAR"}), list(teacher.survey.lines_for)])
            return "終わり"
        with mock.patch.object(teach, "run_teaching", run_teaching), mock.patch.object(teach, "lines_for", lambda *args: ["道"]):
            teach.main([])
        self.assertEqual(seen, [["道"], [5]])

    def test_steps_forward_are_reduced_at_the_start(self):
        """始める時に、新しい塗り分けと届いた回の歩数で、前へ出てよい歩数を数え直し、変えた地点を表に書く（無ければ書かない）。"""
        rows = [{"id": 91, "outcome": "donut_select", "taught": "t1", "way": RiftRoutes.PROCEDURE, "nudges": 2}]
        counts = []
        for fewer in ([91], []):
            table, saved, seen = {"points": {"91": moves("t1")}, "failed": {}, "cameras": {}}, [], []
            with mock.patch.object(teach, "read_moves", lambda: table), mock.patch.object(teach, "write_moves", saved.append), \
                    mock.patch.object(teach, "limit_nudges", lambda t, teacher, done: seen.append((t is table, isinstance(teacher, teach.Teacher), done[91]["ahead"])) or fewer), \
                    mock.patch.object(make_registry, "rows_of", lambda path: rows), mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: "終わり"):
                tour_tool.main([])
            self.assertEqual(seen, [(True, True, [2])], "届いた回の記録を渡す")
            self.assertTrue(all(item is table for item in saved))
            counts.append(len(saved))
        self.assertEqual(counts[0] - counts[1], 1, "変えた時だけ、その分を書く")

    def test_results_are_written(self):
        """1回ごとに results.jsonl へ書き、届かない回は画面を残す。"""
        def run(tour, mornings, now):
            for outcome in ("donut_select", "no_prompt"):
                tour.record({"id": 1, "x": 0.0, "y": 0.0, "taught": "t"}, {"id": 1, "outcome": outcome, "way": RiftRoutes.PROCEDURE})
            return "終わり"
        with mock.patch.object(tour_tool.Tour, "run", run), mock.patch.object(cv2, "imwrite") as saved, \
                mock.patch.object(cv2, "resize", lambda frame, size: frame), mock.patch.object(tour_tool, "around", lambda console, path, read: cv2.imwrite(str(path), None)):
            tour_tool.main([])
        rows = make_registry.rows_of(self.dir / "replay" / "results.jsonl")
        self.assertEqual([(r["outcome"], r["way"]) for r in rows], [("donut_select", RiftRoutes.PROCEDURE), ("no_prompt", RiftRoutes.PROCEDURE)])
        self.assertEqual([Path(c[0][0]).name for c in saved.call_args_list], ["1.jpg", "1_visit.png", "1_around.png"], "届かない回だけ")

    def test_surroundings_are_kept_only_when_nothing_was_found(self):
        """着いたのに A の表示が無い時だけ、まわり一周の画面を残す（移動できない・見つかった などの時は視点を回さない）。"""
        def run(tour, mornings, now):
            for outcome in ("travel_failed", "spotted", "night", "other_rift", "no_prompt"):
                tour.record({"id": 1, "x": 0.0, "y": 0.0, "taught": "t"}, {"id": 1, "outcome": outcome, "way": RiftRoutes.PROCEDURE})
            return "終わり"
        with mock.patch.object(tour_tool.Tour, "run", run), mock.patch.object(tour_tool, "around") as made, mock.patch.object(cv2, "imwrite"), \
                mock.patch.object(cv2, "resize", lambda frame, size: frame):
            tour_tool.main([])
        self.assertEqual([Path(c[0][1]).name for c in made.call_args_list], ["1_around.png"])
        self.assertEqual(made.call_args[0][2](), (0.0, 0.0), "位置は地図で読む")

    def test_screen_and_place_of_every_warp_are_kept(self):
        """届かなかったワープごとに、終わった所の画面を残す（何回目かで分ける）。位置を読めなくても続ける。停止の指示なら止まる。"""
        told = []

        def run(tour, mornings, now):
            survey, runner = tour.teacher.survey, tour.runner
            runner.console.frame = lambda: np.zeros((720, 1280, 3), np.uint8)
            runner.detail, place = {"nudges": 3}, self.dir / "replay" / "diag"
            runner.to_field = mock.Mock()
            for number, read in ((1, lambda: (3.0, 4.0)), (2, mock.Mock(side_effect=core.Conversation())), (3, lambda: None)):
                survey.map_position = read
                runner.on_end({"id": 7}, number, "no_prompt")
                told.append(((place / "7_end{}.png".format(number)).exists(), runner.to_field.call_count))
            for error in (survey_console.ConnectionLost("送れない"), core.StopSurvey("停止の指示")):
                survey.map_position = mock.Mock(side_effect=error)
                try:
                    runner.on_end({"id": 7}, 3, "no_prompt")
                except Exception as exc:                          # どの例外で外へ出るか
                    told.append(type(exc).__name__)
            return "終わり"
        with mock.patch.object(tour_tool.Tour, "run", run):
            tour_tool.main([])
        self.assertEqual(told, [(True, 0), (True, 1), (True, 2), "ConnectionLost", "StopRun"],
                         "位置を読めなければ、次のワープの前にフィールドへ戻す。入力を送れない時は、つながるまで待てるように、そのまま外へ出す")

    def test_one_turn_of_the_view_is_drawn_on_one_sheet(self):
        """視点を1周回した8枚を1枚に並べ、位置を書く。歩かない。地図を開けない・位置を読めない時も残す。"""
        class Console:
            def __init__(self):
                self.inputs, self.waits, self.shade = [], [], 0

            def frame(self):
                self.shade += 20
                return np.full((720, 1280, 3), self.shade, np.uint8)

            def stick(self, side, angle, ms, mag=1.0):
                self.inputs.append((side, angle, ms))

            def sleep(self, seconds):
                self.waits.append(seconds)

        def closed():
            raise core.Conversation()
        for place, read in (((1.4, -2.6), lambda: (1.4, -2.6)), (None, lambda: None), (None, closed)):
            console, path = Console(), self.dir / "around.png"
            tour_tool.around(console, path, read)
            self.assertEqual([console.inputs, len(console.waits)], [[("R", 0, RiftRoutes.LOOK_MS)] * RiftRoutes.LOOKS, RiftRoutes.LOOKS])
            sheet = cv2.imread(str(path))
            self.assertEqual(sheet.shape, (540, 1920, 3))
            self.assertEqual([int(sheet[100 + 270 * (i // 4), 240 + 480 * (i % 4), 0]) for i in range(8)], [20 * (i + 1) for i in range(8)])
            written = sheet[500:540, 0:300]
            self.assertEqual(bool((written != 20 * 5).any()), place is not None, "位置を読めた時だけ書く")
            path.unlink()

    def test_another_run_is_there(self):
        """ほかの実行が主画面を動かしている時は、始めない（止める指示も消さない）。"""
        held = survey_console.only_one(self.dir / "running")
        self.stop.write_text("x", encoding="utf-8")
        with mock.patch.object(self.Console, "neutral", side_effect=AssertionError("触った")):
            for tool in self.TOOLS:
                self.assertEqual(tool.main([]), 3, tool.__name__)
        self.assertTrue(self.stop.exists())
        held.close()

    def test_started_again(self):
        """始め直した時は、その間に出た止める指示を消さずに終わる。"""
        self.stop.write_text("x", encoding="utf-8")
        with mock.patch.object(tour_tool.Tour, "run", side_effect=AssertionError("始めた")):
            self.assertEqual(tour_tool.main(["--again"]), 0)
        self.assertTrue(self.stop.exists())

    def test_connection_that_is_lost(self):
        """PokeCon につながらない・途中で入力を送れなくなった時は、その終了コードで知らせる（登録データは作る）。"""
        import pokecon_ctl
        with mock.patch.object(pokecon_ctl, "choose_target", side_effect=pokecon_ctl.Unreachable("x")):
            self.assertEqual(tour_tool.main([]), tour_tool.LOST_CODE)
        self.made.clear()
        with mock.patch.object(tour_tool.Tour, "run", side_effect=survey_console.ConnectionLost("入力を送れない")):
            self.assertEqual(tour_tool.main([]), tour_tool.LOST_CODE)
        self.assertTrue(self.made)

    def test_console_is_given_the_connection_errors(self):
        import http.client
        import pokecon_ctl
        given = []
        with mock.patch.object(survey_console, "BridgeConsole", lambda *args, **kwargs: given.append(kwargs["errors"]) or self.Console()), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: "終わり"):
            tour_tool.main([])
        for kind in (pokecon_ctl.RequestFailed, pokecon_ctl.Unreachable, OSError, http.client.RemoteDisconnected):
            self.assertTrue(issubclass(kind, given[0]), kind)

    def test_time_limit_is_for_the_whole_run(self):
        """入力を待つ長さは、実行全体の時間の上限まで（待つたびに数え直さない）。"""
        limits = []
        reasons = iter(("映像を取得できない: x", "終わり"))
        with mock.patch.object(tour_tool, "wait_for_input", lambda console, log, should_stop, until: limits.append(until - console.now()) or console.sleep(600.0)), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now=False: next(reasons)):
            tour_tool.main(["--hours", "1"])
        self.assertAlmostEqual(limits[0], 3600.0, delta=5.0)
        self.assertAlmostEqual(limits[1], 3000.0, delta=5.0)

    def test_broken_lines_are_skipped(self):
        place = self.dir / "rows.jsonl"
        place.write_text('{"id": 1}\n{"id": 2, "out\n\n{"id": 3}\n', encoding="utf-8")
        self.assertEqual([r["id"] for r in make_registry.rows_of(place)], [1, 3])

    def test_row_is_written_before_the_screen(self):
        """画面を残す時に映像が切れても、その回の記録は残る。"""
        def run(tour, mornings, now):
            with mock.patch.object(tour.teacher.console, "frame", side_effect=core.StopSurvey("映像を取得できない")):
                tour.record({"id": 1, "x": 0.0, "y": 0.0, "taught": "t"}, {"id": 1, "outcome": "no_prompt", "way": RiftRoutes.PROCEDURE})
        with mock.patch.object(tour_tool.Tour, "run", run), self.assertRaises(core.StopSurvey):
            tour_tool.main([])
        self.assertEqual([r["outcome"] for r in make_registry.rows_of(self.dir / "replay" / "results.jsonl")], ["no_prompt"])

    def test_swap_request(self):
        """前の回の入れ替えの指示は消してから始める。この回で出た指示は、終了コードで知らせる。"""
        tour_tool.SWAP.write_text("x", encoding="utf-8")
        os.utime(str(tour_tool.SWAP), (1.0, 1.0))
        with mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: "終わり" if not tour.swap() else "前の指示が残っている"):
            self.assertEqual(tour_tool.main([]), 0)
        self.assertFalse(tour_tool.SWAP.exists())
        with mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: tour_tool.SWAPPED):
            self.assertEqual(tour_tool.main([]), tour_tool.SWAP_CODE)

    def test_waits_for_input_first_and_after_the_picture_is_gone(self):
        calls = []
        reasons = iter(("映像を取得できない: x", "全部仕上がった"))
        with mock.patch.object(tour_tool, "wait_for_input", lambda *args: calls.append("待つ")), \
                mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now=False: calls.append(now) or next(reasons)):
            self.assertEqual(tour_tool.main(["--now"]), 0)
        self.assertEqual(calls, ["待つ", True, "待つ", False])
        self.made.clear()
        with mock.patch.object(tour_tool, "wait_for_input", side_effect=RiftRoutes.StopRun("停止の指示")):
            self.assertEqual(tour_tool.main([]), 0)
        self.assertTrue(self.made, "待っている間に止めても、登録データを作って終わる")

    def test_miss_screen_is_kept(self):
        with mock.patch.object(tour_tool.Tour, "run", lambda tour, mornings, now: tour.teacher.on_miss(9) or "終わり"), mock.patch.object(cv2, "imwrite") as saved:
            tour_tool.main([])
        self.assertEqual([Path(c[0][0]).name for c in saved.call_args_list], ["9_prove.png"])



class WatchGuiTests(unittest.TestCase):
    """一覧の画面（watch_gui.py）と、場所の画像を作る道具（make_watch_images.py）。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="watch_gui_"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.path = self.dir / "watch_rifts.json"
        self.path.write_text(json.dumps({"_note": "n", "points": [
            {"id": 9, "x": -76.1, "y": -421.7, "stop": True, "group": "見込みが低い", "why": "建物の上", "near": "", "image": "watch/9.png", "video": "", "done": "", "note": ""},
            {"id": 21, "x": -372.2, "y": -311.0, "stop": True, "group": "見込みが低い", "why": "建物の上", "near": "", "image": "watch/21.png", "video": "", "done": "", "note": ""}]},
            ensure_ascii=False), encoding="utf-8")

    def test_list_screen(self):
        import tkinter as tk
        import watch_gui
        (self.dir / "watch").mkdir()
        cv2.imwrite(str(self.dir / "watch" / "9.png"), np.full((900, 1600, 3), 200, np.uint8))
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("画面を開けない")
        root.withdraw()
        self.addCleanup(root.destroy)
        app = watch_gui.WatchApp(root, self.path)
        root.update()
        self.assertEqual(app.current, 9)
        self.assertIsNotNone(app.photo, "画像を出す")
        self.assertLessEqual(app.photo.width(), watch_gui.IMAGE_BOX[0], "大きい画像は縮める")
        self.assertEqual(app.tree.item("9")["values"][1], "✓")
        self.assertFalse(app.link("  "), "空の時は紐づけない")
        self.assertTrue(app.link("D:/Recording/9.mp4"))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual([data["points"][0]["stop"], data["points"][0]["video"], data["points"][1]["stop"]], [False, "D:/Recording/9.mp4", True])
        self.assertEqual([app.tree.item("9")["values"][1], app.tree.item("9")["values"][4], app.stop.get()], ["", "あり", False], "チェックが外れた")
        app.unlink()
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["points"][0]["video"], "")
        app.tree.selection_set("21")
        root.update()
        self.assertEqual([app.current, app.photo], [21, None], "画像が無い地点")
        app.stop.set(False)
        app.toggle()
        app.note.set("手すりの上から見えた")
        app.keep_note()
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual([data["points"][1]["stop"], data["points"][1]["note"]], [False, "手すりの上から見えた"])
        with mock.patch.object(watch_gui.RiftWatch, "save", side_effect=OSError("使われている")), mock.patch.object(watch_gui.messagebox, "showerror") as told:
            app.stop.set(True)
            app.toggle()
        self.assertEqual([told.called, app.stop.get()], [True, False], "書けない時は知らせて、前の状態に戻す")
        self.assertFalse(json.loads(self.path.read_text(encoding="utf-8"))["points"][1]["stop"])
        self.path.write_text("{", encoding="utf-8")
        app.reload()
        self.assertEqual([app.tree.get_children(), app.summary.cget("text").startswith("手で行く地点の一覧を読めない")], [(), True], "壊れている一覧は出さずに理由を出す")
        self.assertFalse(watch_gui.open_outside(""))
        self.assertFalse(watch_gui.open_outside(str(self.dir / "none.mp4")))

    def test_list_screen_with_the_same_number_twice(self):
        """同じ番号が2つある一覧でも画面は開く（先の方だけ出し、重なっていることを出す）。"""
        import tkinter as tk
        import watch_gui
        data = json.loads(self.path.read_text(encoding="utf-8"))
        data["points"].append(dict(data["points"][0], why="2つ目"))
        self.path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("画面を開けない")
        root.withdraw()
        self.addCleanup(root.destroy)
        app = watch_gui.WatchApp(root, self.path)
        root.update()
        self.assertEqual([list(app.tree.get_children()), app.point()["why"]], [["9", "21"], "建物の上"])
        self.assertIn("番号が重なっている: [9]", app.summary.cget("text"))

    def test_pictures_are_made(self):
        import make_watch_images
        self.assertEqual(make_watch_images.main(["--watch", str(self.path), "--only", "9"]), 0)
        image = cv2.imread(str(self.dir / "watch" / "9.png"))
        self.assertEqual(image.shape[:2], (make_watch_images.SIZE[1], make_watch_images.SIZE[0]))
        data = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual([data["points"][0]["image"], bool(data["points"][0]["near"]), data["points"][1]["near"]], ["watch/9.png", True, ""], "作った地点だけ書き足す")
        self.assertFalse((self.dir / "watch" / "21.png").exists())
        self.assertEqual([make_watch_images.direction(10, 0), make_watch_images.direction(0, -10), make_watch_images.direction(-10, 10)], ["東", "北", "南西"])
        self.assertEqual(make_watch_images.main(["--watch", str(self.dir / "none.json")]), 2)
        self.assertLessEqual(104 + make_watch_images.WIDE_PX, make_watch_images.SIZE[1], "左の地図が下で切れない")
        small = make_watch_images.overview(np.full((1320, 1320, 3), 200, np.uint8), np.zeros((1320, 1320), np.uint8), (0.0, 0.0))
        self.assertEqual(small.size, (make_watch_images.INSET_PX, make_watch_images.INSET_PX))
        from PIL import Image, ImageDraw
        draw = ImageDraw.Draw(Image.new("RGB", make_watch_images.ZOOM_PX))
        text, ring = "ここまで行けた（地点まで約 5m）", (270, 170, 330, 230)
        x, y = make_watch_images.label_place(draw, text, 18, (300, 150), [ring], make_watch_images.ZOOM_PX)
        box = draw.textbbox((x, y), text, font=make_watch_images.font(18), stroke_width=3)
        self.assertFalse(make_watch_images.overlaps(box, ring), "文字は地点の印に重ならない所へ")
        self.assertTrue(0 <= box[0] and box[2] <= make_watch_images.ZOOM_PX[0] and 0 <= box[1] and box[3] <= make_watch_images.ZOOM_PX[1], "枠の中")


if __name__ == "__main__":
    unittest.main(verbosity=1)
