# -*- coding: utf-8 -*-
"""登録データと固定移動の部品（Pokemon_Template/ZA/RiftRoutes.py）・教え込み（teach_fixed.py）のテスト（F068）。実機は使わない。"""
import json
import math
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
SERIAL = HERE.parents[1] / "SerialController"
for path in (str(SERIAL), str(HERE.parents[1]), str(HERE)):
    if path not in sys.path:
        sys.path.insert(0, path)

import make_registry                                                                 # noqa: E402
import replay_registered as replay_tool                                              # noqa: E402
import survey_core as core                                                           # noqa: E402
import teach_fixed as teach                                                          # noqa: E402
from Commands.Keys import Button, Direction, Hat, Stick                              # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import MapTravel                    # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftMap as rm                # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftRoutes                   # noqa: E402

FIX = HERE / "fixtures"


class Stopped(Exception):
    """PokeCon の停止ボタン（StopThread）の代わり。"""


class FakeKeys:
    def __init__(self):
        self.released = []

    def replace_hold(self, buttons):
        self.released.append(list(buttons))


class FakeCommand:
    """押されたものを記録する、コマンドの代わり。"""

    def __init__(self, frame=None):
        self.events = []
        self.camera = self
        self.image = np.zeros((720, 1280, 3), np.uint8) if frame is None else frame
        self.keys = FakeKeys()

    def readFrame(self):
        return self.image

    def wait(self, seconds):
        self.events.append(("wait", round(seconds, 3)))

    def press(self, what, duration=0.1, wait=0.1):
        self.events.append(("press", what, round(duration, 3), round(wait, 3)))

    def hold(self, what, wait=0.1):
        self.events.append(("hold", what, round(wait, 3)))

    def holdEnd(self, what):
        self.events.append(("end", what))

    def checkIfAlive(self):
        return True


# ---------------------------------------------------------------- 登録データ
class RegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.registry = json.loads(Path(RiftRoutes.registry_path()).read_text(encoding="utf-8"))
        cls.points = cls.registry["points"]
        cls.catalog = json.loads((HERE / "data" / "catalog.json").read_text(encoding="utf-8"))["points"]
        cls.fixes = json.loads((HERE / "data" / "road_fixes.json").read_text(encoding="utf-8"))

    def test_all_reached_points_are_registered(self):
        built = make_registry.build()
        self.assertGreaterEqual(len(self.points), 58)
        self.assertEqual({p["id"] for p in self.points}, {p["id"] for p in built["points"]},
                         "記録にあるのに登録に無い（make_registry.py を流し直す）")

    def test_registered_in_this_request(self):
        """11/29 に登録した時点の内訳: 調査で届いた48か所と、前の調べの10か所。"""
        earlier = [p["id"] for p in self.points if p["source"] == "earlier"]
        survey = [p["id"] for p in self.points if p["source"] == "survey"]
        self.assertLessEqual(len(earlier), 10)         # 調査で届き直したものは survey へ移る
        self.assertGreaterEqual(len(survey), 48)

    def test_each_point_is_usable(self):
        seen = set()
        zones = json.loads((HERE / "data" / "wz_points.json").read_text(encoding="utf-8"))
        zone_ids = set(zones["inside"]) | set(zones["judged_inside"])        # ゾーン内として外した地点（F113）も登録しない
        for p in self.points:
            self.assertNotIn(p["id"], seen)
            seen.add(p["id"])
            self.assertAlmostEqual(p["x"], self.catalog[p["id"]]["dx"], delta=0.1)
            self.assertAlmostEqual(p["y"], self.catalog[p["id"]]["dy"], delta=0.1)
            self.assertIn(p["origin"], MapTravel._LOCATIONS, "移動スポットは共通部品 MapTravel の名前")
            self.assertNotIn(p["origin"], self.fixes["disabled_origins"], "出る場所がゾーンの中の移動スポットは使わない")
            self.assertNotIn(p["id"], zone_ids, "ワイルドゾーンの中の地点は登録しない")
            self.assertGreaterEqual(p["reached"], 1)

    def test_points_are_apart(self):
        """別の地点のひずみを、登録地点と取り違えない。"""
        points = [(c["dx"], c["dy"]) for c in self.catalog]
        nearest = min(math.hypot(a[0] - b[0], a[1] - b[1]) for i, a in enumerate(points) for b in points[i + 1:])
        self.assertGreater(nearest, RiftRoutes.MATCH_PX * 1.5)

    def test_moves_are_playable(self):
        for p in self.points:
            if p["moves"] is None:
                self.assertEqual(p["status"], "no_moves", p["id"])
                continue
            self.assertTrue(p["moves"], p["id"])
            for angle, ms, dash, *leg in p["moves"]:
                self.assertTrue(not leg or (len(leg) == 2 and 0 <= leg[0] < 360 and 0 <= leg[1] < 60), (p["id"], leg))
                self.assertTrue(0.0 <= angle < 360.0)
                self.assertTrue(30 <= ms <= teach.MAX_PUSH_MS, "1回に押し続ける長さの上限")
                self.assertIsInstance(dash, bool)
            self.assertTrue(0.0 <= p["final"] < 360.0)
            self.assertTrue(p["nudges"] is None or 0 <= p["nudges"] <= RiftRoutes.NUDGES)

    def test_status_matches_the_counts(self):
        """1回も再生していないものを「確認済み」と書かない。"""
        for p in self.points:
            if p["moves"] is None:
                self.assertEqual([p["replays"], p["status"]], [0, "no_moves"])
            elif p["replays"] == 0:
                self.assertEqual(p["status"], "taught")
            else:
                self.assertEqual(p["status"] == "confirmed",
                                 p["replays"] >= make_registry.CONFIRM_REPLAYS and p["replay_last"] == "donut_select")

    def test_discarded_points_are_left_out(self):
        """敵に見つかる #12・#100 は破棄した（F107・12/4 ユーザー「破棄する」）。届いた記録があっても登録に入れず、理由を残す。"""
        gone = make_registry.discarded()
        self.assertLessEqual({12, 100}, set(gone))
        self.assertTrue(all("破棄" in why for why in gone.values()), gone)
        built = make_registry.build()
        self.assertFalse(set(gone) & {p["id"] for p in built["points"]})
        self.assertEqual([item["id"] for item in built["discarded"]], sorted(gone))

    def test_templates_for_the_command_side(self):
        """コマンド側は tools の見本を使わない。同じ見本が Template/ZA_Template/rift_map にある。"""
        for name in ("door_a", "select_donut", "morning", "night", "zone_end", "next_a"):
            ours = Path(RiftRoutes.registry_path()).parent / (name + ".png")
            self.assertEqual(ours.read_bytes(), (HERE / "data" / "templates" / (name + ".png")).read_bytes(), name)
        text = Path(RiftRoutes.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import survey_core", text)
        self.assertNotIn("sys.path", text)

    def test_all_registered_points_are_seen_from_the_fixed_spots(self):
        """地図のカーソルを動かさなくても、定点2か所で登録地点が全部映る（上下の帯・左上の欄にも隠れない）。映らない地点は、MORE_SPOTS の移動スポットで映る。"""
        spots = {o["key"]: o for o in json.loads((HERE / "data" / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None}
        catalog = json.loads((HERE / "data" / "catalog.json").read_text(encoding="utf-8"))["points"]
        more = [{"id": i, "x": float(catalog[i]["dx"]), "y": float(catalog[i]["dy"])} for _spot, ids in RiftRoutes.MORE_SPOTS for i in ids]
        for p in list(self.points) + more:
            seen = False
            for key in RiftRoutes.VIEW_SPOTS + tuple(name for name, ids in RiftRoutes.MORE_SPOTS if p["id"] in ids):
                x, y = rm.CENTER_X + p["x"] - spots[key]["dx"], rm.CENTER_Y + p["y"] - spots[key]["dy"]
                if 30 <= x <= 1250 and 100 <= y <= 640 and not (x < 265 and y < 195):
                    seen = True
            self.assertTrue(seen, p["id"])


class MakeRegistryTests(unittest.TestCase):
    """記録から登録を作る所。実データではなく、小さな記録で確かめる。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.data, self.results = self.dir / "data", self.dir / "results"
        self.data.mkdir()
        (self.results / "replay").mkdir(parents=True)
        points = [{"dx": 10.0 * i, "dy": 0.0, "kinds": "x", "stars": 3} for i in range(4)]
        self.write(self.data / "catalog.json", {"points": points})
        self.write(self.data / "origins.json", [{"key": "A", "label": "甲", "dx": 0, "dy": 0}])
        self.write(self.data / "discarded.json", {"points": {}})              # 破棄した地点なし（F107）
        self.moves = {"origin": "A", "moves": [[90.0, 900, True]], "final": 90.0, "nudges": 4, "touches": 0,
                      "taught": "2026-11-29 10:00"}

    @staticmethod
    def write(path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    @staticmethod
    def lines(path, rows):
        path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")

    def build(self):
        return {p["id"]: p for p in make_registry.build(results=self.results, data=self.data)["points"]}

    def row(self, index, outcome="donut_select", **extra):
        return dict({"id": index, "outcome": outcome, "origin": "A", "at": "10:00:00"}, **extra)

    def replay(self, index, outcome="donut_select", morning=1, seen=True, at="2026-11-29 11:00", taught="2026-11-29 10:00"):
        return {"id": index, "outcome": outcome, "run": "2026-11-29 11:00:00", "morning": morning, "morning_seen": seen,
                "taught": taught, "at": at, "way": RiftRoutes.PROCEDURE}

    def test_search_is_written(self):
        """見つからない時にまわりを歩いて探してよいかを、登録データに入れる。"""
        self.lines(self.results / "results.jsonl", [self.row(0), self.row(1)])
        self.teach(0, 1)
        self.write(self.data / "fixed_moves.json", {"points": {"0": dict(self.moves, search=1), "1": self.moves}, "failed": {}})
        built = self.build()
        self.assertEqual([built[0]["search"], built[1]["search"]], [1, None])

    def test_ladder_and_edge_are_written(self):
        """はしごを登る地点・屋上の縁から落ちる地点の印と入力を、登録データに入れる（無い地点は空）。"""
        self.lines(self.results / "results.jsonl", [self.row(0, elevator={"pressed": True, "result": "pressed"}), self.row(1)])
        extra = {"lift": {"final": 1.0, "camera": 2.0}, "roof": [[1.0, 200, False]], "roof_drop": 0, "climb": {"final": 3.0, "camera": 4.0}, "top": [[5.0, 600, False]]}
        self.write(self.data / "fixed_moves.json", {"points": {"0": dict(self.moves, **extra), "1": self.moves}, "failed": {}})
        built = self.build()
        self.assertEqual([built[0][key] for key in extra], [extra[key] for key in extra])
        self.assertEqual([built[1][key] for key in ("roof_drop", "climb", "top")], [None] * 3)

    def test_replays_of_the_former_procedure_are_not_counted(self):
        """着いた後の手順（視点の合わせ方）を変える前に届いた回は、数えない。"""
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.teach(0)
        old = dict(self.replay(0), way=1)
        none = self.replay(0, morning=2)
        none.pop("way")
        self.lines(self.results / "replay" / "results.jsonl", [old, none])
        self.assertEqual([self.build()[0]["status"], self.build()[0]["replays"]], ["taught", 0])

    def test_counts_tell_how_many(self):
        """「実装は何件」に答えられる件数: 状態ごと・固定移動だけでドーナツ選択まで届いた地点。"""
        self.lines(self.results / "results.jsonl", [self.row(i) for i in range(4)])
        self.teach(0, 1, 2)
        self.lines(self.results / "replay" / "results.jsonl", [self.replay(0)])
        table = json.loads((self.data / "fixed_moves.json").read_text(encoding="utf-8"))
        table["points"]["1"].update(donut="donut_select", way=RiftRoutes.PROCEDURE)
        table["points"]["2"].update(donut="donut_select", way=1)                 # 前の手順で届いた
        table["points"]["2"]["refine_note"] = "☆へ寄っても A まで届かない（blocked）"
        self.write(self.data / "fixed_moves.json", table)
        registry = make_registry.build(results=self.results, data=self.data)
        self.assertEqual(registry["counts"], {"replayed_1": 1, "taught": 2, "no_moves": 1})
        self.assertEqual([registry["with_moves"], registry["donut_by_moves"]], [3, 2])
        self.assertIn("A まで届かない", registry["points"][2]["note"])

    def teach(self, *ids):
        self.write(self.data / "fixed_moves.json", {"points": {str(i): self.moves for i in ids}, "failed": {}})

    def test_only_reached_points(self):
        self.lines(self.results / "results.jsonl", [self.row(0), self.row(2, "blocked")])
        self.lines(self.data / "donut_results.jsonl", [{"id": 3, "how": "donut_select", "origin": "A", "at": "x"},
                                                       {"id": 2, "how": "above", "origin": "A", "at": "x"}])
        points = self.build()
        self.assertEqual(sorted(points), [0, 3])
        self.assertEqual([points[0]["source"], points[3]["source"]], ["survey", "earlier"])

    def test_elevator_points(self):
        """エレベーターで上がった地点は、乗る固定移動（lift）を決めるまでは「固定移動なし」で登録する。届いた時と行き方の形が違う固定移動は登録に入れない。"""
        lift = {"result": "pressed"}
        self.lines(self.results / "results.jsonl", [self.row(0), self.row(1, elevator=lift), self.row(2, elevator=lift), self.row(3)])
        built = self.build()
        self.assertEqual([built[1]["status"], built[1]["moves"], built[1]["lift"], "エレベーター" in built[1]["note"]], ["no_moves", None, None, True])
        self.assertNotIn("エレベーター", built[0]["note"])
        ride = dict(self.moves, lift={"final": 10.0, "camera": 120.0}, roof=[[90.0, 500, False]])
        self.write(self.data / "fixed_moves.json", {"points": {"0": self.moves, "1": ride, "2": self.moves, "3": ride}, "failed": {}})
        built = self.build()
        self.assertEqual(sorted(built), [0, 1, 2, 3], "届いた地点を、登録から落とさない")
        self.assertEqual([built[1]["status"], built[1]["lift"], built[1]["roof"], built[1]["moves"]], ["taught", ride["lift"], ride["roof"], ride["moves"]])
        self.assertEqual([built[0]["lift"], built[0]["roof"]], [None, None])
        for index in (2, 3):
            self.assertEqual([built[index][k] for k in ("status", "moves", "lift", "roof", "replays")], ["no_moves", None, None, None, 0], index)
            self.assertIn("行き方（エレベーター）が違うので使わない", built[index]["note"])
        self.write(self.data / "fixed_moves.json", {"points": {"1": dict(self.moves, ground=True), "2": dict(ride, ground=True)}, "failed": {}})
        built = self.build()
        self.assertEqual([built[1]["status"], built[1]["lift"], "エレベーター" in built[1]["note"]], ["taught", None, False], "人が地上の道を決めた地点は、エレベーターを使わない固定移動で登録する")
        self.assertEqual([built[2]["status"], built[2]["moves"]], ["no_moves", None], "地上の道と決めたのに、乗る固定移動のもの")

    def test_ride_that_was_not_taken_is_not_a_roof(self):
        """エレベーターの補助がある地点で、エレベーターまで歩けずに地上で届いた回は、屋上の地点とみなさない。"""
        for lift, roof in (({"walk": "blocked"}, False), ({"result": "no_prompt"}, False), ({"result": "pressed"}, True), ({"pressed": True, "pushes": 1}, True), ({}, False), (None, False)):
            self.assertEqual(make_registry.lifted({"elevator": lift}), roof, lift)
        self.assertFalse(make_registry.lifted({}))
        self.lines(self.results / "results.jsonl", [self.row(0, elevator={"walk": "blocked"})])
        self.teach(0)
        point = self.build()[0]
        self.assertEqual([point["status"], "エレベーター" in point["note"]], ["taught", False])

    def test_unmarked_moves_of_a_dropped_point_are_not_used(self):
        """人が「飛び降りる」と決めた地点で、その印（drop）の無い古い固定移動は、登録に入れない（届いた地点は落とさない）。"""
        self.lines(self.results / "results.jsonl", [self.row(0), self.row(1), self.row(2), self.row(3)])
        close = [[90, 500]]
        self.write(self.data / "fixed_lines.json", {"points": {"0": {"lines": [], "close": close, "drop": True}, "1": {"lines": [], "close": close, "drop": True},
                                                               "2": {"lines": [], "drop": True}, "3": {"lines": [], "close": close, "drop": True}}})      # 2 は close が無い（書き間違い）。飛び降りる地点として扱わない
        self.write(self.data / "fixed_moves.json", {"points": {"0": self.moves, "1": dict(self.moves, drop=2), "2": self.moves}, "failed": {}})
        built = self.build()
        self.assertEqual([built[i]["status"] for i in (0, 1, 2)], ["no_moves", "taught", "taught"])
        self.assertEqual([built[0]["moves"], built[3]["moves"]], [None, None])
        self.assertEqual(["印が無い古いもの" in built[i]["note"] for i in (0, 1, 2, 3)], [True, False, False, False])      # 固定移動がまだ無い地点（3）には書かない

    def test_drop_is_written(self):
        self.lines(self.results / "results.jsonl", [self.row(0), self.row(1), self.row(2)])
        self.write(self.data / "fixed_moves.json", {"points": {"0": dict(self.moves, drop=3), "1": self.moves}, "failed": {}})
        built = self.build()
        self.assertEqual([built[i]["drop"] for i in (0, 1, 2)], [3, None, None])

    def test_discarded_points_are_not_registered(self):
        """破棄した地点（F107・12/4 ユーザー「破棄する」）は、届いていても登録に入れず、discarded に理由を残す。ほかの地点は変えない。
        一覧が無い・読めない時は ValueError（黙って全部を登録しない）。"""
        self.lines(self.results / "results.jsonl", [self.row(i) for i in range(4)])
        self.teach(0, 1, 2)
        self.lines(self.results / "replay" / "results.jsonl", [self.replay(1)])
        before = make_registry.build(results=self.results, data=self.data)
        self.assertEqual([before["discarded"], [p["id"] for p in before["points"]]], [[], [0, 1, 2, 3]])
        self.write(self.data / "discarded.json", {"_note": "x", "points": {"1": {"why": "見つかる", "at": "2026-12-04"}, "3": {"why": "倒された"}}})
        after = make_registry.build(results=self.results, data=self.data)
        self.assertEqual([p["id"] for p in after["points"]], [0, 2])
        self.assertEqual(after["discarded"], [{"id": 1, "why": "見つかる"}, {"id": 3, "why": "倒された"}])
        self.assertEqual(after["points"], [p for p in before["points"] if p["id"] in (0, 2)], "ほかの地点は変えない")
        self.assertEqual([after["reached_points"], after["with_moves"], after["donut_by_moves"], after["counts"]], [2, 2, 0, {"taught": 2}])
        path = self.data / "discarded.json"
        path.write_text("\ufeff" + json.dumps({"points": {"1": {"why": "見つかる"}}}), encoding="utf-8")
        self.assertEqual([p["id"] for p in make_registry.build(results=self.results, data=self.data)["points"]], [0, 2, 3], "手で直して BOM が付いても読む")
        for broken in (None, "{", '{"points": []}', '{"other": {}}', '{"points": {"x": {}}}', '{"points": {"1": "見つかる"}}'):
            if broken is None:
                path.unlink()                                                      # 一覧が無い
            else:
                path.write_text(broken, encoding="utf-8")
            with self.assertRaises(ValueError, msg=broken):
                make_registry.build(results=self.results, data=self.data)

    def test_tilt_is_written(self):
        """視点を下・上へ向ける地点の印を、登録データに入れる。"""
        self.lines(self.results / "results.jsonl", [self.row(0), self.row(1), self.row(2)])
        self.write(self.data / "fixed_moves.json", {"points": {"0": dict(self.moves, pitch=-1), "1": self.moves}, "failed": {}})
        built = self.build()
        self.assertEqual([built[i]["pitch"] for i in (0, 1, 2)], [-1, 0, 0])

    def test_without_moves_it_is_told(self):
        self.lines(self.results / "results.jsonl", [self.row(0)])
        point = self.build()[0]
        self.assertIsNone(point["moves"])
        self.assertEqual([point["status"], point["replays"]], ["no_moves", 0])

    def test_why_there_are_no_moves(self):
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.write(self.data / "fixed_moves.json", {"points": {}, "failed": {"0": {"why": "進めない", "at": "x"}}})
        self.assertIn("進めない", self.build()[0]["note"])

    def test_moves_come_from_teaching(self):
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.teach(0)
        point = self.build()[0]
        self.assertEqual([point["moves"], point["final"], point["nudges"], point["status"]], [[[90.0, 900, True]], 90.0, 4, "taught"])

    def test_touching_moves_are_told(self):
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.moves["touches"] = 2
        self.teach(0)
        point = self.build()[0]
        self.assertEqual(point["touches"], 2)
        self.assertIn("当たる", point["note"])

    def test_unstable_moves_are_told(self):
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.moves["stability"] = 0.6
        self.teach(0)
        point = self.build()[0]
        self.assertEqual(point["stability"], 0.6)
        self.assertIn("ばらつく", point["note"])

    def test_origin_follows_the_taught_moves(self):
        """教えた時の移動スポットが届いた時と違う場合は、教えた方へワープする。"""
        self.moves["origin"] = "B"
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.teach(0)
        self.assertEqual(self.build()[0]["origin"], "B")

    def test_manual_and_failed_after_reaching_are_told(self):
        """手で届いたもの・届いた後に届かなくなったものを、区別して残す。"""
        self.lines(self.results / "results.jsonl", [self.row(0), self.row(0, "blocked"), self.row(0, "blocked"),
                                                    self.row(0, "night")])
        self.lines(self.data / "donut_results.jsonl", [{"id": 3, "how": "donut_select", "origin": "A", "at": "manual"}])
        points = self.build()
        self.assertEqual([points[0]["reached"], points[0]["misses_after"]], [1, 2])
        self.assertIn("手で", points[3]["note"])

    def test_replays_are_counted_per_morning(self):
        """同じ朝に2回届いても1回。朝の画面を見ていない回（並びが前と同じことがある）・位置を確かめられない回・割り込みは数えない。"""
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.teach(0)
        self.lines(self.results / "replay" / "results.jsonl", [
            self.replay(0), self.replay(0), self.replay(0, morning=2), self.replay(0, morning=3, seen=False),
            self.replay(0, "no_prompt", morning=4), self.replay(0, "night", morning=5), self.replay(0, "spotted", morning=6),
            self.replay(0, "position_unknown", morning=7), self.replay(0, "wrong_place", morning=8)])
        point = self.build()[0]
        self.assertEqual([point["replays"], point["replay_fails"], point["replay_interrupted"]], [2, 2, 3])
        self.assertEqual(point["status"], "replayed_2")

    def test_replays_of_older_moves_do_not_count(self):
        """固定移動を教え直したら、前の入力で届いた回は数えない。"""
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.moves["taught"] = "2026-11-29 12:00"
        self.teach(0)
        self.lines(self.results / "replay" / "results.jsonl", [self.replay(0, morning=1), self.replay(0, morning=2)])
        self.assertEqual([self.build()[0]["replays"], self.build()[0]["status"]], [0, "taught"])

    def test_rows_without_moves_do_not_count(self):
        """11/29 09:17 の試運転（画面を見て動く方式）の行には taught が無い。固定移動の回数に入れない。"""
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.teach(0)
        old = self.replay(0)
        del old["taught"]
        self.lines(self.results / "replay" / "results.jsonl", [old])
        self.assertEqual(self.build()[0]["replays"], 0)

    def test_three_mornings_confirm(self):
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.teach(0)
        self.lines(self.results / "replay" / "results.jsonl", [self.replay(0, morning=n) for n in (1, 2, 3)])
        self.assertEqual(self.build()[0]["status"], "confirmed")

    def test_confirm_needs_the_last_one_to_reach(self):
        """3回届いていても、最後の再生で届かなければ確認済みにしない。"""
        self.lines(self.results / "results.jsonl", [self.row(0)])
        self.teach(0)
        rows = [self.replay(0, morning=n) for n in (1, 2, 3)] + [self.replay(0, "no_prompt", morning=4)]
        self.lines(self.results / "replay" / "results.jsonl", rows)
        point = self.build()[0]
        self.assertEqual([point["replays"], point["status"]], [3, "replayed_3"])


class MatchTests(unittest.TestCase):
    def setUp(self):
        self.points = [{"id": 1, "x": 100.0, "y": 50.0}, {"id": 2, "x": -10.0, "y": 0.0}]

    def test_same_place_green_only(self):
        rifts = [{"x": 104.0, "y": 47.0, "kind": rm.KIND_WILD}, {"x": -9.0, "y": 1.0, "kind": rm.KIND_BATTLE},
                 {"x": -300.0, "y": 300.0, "kind": rm.KIND_WILD}]
        self.assertEqual([(e["id"], r["x"]) for e, r in RiftRoutes.match(rifts, self.points)], [(1, 104.0)])

    def test_far_is_not_the_same_place(self):
        rifts = [{"x": 100.0 + RiftRoutes.MATCH_PX + 1, "y": 50.0, "kind": rm.KIND_WILD}]
        self.assertEqual(RiftRoutes.match(rifts, self.points), [])

    def test_unknown_kinds_are_left_out(self):
        for kind in (rm.KIND_BATTLE, rm.KIND_UNKNOWN, rm.KIND_OTHER):
            self.assertEqual(RiftRoutes.match([{"x": 100.0, "y": 50.0, "kind": kind}], self.points), [])

    def test_two_views_are_merged(self):
        first = [{"x": 0.0, "y": 0.0, "kind": rm.KIND_OTHER}, {"x": 50.0, "y": 0.0, "kind": rm.KIND_WILD}]
        second = [{"x": 2.0, "y": 1.0, "kind": rm.KIND_BATTLE}, {"x": 51.0, "y": 0.0, "kind": rm.KIND_WILD}, {"x": 90.0, "y": 9.0, "kind": rm.KIND_WILD}]
        out = RiftRoutes.merge(first, second)
        self.assertEqual([(r["x"], r["kind"]) for r in out], [(0.0, rm.KIND_BATTLE), (50.0, rm.KIND_WILD), (90.0, rm.KIND_WILD)])
        self.assertEqual(first[0]["kind"], rm.KIND_OTHER, "元の一覧は変えない")

    def test_two_views_that_disagree(self):
        """2つの定点で種類が食い違う時は、緑でない方にする（どちらを先に読んでも）。"""
        green, pink = {"x": 0.0, "y": 0.0, "kind": rm.KIND_WILD}, {"x": 1.0, "y": 0.0, "kind": rm.KIND_BATTLE}
        mark = {"x": 1.0, "y": 0.0, "kind": rm.KIND_UNKNOWN}
        for other in (pink, mark):
            for pair in (([green], [other]), ([other], [green])):
                self.assertEqual([r["kind"] for r in RiftRoutes.merge(*pair)], [other["kind"]])
        self.assertEqual([r["kind"] for r in RiftRoutes.merge([green], [{"x": 1.0, "y": 0.0, "kind": rm.KIND_OTHER}])], [rm.KIND_WILD])


class PathTests(unittest.TestCase):
    def test_path_of_the_moves(self):
        points = RiftRoutes.path_of((5.0, 5.0), [[50.0, 2000, True, 50.0, 10.0], [140.0, 1000, False]], 40.0)
        self.assertEqual([(round(x, 1), round(y, 1)) for x, y in points[:2]], [(5.0, 5.0), (15.0, 5.0)], "動いた距離が分かる手は、それを使う")
        self.assertAlmostEqual(points[2][1], 5.0 - RiftRoutes.reach_of(1000, False), delta=0.1)

    def test_path_is_fitted_to_the_measured_end(self):
        """視点の向きの読みが数度ずれていても、実機で読んだ終点に合うように回して伸び縮みさせる。"""
        legs = [[90.0, 900, True, 90.0, 10.0], [0.0, 900, True, 0.0, 10.0]]
        true = RiftRoutes.path_of((3.0, 4.0), legs, 0.0)
        guess = RiftRoutes.path_of((3.0, 4.0), [[a, b, c, d, 9.5] for a, b, c, d, _px in legs], 6.0, true[-1])
        for a, b in zip(true, guess):
            self.assertAlmostEqual(math.hypot(a[0] - b[0], a[1] - b[1]), 0.0, places=6)
        short = RiftRoutes.path_of((0.0, 0.0), [[90.0, 100, False, 90.0, 1.0]], 0.0, (50.0, 50.0))
        self.assertLess(math.hypot(*short[-1]), 1.1, "ほとんど動かない道は、合わせない")

    def test_segment_distance(self):
        for point, want in (((5.0, 3.0), 3.0), ((-4.0, 3.0), 5.0), ((13.0, 4.0), 5.0), ((5.0, 0.0), 0.0)):
            self.assertAlmostEqual(RiftRoutes.segment_distance(point, (0.0, 0.0), (10.0, 0.0)), want)
        self.assertAlmostEqual(RiftRoutes.segment_distance((3.0, 4.0), (0.0, 0.0), (0.0, 0.0)), 5.0)

    def test_battle_rift_near_the_road(self):
        item = {"path": [[0.0, 0.0], [100.0, 0.0]]}
        limit = RiftRoutes.BATTLE_PX
        for kind, y, want in ((rm.KIND_BATTLE, limit - 1, True), (rm.KIND_UNKNOWN, limit - 1, True), (rm.KIND_WILD, 0.0, False),
                              (rm.KIND_OTHER, 0.0, False), (rm.KIND_BATTLE, limit + 1, False)):
            self.assertEqual(RiftRoutes.battle_near(item, [{"x": 50.0, "y": y, "kind": kind}]), want, (kind, y))
        self.assertTrue(RiftRoutes.battle_near({"path": [[0.0, 0.0]]}, [{"x": 5.0, "y": 0.0, "kind": rm.KIND_BATTLE}]))
        for path in ([], None):
            for kind in (rm.KIND_BATTLE, rm.KIND_UNKNOWN):
                self.assertTrue(RiftRoutes.battle_near({"path": path}, [{"x": 900.0, "y": 0.0, "kind": kind}]), "道が分からない時は、そばを通るとみなす")
            self.assertFalse(RiftRoutes.battle_near({"path": path}, [{"x": 0.0, "y": 0.0, "kind": rm.KIND_WILD}]))
            self.assertFalse(RiftRoutes.battle_near({"path": path}, []))

    def test_same_distance_as_the_teaching(self):
        self.assertEqual(teach.BATTLE_PX, RiftRoutes.BATTLE_PX)

    def test_registry_has_the_roads(self):
        """登録データの道は、移動スポットから始まり、教えた終点（target）で終わる。"""
        spots = {o["key"]: o for o in json.loads((HERE / "data" / "origins.json").read_text(encoding="utf-8"))}
        table = teach.read_moves()["points"]
        points = [p for p in make_registry.build()["points"] if p["moves"]]
        self.assertTrue(points)
        for p in points:
            spot, item = spots[p["origin"]], table[str(p["id"])]
            self.assertEqual([p["path"][0], len(p["path"])], [[float(spot["dx"]), float(spot["dy"])], len(p["moves"]) + 1], p["id"])
            self.assertLess(teach.distance(p["path"][-1], item["target"]), 0.2, p["id"])
            rough = RiftRoutes.path_of((spot["dx"], spot["dy"]), item["moves"], item["camera"])
            self.assertTrue(all(teach.distance(a, b) < 20.0 for a, b in zip(rough, p["path"])), p["id"])
        self.assertIsNone(make_registry.road(None, {"moves": [], "camera": 0.0}))
        self.assertIsNone(make_registry.road({"dx": 0, "dy": 0}, {"moves": []}))


# ---------------------------------------------------------------- 画面の判定・入力
def picture(name):
    raw = cv2.imread(str(FIX / name))
    return raw if raw.shape[1] == 1280 else cv2.resize(raw, (1280, 720), interpolation=cv2.INTER_CUBIC)


class ScreenTests(unittest.TestCase):
    """コマンド側の判定は、調査プログラムの判定と同じ（実画面の見本で）。"""

    def test_same_as_the_survey(self):
        screen, count = RiftRoutes.Screen(), 0
        for path in sorted(FIX.glob("*.*")):
            if cv2.imread(str(path)) is None:
                continue
            image = picture(path.name)
            for name in ("in_range", "donut_select", "time_card", "zone_result", "next_a", "is_night", "is_spotted"):
                self.assertEqual(getattr(screen, name)(image), getattr(core, name)(image), (path.name, name))
            count += 1
        self.assertGreaterEqual(count, 30)

    def test_in_range_needs_both(self):
        screen = RiftRoutes.Screen()
        self.assertTrue(screen.in_range(picture("in_range_full.png")))
        self.assertFalse(screen.in_range(picture("card_no_prompt_17.jpg")), "札だけ")
        self.assertFalse(screen.in_range(picture("elevator_talk_e14.png")), "A の表示だけ")

    @staticmethod
    def labelled(name):
        """緑の札と「A 調べる」の実画面に、別の画面の A の表示（話しかける など）を貼ったもの。"""
        def place(image):
            area = cv2.cvtColor(image[340:716, 520:960], cv2.COLOR_BGR2GRAY)
            _l, _v, _a, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, rm._template("door_a.png"), cv2.TM_CCOEFF_NORMED))
            return x + 520, y + 340
        base_image, other = picture("in_range_full.png").copy(), picture(name)
        (x, y), (u, v) = place(base_image), place(other)
        base_image[y - 12:y + 34, x - 8:x + 170] = other[v - 12:v + 34, u - 8:u + 170]
        return base_image

    def test_only_the_examine_prompt(self):
        """緑の札があっても、人・ポケモン・いすの A の表示（話しかける・ふれあう・座る）では押さない。"""
        screen = RiftRoutes.Screen()
        for name in ("in_range_full.png", "in_range_23.jpg", "prompt_roof_101.jpg", "card_unknown_137.jpg"):
            self.assertGreaterEqual(screen.examine(picture(name)), 0.75, name)
        self.assertEqual(screen.examine(picture("card_no_prompt_17.jpg")), 0.0, "A の表示が無い")
        for name in ("prompt_talk_111.jpg", "prompt_pet_131.jpg", "prompt_sit_84.jpg"):
            self.assertLess(screen.examine(picture(name)), 0.55, name)
            image = self.labelled(name)
            self.assertTrue(screen.door(image) and screen.card_kind(image) == rm.KIND_WILD, name)
            self.assertFalse(screen.in_range(image), name)
            self.assertFalse(core.in_range(image), name)
            self.assertTrue(0.0 < screen.other_prompt(image) < 0.55, name)
            with mock.patch.object(RiftRoutes.Screen, "LABEL", False):
                self.assertTrue(screen.in_range(image), "ほかの言語: 緑の札と A の印だけで見る")
        self.assertEqual(screen.other_prompt(picture("prompt_talk_111.jpg")), 0.0, "緑の札が無い")

    def test_prompt_at_the_edge(self):
        """A の表示が範囲の端にあっても落ちない。"""
        image, source = np.zeros((720, 1280, 3), np.uint8), picture("prompt_talk_111.jpg")
        area = cv2.cvtColor(source[340:716, 520:960], cv2.COLOR_BGR2GRAY)
        _l, _v, _a, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, rm._template("door_a.png"), cv2.TM_CCOEFF_NORMED))
        cut = source[y + 340:y + 340 + 26, x + 520:x + 520 + 26]
        for at in ((690, 930), (345, 930), (690, 522)):
            image[:] = 0
            image[at[0]:at[0] + 26, at[1]:at[1] + 26] = cut
            self.assertLess(RiftRoutes.Screen.examine(image), 0.64)

    def test_list_is_not_open_on_the_map_or_the_field(self):
        screen = RiftRoutes.Screen()
        for name in ("map_day.png", "map_night.png", "field_level.png", "night_field_2.png"):
            self.assertFalse(screen.list_open(picture(name)), name)

    def test_donut_screen_is_closed_with_b_only(self):
        """ドーナツ選択の画面では、会話送り（A を押すことがある）へ進まない。"""
        pressed = []

        class Console:
            def __init__(self):
                self.clock = 0.0

            def now(self):
                return self.clock

            def sleep(self, seconds):
                self.clock += seconds

            def frame(self):
                return "donut" if "B" not in pressed else "field"

            def press(self, name, ms=150):
                pressed.append(name)

        class FakeScreen:
            donut_select = staticmethod(lambda frame: frame == "donut")
            is_field = staticmethod(lambda frame: frame == "field")
            is_map = staticmethod(lambda frame: False)

        runner = RiftRoutes.FixedRunner(Console(), points=[], screen=FakeScreen())
        with mock.patch.object(rm, "skip_comments", side_effect=AssertionError("会話送りへ進んだ")):
            runner.clear_comments()
        self.assertEqual(set(pressed), {"B"})


class RideScreenTests(unittest.TestCase):
    """エレベーターの操作盤の「A 調べる」（F062）。画面は 11/29 の E14 の実機。"""

    def load(self, name):
        image = cv2.imread(str(HERE / "fixtures" / name))
        return image if image.shape[:2] == (720, 1280) else cv2.resize(image, (1280, 720), interpolation=cv2.INTER_CUBIC)

    def test_ride_prompt(self):
        screen = RiftRoutes.Screen()
        self.assertTrue(screen.ride_prompt(self.load("elevator_examine_e14.png")))
        for name in ("elevator_talk_e14.png", "elevator_front_e14.png", "elevator_far_e14.png", "in_range_full.png", "field_level.png"):
            self.assertFalse(screen.ride_prompt(self.load(name)), name)
        with mock.patch.object(RiftRoutes.Screen, "LABEL", False):
            self.assertTrue(screen.ride_prompt(self.load("elevator_talk_e14.png")), "ほかの言語では、A の印と光の柱だけで見る")

    def test_ride_prompt_needs_the_pillar_and_no_card(self):
        frame = self.load("elevator_examine_e14.png")
        screen = RiftRoutes.Screen()
        for found, want in (((RiftRoutes.PILLAR_AREA, 640 + RiftRoutes.PILLAR_PX), True), ((RiftRoutes.PILLAR_AREA - 1, 640), False),
                            ((90000, 640 + RiftRoutes.PILLAR_PX + 1), False), ((90000, 640 - RiftRoutes.PILLAR_PX - 1), False), (None, False)):
            with mock.patch.object(RiftRoutes.Screen, "pillar", staticmethod(lambda f, found=found: found)):
                self.assertEqual(screen.ride_prompt(frame), want, found)
        for kind in (rm.KIND_WILD, rm.KIND_BATTLE, rm.KIND_UNKNOWN):
            screen.card_kind = lambda f, kind=kind: kind
            self.assertFalse(screen.ride_prompt(frame), "ひずみの札が出ている時は、エレベーターとみない")

    CLIMBS = ("climb_e14.jpg", "climb_e17.jpg", "climb_e8.jpg")      # はしごの「A のぼる」
    OTHERS = ("elevator_examine_e14.png", "elevator_talk_e14.png", "prompt_sit_84.jpg", "prompt_pet_131.jpg", "prompt_talk_111.jpg", "in_range_full.png",
              "in_range_23.jpg", "prompt_roof_101.jpg", "climb_top_sit_e14.jpg", "climb_up_e17.jpg", "field_level.png")

    def test_climb_prompt(self):
        """はしごの「A のぼる」だけを見分ける（調べる・話しかける・座る・ふれあう・登っている途中・A の表示が無い画面では違う）。調査プログラムも同じ。"""
        screen = RiftRoutes.Screen()
        for name in self.CLIMBS:
            frame = self.load(name)
            self.assertGreaterEqual(screen.words(frame, RiftRoutes.CLIMB_TEMPLATES), 0.95, name)
            self.assertEqual([screen.climb_prompt(frame), core.climb_prompt(frame)], [True, True], name)
            self.assertEqual([screen.in_range(frame), screen.ride_prompt(frame), core.in_range(frame), core.examine_prompt(frame)], [False] * 4, "ひずみ・エレベーターの A とは別 " + name)
        for name in self.OTHERS:
            frame = self.load(name)
            self.assertLess(screen.words(frame, RiftRoutes.CLIMB_TEMPLATES), 0.62, name)
            self.assertEqual([screen.climb_prompt(frame), core.climb_prompt(frame)], [False, False], name)
            self.assertAlmostEqual(screen.words(frame, RiftRoutes.CLIMB_TEMPLATES), core.words_score(frame, (core.T_CLIMB,)), delta=0.02, msg=name)
        self.assertEqual(RiftRoutes.CLIMB_SCORE, 0.80)

    def test_climb_prompt_with_a_card_or_other_languages(self):
        """ひずみの札が出ていても、文字が「のぼる」なら登る（ひずみの A とは文字で見分ける）。文字で見分けられないほかの言語では、登らない。"""
        for name, seen in (("climb_e14.jpg", True), ("in_range_full.png", False)):
            for kind in (rm.KIND_WILD, rm.KIND_BATTLE, rm.KIND_UNKNOWN, None):
                screen = RiftRoutes.Screen()
                screen.card_kind = lambda f, kind=kind: kind
                self.assertEqual(screen.climb_prompt(self.load(name)), seen, (name, kind))
                with mock.patch.object(core.rm, "card_kind", lambda f, kind=kind: kind):
                    self.assertEqual(core.climb_prompt(self.load(name)), seen, (name, kind))
        with mock.patch.object(RiftRoutes.Screen, "LABEL", False):
            for name in ("climb_e14.jpg", "elevator_talk_e14.png", "field_level.png"):
                self.assertFalse(RiftRoutes.Screen().climb_prompt(self.load(name)), name)

    def test_pillar_is_the_same_as_the_survey(self):
        """光の柱の読みは、調査プログラムと同じ。"""
        for name in ("elevator_far_e14.png", "elevator_near_e14.png", "elevator_front_e14.png", "elevator_roof_e14.png", "elevator_examine_e14.png",
                     "elevator_talk_e14.png", "field_level.png", "center_roof_f064.png"):
            frame = self.load(name)
            found, want = RiftRoutes.Screen.pillar(frame), core.elevator_pillar(frame)
            self.assertEqual(found, None if want is None else (want["area"], want["cx"]), name)
        self.assertEqual([RiftRoutes.PILLAR_AREA, RiftRoutes.PILLAR_PX], [core.ELEVATOR_NEAR_AREA, core.ELEVATOR_NEAR_PX])


class CommandConsoleTests(unittest.TestCase):
    def test_button_and_dpad(self):
        command = FakeCommand()
        console = RiftRoutes.CommandConsole(command)
        console.press("A", 150)
        console.press("DOWN", 120)
        self.assertEqual(command.events[0], ("press", Button.A, 0.15, 0.0))
        self.assertEqual(command.events[1], ("press", Hat.BTM, 0.12, 0.0))

    def test_every_name_that_is_pressed_is_known(self):
        """部品が押す名前を全部変えられる（知らない名前だと実機で落ちる）。"""
        names = set(re.findall(r'console\.press\("([A-Z]+)"', Path(RiftRoutes.__file__).read_text(encoding="utf-8")))
        names |= set(re.findall(r"Button\.([A-Z]+)", Path(rm.__file__).read_text(encoding="utf-8")))
        names |= set(RiftRoutes.LIST_KEYS.values())
        self.assertLessEqual({"A", "B", "PLUS", "Y", "MINUS", "DOWN"}, names)
        console = RiftRoutes.CommandConsole(FakeCommand())
        for name in sorted(names):
            console.press(name, 100)

    def test_list_keys_cover_map_travel(self):
        self.assertEqual(set(MapTravel.LIST_BUTTONS.values()), set(RiftRoutes.LIST_KEYS))

    def test_stick_and_dash(self):
        command = FakeCommand()
        console = RiftRoutes.CommandConsole(command)
        console.stick("L", 450, 600, mag=0.5)
        _kind, direction, duration, _wait = command.events[0]
        self.assertEqual((direction.stick, round(direction.angle_for_show), direction.mag, duration), (Stick.LEFT, 90, 0.5, 0.6))
        command.events.clear()
        console.dash(90, 900)
        self.assertEqual([e[0] for e in command.events], ["hold", "hold", "end", "end"])
        self.assertEqual(command.events[0][2], 0.1)                 # 倒してから 0.1 秒
        self.assertEqual(command.events[1][1], Button.B)
        self.assertEqual(command.events[1][2], 0.8)                 # B は押しっぱなし
        self.assertEqual(command.events[2][1], Button.B)
        self.assertIs(command.events[3][1], command.events[0][1], "倒したのと同じ向きを離す（別の向きだと片方の軸が残る）")

    def test_same_stick_angles_as_the_bridge(self):
        """ブリッジ経由（-180〜180）とコマンド経由（0〜360）で、同じスティックの値になる。"""
        from survey_console import normal_angle
        for angle in (-90, -1.5, 0, 12.5, 90, 179.9, 180, 270, 359, 450):
            a, b = Direction(Stick.LEFT, normal_angle(angle)), Direction(Stick.LEFT, angle % 360)
            self.assertLessEqual(abs(a.x - b.x), 1, angle)
            self.assertLessEqual(abs(a.y - b.y), 1, angle)

    def test_frame_is_a_game_size_copy(self):
        command = FakeCommand(np.zeros((360, 640, 3), np.uint8))
        frame = RiftRoutes.CommandConsole(command).frame()
        self.assertEqual(frame.shape, (720, 1280, 3))
        command = FakeCommand()
        RiftRoutes.CommandConsole(command).frame()[:] = 255
        self.assertEqual(int(command.image.max()), 0)

    def test_no_frame_stops(self):
        command = FakeCommand()
        command.image = None
        with self.assertRaises(RiftRoutes.StopRun):
            RiftRoutes.CommandConsole(command).frame()

    def test_neutral_releases_everything(self):
        command = FakeCommand()
        RiftRoutes.CommandConsole(command).neutral()
        self.assertEqual(command.keys.released, [[]])

    def test_neutral_after_stop_does_nothing(self):
        """停止した後は keys が無い。ここで例外を出すと、停止が不具合による停止として扱われる。"""
        command = FakeCommand()
        command.keys = None
        RiftRoutes.CommandConsole(command).neutral()

    def test_command_stand_in_for_common_parts(self):
        command = FakeCommand()
        stand_in = RiftRoutes.ConsoleCommand(RiftRoutes.CommandConsole(command), lambda: None)
        stand_in.press(Button.MINUS, duration=0.15, wait=0.2)
        stand_in.press(Direction(Stick.RIGHT, 270), duration=0.18, wait=0.05)
        stand_in.etc_sendCommand("Lbutton_right")
        self.assertEqual(command.events[0][:2], ("press", Button.MINUS))
        self.assertEqual(command.events[2][1].stick, Stick.RIGHT)
        self.assertEqual(command.events[4][1], Hat.RIGHT)
        self.assertEqual(stand_in.camera.readFrame().shape, (720, 1280, 3))


class RuleTests(unittest.TestCase):
    """コマンド側の決まり。"""

    def setUp(self):
        self.text = Path(RiftRoutes.__file__).read_text(encoding="utf-8")

    def test_map_cursor_is_not_moved(self):
        """地図のカーソルをずらして確認する処理は、Commands の中では行わない（ユーザー指定 11/23）。"""
        for word in ("rm.scan", "rm.focus", "rm.set_pin", "rm.visit_all", "_pan_to", "_move_cursor", "_tilt_left"):
            self.assertNotIn(word, self.text.replace("MapTravel._move_cursor", ""))
        calls = set(re.findall(r"\brm\.([a-z_]+)\(", self.text))
        self.assertLessEqual(calls, {"is_spotted", "_score", "_template", "skip_comments", "open_view", "read_cursor", "detect", "close_view"})

    def test_no_files_are_made(self):
        for word in ("imwrite", "write_text", "mkdir", "mkdtemp", '"w"', '"a"'):
            self.assertNotIn(word, self.text, "記録を既定で作らない")

    def test_a_is_pressed_only_where_intended(self):
        """A を押すのは、会話送り（バトルゾーンの結果）・移動スポット・ベンチ・ひずみ・エレベーター・はしごと、屋上から渡るグライドだけ。"""
        self.assertEqual(self.text.count('console.press("A"'), 9, "ひずみは、ふつうに押す所と、前へ出ながら押す所の2つ")
        self.assertEqual([self.text.count("rotom_glide("), self.text.count("console.rotom_glide(90.0, **GLIDE)"), self.text.count("pressRep")], [5, 1, 1], "グライドの A の連打は、屋上から渡る所（glide）だけ（ほかは、読み出し・その関数の呼び出し）")


# ---------------------------------------------------------------- 実機の代わり
class World:
    """平面を歩く、実機の代わり。走り・歩きの速さは実機の測定どおり。壁（x0, y0, x1, y1）には入れない。
    視点は、L で主人公の向きに合い、右スティックで回る（450ms で 45°）。needs_view の時は、ひずみが視点の正面 35° 以内の時だけ A が出る。"""

    def __init__(self, start=(0.0, 0.0), camera=0.0, walls=()):
        self.start, self.camera, self.walls = start, camera, list(walls)
        self.warp_camera, self.facing, self.needs_view = camera, None, False
        self.behind = 0.0                      # カメラが主人公の後ろへ離れている距離（ひずみが映るかは、カメラから見て決まる）
        self.lift, self.floor, self.rift_floor = None, 0, 0          # エレベーター (x, y, 届く距離)・今いる階・ひずみのある階
        self.ladder, self.ladder_heading, self.top_camera = None, None, 0.0      # 屋上（階 1）のはしご (x, y, 届く距離)・はしごの方の向き（視点がその正面 35° 以内の時だけ「のぼる」が出る）・登った所の視点
        self.grab, self.climb_ups, self.ups = True, 5, 0         # A でつかまるか・登り切るまでの上の回数（None は登り切らない）・上を押した回数
        self.glide_from, self.glide_heading, self.glide_to, self.no_glide = None, 0.0, None, False      # 屋上（階 1）からグライドで渡れる所 (x, y, 届く距離)・向き・着く所（階 2）・関数が無い
        self.flown_at = self.flown_to = None   # 飛んだ時刻・その後に初めて動かした時刻
        self.landing, self.glide_fails, self.door = 0, False, False      # 着地まで、フィールドではない画面の枚数・呼んでも使えない・人などの A の表示が出ている
        self.brief, self.flash = False, 0.07   # 動いた直後の flash 秒だけ A が出るか
        self.lift_heading = None               # エレベーターの操作盤の方の向き（視点がその正面 35° 以内の時だけ「調べる」が出る。None はいつでも出る）
        self.ride_time, self.ride_until, self.ride_talk, self.roof_camera = 2.0, 0.0, False, 0.0      # 上がる秒数（None は動かない）・A で会話になる・上がった所の視点
        self.position, self.clock = start, 0.0
        self.kind = "field"                    # field / spotted / talk / night / donut / map
        self.rift = None                       # (x, y, 届く距離)
        self.card = None
        self.label = None                      # A の表示が「調べる」でない時の、調べるの度合い
        self.inputs = []
        self.after_move = None                 # 動いた後に呼ぶ（割り込みを起こす）
        self.moved_at, self.delay = -100.0, 0.0    # 最後に動いた時刻・止まってから A の表示が出るまでの秒数
        self.tilt, self.rift_tilt = 0, None    # 視点の上下（下が負。L で水平に戻る）・ひずみが映る上下の向き（None は水平）

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds

    def frame(self):
        self.clock += 0.05
        if self.kind == "fly":
            self.landing -= 1
            self.kind = "fly" if self.landing > 0 else "field"
        if self.kind == "ride" and self.clock >= self.ride_until:
            self.kind, self.floor, self.camera, self.facing = "field", 1, self.roof_camera, None
        shown = self.clock - self.moved_at >= self.delay
        if self.needs_view and self.rift is not None:
            eye = teach.ahead(self.position, self.camera, -self.behind)
            shown = shown and abs(teach.turn(teach.heading_to(eye, self.rift[:2]), self.camera)) <= 35
        if self.brief and self.clock - self.moved_at > self.flash:
            shown = False
        if self.rift_tilt is not None and self.tilt * self.rift_tilt <= 0:
            shown = False
        return {"kind": self.kind, "position": self.position, "rift": self.rift, "card": self.card, "shown": shown, "label": self.label,
                "lift": self.lift, "floor": self.floor, "rift_floor": self.rift_floor, "door": self.door,
                "lift_shown": self.lift_heading is None or abs(teach.turn(self.lift_heading, self.camera)) <= 35,
                "ladder": self.ladder, "ladder_shown": self.ladder_heading is None or abs(teach.turn(self.ladder_heading, self.camera)) <= 35}

    def arrive(self):
        """ワープした。"""
        self.position, self.camera, self.facing, self.floor, self.tilt = self.start, self.warp_camera, None, 0, 0

    def _move(self, angle, length):
        if self.flown_at is not None and self.flown_to is None:
            self.flown_to = self.started
        self.moved_at = self.clock
        self.facing = (angle + self.camera - 90) % 360
        heading = math.radians(self.facing)
        x, y = self.position
        for _ in range(max(1, int(length / 0.25))):
            nx, ny = x + 0.25 * math.cos(heading), y - 0.25 * math.sin(heading)
            if any(x0 <= nx <= x1 and y0 <= ny <= y1 for x0, y0, x1, y1 in self.walls):
                break
            x, y = nx, ny
        self.position = (x, y)

    def stick(self, side, angle, ms, mag=1.0):
        self.started = self.clock
        self.clock += ms / 1000.0
        if side == "R" and angle in (90, 270):
            self.inputs.append("R@{}".format(angle))
            self.tilt += 1 if angle == 90 else -1
            return
        if side == "R":
            self.inputs.append("R")
            self.camera = (self.camera - ms * 0.1 * math.cos(math.radians(angle))) % 360
            return
        if self.kind == "climb":                                 # はしごにつかまっている
            self.inputs.append(("up", round(angle, 1), ms))
            self.ups += angle == 90
            if self.climb_ups is not None and self.ups >= self.climb_ups:
                self.kind, self.floor, self.camera, self.facing = "field", 2, self.top_camera, None
            return
        self.inputs.append(("walk", round(angle, 1), ms))
        self._move(angle, teach.reach_of(ms, False))
        if self.after_move:
            self.after_move(self)

    def dash(self, angle, ms):
        self.started = self.clock
        self.inputs.append(("dash", round(angle, 1), ms))
        self.clock += ms / 1000.0
        self._move(angle, teach.reach_of(ms, True))
        if self.after_move:
            self.after_move(self)

    def press(self, name, ms=150):
        self.inputs.append(name)
        self.clock += ms / 1000.0
        if name == "A" and self.kind == "field":
            near = self.rift is not None and self.floor == self.rift_floor and math.hypot(self.position[0] - self.rift[0], self.position[1] - self.rift[1]) <= self.rift[2]
            lift = self.lift is not None and self.floor == 0 and math.hypot(self.position[0] - self.lift[0], self.position[1] - self.lift[1]) <= self.lift[2]
            ladder = self.ladder is not None and self.floor == 1 and math.hypot(self.position[0] - self.ladder[0], self.position[1] - self.ladder[1]) <= self.ladder[2]
            if ladder and not near:
                if self.grab:
                    self.kind, self.ups = "climb", 0
            elif near or not lift or self.ride_talk:
                self.kind = "donut" if near else "talk"
            elif self.ride_time is not None:
                self.kind, self.ride_until = "ride", self.clock + self.ride_time
        elif name == "B" and self.kind in ("donut", "talk"):
            self.kind = "field"
        elif name == "L" and self.facing is not None:
            self.camera, self.tilt = self.facing, 0

    def can_glide(self):
        return not self.no_glide

    def rotom_glide(self, direction, a_count, **times):
        """屋上の縁の手前で、飛ぶ向きの 12° 以内を向いていれば、隣の建物（階 2）へ渡る。違えば、通り（階 0）へ落ちる。視点は変わらない。"""
        if self.no_glide or self.glide_fails:
            return False
        self.inputs.append(("glide", direction, a_count, times))
        heading = (self.camera + direction - 90) % 360
        over = (self.floor == 1 and self.glide_from is not None and abs(teach.turn(heading, self.glide_heading)) <= 12
                and math.hypot(self.position[0] - self.glide_from[0], self.position[1] - self.glide_from[1]) <= self.glide_from[2])
        self.flown_at, self.flown_to = self.clock, None
        self.position, self.floor, self.facing = (self.glide_to, 2, heading) if over else (teach.ahead(self.position, heading, 5.0), 0, heading)
        if self.landing:
            self.kind = "fly"
        if self.after_move:
            self.after_move(self)
        return True

    def neutral(self, reset=False):
        self.inputs.append("neutral")


class WorldScreen:
    def is_field(self, frame):
        return frame["kind"] in ("field", "spotted", "night")

    def is_map(self, frame):
        return frame["kind"] == "map"

    def is_spotted(self, frame):
        return frame["kind"] == "spotted"

    def is_night(self, frame):
        return frame["kind"] == "night"

    def prompt(self, frame):
        if frame["kind"] != "field" or frame["rift"] is None or frame["card"] is not None or not frame.get("shown", True):
            return False
        x, y, reach = frame["rift"]
        return frame.get("floor", 0) == frame.get("rift_floor", 0) and math.hypot(frame["position"][0] - x, frame["position"][1] - y) <= reach

    def ride_prompt(self, frame):
        if frame["kind"] != "field" or frame.get("lift") is None or frame.get("floor", 0) or not frame.get("lift_shown", True):
            return False
        x, y, reach = frame["lift"]
        return math.hypot(frame["position"][0] - x, frame["position"][1] - y) <= reach

    def door(self, frame):
        return bool(frame.get("door"))

    def climb_prompt(self, frame):
        if frame["kind"] != "field" or frame.get("ladder") is None or frame.get("floor", 0) != 1 or not frame.get("ladder_shown", True):
            return False
        x, y, reach = frame["ladder"]
        return math.hypot(frame["position"][0] - x, frame["position"][1] - y) <= reach

    def in_range(self, frame):
        return self.prompt(frame) and frame.get("label") is None

    def other_prompt(self, frame):
        return frame["label"] if frame.get("label") is not None and self.prompt(frame) else 0.0

    def donut_select(self, frame):
        return frame["kind"] == "donut"

    def card_kind(self, frame):
        return frame["card"]


class WorldRunner(RiftRoutes.FixedRunner):
    """ワープ・朝・地図・会話の部分だけを台本に置き換える。"""

    def __init__(self, world, points=(), **kwargs):
        super().__init__(world, points=list(points), screen=WorldScreen(), log=lambda text: None, **kwargs)
        self.world, self.warps, self.mornings, self.cleared = world, [], 0, 0
        self.rifts, self.morning_kinds, self.travel_ok, self.clear_fails = [], [], True, 0

    def travel(self, spot):
        self.check_stop()
        self.warps.append(spot)
        if self.world.kind == "spotted":
            raise RiftRoutes.Spotted()
        if self.world.kind in ("talk", "donut"):
            raise RiftRoutes.Conversation()
        self.world.arrive()
        self.start_walk()
        return self.travel_ok

    def to_morning(self):
        self.mornings += 1
        if self.world.kind == "night":
            self.world.kind = "field"
        kind = self.morning_kinds.pop(0) if self.morning_kinds else "morning"
        if isinstance(kind, Exception):
            raise kind
        return kind

    def read_rifts(self, wanted=None):
        self.wanted = wanted
        return self.rifts

    def clear_comments(self):
        self.cleared += 1
        if self.clear_fails:
            self.clear_fails -= 1
            raise RiftRoutes.Stuck("会話が終わらない")
        self.world.kind = "field"


def entry(index=1, moves=((90.0, 2000, True), (0.0, 1000, False)), origin="QUASAR", status="confirmed", **extra):
    return dict({"id": index, "x": 30.0 * index, "y": 0.0, "origin": origin, "status": status,
                 "moves": None if moves is None else [list(m) for m in moves], "final": 0.0,
                 "path": [[30.0 * index, 40.0], [30.0 * index, 0.0]]}, **extra)


def end_of(world, item):
    """その入力で着く所。"""
    twin = World(world.start, world.warp_camera, world.walls)
    for angle, ms, dash in (move[:3] for move in item["moves"]):
        (twin.dash if dash else lambda a, m: twin.stick("L", a, m))(angle, ms)
    return twin.position


class GoTests(unittest.TestCase):
    def make(self, item=None, **kwargs):
        world = World(start=(50.0, 60.0), camera=30.0)
        item = item or entry()
        runner = WorldRunner(world, [item], **kwargs)
        world.rift = end_of(world, item) + (3.0,)
        return runner, world, item

    def test_reaches_with_the_moves_only(self):
        runner, world, item = self.make()
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(runner.warps, ["QUASAR"])
        self.assertEqual(world.inputs[:2], [("dash", 90.0, 2000), ("walk", 0.0, 1000)])
        self.assertEqual([i for i in world.inputs if isinstance(i, str)], ["A", "B"], "A は1回、ドーナツは選ばず B")
        self.assertEqual(world.kind, "field")
        self.assertEqual(runner.detail, {"attempts": 1, "nudges": 0, "way": RiftRoutes.PROCEDURE, "scene": "arrived"})

    def test_prompt_of_someone_else_is_not_pressed(self):
        """緑の札があっても、A の表示が「調べる」でなければ押さない（度合いを記録に残す）。"""
        runner, world, item = self.make()
        world.label = 0.48
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertNotIn("A", world.inputs)
        self.assertEqual(runner.detail["label"], 0.48)
        runner, world, item = self.make()
        runner.go(item)
        self.assertNotIn("label", runner.detail)

    def lifted(self, **extra):
        """地上の入力の終点にエレベーターがあり、屋上で 1 回歩いた先にひずみがある。"""
        item = entry(lift={"final": 0.0, "camera": 120.0}, roof=[[90.0, 1000, False]], final=90.0, **extra)
        runner, world, item = self.make(item)
        x, y = end_of(world, item)
        world.lift, world.roof_camera, world.rift_floor = (x, y, 1.5), 120.0, 1
        length, heading = self.walked(1000), math.radians(120.0)
        world.rift = (x + length * math.cos(heading), y - length * math.sin(heading), 3.0)
        return runner, world, item

    def test_rides_and_reaches(self):
        """地上の入力 → A を1回で上がる → 屋上の入力 → ひずみの A。上がった後は、歩いた道と視点を覚え直す（上がった所の視点で押す）。"""
        for seconds in (1.0, 8.0):
            runner, world, item = self.lifted()
            world.ride_time = seconds
            self.assertEqual(runner.go(item), "donut_select")
            self.assertEqual(world.inputs, [("dash", 90.0, 2000), ("walk", 0.0, 1000), "A", ("walk", 90.0, 1000), "A", "B"])
            self.assertEqual([runner.walked, runner.view, world.floor], [[(90.0, teach.reach_of(1000, False))], 0.0, 1])
            self.assertEqual(runner.detail, {"attempts": 1, "nudges": 0, "way": RiftRoutes.PROCEDURE, "scene": "arrived"})
        runner, world, item = self.lifted()
        item.pop("roof")
        world.rift = world.lift[:2] + (3.0,)
        self.assertEqual(runner.go(item), "donut_select", "屋上の入力がまだ無い地点")

    def test_flaky_ground_does_not_stop_the_steps_on_the_roof(self):
        """エレベーターで上がる地点は、地上の終点がばらついても（人に止められる回がある）、上がった後は今までどおり前へ少しずつ出る。"""
        for stability in (0.6, 0.8, 1.0):
            runner, world, item = self.lifted(stability=stability)
            heading = math.radians(120.0)
            world.rift = (world.rift[0] + 5.0 * math.cos(heading), world.rift[1] - 5.0 * math.sin(heading), 3.0)
            self.assertEqual(runner.go(item), "donut_select", stability)
            self.assertEqual([runner.detail["attempts"], runner.detail["scene"], runner.detail["nudges"]], [1, "forward", 2], stability)

    def test_points_without_a_lift_do_not_ride(self):
        runner, world, item = self.lifted()
        item.pop("lift")
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertNotIn("A", world.inputs)

    def test_steps_toward_the_panel(self):
        """「調べる」が出なければ、操作盤の方へ少しずつ出る（決まった回数だけ）。"""
        runner, world, item = self.lifted()
        x, y, reach = world.lift
        heading = math.radians(0.0 + 30.0 - 90)
        world.lift = (x + 2.6 * math.cos(heading), y - 2.6 * math.sin(heading), reach)
        world.rift = world.rift[:2] + (5.0,)
        self.assertEqual(runner.go(item), "donut_select")
        step = ("walk", 90.0, RiftRoutes.NUDGE_MS)           # 視点を合わせた後なので、まっすぐ前
        self.assertEqual(world.inputs[:8], [("dash", 90.0, 2000), ("walk", 0.0, 1000), "L", step, "L", step, "A", ("walk", 90.0, 1000)])
        runner, world, item = self.lifted()
        world.lift = None
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([world.inputs.count("A"), len(self.steps(world)), world.inputs.count("L"), len(runner.warps)],
                         [0, RiftRoutes.RIDE_NUDGES * (RiftRoutes.ATTEMPTS + 1), 2 * (RiftRoutes.ATTEMPTS + 1), RiftRoutes.ATTEMPTS + 1])
        self.assertIn("出ない", runner.detail["ride"])

    def test_view_is_turned_to_the_panel(self):
        """台の上にいても、視点がほかを向いていると「調べる」が出ない（11/30 E14）。L で、最後に押した向きへ視点を合わせる（歩かない）。
        操作盤の方が、最後に押した向きと違う時は、操作盤の方へ1歩出てから合わせ直す。見えている時は L も押さない。"""
        runner, world, item = self.lifted()
        world.lift_heading = (0.0 + world.camera - 90) % 360
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[:4], [("dash", 90.0, 2000), ("walk", 0.0, 1000), "L", "A"])
        runner, world, item = self.lifted()
        item["lift"] = {"final": 180.0, "camera": 120.0}
        world.lift, world.lift_heading = world.lift[:2] + (5.0,), (180.0 + world.camera - 90) % 360
        world.rift = world.rift[:2] + (5.0,)
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[:6], [("dash", 90.0, 2000), ("walk", 0.0, 1000), "L", ("walk", 270.0, RiftRoutes.NUDGE_MS), "L", "A"])
        runner, world, item = self.lifted()
        world.lift_heading = world.camera
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[:3], [("dash", 90.0, 2000), ("walk", 0.0, 1000), "A"])

    def test_lift_that_does_not_move(self):
        """A を押しても画面が変わらなければ、その回はあきらめる（押し続けない）。"""
        runner, world, item = self.lifted()
        world.ride_time = None
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([world.inputs.count("A"), world.inputs.count("B")], [RiftRoutes.ATTEMPTS + 1, 0])
        self.assertIn("上がらない", runner.detail["ride"])

    def test_talk_or_a_long_ride_is_closed_with_b(self):
        """A の後に会話になった・フィールドに戻らない時は、会話として送って次へ進む（A は1回のワープで1回だけ）。"""
        for talk, seconds in ((True, 2.0), (False, RiftRoutes.RIDE_WAIT + 30.0)):
            runner, world, item = self.lifted()
            world.ride_talk, world.ride_time = talk, seconds
            self.assertEqual(runner.go(item), "event")
            self.assertEqual([world.inputs.count("A"), runner.cleared], [RiftRoutes.ATTEMPTS, RiftRoutes.ATTEMPTS])

    def test_interruptions_around_the_lift(self):
        """「調べる」を待つ間・上がる間も、見つかった・夜・停止の指示で止まる。"""
        for kind, outcome in (("spotted", "spotted_stuck"), ("night", "night")):
            runner, world, item = self.lifted()
            world.lift = None

            def happen(w, kind=kind):
                if self.steps(w):
                    w.kind = kind
            world.after_move = happen
            self.assertEqual(runner.go(item), outcome)
            self.assertNotIn("A", world.inputs)
            self.assertEqual(len(self.steps(world)), 1, "すぐに止まる")
        runner, world, item = self.lifted()
        runner.should_stop = lambda: "停止の指示" if world.kind == "ride" else None
        self.assertEqual([runner.go(item), runner.reason], ["stopped", "停止の指示"])

    def climbing(self, **extra):
        """屋上の入力の先にはしごがあり、登った上で 1 回歩いた先にひずみがある。"""
        runner, world, item = self.lifted(climb={"final": 0.0, "camera": 80.0}, top=[[90.0, 1500, False]], **extra)
        x, y = world.rift[:2]                                # 屋上の入力の終点
        world.ladder, world.top_camera, world.rift_floor = (x, y, 1.5), 80.0, 2
        length, heading = self.walked(1500), math.radians(80.0)
        world.rift = (x + length * math.cos(heading), y - length * math.sin(heading), 3.0)
        return runner, world, item

    @staticmethod
    def ups(world):
        """はしごを登る時の、上の押し。"""
        return [i for i in world.inputs if isinstance(i, tuple) and i[0] == "up"]

    def test_climbs_and_reaches(self):
        """上がって屋上の入力 → 「のぼる」で A を1回 → 上を短く押して登り切る → 登った後の入力 → ひずみの A。登った後は、歩いた道と視点を覚え直す。"""
        for count in (1, 5, RiftRoutes.CLIMB_PUSHES):
            runner, world, item = self.climbing()
            world.climb_ups = count
            self.assertEqual(runner.go(item), "donut_select")
            self.assertEqual(world.inputs, [("dash", 90.0, 2000), ("walk", 0.0, 1000), "A", ("walk", 90.0, 1000), "A"]
                             + [("up", 90, RiftRoutes.CLIMB_MS)] * count + [("walk", 90.0, 1500), "A", "B"])
            self.assertEqual([runner.walked, runner.view, world.floor], [[(90.0, teach.reach_of(1500, False))], 0.0, 2])
            self.assertEqual(runner.detail, {"attempts": 1, "nudges": 0, "way": RiftRoutes.PROCEDURE, "scene": "arrived"})
        runner, world, item = self.climbing()
        item.pop("top")
        world.rift = world.ladder[:2] + (3.0,)
        self.assertEqual(runner.go(item), "donut_select", "登った後の入力がまだ無い地点")

    def test_points_without_a_ladder_do_not_climb(self):
        """はしごを登らない地点では、「のぼる」が出ていても A を押さない（乗る時の A だけ）。"""
        runner, world, item = self.climbing()
        item.pop("climb")
        self.assertEqual([runner.go(item), world.inputs.count("A"), self.ups(world)], ["no_prompt", RiftRoutes.ATTEMPTS + 1, []])

    def test_steps_toward_the_ladder(self):
        """「のぼる」が出なければ、L で視点を合わせ、はしごの方へ少しずつ出る（決まった回数だけ）。出なければ A も上も押さない。"""
        runner, world, item = self.climbing()
        x, y, reach = world.ladder
        heading = math.radians(0.0 + 120.0 - 90)             # はしごの方（final 0.0）は、上がった所の視点（120）から見た向き
        world.ladder = (x + 2.6 * math.cos(heading), y - 2.6 * math.sin(heading), reach)
        world.rift = world.rift[:2] + (5.0,)
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[3:9], [("walk", 90.0, 1000), "L", ("walk", 0.0, RiftRoutes.NUDGE_MS), "L", ("walk", 90.0, RiftRoutes.NUDGE_MS), "A"])
        self.assertEqual(world.inputs[9:15], [("up", 90, RiftRoutes.CLIMB_MS)] * 5 + [("walk", 90.0, 1500)], "登った後の視点から見た入力")
        runner, world, item = self.climbing()
        world.ladder = None
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([world.inputs.count("A"), len(self.steps(world)), self.ups(world), len(runner.warps)],
                         [RiftRoutes.ATTEMPTS + 1, RiftRoutes.RIDE_NUDGES * (RiftRoutes.ATTEMPTS + 1), [], RiftRoutes.ATTEMPTS + 1])
        self.assertIn("のぼる", runner.detail["ride"])

    def test_view_is_turned_to_the_ladder(self):
        """はしごのそばにいても、視点がほかを向いていると「のぼる」が出ない（12/1 E14）。L で、最後に押した向きへ視点を合わせる（歩かない）。見えている時は L も押さない。"""
        runner, world, item = self.climbing()
        item["roof"] = [[90.0, 500, False], [0.0, 500, False]]
        world.ladder, world.ladder_heading, world.rift = world.ladder[:2] + (9.0,), (0.0 + 120.0 - 90) % 360, world.rift[:2] + (9.0,)
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[3:7], [("walk", 90.0, 500), ("walk", 0.0, 500), "L", "A"])
        runner, world, item = self.climbing()
        world.ladder_heading = 120.0
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[3:5], [("walk", 90.0, 1000), "A"])

    def test_ladder_that_is_not_grabbed(self):
        """A を押してもつかまらなければ（フィールドのまま）、上を押さずにその回をあきらめる（押すと屋根を歩いて落ちる）。"""
        runner, world, item = self.climbing()
        world.grab = False
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([world.inputs.count("A"), self.ups(world)], [2 * (RiftRoutes.ATTEMPTS + 1), []])
        self.assertIn("登り始めない", runner.detail["ride"])

    def test_one_misread_screen_is_not_the_ladder(self):
        """A の後、1枚目だけフィールドではないように見えても、つかまったとみなさない（屋根の上で上を押さない）。"""
        runner, world, item = self.climbing()
        world.grab, frame, seen = False, world.frame, set()

        def misread():
            image, count = frame(), world.inputs.count("A")
            if world.inputs and world.inputs[-1] == "A" and count % 2 == 0 and count not in seen:      # はしごの A（1回のワープで、乗る A・はしごの A の順）の後の、1枚目だけ
                seen.add(count)
                image = dict(image, kind="climb")
            return image
        world.frame = misread
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([i for i in world.inputs if isinstance(i, tuple) and i[2] == RiftRoutes.CLIMB_MS], [], "屋根の上で、上を押さない")

    def test_ladder_that_does_not_end(self):
        """登り切らない（フィールドに戻らない）時は、決まった回数で止め、会話などの画面として閉じて、ワープからやり直す。"""
        runner, world, item = self.climbing()
        world.climb_ups = None
        self.assertEqual(runner.go(item), "event")
        self.assertEqual([len(self.ups(world)), world.inputs.count("A"), runner.cleared], [RiftRoutes.CLIMB_PUSHES * RiftRoutes.ATTEMPTS, 2 * RiftRoutes.ATTEMPTS, RiftRoutes.ATTEMPTS])

    def test_field_for_a_moment_is_not_the_top(self):
        """登っている途中で一瞬だけフィールドに見えても、登り切ったとみなさない。"""
        runner, world, item = self.climbing()
        seen, frame = [], world.frame

        def flicker():
            image = frame()
            if image["kind"] == "climb":
                seen.append(len(self.ups(world)))
                if world.ups == 2 and seen.count(2) == 1:
                    image = dict(image, kind="field")
            return image
        world.frame = flicker
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([len(self.ups(world)), seen.count(2)], [5, 2], "2回目の上の後に、見直してから続ける")

    def test_interruptions_around_the_ladder(self):
        """「のぼる」を待つ間の、見つかった・夜で止まる。登っている間は、停止の指示で止まる（登り切るまでの約2.5秒は、見つかった・夜は見ない）。"""
        for kind, outcome in (("spotted", "spotted_stuck"), ("night", "night")):
            runner, world, item = self.climbing()
            world.ladder = None

            def happen(w, kind=kind):
                if w.floor == 1 and self.steps(w):
                    w.kind = kind
            world.after_move = happen
            self.assertEqual(runner.go(item), outcome)
            self.assertEqual([world.inputs.count("A"), len(self.steps(world)), self.ups(world)], [1, 1, []], "すぐに止まる")
        runner, world, item = self.climbing()
        runner.should_stop = lambda: "停止の指示" if world.kind == "climb" and world.ups == 2 else None
        self.assertEqual([runner.go(item), runner.reason, len(self.ups(world))], ["stopped", "停止の指示", 2])

    def test_way_is_forgotten_where_the_roof_ends(self):
        """屋上の縁から落ちる地点（#37）は、落ち始める手から来た道を覚えない（見つかっても、縁へ走らない）。届くまでの動きは変わらない。"""
        for drop, kept, keep in ((None, 2, True), (1, 0, False), (2, 2, True)):
            runner, world, item = self.lifted(**({} if drop is None else {"roof_drop": drop}))
            item["roof"] = [[90.0, 500, False], [90.0, 500, False]]
            self.assertEqual(runner.go(item), "donut_select", drop)
            self.assertEqual([len(runner.walked), runner.keep_way], [kept, keep], drop)
            self.assertEqual(world.inputs, [("dash", 90.0, 2000), ("walk", 0.0, 1000), "A", ("walk", 90.0, 500), ("walk", 90.0, 500), "A", "B"])

    def flying(self, **extra):
        """屋上の入力の先からグライドで隣の建物へ渡り、渡った所から 1 回歩いた先にひずみがある。飛ぶ向きは、上がった所の視点（120）で 45°。"""
        runner, world, item = self.lifted(climb={"final": 45.0, "camera": 75.0, "glide": True}, top=[[90.0, 1500, False]], **extra)
        x, y = world.rift[:2]                                # 屋上の入力の終点
        world.glide_heading = (45.0 + 120.0 - 90) % 360
        start = teach.ahead((x, y), world.glide_heading, teach.reach_of(RiftRoutes.GLIDE_ALIGN, False))
        world.glide_from, world.glide_to, world.rift_floor = start + (1.5,), teach.ahead(start, world.glide_heading, 10.0), 2
        world.rift = tuple(teach.ahead(world.glide_to, world.glide_heading, self.walked(1500))) + (3.0,)
        return runner, world, item

    def test_glides_and_reaches(self):
        """上がって屋上の入力 → 飛ぶ向きへ少し歩いて L で視点を合わせる → ZA_ROTOM_GLIDE(dir=90) → 渡った後の入力 → ひずみの A。渡った後は、来た道を走って戻らない。"""
        for landing in (0, 3):
            runner, world, item = self.flying()
            world.landing = landing
            self.assertEqual(runner.go(item), "donut_select")
            flown = ("glide", 90.0, 20, {"a_duration": 0.05, "a_interval": 0.05, "a_wait": 1.2})
            self.assertEqual(world.inputs, [("dash", 90.0, 2000), ("walk", 0.0, 1000), "A", ("walk", 90.0, 1000), ("walk", 45.0, RiftRoutes.GLIDE_ALIGN), "L", flown,
                                            ("walk", 90.0, 1500), "A", "B"])
            self.assertEqual([runner.walked, runner.keep_way, world.floor], [[], False, 2])
            self.assertGreaterEqual(world.flown_to - world.flown_at, RiftRoutes.GLIDE_SETTLE, "着地して軒からよじ登り終わるまで、決まった長さを待ってから次を押す（その間もフィールドの画面）")
            self.assertEqual(runner.detail, {"attempts": 1, "nudges": 0, "way": RiftRoutes.PROCEDURE, "scene": "arrived"})
        runner, world, item = self.flying()
        item.pop("top")
        world.rift = tuple(world.glide_to) + (3.0,)
        self.assertEqual(runner.go(item), "donut_select", "渡った後の入力がまだ無い地点")
        self.assertEqual([RiftRoutes.GLIDE_WAITS, RiftRoutes.GLIDE_ALIGN, RiftRoutes.GLIDE_SETTLE], [10, 250, 2.0])

    def test_glide_that_is_not_available(self):
        """ZA_ROTOM_GLIDE を使えない（読み出せない・呼べない）時・人などの A の表示が出ている時は、その回をあきらめる（渡った後の入力も押さない）。読み出せない時は、縁へも歩かない。"""
        for change, near, word in (("gone", 0, "ZA_ROTOM_GLIDE"), ("missing", 0, "ZA_ROTOM_GLIDE"), ("fails", 1, "ZA_ROTOM_GLIDE"), ("door", 1, "A の表示")):
            runner, world, item = self.flying()
            world.no_glide, world.glide_fails, world.door = change == "gone", change == "fails", change == "door"
            if change == "missing":                              # グライドの無い接続
                runner.console = mock.Mock(wraps=world, spec=["now", "sleep", "frame", "press", "stick", "dash", "neutral"])
            self.assertEqual(runner.go(item), "no_prompt", change)
            walks = [i[2] for i in world.inputs if isinstance(i, tuple) and i[0] == "walk"]
            self.assertEqual([walks.count(1500), walks.count(RiftRoutes.GLIDE_ALIGN), [i for i in world.inputs if i[0] == "glide"]], [0, near * (RiftRoutes.ATTEMPTS + 1), []], change)
            self.assertEqual([world.inputs.count("A"), len(runner.warps)], [RiftRoutes.ATTEMPTS + 1, RiftRoutes.ATTEMPTS + 1])
            self.assertIn(word, runner.detail["ride"])

    def test_glide_that_falls(self):
        """通りへ落ちた時は、渡った後の入力を押しても A は出ず、ワープからやり直す（ひずみの A は押さない）。"""
        runner, world, item = self.flying()
        world.glide_heading = (world.glide_heading + 40) % 360
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([world.inputs.count("A"), len(runner.warps)], [RiftRoutes.ATTEMPTS + 1, RiftRoutes.ATTEMPTS + 1])

    def test_interruptions_around_the_glide(self):
        """飛ぶ前・着いた後の、見つかった・夜で止まる（飛ぶ前なら飛ばない）。着地を待つ間は、停止の指示で止まる。"""
        for kind, outcome in (("spotted", "spotted_stuck"), ("night", "night")):
            for before in (True, False):
                runner, world, item = self.flying()

                def happen(w, kind=kind, before=before):
                    steps = [i for i in w.inputs if isinstance(i, tuple) and i[0] in ("walk", "glide")]
                    if steps and steps[-1][0] == ("walk" if before else "glide") and steps[-1][2] in (RiftRoutes.GLIDE_ALIGN, 20):
                        w.kind = kind
                world.after_move = happen
                self.assertEqual(runner.go(item), outcome, (kind, before))
                self.assertEqual([i[0] for i in world.inputs if isinstance(i, tuple) and i[0] == "glide"], [] if before else ["glide"])
                self.assertEqual(world.inputs.count("A"), 1, "すぐに止まる")
                if not before:
                    self.assertEqual([i for i in world.inputs[world.inputs.index(next(i for i in world.inputs if i[0] == "glide")) + 1:] if isinstance(i, tuple)], [], "来た道を走らない")
        runner, world, item = self.flying()
        world.landing = 99
        runner.should_stop = lambda: "停止の指示" if world.kind == "fly" and 95 < world.landing < 98 else None      # 待っている間だけ
        self.assertEqual([runner.go(item), runner.reason], ["stopped", "停止の指示"])
        runner, world, item = self.flying()                       # L で視点を合わせた時に見つかった
        press = world.press

        def seen(name, ms=150):
            press(name, ms)
            if name == "L" and world.floor == 1:
                world.kind = "spotted"
        world.press = seen
        self.assertEqual([runner.go(item), [i for i in world.inputs if i[0] == "glide"]], ["spotted_stuck", []])
        runner, world, item = self.flying()                       # 渡った後の入力が無くても（教える時）、着いた所で見つかったことを知らせる
        runner.start_walk()
        world.after_move = lambda w: setattr(w, "kind", "spotted" if w.inputs[-1][0] == "glide" else w.kind)
        with self.assertRaises(RiftRoutes.Spotted):
            runner.cross(item["climb"])
        runner, world, item = self.flying()                       # 着地しない（フィールドに戻らない）
        world.landing = 10 ** 6
        self.assertEqual(runner.go(item), "event")
        self.assertEqual([world.inputs.count("B") >= RiftRoutes.GLIDE_BACKS * RiftRoutes.ATTEMPTS, world.inputs.count("A"), RiftRoutes.GLIDE_BACKS], [True, RiftRoutes.ATTEMPTS, 6], "B だけで閉じる")
        runner, world, item = self.flying()                       # 連打で会話などになったが、B で閉じられた
        world.landing, waited, press = RiftRoutes.GLIDE_WAITS + 2, [], world.press

        def timed(name, ms=150):
            if name == "B" and world.kind == "fly":
                waited.append(world.clock - world.flown_at)
            press(name, ms)
        world.press = timed
        self.assertEqual([runner.go(item), world.inputs.count("B")], ["donut_select", 2 + 1])
        self.assertGreaterEqual(waited[0], RiftRoutes.GLIDE_SETTLE + 0.5 * RiftRoutes.GLIDE_WAITS, "B を押す前に、0.5 秒ずつ待つ")

    def test_unconfirmed_moves_are_not_used_by_default(self):
        for status in ("taught", "replayed_2", None):
            runner, world, item = self.make(entry(status=status))
            self.assertEqual(runner.go(item), "unconfirmed")
            self.assertEqual([runner.warps, world.inputs], [[], []])
            self.assertEqual(runner.go(item, unconfirmed=True), "donut_select")

    def test_prompt_behind_the_camera_is_found_by_turning_the_view(self):
        """A の表示は、ひずみが画面に映っている時だけ出る（11/29 実機 #50）。着いた位置が合っていても視点が反対を向いていたら、
        ひずみの方を向いて L で視点を合わせる。ひずみの方を向いたら、それより前へは出ない。"""
        runner, world, item = self.make(entry(moves=((270.0, 1000, False),), final=270.0))
        world.needs_view = True
        x, y = end_of(world, item)
        heading = math.radians(270.0 + world.camera - 90)
        world.rift = (x + 2.5 * math.cos(heading), y - 2.5 * math.sin(heading), 3.0)
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.detail["nudges"], runner.detail["scene"]], [1, "faced"])
        self.assertEqual([i for i in world.inputs if isinstance(i, str)], ["L", "A", "B"])

    def test_view_is_turned_once_around_when_the_card_is_there(self):
        """final の向きが違っていても、緑の札が出ている（ひずみのそば）なら、その場で視点を1周回して A を探す。札が無ければ、最後のワープまで回さない。"""
        runner, world, item = self.make(entry(moves=((90.0, 1000, False),), final=90.0, nudges=1))
        world.needs_view, world.reaches = True, None
        x, y = end_of(world, item)
        heading = math.radians(210.0 + world.camera - 90)
        world.rift = (x + 1.5 * math.cos(heading), y - 1.5 * math.sin(heading), 4.0)
        runner.near_rift = lambda: True
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.detail["nudges"], runner.detail["scene"]], [1, "around"])
        self.assertLessEqual(world.inputs.count("R"), RiftRoutes.LOOKS)
        runner, world, item = self.make()
        world.rift = None
        runner.near_rift = lambda: False
        self.assertEqual(runner.go(item, search=False), "no_prompt")
        self.assertNotIn("R", world.inputs)
        self.assertEqual(runner.detail["cards"], [False, False])
        runner, world, item = self.make()
        world.rift = None
        runner.near_rift = lambda: True
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual(world.inputs.count("R"), 2 * RiftRoutes.LOOKS * (RiftRoutes.ATTEMPTS + 1), "着いた所と、前へ出た後に1周ずつ（最後のワープも、同じ所では2周しない）")
        self.assertEqual(runner.detail["cards"], [True, True])

    @staticmethod
    def walked(ms):
        """模擬の世界で、その長さの歩きで動く距離。"""
        return int(teach.reach_of(ms, False) / 0.25) * 0.25

    def beside(self, right, ahead, **extra):
        """固定移動で着いて前へ出切った所から見て、final の右へ right・前へ ahead の所にひずみがある（着いた所は ahead -6）。"""
        runner, world, item = self.make(entry(**extra))
        x, y = end_of(world, item)
        forward = math.radians(item["final"] + world.camera - 90)
        ahead += self.walked(RiftRoutes.NUDGE_MS) * RiftRoutes.NUDGES
        world.rift = (x + ahead * math.cos(forward) + right * math.sin(forward), y - ahead * math.sin(forward) + right * math.cos(forward), 3.0)
        runner.near_rift = lambda: False
        return runner, world, item

    @staticmethod
    def ring(world):
        """まわりを探した押し（視点での向き）。"""
        return [i[1] for i in world.inputs if isinstance(i, tuple) and i[0] == "walk" and i[2] == RiftRoutes.STEP_MS]

    WHOLE = [270.0] * 4 + [180.0] * 2 + [90.0] * 6 + [0.0] * 4 + [270.0] * 6      # 一周: 後ろ → 左 → 前 → 右 → 後ろ（前を向いた視点で）

    def test_around_is_searched_after_the_last_warp(self):
        """2回ワープしても見つからない時だけ、もう1回ワープして、前へ出切った所のまわりを決まった順に一周する（11/30: 届かなかった所の多くは、ひずみから 2〜7m の所に止まっていた）。"""
        for right, ahead, steps in ((0.0, -9.5, 4), (-3.5, -9.0, 5), (-6.0, -5.0, 7), (-6.0, 2.5, 11), (0.0, 6.0, 14), (6.0, 3.5, 16), (6.0, -4.0, 20), (6.0, -7.0, 22)):
            for final in (0.0, 200.0):
                runner, world, item = self.beside(right, ahead, search=1, final=final)
                self.assertEqual(runner.go(item), "donut_select", (right, ahead))
                self.assertEqual([runner.detail["attempts"], runner.detail["scene"], len(runner.warps)], [RiftRoutes.ATTEMPTS + 1, "search", RiftRoutes.ATTEMPTS + 1])
                self.assertEqual(self.ring(world), self.WHOLE[:steps], (right, ahead))
                self.assertEqual([runner.detail["nudges"], runner.detail["ring"]], [RiftRoutes.NUDGES + steps, steps], "探した歩数も寄せの回数に入る（まわりを歩いた歩数は、別にも残す）")

    def test_rift_ahead_of_the_camera_is_seen_while_walking_around(self):
        """視点は前を向いたままなので、横や後ろへ歩いている間に、前に映ったひずみで A の表示が出る。"""
        for right, ahead in ((-4.5, 2.0), (4.5, 3.0), (-3.5, -8.5), (-4.5, -3.0), (4.5, -4.0)):
            runner, world, item = self.beside(right, ahead, search=1)
            world.needs_view, world.behind = True, 3.5
            self.assertEqual(runner.go(item), "donut_select", (right, ahead))
            self.assertEqual([runner.detail["attempts"], runner.detail["scene"]], [RiftRoutes.ATTEMPTS + 1, "search"])
            self.assertTrue(0 < len(self.ring(world)) < len(self.WHOLE))

    def test_view_is_turned_where_it_arrived_and_where_it_went_forward(self):
        """着いた所・前へ出切った所の真横にあって画面に映っていないひずみは、歩かずに視点を1周回して見つける（11/30 #150・#112）。左右どちらでも同じ。"""
        for right in (2.5, -2.5):
            for ahead, nudges, looks in ((-6.0, 0, 1), (0.0, RiftRoutes.NUDGES, 2)):
                runner, world, item = self.beside(right, ahead, search=1, final=90.0)       # 着いた時の視点は final の向き
                world.needs_view = True
                self.assertEqual(runner.go(item), "donut_select", (right, ahead))
                self.assertEqual([runner.detail["attempts"], runner.detail["scene"], runner.detail["nudges"]], [RiftRoutes.ATTEMPTS + 1, "search", nudges])
                self.assertEqual([self.ring(world), "ring" in runner.detail], [[], False])
                self.assertTrue((looks - 1) * RiftRoutes.LOOKS < world.inputs.count("R") <= looks * RiftRoutes.LOOKS)

    def test_first_warps_are_not_changed(self):
        """1回目・2回目のワープの動きは変わらない（視点を回さず、まわりも歩かない）。search=False なら、そこで終える。"""
        for extra in ({"search": 1}, {}):
            runner, world, item = self.beside(-6.0, -5.0, **extra)
            self.assertEqual(runner.go(item, search=False), "no_prompt")
            self.assertEqual([len(runner.warps), self.ring(world), world.inputs.count("R")], [RiftRoutes.ATTEMPTS, [], 0])
            before = list(world.inputs)
            runner.go(item)
            self.assertEqual(world.inputs[len(before):2 * len(before)], before, "探す時も、2回目のワープまでは同じ入力")

    def test_number_of_steps_around_is_fixed(self):
        """見つからなくても、決まった歩数の一周だけで終える。視点を回すのは、着いた所・前へ出切った所・一周した後の1周ずつ。"""
        runner, world, item = self.make(entry(search=1))
        world.rift = None
        x, y = end_of(world, item)
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual(self.ring(world), self.WHOLE)
        self.assertEqual([len(runner.warps), world.inputs.count("R")], [RiftRoutes.ATTEMPTS + 1, 3 * RiftRoutes.LOOKS])
        self.assertEqual(runner.detail["cards"], [False, False])
        forward, step = math.radians(item["final"] + world.warp_camera - 90), self.walked(RiftRoutes.STEP_MS)
        ahead, right = self.walked(RiftRoutes.NUDGE_MS) * RiftRoutes.NUDGES - 4 * step, 2 * step
        self.assertAlmostEqual(world.position[0], x + ahead * math.cos(forward) + right * math.sin(forward), delta=0.3)
        self.assertAlmostEqual(world.position[1], y - ahead * math.sin(forward) + right * math.cos(forward), delta=0.3)

    def test_around_is_not_walked_near_a_zone(self):
        """ゾーンの近くの地点（search が 0）・登録に無い地点は、まわりへ歩かない。視点だけを、着いた所と前へ出切った所で1周ずつ回す。"""
        for extra in ({"search": 0}, {"search": None}, {}):
            runner, world, item = self.beside(-6.0, -5.0, **extra)
            self.assertEqual(runner.go(item), "no_prompt")
            self.assertEqual([self.ring(world), world.inputs.count("R")], [[], 2 * RiftRoutes.LOOKS])

    def test_flaky_end_is_not_searched_around(self):
        """終点がばらつく地点で緑の札も無い時は、まわりへも歩かない（違う所に着いたとみる）。視点だけを1周回す。"""
        runner, world, item = self.beside(-3.8, -6.0, search=1, stability=RiftRoutes.FLAKY - 0.01)
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([self.ring(world), self.steps(world), runner.detail["nudges"], world.inputs.count("R")], [[], [], 0, RiftRoutes.LOOKS])
        runner, world, item = self.beside(-6.0, -5.0, search=1, stability=RiftRoutes.FLAKY)
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([self.ring(world), runner.detail["nudges"]], [[], RiftRoutes.NUDGES], "ばらつきが小さくても、まわりへは歩かない")
        runner, world, item = self.beside(-3.8, -6.0, search=1, stability=1.0)
        self.assertEqual(runner.go(item), "donut_select")
        self.assertTrue(self.ring(world))

    def test_view_is_turned_when_the_card_appears_on_the_way(self):
        """まわりを歩いて緑の札が出たら、A の表示が無くても、そこで視点を1周回す。回すのは RING_LOOKS 回まで。"""
        runner, world, item = self.beside(-6.0, -5.25, search=1)
        world.needs_view = True
        runner.near_rift = lambda: math.hypot(world.position[0] - world.rift[0], world.position[1] - world.rift[1]) <= 3.0
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.detail["scene"], len(self.ring(world))], ["search", 7])
        runner, world, item = self.make(entry(search=1))
        world.rift = None
        runner.near_rift = lambda: bool(self.ring(world))
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([len(self.ring(world)), world.inputs.count("R")], [len(self.WHOLE), (3 + 2) * RiftRoutes.LOOKS], "途中で回すのは2回まで")

    def test_view_is_turned_after_walking_around(self):
        """一周し終えた所でも、視点を1周回す（止まった所の横や後ろにあった時）。"""
        runner, world, item = self.beside(6.0, -7.0, search=1)
        world.needs_view = True                          # カメラは主人公の所（behind 0）。真横のものは、歩いている間は映らない
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.detail["scene"], len(self.ring(world))], ["search", len(self.WHOLE)])
        self.assertGreater(world.inputs.count("R"), 2 * RiftRoutes.LOOKS)

    def test_turned_place_is_forgotten_after_a_warp(self):
        """1周回した所では、歩くまで回し直さない。ワープしたら、その覚えは消す。"""
        runner, world, _item = self.make()
        world.rift = None
        runner.start_walk()
        self.assertEqual([runner.look_once(), runner.look_once(), world.inputs.count("R")], ["none", "none", RiftRoutes.LOOKS])
        runner.start_walk()
        runner.look_once()
        self.assertEqual(world.inputs.count("R"), 2 * RiftRoutes.LOOKS)
        runner.push(90.0, 300)
        runner.look_once()
        self.assertEqual(world.inputs.count("R"), 3 * RiftRoutes.LOOKS)

    def test_only_missing_rifts_are_searched(self):
        """探すのは、2回とも「着いたが A の表示が無い」で終わった時だけ（移動先を確かめられない・会話などの時は、今までどおりの回数で終える）。"""
        runner, _world, item = self.make(entry(search=1))
        runner.travel_ok = False
        self.assertEqual(runner.go(item), "travel_failed")
        self.assertEqual(len(runner.warps), RiftRoutes.ATTEMPTS)
        for last in ("no_donut_screen", "prompt_lost"):
            runner, world, item = self.make(entry(search=1))
            runner.press_a = lambda stay=False, room=0: last
            self.assertEqual(runner.go(item), last)
            self.assertEqual([len(runner.warps), world.inputs.count("R")], [RiftRoutes.ATTEMPTS, 0])

    def test_search_ends_when_interrupted(self):
        """まわりを探している間に、ピンクなどの札が出た・見つかった・会話・夜・停止の指示になった時は、そこで終える。A は押さない。"""
        for kind, outcome in (("card", "other_rift"), ("spotted", "spotted_stuck"), ("talk", "event"), ("night", "night"), ("stop", "stopped")):
            runner, world, item = self.make(entry(search=1))
            world.rift = None
            if kind == "stop":
                runner.should_stop = lambda: "停止の指示" if self.ring(world) else None

            def happen(w, kind=kind):
                if self.ring(w) and kind != "stop":
                    w.card, w.kind = (rm.KIND_BATTLE, w.kind) if kind == "card" else (w.card, kind)
            world.after_move = happen
            self.assertEqual(runner.go(item), outcome)
            self.assertNotIn("A", world.inputs)
            self.assertEqual(len(runner.warps), RiftRoutes.ATTEMPTS + 1)
            self.assertEqual(self.ring(world)[0], 270.0)
            if kind != "spotted":                        # 見つかった時は、来た道を戻る（同じ長さの押しがある）
                self.assertEqual(len(self.ring(world)), 1, kind)

    def test_view_is_turned_before_stepping_forward(self):
        """緑の札が出ている時は、前へ出る前に視点を1周回す（向きが違うだけの時に、前へ出て通り過ぎない: 11/29 #78）。"""
        runner, world, item = self.make(entry(moves=((90.0, 1000, False),), final=90.0))
        world.needs_view = True
        x, y = end_of(world, item)
        heading = math.radians(210.0 + world.camera - 90)
        world.rift = (x + 1.5 * math.cos(heading), y - 1.5 * math.sin(heading), 3.5)       # final と違う向き。前へ出ると遠くなる
        runner.near_rift = lambda: True
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.detail["nudges"], runner.detail["scene"]], [1, "around"])

    def test_steps_after_turning_around_go_the_same_way(self):
        """視点を1周回した後に前へ出る時も、L で合わせ直して final と同じ向き（地図の向き）へ出る。"""
        runner, world, item = self.make(entry(final=200.0))
        world.rift = None
        runner.near_rift = lambda: True
        original = runner.look_around

        def look_around():
            state = original()
            world.camera = (world.camera + 50.0) % 360           # 視点の回り方は、見込みと違うことがある
            return state
        runner.look_around = look_around
        x, y = end_of(world, item)
        runner.go(item)
        heading = math.radians(200.0 + world.warp_camera - 90)
        length = teach.reach_of(RiftRoutes.NUDGE_MS, False) * RiftRoutes.NUDGES
        self.assertAlmostEqual(world.position[0], x + length * math.cos(heading), delta=1.0)
        self.assertAlmostEqual(world.position[1], y - length * math.sin(heading), delta=1.0)

    def test_flaky_end_without_the_card_is_not_walked_further(self):
        """終点が大きくばらつく地点で緑の札も無い時は、違う所に着いたとみて、前へ出ない（向きを確かめていない）。"""
        runner, world, item = self.make(entry(stability=RiftRoutes.FLAKY - 0.01))
        world.rift = None
        runner.near_rift = lambda: False
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual(runner.detail["nudges"], 0)
        runner, world, item = self.make(entry(stability=0.8))
        self.shift(world, item, 6.0)
        runner.near_rift = lambda: True
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[2], ("walk", 0.0, RiftRoutes.NUDGE_MS), "緑の札が出ていれば、ばらつく地点でも先にひずみの方へ出る")

    def test_end_that_is_a_little_flaky_is_walked_forward_last(self):
        """ばらつきが小さい地点（合った割合 FLAKY 以上）は、視点を合わせても見つからない時に、前へ少しずつ出る（11/30 #111: ひずみが 5m 先に見えたまま終わった）。
        1歩目で向き直ったところへ視点を合わせ直す。視点を合わせただけで見つかる時は、今までどおり歩かない。"""
        self.assertEqual(RiftRoutes.FLAKY, 0.8)
        runner, world, item = self.make(entry(stability=RiftRoutes.FLAKY, final=200.0))
        runner.near_rift = lambda: False
        world.needs_view = True
        x, y = end_of(world, item)
        heading = math.radians(200.0 + world.camera - 90)
        world.rift = (x + 6.5 * math.cos(heading), y - 6.5 * math.sin(heading), 3.0)
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.detail["attempts"], runner.detail["scene"], runner.detail["nudges"]], [1, "forward", 4])
        self.assertEqual([i for i in world.inputs if isinstance(i, str)], ["L", "L", "A", "B"])
        self.assertEqual([i if isinstance(i, str) else i[0] for i in world.inputs[2:5]], ["L", "walk", "L"])
        runner, world, item = self.make(entry(stability=RiftRoutes.FLAKY, moves=((270.0, 1000, False),), final=90.0))
        runner.near_rift = lambda: False
        world.needs_view = True
        x, y = end_of(world, item)
        heading = math.radians(270.0 + world.camera - 90)
        world.rift = (x + 2.5 * math.cos(heading), y - 2.5 * math.sin(heading), 3.0)
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.detail["scene"], runner.detail["nudges"]], ["faced", 0], "歩いて来た向きに視点を合わせただけで見つかる")
        runner, world, item = self.make(entry(stability=RiftRoutes.FLAKY, nudges=2))
        runner.near_rift = lambda: False
        world.rift = None
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual(len(self.steps(world)), 2 * (RiftRoutes.ATTEMPTS + 1), "ゾーンのそばの上限は守る")

    def test_spotted_conversation_or_night_while_waiting_for_the_prompt(self):
        """A を待つ間に見つかった・会話になった・夜になった時は、前へ出ず、A も押さない（A の表示が出ていても）。"""
        for kind, outcome in (("spotted", "spotted_stuck"), ("talk", "event"), ("night", "night")):
            runner, world, item = self.make()
            world.delay = 0.5
            frames, original = {"n": 0}, world.frame

            def frame(kind=kind, frames=frames, original=original, world=world):
                picture = original()
                frames["n"] += 1
                if frames["n"] >= 5:                             # 2手を押し終えた後の、待ちの間から
                    world.kind = kind
                return dict(picture, kind=world.kind)
            world.frame = frame
            self.assertEqual(runner.go(item), outcome)
            self.assertNotIn("A", world.inputs)
            self.assertNotIn(("walk", item["final"], RiftRoutes.NUDGE_MS), world.inputs)

    def test_a_is_not_pressed_while_spotted(self):
        """A の表示が出ていても、見つかっている時は押さない。"""
        runner, world, _item = self.make()
        world.position = world.rift[:2]
        original = runner.screen.in_range
        world.kind = "spotted"
        runner.screen.in_range = lambda frame: True
        with self.assertRaises(RiftRoutes.Spotted):
            runner.press_a()
        self.assertNotIn("A", world.inputs)
        runner.screen.in_range = original

    def test_stay_leaves_the_donut_screen(self):
        runner, world, item = self.make()
        self.assertEqual(runner.go(item, stay=True), "donut_select")
        self.assertEqual(world.kind, "donut")
        self.assertNotIn("B", world.inputs)

    def shift(self, world, item, length):
        x, y, reach = world.rift
        heading = math.radians(item["final"] + world.camera - 90)
        world.rift = (x + length * math.cos(heading), y - length * math.sin(heading), reach)

    def test_small_shift_is_covered_by_stepping_forward(self):
        runner, world, item = self.make()
        self.shift(world, item, 6.0)                       # 3px 足りない
        self.assertEqual(runner.go(item), "donut_select")
        self.assertTrue(1 <= runner.detail["nudges"] <= RiftRoutes.NUDGES)
        self.assertEqual(runner.detail["nudges"], len(self.steps(world)), "寄せた回数が分かる")
        self.assertEqual(len(set(self.steps(world)[1:])), 1, "視点を合わせた後は、まっすぐ前")
        self.assertEqual(world.inputs.count("L"), 1)

    @staticmethod
    def steps(world):
        """前へ出た押し（固定移動より後の、短い歩き）。"""
        return [i for i in world.inputs if isinstance(i, tuple) and i[0] == "walk" and i[2] == RiftRoutes.NUDGE_MS]

    def test_steps_after_the_view_is_turned_go_the_same_way(self):
        """L で視点を合わせた後も、final と同じ向き（地図の向き）へ出る。"""
        runner, world, item = self.make(entry(final=200.0))
        world.rift = None
        x, y = end_of(world, item)
        runner.go(item)
        heading = math.radians(200.0 + world.warp_camera - 90)
        length = teach.reach_of(RiftRoutes.NUDGE_MS, False) * RiftRoutes.NUDGES
        self.assertAlmostEqual(world.position[0], x + length * math.cos(heading), delta=1.0)
        self.assertAlmostEqual(world.position[1], y - length * math.sin(heading), delta=1.0)

    def test_stepping_forward_is_limited_near_a_zone(self):
        """ゾーンのそばの地点は、前へ出てよい回数が登録にある。"""
        runner, world, item = self.make(entry(nudges=1))
        self.shift(world, item, 6.0)
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual(len(self.steps(world)), RiftRoutes.ATTEMPTS + 1)
        runner, world, item = self.make(entry(nudges=0))
        self.shift(world, item, 6.0)
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual(self.steps(world), [], "0 の地点は歩かず、視点だけを合わせる")
        self.assertIn("L", world.inputs)

    def test_no_rift_is_given_up_after_the_set_number_of_tries(self):
        runner, world, item = self.make()
        world.rift = None
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual(len(runner.warps), RiftRoutes.ATTEMPTS + 1)
        self.assertEqual(len(self.steps(world)), RiftRoutes.NUDGES * (RiftRoutes.ATTEMPTS + 1), "決まった回数だけ")
        self.assertNotIn("A", world.inputs, "A の表示と札が無い時は A を押さない")

    def test_battle_rift_is_not_approached_further(self):
        for kind in (rm.KIND_BATTLE, rm.KIND_UNKNOWN):
            runner, world, item = self.make()
            world.card = kind
            self.assertEqual(runner.go(item), "other_rift")
            self.assertNotIn("A", world.inputs)
            self.assertNotIn(("walk", item["final"], RiftRoutes.NUDGE_MS), world.inputs)

    def test_second_try_can_reach(self):
        """1回目は人にぶつかって届かない → ワープからやり直す。"""
        runner, world, item = self.make()
        person = {"count": 0}

        def bump(w):
            person["count"] += 1
            if person["count"] == 1:
                w.position = (w.position[0] + 15.0, w.position[1] + 15.0)
        world.after_move = bump
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(len(runner.warps), 2)
        self.assertEqual(runner.detail["attempts"], 2)

    def test_without_moves_nothing_is_pressed(self):
        runner, world, _item = self.make()
        self.assertEqual(runner.go(entry(2, moves=None)), "no_moves")
        self.assertEqual([runner.warps, world.inputs], [[], []])

    def test_wrong_spot_is_not_walked(self):
        runner, world, item = self.make()
        runner.travel_ok = False
        self.assertEqual(runner.go(item), "travel_failed")
        self.assertEqual(world.inputs, [])

    def test_spotted_goes_back_the_way_it_came(self):
        runner, world, item = self.make()

        def seen(w):
            if len(w.inputs) == 1:
                w.kind = "spotted"
            elif len(w.inputs) == 2:
                w.kind = "field"
        world.after_move = seen
        self.assertEqual(runner.go(item), "spotted")
        self.assertEqual(world.inputs[1], ("dash", 270.0, 2000), "1手目（90°）を、同じ長さだけ逆へ")
        self.assertNotIn("A", world.inputs)

    def test_escape_stays_on_the_path(self):
        """見つかったままなら、来た道の中だけを戻って・進んでを繰り返す（道から外れて走らない）。歩きの手は同じ距離だけ。"""
        runner, world, _item = self.make()
        runner.walked = [(90.0, 17.2), (0.0, 5.5)]
        world.kind = "spotted"
        self.assertFalse(runner.escape())
        self.assertEqual([i[1] for i in world.inputs[:4]], [180.0, 270.0, 90.0, 0.0])
        for push, px in zip(world.inputs[:4], (5.5, 17.2, 17.2, 5.5)):
            self.assertAlmostEqual(teach.reach_of(push[2], push[0] == "dash"), px, delta=0.1)
        self.assertEqual(len(world.inputs), RiftRoutes.ESCAPE_PUSHES, "走る回数に上限がある")

    def walk_back(self, walked, view=0.0, facing=None):
        """来た道 walked を戻った時に通った位置（出た所を 0 とする）。"""
        world = World(start=(0.0, 0.0), camera=30.0)
        runner = WorldRunner(world, [])
        for angle, px in walked:
            heading = math.radians(angle + world.warp_camera - 90)
            world.position = (world.position[0] + px * math.cos(heading), world.position[1] - px * math.sin(heading))
        world.camera, world.facing = (30.0 + (view or 0.0)) % 360, None if facing is None else (facing + 30.0 - 90) % 360
        runner.walked, runner.view, runner.facing, world.kind = list(walked), view, facing, "spotted"
        spots = []
        world.after_move = lambda w: spots.append(w.position)
        with mock.patch.object(RiftRoutes, "ESCAPE_PUSHES", len(RiftRoutes.legs_of(walked))):
            runner.escape()
        return spots, world

    def test_way_back_uses_the_distance_really_moved(self):
        """走り4秒の押しが壁で 5px しか動かなかった時は、戻りも 5px だけ（来た道からはみ出さない）。短い寄せは、まとめて同じ距離だけ歩く。"""
        spots, _world = self.walk_back([(90.0, 5.0), (0.0, 20.0)] + [(45.0, 1.1)] * 6)
        self.assertLessEqual(math.hypot(*spots[-1]), 1.5, "出た所へ戻る")
        self.assertEqual(len(spots), 3, "寄せの6回は1つにまとめる")
        legs = RiftRoutes.legs_of([(10.0, 2.0), (0.0, 30.0)])
        self.assertEqual(len(legs), 1)
        self.assertAlmostEqual(legs[0][0], 0.6, delta=0.3, msg="向きは長い方に近い（短い方の向きで長い区間を戻らない）")
        self.assertAlmostEqual(legs[0][1], 32.0, delta=0.2)
        for px in (0.6, 1.1, 2.9, 3.0, 6.6, 20.0, 34.0):
            ms, dash = RiftRoutes.push_back(px)
            self.assertAlmostEqual(teach.reach_of(ms, dash), px, delta=0.15, msg="{}px".format(px))

    def test_way_back_after_the_view_was_turned(self):
        """L で視点を合わせた後・視点を1周回した後も、地図の向きとして来た道を戻る。"""
        walked = [(90.0, 20.0), (200.0, 8.0)]
        for view, facing in ((110.0, 200.0), (None, 200.0)):
            spots, world = self.walk_back(walked, view=view, facing=facing)
            self.assertLessEqual(math.hypot(*spots[-1]), 1.5, "視点 {}".format(view))
            self.assertEqual("L" in world.inputs, view is None, "分からない時だけ L で合わせる")

    def test_escaping_again_stays_on_the_path(self):
        """途中まで戻って離れた後にまた見つかっても、今いる所から戻る（前の道の終わりからやり直さない: 11/29 確認役の指摘）。"""
        world = World(start=(0.0, 0.0), camera=30.0)
        runner = WorldRunner(world, [])
        walked = [(90.0, 20.0), (0.0, 20.0)]                     # A→B→C
        corners = [(0.0, 0.0)]
        for angle, px in walked:
            heading = math.radians(angle + 30.0 - 90)
            corners.append((corners[-1][0] + px * math.cos(heading), corners[-1][1] - px * math.sin(heading)))
        world.position, runner.walked = corners[-1], list(walked)
        for expected in (corners[1], corners[0]):                # 1回走るごとに離れられて、また見つかる
            world.kind = "spotted"
            world.after_move = lambda w: setattr(w, "kind", "field")
            self.assertTrue(runner.escape())
            self.assertLessEqual(math.hypot(world.position[0] - expected[0], world.position[1] - expected[1]), 0.5)
        world.kind = "spotted"                                   # 出発点まで戻った後は、その場で待つ
        self.assertFalse(runner.escape())
        self.assertLessEqual(math.hypot(*world.position), 0.5)
        world.position, runner.walked, world.kind, world.after_move = corners[-1], list(walked), "spotted", None
        for _ in range(3):                                       # 離れられないまま何度呼んでも、道の角の上にいる
            self.assertFalse(runner.escape())
            self.assertLessEqual(min(math.hypot(world.position[0] - x, world.position[1] - y) for x, y in corners), 0.6)

    def test_defeated_forgets_the_path(self):
        """逃げる途中で倒された（会話の画面になった）時は、来た道の上にいないので、次に見つかっても走らない。"""
        runner, world, _item = self.make()
        runner.walked, world.kind = [(90.0, 20.0)], "talk"
        self.assertTrue(runner.escape())
        world.inputs.clear()
        world.kind = "spotted"
        self.assertFalse(runner.escape())
        self.assertEqual(world.inputs, [])

    def test_escape_after_looking_around(self):
        """視点を1周回した後（視点の向きが分からない）に見つかっても、L で合わせてから来た道を戻る。"""
        runner, world, item = self.make(entry(moves=((90.0, 1000, False),), final=90.0, nudges=1))
        world.rift = None
        runner.near_rift = lambda: True
        original = runner.look_around

        def look_around():
            state = original()
            world.camera = (world.camera + 77.0) % 360           # 視点の回り方は、見込みと違うことがある
            world.kind = "spotted"
            runner.guard(world.frame())
            return state
        runner.look_around = look_around
        spots = []
        world.after_move = lambda w: spots.append((w.kind, w.position))
        with mock.patch.object(RiftRoutes, "ESCAPE_PUSHES", 1):      # 固定移動と寄せは同じ向きなので、1区間
            self.assertEqual(runner.go(item), "spotted_stuck")
        self.assertEqual(world.inputs.count("L"), 2, "着いた後の1回と、逃げる前の1回")
        back = [p for kind, p in spots if kind == "spotted"]
        self.assertLessEqual(math.hypot(back[-1][0] - world.start[0], back[-1][1] - world.start[1]), 1.5, "出た所へ戻る")

    def test_spotted_before_walking_waits_there(self):
        """ワープした所で見つかった時は、確かめていない向きへ走らず、その場で待つ。"""
        runner, world, _item = self.make()
        world.kind = "spotted"
        self.assertFalse(runner.escape())
        self.assertEqual(world.inputs, [])
        self.assertLess(world.clock, 60.0)

    def test_path_is_kept_until_the_next_arrival(self):
        """届いた後に見つかって、次のワープができない時も、来た道が分かる（ワープで着くまで消さない）。"""
        runner, world, item = self.make()
        self.assertEqual(runner.go(item), "donut_select")
        self.assertTrue(runner.walked)
        world.kind = "spotted"
        world.inputs.clear()
        self.assertEqual(runner.go(item), "spotted_stuck")
        self.assertEqual(world.inputs[0][1], 180.0, "最後の歩き（0°）の逆から戻る")
        self.assertIsInstance(world.inputs[0], tuple)

    def test_spotted_and_cannot_leave(self):
        runner, world, item = self.make()
        world.after_move = lambda w: setattr(w, "kind", "spotted")
        self.assertEqual(runner.go(item), "spotted_stuck")
        self.assertLessEqual(len(world.inputs), 1 + RiftRoutes.ESCAPE_PUSHES)

    def test_defeated_while_leaving(self):
        """逃げる途中で倒されると会話の画面になる。送って戻り、その地点は見つかったとして終える。"""
        runner, world, item = self.make()

        def seen(w):
            w.kind = "spotted" if len(w.inputs) == 1 else "talk"
        world.after_move = seen
        self.assertEqual(runner.go(item), "spotted")
        self.assertEqual(runner.cleared, 1)

    def test_conversation_is_cleared_and_tried_again(self):
        runner, world, item = self.make()

        def talk(w):
            if len(w.inputs) == 1:
                w.kind = "talk"
        world.after_move = talk
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.cleared, len(runner.warps)], [1, 2])

    def test_night_screen_is_not_a_conversation(self):
        """夜になった時の画面（フィールドではない）を送ったら夜だった: 会話として2回目へ行かず、夜として終える（11/29 18:54 #41）。"""
        runner, world, item = self.make()

        def fall(w):
            w.kind = "talk"
        world.after_move = fall
        runner.clear_comments = lambda: setattr(world, "kind", "night")
        self.assertEqual(runner.go(item), "night")
        self.assertEqual(len(runner.warps), 1)

    def test_conversation_every_time(self):
        runner, world, item = self.make()
        world.after_move = lambda w: setattr(w, "kind", "talk")
        self.assertEqual(runner.go(item), "event")
        self.assertEqual(len(runner.warps), RiftRoutes.ATTEMPTS)

    def test_conversation_that_does_not_end(self):
        runner, world, item = self.make()
        runner.clear_fails = 1
        world.after_move = lambda w: setattr(w, "kind", "talk")
        self.assertEqual(runner.go(item), "stuck")
        self.assertIn("会話", runner.reason)

    def test_night_stops_the_walk(self):
        runner, world, item = self.make()
        world.after_move = lambda w: setattr(w, "kind", "night")
        self.assertEqual(runner.go(item), "night")
        self.assertEqual(len([i for i in world.inputs if isinstance(i, tuple)]), 1, "夜になったら次の手を押さない")

    def test_a_is_not_pressed_when_the_prompt_is_gone(self):
        runner, world, item = self.make()
        runner.approach = lambda e, search=False: "ready"
        world.rift = None
        self.assertEqual(runner.go(item), "prompt_lost")
        self.assertNotIn("A", world.inputs)

    def brief_case(self, flash=0.07, **extra):
        """final の向きへ出た直後の一瞬（flash 秒）だけ A が出て、すぐ消える。"""
        runner, world, item = self.make(entry(final=200.0, **extra))
        self.shift(world, item, 3.4)
        world.brief, world.flash = True, flash
        return runner, world, item

    @staticmethod
    def walks(world):
        return [i for i in world.inputs if isinstance(i, tuple)]

    def test_prompt_that_shows_only_for_a_moment(self):
        """A を押す直前に表示が消えたら、ひずみの方へ1回ずつ短く出て、表示が出たら待たずに A を1回押す（12/1 #20）。倒したままにはしない。"""
        runner, world, item = self.brief_case()
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[2:], [("walk", 200.0, RiftRoutes.NUDGE_MS), ("walk", 200.0, RiftRoutes.NUDGE_MS), "A", "B"])
        self.assertEqual([runner.detail["attempts"], runner.detail["creep"], runner.detail["nudges"]], [1, True, 2])
        self.assertEqual(runner.room, RiftRoutes.NUDGES - 2, "前へ出た分は、残りの回数から引く")
        runner, world, item = self.make()
        self.assertEqual(runner.go(item), "donut_select")
        self.assertNotIn("creep", runner.detail, "表示が出たままなら、出ない")
        self.assertEqual(len(self.walks(world)), 2)

    def test_creep_after_a_press_that_did_nothing(self):
        """表示が見えて A を押したのに何も起きない時（押した時には表示が消えていた: 12/1 04:30 #20）は、少し前へ出ながらもう一度だけ押す。
        前へ出てよい回数が無い所・押した後に会話などの画面になった時は、出ない。出ても表示が出なければ、そこで終える。"""
        def case(**extra):
            runner, world, item = self.brief_case(flash=0.12, **extra)
            press = world.press

            def weak(name, ms=150):
                if name == "A" and world.clock - world.moved_at > 0.08:      # 見えていても、押した時には効かない
                    world.inputs.append(name)
                    world.clock += ms / 1000.0
                    return
                press(name, ms)
            world.press = weak
            return runner, world, item
        runner, world, item = case()
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(world.inputs[2:], [("walk", 200.0, RiftRoutes.NUDGE_MS), "A", ("walk", 200.0, RiftRoutes.NUDGE_MS), "A", "B"])
        self.assertEqual(runner.detail["creep"], 1, "1歩出て押し直した")
        self.assertEqual([runner.detail["attempts"], runner.detail["creep"]], [1, True])
        runner, world, item = case(nudges=1)
        self.assertEqual(runner.go(item), "no_donut_screen")
        self.assertEqual([world.inputs.count("A"), len(self.walks(world)), "creep" in runner.detail], [RiftRoutes.ATTEMPTS, 3 * RiftRoutes.ATTEMPTS, False])
        runner, world, item = case()
        runner.screen.is_field = lambda frame: frame["kind"] in ("field", "spotted", "night") and "A" not in world.inputs      # 押した後に、ほかの画面になった
        runner.back_with_b = lambda limit=16: True
        world.brief = False
        runner.travel("QUASAR")
        runner.play(item["moves"])
        world.rift = world.position + (3.0,)
        runner.ahead, runner.room = 200.0, 6
        self.assertEqual([runner.press_a(), len(self.walks(world))], ["no_donut_screen", 2])

    def test_press_that_was_lost_is_repeated_without_walking(self):
        """A の入力だけが落ちて、表示は出たままの時は、歩かずにもう一度だけ押す（前へ出てよい回数が無い地点でも）。"""
        for extra in ({}, {"nudges": 1}):
            for lost, outcome, presses in ((1, "donut_select", 2), (9, "no_donut_screen", 2 * RiftRoutes.ATTEMPTS)):
                runner, world, item = self.make(entry(final=200.0, **extra))
                self.shift(world, item, 3.4)
                press, left = world.press, [lost]

                def drop(name, ms=150, world=world, press=press, left=left):
                    if name == "A" and left[0]:
                        left[0] -= 1
                        world.inputs.append(name)
                        world.clock += ms / 1000.0
                        return
                    press(name, ms)
                world.press = drop
                self.assertEqual([runner.go(item), world.inputs.count("A")], [outcome, presses], (extra, lost))
                self.assertEqual(len(self.walks(world)), 3 * runner.detail["attempts"], "歩くのは、着くまでと最初の1歩だけ")
                self.assertEqual(runner.detail["creep"], 0, "その場で押し直した")

    def test_no_creep_where_the_view_is_not_known(self):
        """屋上に上がってから一度も歩かずに視点を回した所では、L の後の視点の向きが分からないので、歩かない（L も押さない）。表示が出たままなら押す。"""
        for view, facing, walks in ((None, None, 0), (None, 310.0, RiftRoutes.CREEPS), (0.0, None, RiftRoutes.CREEPS)):
            runner, world, item = self.make()
            world.rift = None
            runner.start_walk()
            runner.detail = {"attempts": 1, "nudges": 0}
            runner.view, runner.facing, runner.ahead, runner.room = view, facing, 90.0, 5
            self.assertEqual([runner.creep_and_press(), len(self.walks(world)), runner.room], [False, walks, 5 - walks], (view, facing))
            self.assertEqual("L" in world.inputs, view is None and bool(walks))
        runner, world, item = self.make()
        runner.start_walk()
        runner.detail = {"attempts": 1, "nudges": 0}
        runner.view, runner.facing, runner.ahead, runner.room = None, None, 90.0, 5
        runner.screen.in_range = lambda frame: True
        self.assertEqual([runner.creep_and_press(), world.inputs], [True, ["A"]])

    def test_creep_goes_toward_the_rift(self):
        """まわりを探して別の向きへ歩いた後・視点を回した後でも、ひずみの方（final。前へ出てよい回数を決めた向き）へ出る。"""
        for turned in (False, True):
            runner, world, item = self.brief_case()
            approach, places = runner.approach, []

            def around(e, search=False, runner=runner, world=world, approach=approach, places=places, turned=turned):
                approach(e, search)
                runner.push(310.0, 150)                                  # まわりを探す時の押し
                if turned:
                    runner.look_around()
                    runner.room, runner.ahead = 5, 200.0
                world.clock += world.flash + 0.1
                places.append(world.position)
                return "ready"
            runner.approach = around
            self.assertEqual(runner.go(item), "donut_select")
            heading = teach.heading_to(places[0], world.position)
            self.assertLess(abs(teach.turn(heading, (200.0 + world.warp_camera - 90) % 360)), 1.0, turned)

    def test_room_for_the_creep_is_what_is_left_after_the_approach(self):
        """もう少し前へ出てよい回数は、着いた後の手順で残った回数で決める。終点のばらつきが大きく、緑の札も無い地点は 0（1歩も前へ出ない）。"""
        def approached(item, rift=None, **state):
            runner, world, item = self.make(item)
            world.rift = rift or world.rift
            for name, value in state.items():
                setattr(world, name, value)
            self.assertEqual([runner.ahead, runner.room], [None, 0], "歩く前は出ない")
            runner.travel(item["origin"])
            runner.play(item["moves"])
            found = runner.approach(item), runner.room, runner.ahead
            runner.start_walk()
            self.assertEqual([runner.ahead, runner.room], [None, 0], "ワープしたら決め直す")
            return found
        for extra, want in (({}, RiftRoutes.NUDGES), ({"nudges": 2}, 2), ({"nudges": 40}, RiftRoutes.NUDGES)):
            self.assertEqual(approached(entry(final=200.0, **extra)), ("ready", want, 200.0), extra)
        self.assertEqual(approached(entry(final=200.0), rift=(900.0, 900.0, 3.0))[:2], ("none", 0), "前へ出切った")
        away = entry(final=0.0)                                          # 視点を合わせると映る向きにあるひずみ
        end = end_of(World(start=(50.0, 60.0), camera=30.0), away)
        ahead_of = teach.ahead(end, 0.0 + 30.0 - 90, 2.0)
        for stability, want in ((0.6, 0), (RiftRoutes.FLAKY, RiftRoutes.NUDGES), (1.0, RiftRoutes.NUDGES - 1)):
            self.assertEqual(approached(dict(away, stability=stability), rift=ahead_of + (3.0,), needs_view=True)[:2], ("ready", want), stability)
        runner, world, item = self.make()
        runner.approach = lambda e, search=False: "ready"                # 回数が残っていない
        world.rift = None
        self.assertEqual([runner.go(item), len(self.walks(world))], ["prompt_lost", 2 * RiftRoutes.ATTEMPTS])

    def test_third_warp_is_only_after_two_without_the_prompt(self):
        """3回目のワープ（まわりまで探す）は、2回とも「着いたが A の表示が無い」で終わった時だけ。押す直前に消えた・違う所へ着いた回があれば、決まった回数で終える。"""
        for ends, warps in ((("no_prompt", "no_prompt"), 3), (("prompt_lost", "no_prompt"), 2), (("no_prompt", "prompt_lost"), 2), (("no_donut_screen", "no_prompt"), 2)):
            runner, _world, item = self.make(entry(search=1))
            runner.approach = lambda e, search=False: "none" if (ends + ("no_prompt",))[len(runner.warps) - 1] == "no_prompt" else "ready"
            runner.press_a = lambda stay=False: ends[len(runner.warps) - 1]
            self.assertEqual([runner.go(item), len(runner.warps)], [ends[1], warps], ends)
        runner, _world, item = self.make(entry(search=1))
        answers = [False, True, True]
        travel = runner.travel
        runner.travel = lambda spot: travel(spot) and answers.pop(0)
        runner.approach = lambda e, search=False: "none"
        self.assertEqual([runner.go(item), len(runner.warps)], ["no_prompt", RiftRoutes.ATTEMPTS], "1回目は移動できなかった")

    def test_every_warp_that_did_not_reach_is_told(self):
        """届かなかったワープごとに、どう終わったかを残し、止まった所で知らせる（渡された時だけ）。届いた回は知らせない。"""
        runner, world, item = self.make(entry(search=1))
        told = []
        runner.on_end = lambda e, number, outcome: told.append((e["id"], number, outcome, round(world.position[0], 1), runner.detail.get("ends")))
        ends = ("prompt_lost", "donut_select")
        runner.approach = lambda e, search=False: "ready"
        runner.press_a = lambda stay=False: ends[len(runner.warps) - 1]
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual(told, [(1, 1, "prompt_lost", round(end_of(world, item)[0], 1), None)])
        self.assertEqual([runner.detail["attempts"], runner.detail["ends"]], [2, ["prompt_lost"]])
        del told[:]
        runner.approach = lambda e, search=False: "none"
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual([t[1:3] for t in told], [(1, "no_prompt"), (2, "no_prompt"), (3, "no_prompt")])
        self.assertEqual(runner.detail["ends"], ["no_prompt", "no_prompt"])
        runner, world, item = self.lifted()
        world.lift, told = None, []
        runner.on_end = lambda e, number, outcome: told.append((number, outcome, runner.detail["ride"]))
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertEqual(told, [(n, "no_prompt", "エレベーターの「調べる」が出ない") for n in (1, 2, 3)])
        runner, world, item = self.make()
        runner.on_end = mock.Mock(side_effect=AssertionError("届いたのに呼んだ"))
        self.assertEqual([runner.go(item), runner.detail.get("ends")], ["donut_select", None])
        runner, world, item = self.make()
        runner.travel_ok, runner.on_end = False, mock.Mock(side_effect=AssertionError("移動していないのに呼んだ"))
        self.assertEqual(runner.go(item), "travel_failed")

    def test_way_is_not_run_back_after_the_drop(self):
        """飛び降りる地点（drop）は、飛び降り始めたら、見つかっても来た道を走らず、その場で待つ（段が違う所の道なので、ゾーンの方へ走ることがある: 12/1 #117）。"""
        for drop, after, ran in ((None, 2, True), (1, 2, False), (1, 1, False), (None, 1, True)):
            runner, world, item = self.make(entry(**({} if drop is None else {"drop": drop})))
            pushes = []

            def spotted(w, pushes=pushes, after=after):
                pushes.append(w.inputs[-1])
                if len(pushes) == after:
                    w.kind = "spotted"
            world.after_move = spotted
            self.assertEqual(runner.go(item), "spotted_stuck")
            self.assertEqual(len(pushes) > after, ran, (drop, after))
            self.assertNotIn("A", world.inputs)
        runner, world, item = self.make(entry(drop=1))
        self.assertEqual(runner.go(item), "donut_select", "届くまでの動きは変わらない")
        self.assertEqual([runner.walked, runner.keep_way, runner.steps], [[], False, 2])
        runner.start_walk()
        self.assertEqual([runner.keep_way, runner.steps, runner.walked], [True, 0, []], "ワープしたら、また覚える")
        runner, world, item = self.make(entry(drop=1))
        self.shift(world, item, 6.0)
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([runner.walked, runner.detail["nudges"] > 0], [[], True], "前へ出た分も覚えない")

    def test_one_turn_of_the_view_after_the_drop(self):
        """飛び降りた後も、歩いたら、もう一度視点を1周回す（同じ所では回さない）。"""
        runner, world, item = self.make()
        runner.start_walk()
        runner.push(90.0, 300)
        runner.forget_way()
        world.rift = None
        runner.look_once()
        runner.look_once()
        self.assertEqual(world.inputs.count("R"), RiftRoutes.LOOKS)
        runner.push(90.0, 300)
        runner.look_once()
        self.assertEqual(world.inputs.count("R"), 2 * RiftRoutes.LOOKS)

    def test_view_is_tilted_for_a_rift_below(self):
        """運河の下など、視点を下へ向けないと映らないひずみ（pitch が -1）: final の方を向いて L で合わせた後に、視点を下へ向けて A の表示を待つ。"""
        self.assertEqual(RiftRoutes.TILT_MS, 380)
        for pitch, stick in ((-1, "R@270"), (1, "R@90")):
            runner, world, item = self.make(entry(pitch=pitch))
            world.rift_tilt = pitch
            self.assertEqual(runner.go(item), "donut_select")
            self.assertEqual([runner.detail["attempts"], runner.detail["scene"]], [1, "faced"])
            self.assertEqual(world.inputs[world.inputs.index("L") + 1:], [stick, "A", "B"])
        runner, world, item = self.make(entry(pitch=-1))
        world.rift_tilt = 1                                              # 上にしか映らない
        self.assertEqual(runner.go(item), "no_prompt")
        self.assertNotIn("A", world.inputs)
        self.assertEqual(world.inputs.count("R@270"), RiftRoutes.ATTEMPTS + 1, "ワープごとに1回")
        for extra in ({}, {"pitch": 0}, {"pitch": None}):
            runner, world, item = self.make(entry(**extra))
            world.rift_tilt = -1
            self.assertEqual(runner.go(item), "no_prompt")
            self.assertFalse([i for i in world.inputs if i in ("R@270", "R@90")], "指定の無い地点では、上下に動かさない")
        runner, world, item = self.make(entry(pitch=-1))
        self.assertEqual([runner.go(item), [i for i in world.inputs if isinstance(i, str)]], ["donut_select", ["A", "B"]], "着いた所で出ていれば、下を向かない")

    def test_tilted_view_is_kept_while_stepping_forward(self):
        """下を向いた後に前へ少しずつ出る間も、下を向いたまま（視点の左右は変わらないので、まっすぐ前へ出る）。"""
        runner, world, item = self.make(entry(pitch=-1))
        self.shift(world, item, 6.0)
        world.rift_tilt = -1
        self.assertEqual(runner.go(item), "donut_select")
        self.assertEqual([world.inputs.count("R@270"), world.inputs.count("L"), runner.detail["scene"]], [1, 1, "forward"])
        self.assertEqual(len(set(self.steps(world)[1:])), 1)

    def test_creep_does_not_press_without_the_prompt(self):
        """出ても表示が出ない・緑の札が無い・「調べる」でない時は押さない。決まった回数だけで終える。"""
        for change in (lambda w: setattr(w, "rift", None), lambda w: setattr(w, "label", 0.3), lambda w: setattr(w, "card", rm.KIND_BATTLE)):
            runner, world, item = self.brief_case()
            rift, arrive = world.rift, world.arrive

            def again(world=world, rift=rift, arrive=arrive):
                arrive()
                world.rift, world.label, world.card = rift, None, None

            def moved(w, change=change, runner=runner):
                if runner.ahead is not None and runner.detail.get("scene"):      # approach が終わった後（もう少し前へ出る時）
                    change(w)
            world.after_move, world.arrive = moved, again
            self.assertEqual(runner.go(item), "prompt_lost")
            self.assertNotIn("A", world.inputs)
            self.assertEqual(len(self.walks(world)), RiftRoutes.ATTEMPTS * (3 + (1 if world.card else RiftRoutes.CREEPS)), "ピンク・「?」の札が出たら、そこでやめる")
            self.assertNotIn("creep", runner.detail)
        runner, world, item = self.make()
        runner.start_walk()
        self.assertEqual([runner.creep_and_press(), world.inputs], [False, []], "まだ着いていない時は、出ない")

    def test_creep_stays_within_the_steps_left(self):
        """前へ出てよい残りの回数（ゾーンのそばでは少ない）と CREEPS を超えて出ない。"""
        self.assertEqual(RiftRoutes.CREEPS, 4)
        for limit, steps in ((1, 0), (2, 1), (3, 2), (None, RiftRoutes.CREEPS)):
            runner, world, item = self.brief_case(nudges=limit)
            shown = runner.screen.in_range

            def once(frame, runner=runner, shown=shown):                 # 着いた後の手順では出るが、その後は出ない
                return shown(frame) and "scene" not in runner.detail
            runner.screen.in_range = once
            self.assertEqual(runner.go(item), "prompt_lost", limit)
            self.assertEqual(len(self.walks(world)), RiftRoutes.ATTEMPTS * (3 + steps), limit)
            self.assertNotIn("A", world.inputs)

    def test_creep_ends_when_interrupted(self):
        """少し前へ出る間に、見つかった・会話・夜・停止の指示になった時は、A を押さずに終える。"""
        for kind, outcome in (("spotted", "spotted_stuck"), ("talk", "event"), ("night", "night"), ("stop", "stopped")):
            runner, world, item = self.brief_case()

            def moved(w, kind=kind, runner=runner):
                if "scene" not in runner.detail:
                    return
                if kind == "stop":
                    runner.should_stop = lambda: "停止の指示"
                else:
                    w.kind = kind
            world.after_move = moved
            self.assertEqual(runner.go(item), outcome)
            self.assertNotIn("A", world.inputs)
            if kind in ("night", "stop"):
                self.assertEqual(len(self.walks(world)), 4, kind)

    def test_creep_does_not_start_when_interrupted(self):
        """押しても何も起きず、待つ間に夜・停止の指示になった時は、1歩も前へ出ずに終える。"""
        for kind, outcome in (("night", "night"), ("stop", "stopped")):
            runner, world, item = self.brief_case()
            world.brief = False
            press = world.press

            def weak(name, ms=150, world=world, press=press, kind=kind, runner=runner):
                if name != "A":
                    return press(name, ms)
                world.inputs.append(name)                                # 押したが効かない
                if kind == "stop":
                    runner.should_stop = lambda: "停止の指示"
                else:
                    world.kind = kind
            world.press = weak
            runner.wait_donut = lambda: "no_donut_screen"
            self.assertEqual([runner.go(item), world.inputs.count("A"), len(self.walks(world))], [outcome, 1, 3], kind)

    def test_donut_screen_does_not_appear(self):
        runner, world, item = self.make()
        runner.screen.donut_select = lambda frame: False
        self.assertEqual(runner.go(item), "no_donut_screen")
        self.assertEqual(world.kind, "field", "B で戻っている")

    def test_cannot_leave_the_donut_screen(self):
        runner, world, item = self.make()
        press = world.press
        world.press = lambda name, ms=150: press(name, ms) if name != "B" else world.inputs.append("B")
        self.assertEqual(runner.go(item), "stuck")
        self.assertIn("ドーナツ", runner.reason)
        self.assertEqual(world.inputs.count("A"), 1, "戻れなくても A は押さない")

    def test_stop_time_limit_and_lost_video_are_returned_not_raised(self):
        """例外を外へ出すと、コマンドでは不具合による停止（設定によってはセーブからの復旧）になる。"""
        runner, _world, item = self.make(should_stop=lambda: "停止の指示")
        self.assertEqual([runner.go(item), runner.reason], ["stopped", "停止の指示"])
        runner, world, item = self.make(hours=0.0001)
        world.clock = 10.0
        self.assertEqual([runner.go(item), runner.reason], ["stopped", "時間の上限"])
        runner, world, item = self.make()

        def lost():
            raise RiftRoutes.StopRun("映像を取得できない")
        world.frame = lost
        self.assertEqual([runner.go(item), runner.reason], ["stopped", "映像を取得できない"])

    def test_stop_button_passes_through(self):
        runner, world, item = self.make()

        def stop(w):
            raise Stopped()
        world.after_move = stop
        with self.assertRaises(Stopped):
            runner.go(item)


class RunTests(unittest.TestCase):
    def make(self, count=3, reach=(1, 2, 3), **kwargs):
        world = World(start=(0.0, 0.0), camera=90.0)
        items = [entry(i) for i in range(1, count + 1)]
        runner = WorldRunner(world, items, **kwargs)
        runner.rifts = [{"x": item["x"], "y": item["y"], "kind": rm.KIND_WILD} for item in items]
        world.rift = end_of(world, items[0]) + (3.0,)
        original = runner.go

        def go(item, stay=False, unconfirmed=False):
            world.rift = (end_of(world, item) + (3.0,)) if item["id"] in reach else None
            return original(item, stay, unconfirmed)
        runner.go = go
        return runner, world, items

    @staticmethod
    def pairs(results):
        return [(r["id"], r["outcome"]) for r in results]

    def test_visits_every_visible_point(self):
        runner, world, _items = self.make()
        self.assertEqual(self.pairs(runner.run()), [(1, "donut_select"), (2, "donut_select"), (3, "donut_select")])
        self.assertEqual(runner.reason, "指定の朝の回数まで行った")
        self.assertTrue(runner.ended_normally())
        self.assertEqual(world.inputs[-1], "neutral")

    def test_only_confirmed_points_by_default(self):
        runner, _world, items = self.make()
        items[1]["status"], items[2]["status"] = "taught", "replayed_2"
        self.assertEqual([r["id"] for r in runner.run()], [1], "確かめていない固定移動は、既定では使わない")
        self.assertEqual([r["id"] for r in runner.run(confirmed_only=False)], [1, 2, 3])

    def test_not_visible_points_are_not_visited(self):
        runner, _world, _items = self.make()
        runner.rifts = runner.rifts[1:2] + [dict(runner.rifts[0], kind=rm.KIND_BATTLE)]
        self.assertEqual(self.pairs(runner.run()), [(2, "donut_select")], "ピンクと、出ていない地点へは行かない")

    def test_battle_rift_near_the_road_is_left_for_another_morning(self):
        """ピンク・虹色・「?」のひずみが道の近くにある朝は、その地点へ行かない（ほかの地点へは行く）。"""
        for kind in (rm.KIND_BATTLE, rm.KIND_UNKNOWN):
            runner, _world, items = self.make()
            lines = []
            runner.log = lines.append
            items[0]["path"], items[1]["path"] = [[0.0, 0.0], [0.0, 200.0]], [[300.0, 300.0], [400.0, 300.0]]
            runner.rifts.append({"x": 10.0, "y": 100.0, "kind": kind})
            self.assertEqual(self.pairs(runner.run()), [(2, "donut_select"), (3, "donut_select")])
            self.assertTrue(any("行かない: [1]" in text for text in lines))

    def test_points_without_moves_are_not_visited(self):
        runner, _world, items = self.make()
        items[1]["moves"] = None
        self.assertEqual([r["id"] for r in runner.run(confirmed_only=False)], [1, 3])
        self.assertEqual(runner.wanted, {1, 3}, "地図は、行く地点のために読む（固定移動の無い地点のためには寄らない）")
        runner, _world, items = self.make()
        runner.run(only=[2])
        self.assertEqual(runner.wanted, {2})

    def test_only_limit_order(self):
        runner, _world, _items = self.make()
        self.assertEqual([r["id"] for r in runner.run(only=[2, 3], limit=1)], [2])
        self.assertEqual(runner.reason, "指定の地点数まで行った")
        runner, _world, _items = self.make()
        self.assertEqual([r["id"] for r in runner.run(order={1: 5, 2: 1, 3: 0})], [3, 2, 1])

    def test_limit_does_not_start_another_morning(self):
        runner, _world, _items = self.make()
        self.assertEqual(len(runner.run(limit=3, mornings=5)), 3)
        self.assertEqual(runner.mornings, 1, "地点数に達したら、次の朝のベンチへ行かない")

    def test_only_and_order_are_looked_at_every_morning(self):
        runner, _world, _items = self.make()
        wanted, order = {1, 2}, {1: 0, 2: 1}

        def told(item, result):
            wanted.discard(1)
            order[3] = -1
            wanted.add(3)
        self.assertEqual([r["id"] for r in runner.run(only=wanted, order=order, mornings=2, on_result=told)], [1, 2, 3, 2])

    def test_failed_point_does_not_stop_the_others(self):
        runner, _world, _items = self.make(reach=(2, 3))
        self.assertEqual(self.pairs(runner.run()), [(1, "no_prompt"), (2, "donut_select"), (3, "donut_select")])

    def test_point_that_keeps_failing_is_left_out(self):
        runner, _world, _items = self.make(reach=(2, 3))
        ids = [r["id"] for r in runner.run(mornings=4)]
        self.assertEqual(ids.count(1), RiftRoutes.GIVE_UP)
        self.assertEqual(ids.count(2), 4)

    def test_all_failing_ends_instead_of_resting_again_and_again(self):
        runner, _world, _items = self.make(count=1, reach=())
        runner.run(mornings=10)
        self.assertEqual([runner.mornings, runner.reason], [RiftRoutes.GIVE_UP, "届かない地点だけが残った"])
        self.assertFalse(runner.ended_normally())

    def test_morning_numbers_and_seen(self):
        runner, _world, _items = self.make(count=1, reach=(1,))
        runner.morning_kinds = ["morning", "day", "morning"]
        results = runner.run(mornings=3)
        self.assertEqual([(r["morning"], r["morning_seen"]) for r in results], [(1, True), (2, False), (3, True)])
        self.assertEqual(runner.mornings, 3)

    def test_night_goes_back_to_morning(self):
        runner, world, _items = self.make(count=2, reach=(1, 2))

        def night(w):
            if len([i for i in w.inputs if isinstance(i, tuple)]) == 1:
                w.kind = "night"
        world.after_move = night
        results = runner.run(mornings=2)
        self.assertEqual(self.pairs(results), [(1, "night"), (1, "donut_select"), (2, "donut_select")])
        self.assertEqual(runner.mornings, 2)
        self.assertTrue(runner.ended_normally())

    def test_ending_in_the_night_is_not_a_normal_end(self):
        runner, world, _items = self.make()
        world.after_move = lambda w: setattr(w, "kind", "night")
        self.assertEqual(self.pairs(runner.run(mornings=1)), [(1, "night")])
        self.assertFalse(runner.ended_normally(), runner.reason)

    def test_unexpected_screens_stop_after_three(self):
        runner, _world, _items = self.make()
        runner.morning_kinds = [RiftRoutes.Conversation(), RiftRoutes.Spotted(), RiftRoutes.Stuck("x"), RiftRoutes.Conversation()]
        self.assertEqual(runner.run(mornings=10), [])
        self.assertIn("想定外", runner.reason)
        self.assertFalse(runner.ended_normally())
        self.assertEqual(runner.mornings, RiftRoutes.PROBLEM_LIMIT)

    def test_a_stumble_in_the_morning_is_not_counted_as_a_morning(self):
        """朝が1回の指定で1回つまずいても、1か所も行かずに「正常に終わった」にしない。"""
        runner, _world, _items = self.make()
        runner.morning_kinds = [RiftRoutes.Conversation()]
        self.assertEqual(len(runner.run(mornings=1)), 3)
        self.assertTrue(runner.ended_normally())
        self.assertEqual(runner.mornings, 2)

    def test_cannot_leave_goes_on_and_stops_after_three(self):
        """離れられなくても1回で終わらせず、立て直して次へ。続いたら止める。"""
        runner, world, _items = self.make(count=5, reach=(1, 2, 3, 4, 5))
        world.after_move = lambda w: setattr(w, "kind", "spotted")
        results = runner.run()
        self.assertEqual([r["outcome"] for r in results], ["spotted_stuck"] * RiftRoutes.PROBLEM_LIMIT)
        self.assertFalse(runner.ended_normally())

    def test_stuck_once_goes_on_with_the_next_point(self):
        runner, world, _items = self.make()
        runner.clear_fails = 1

        def talk(w):
            if len([i for i in w.inputs if isinstance(i, tuple)]) == 1:
                w.kind = "talk"
        world.after_move = talk
        self.assertEqual(self.pairs(runner.run()), [(1, "stuck"), (2, "donut_select"), (3, "donut_select")])

    def test_nothing_reached_is_not_a_normal_end(self):
        """全部届かなかった・出ている地点が無かった時は、朝の回数を終えても正常に終わったことにしない。"""
        runner, _world, _items = self.make(reach=())
        self.assertEqual({o for _i, o in self.pairs(runner.run())}, {"no_prompt"})
        self.assertFalse(runner.ended_normally(), runner.reason)
        self.assertIn("届かなかった", runner.reason)
        runner, _world, _items = self.make()
        runner.travel_ok = False
        self.assertEqual({o for _i, o in self.pairs(runner.run())}, {"travel_failed"})
        self.assertFalse(runner.ended_normally(), runner.reason)
        runner, _world, _items = self.make()
        runner.rifts = []
        self.assertEqual(runner.run(mornings=2), [])
        self.assertEqual([runner.reason, runner.ended_normally()], ["出ている登録地点が無かった（朝2回）", False])
        runner, _world, _items = self.make(reach=())
        self.assertEqual(len(runner.run(limit=2)), 2)
        self.assertEqual([runner.ended_normally(), "届かなかった" in runner.reason], [False, True], "地点数の上限で終わった時も同じ")
        runner, _world, _items = self.make(reach=())
        wanted = {1, 2, 3}
        runner.run(only=wanted, mornings=3, on_result=lambda item, result: wanted.discard(item["id"]))
        self.assertFalse(runner.ended_normally(), runner.reason)
        runner, _world, _items = self.make(reach=(2,))
        runner.run(limit=2)
        self.assertEqual([runner.reason, runner.ended_normally()], ["指定の地点数まで行った", True], "1か所でも届けば正常")

    def test_stop_request_and_no_points(self):
        runner, _world, _items = self.make(should_stop=lambda: "停止の指示")
        self.assertEqual(runner.run(), [])
        self.assertEqual([runner.reason, runner.ended_normally()], ["停止の指示", False])
        runner, _world, items = self.make()
        for item in items:
            item["moves"] = None
        self.assertEqual(runner.run(), [])
        self.assertEqual([runner.reason, runner.ended_normally()], ["行く地点が無い", False], "1か所も行けていない")

    def test_all_wanted_points_are_done(self):
        """頼まれた地点が途中で全部済んだ（only から無くなった）時は、正常に終わる。"""
        runner, _world, _items = self.make()
        wanted = {1, 2}
        runner.run(only=wanted, mornings=5, on_result=lambda item, result: wanted.discard(item["id"]))
        self.assertEqual([runner.reason, runner.ended_normally()], ["行く地点が無くなった", True])

    def test_stop_in_the_middle_of_a_point(self):
        runner, world, _items = self.make()
        count = {"n": 0}

        def stop():
            return "停止の指示" if count["n"] else None
        runner.should_stop = stop
        world.after_move = lambda w: count.update(n=1)
        self.assertEqual(runner.run(), [])
        self.assertEqual(runner.reason, "停止の指示")

    def test_every_result_is_told_at_once(self):
        runner, _world, _items = self.make()
        told = []
        runner.run(on_result=lambda item, result: told.append((item["id"], result["outcome"], result["attempts"])))
        self.assertEqual(told, [(1, "donut_select", 1), (2, "donut_select", 1), (3, "donut_select", 1)])

    def test_second_run_starts_over(self):
        runner, _world, _items = self.make(reach=(2, 3))
        runner.run(mornings=3)
        self.assertEqual(len(runner.run()), 3, "前の run で外した地点も、次の run ではまた行く")

    def test_stop_button_is_not_hidden(self):
        """停止ボタンは、後始末の例外で隠さずそのまま外へ出す。"""
        runner, world, _items = self.make()

        def stop(w):
            raise Stopped()
        world.after_move = stop
        with self.assertRaises(Stopped):
            runner.run()
        self.assertEqual(world.inputs[-1], "neutral")


# ---------------------------------------------------------------- 移動スポット・ベンチ・地図
class MenuWorld:
    """フィールド → 地図 → 移動スポットの一覧 → 出発、の画面の代わり。"""

    def __init__(self):
        self.kind, self.clock, self.pressed = "field", 0.0, []
        self.drop = []                        # 効かない入力（先頭から1回ずつ）
        self.blocked = False                  # 出発できない（見つかっている）
        self.spotted = False
        self.loading = 0
        self.card = None

    def now(self):
        return self.clock

    def sleep(self, seconds):
        self.clock += seconds

    def frame(self):
        self.clock += 0.02
        if self.kind == "loading":
            self.loading -= 1
            if self.loading <= 0:
                self.kind = "field"
        return {"kind": self.kind, "spotted": self.spotted, "card": self.card}

    def press(self, name, ms=150):
        self.pressed.append(name)
        if self.drop and self.drop[0] == name:
            self.drop.pop(0)
            return
        if name == "PLUS" and self.kind == "field":
            self.kind = "map"
        elif name == "Y" and self.kind == "map":
            self.kind = "list"
        elif name == "MINUS" and self.kind == "list":
            self.kind = "filter"
        elif name == "A" and self.kind == "filter":
            self.kind = "list"
        elif name == "A" and self.kind == "list" and not self.blocked:
            self.kind = "confirm"
        elif name == "A" and self.kind == "confirm":
            self.kind, self.loading = "loading", 4
        elif name == "B":
            self.kind = {"confirm": "list", "filter": "list", "list": "map", "map": "field"}.get(self.kind, self.kind)

    def stick(self, side, angle, ms, mag=1.0):
        self.pressed.append("{}@{:.0f}".format(side, angle))

    def dash(self, angle, ms):
        self.pressed.append("dash@{:.0f}".format(angle))

    def neutral(self, reset=False):
        pass


class MenuScreen:
    def is_field(self, frame):
        return frame["kind"] == "field"

    def is_map(self, frame):
        return frame["kind"] in ("map", "list", "filter", "confirm")

    def list_open(self, frame):
        return frame["kind"] == "list"

    def is_spotted(self, frame):
        return frame["spotted"]

    def is_night(self, frame):
        return False

    def card_kind(self, frame):
        return frame["card"]

    def donut_select(self, frame):
        return False

    def zone_result(self, frame):
        return False

    def next_a(self, frame):
        return False

    def time_card(self, frame):
        return None


class TravelTests(unittest.TestCase):
    def make(self, align=MapTravel.ALIGN_OK):
        world = MenuWorld()
        runner = RiftRoutes.FixedRunner(world, points=[], screen=MenuScreen(), log=lambda text: None)
        for name, value in (("align", lambda *a, **k: align), ("_press_moves", lambda command, moves: world.pressed.extend(moves))):
            patch = mock.patch.object(MapTravel, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        return runner, world

    def test_travel_arrives(self):
        runner, world = self.make()
        runner.walked, runner.view, runner.facing = [(90.0, 10.0)], 120.0, 210.0
        self.assertTrue(runner.travel("QUASAR"))
        self.assertEqual(world.kind, "field")
        self.assertEqual([runner.walked, runner.view, runner.facing], [[], 0.0, None], "着いたら、戻る道と視点の向きを新しくする")
        filter_no, right, rows = MapTravel.route("QUASAR")
        self.assertEqual(world.pressed.count("DOWN"), filter_no)
        self.assertEqual(world.pressed.count("right"), right)
        self.assertEqual(world.pressed.count("down") + world.pressed.count("up"), abs(rows))

    def test_first_press_that_does_not_reach(self):
        for button in ("PLUS", "Y"):
            runner, world = self.make()
            world.drop = [button]
            self.assertTrue(runner.travel("QUASAR"), button)

    def test_a_is_not_pressed_when_the_list_does_not_open(self):
        """一覧が出ないまま A を押すと、地図にピンを立てる。"""
        runner, world = self.make()
        world.drop = ["Y", "Y"]
        self.assertFalse(runner.travel("QUASAR"))
        self.assertNotIn("A", world.pressed)
        self.assertEqual(world.kind, "field", "地図を閉じて戻っている")

    def test_wrong_spot_is_not_departed(self):
        runner, world = self.make(align=MapTravel.ALIGN_FAILED)
        runner.walked = [(90.0, 1000, True)]
        self.assertFalse(runner.travel("QUASAR"))
        self.assertEqual(world.pressed.count("A"), 1, "フィルターを選ぶ A だけ。出発の A は押さない")
        self.assertEqual(world.kind, "field")
        self.assertTrue(runner.walked, "着いていないので、戻る道は残す")

    def test_unclear_spot_is_not_departed(self):
        runner, world = self.make(align=MapTravel.ALIGN_SKIP)
        self.assertFalse(runner.travel("QUASAR"))
        self.assertEqual(world.kind, "field")

    def test_cannot_depart(self):
        runner, world = self.make()
        world.blocked = True
        self.assertFalse(runner.travel("QUASAR"), "見つかっていないのに出発できない時は、移動失敗")
        self.assertEqual(world.kind, "field")
        runner, world = self.make()
        world.blocked = True
        original = runner.back_with_b

        def back(limit=16):
            world.spotted = True
            return original(limit)
        runner.back_with_b = back
        with self.assertRaises(RiftRoutes.Spotted):
            runner.travel("QUASAR")

    def test_spotted_and_conversation_before_travel(self):
        runner, world = self.make()
        world.spotted = True
        with self.assertRaises(RiftRoutes.Spotted):
            runner.travel("QUASAR")
        runner, world = self.make()
        world.kind = "talk"
        with self.assertRaises(RiftRoutes.Conversation):
            runner.travel("QUASAR")
        self.assertEqual(world.pressed, [], "会話中は何も押さない")

    def test_map_that_does_not_open(self):
        runner, world = self.make()
        world.drop = ["PLUS", "PLUS"]
        with self.assertRaises(RiftRoutes.Conversation):
            runner.travel("QUASAR")

    def test_arrival_with_a_conversation(self):
        runner, world = self.make()
        original = world.frame

        def frame():
            result = original()
            if world.kind == "field" and "A" in world.pressed:
                world.kind = "talk"
                result = {"kind": "talk", "spotted": False, "card": None}
            return result
        world.frame = frame
        with self.assertRaises(RiftRoutes.Conversation):
            runner.travel("QUASAR")

    def test_every_registered_spot_has_a_route(self):
        for key in {p["origin"] for p in RiftRoutes.load()} | set(RiftRoutes.VIEW_SPOTS) | {name for name, _ids in RiftRoutes.MORE_SPOTS} | {RiftRoutes.BENCH_SPOT}:
            filter_no, right, rows = MapTravel.route(key)
            self.assertIn(filter_no, (1, 2, 3))


class BenchTests(unittest.TestCase):
    class Bench(MenuWorld):
        def __init__(self, cards):
            super().__init__()
            self.cards, self.card_now, self.sit = list(cards), None, True

        def press(self, name, ms=150):
            self.pressed.append(name)
            if name == "A" and self.kind == "field" and self.sit and self.cards:
                self.kind, self.card_now = "time", self.cards.pop(0)
            elif name == "B" and self.kind == "time":
                self.kind, self.card_now = "field", None

    def make(self, cards, night=False):
        world = self.Bench(cards)
        screen = MenuScreen()
        screen.time_card = lambda frame: world.card_now
        screen.is_night = lambda frame: night
        runner = RiftRoutes.FixedRunner(world, points=[], screen=screen, log=lambda text: None)
        runner.travels = []
        runner.travel = lambda spot: runner.travels.append(spot) or True
        return runner, world

    def test_rests_until_morning(self):
        runner, world = self.make(["night", "morning"])
        self.assertEqual(runner.to_morning(), "morning")
        self.assertEqual(runner.travels, [RiftRoutes.BENCH_SPOT])
        self.assertEqual(world.kind, "field")

    def test_day_when_the_card_is_not_seen(self):
        runner, world = self.make([])
        self.assertEqual(runner.to_morning(), "day")

    def test_night_and_cannot_sit(self):
        runner, world = self.make([], night=True)
        with self.assertRaises(RiftRoutes.Stuck):
            runner.to_morning()
        self.assertEqual(len(runner.travels), 3)

    def test_cannot_travel_to_the_bench(self):
        runner, world = self.make(["morning"])
        runner.travel = lambda spot: False
        with self.assertRaises(RiftRoutes.Stuck) as caught:
            runner.to_morning()
        self.assertIn("移動できない", str(caught.exception))

    def test_a_is_not_pressed_beside_a_rift(self):
        runner, world = self.make(["morning"])
        world.card = rm.KIND_WILD
        self.assertIsNone(runner.bench_once(True))
        self.assertNotIn("A", world.pressed)


class ViewTests(unittest.TestCase):
    """地図を、カーソルを動かさずに読む。"""

    def make(self, views, scores=None, opened=True):
        world = MenuWorld()
        runner = RiftRoutes.FixedRunner(world, points=[entry(1, moves=None)], screen=MenuScreen(), log=lambda text: None)
        runner.spots, runner.closed = [], 0
        runner.travel = lambda spot: runner.spots.append(spot) or True
        scores = list(scores or [0.9] * 20)

        def close(command):
            runner.closed += 1
            return True
        patches = {"open_view": lambda command: opened, "close_view": close,
                   "read_cursor": lambda frame: (scores.pop(0),) + views[len(runner.spots) - 1][0],
                   "detect": lambda frame: views[len(runner.spots) - 1][1]}
        for name, value in patches.items():
            patch = mock.patch.object(rm, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        return runner, world

    def test_two_fixed_spots_are_read_without_moving_the_cursor(self):
        views = [((-14, 251), [{"x": 640 + 44, "y": 360 - 251, "kind": rm.KIND_WILD}]),
                 ((-192, -232), [{"x": 640 + 222, "y": 360 + 232, "kind": rm.KIND_WILD}, {"x": 700, "y": 300, "kind": rm.KIND_BATTLE}])]
        runner, world = self.make(views)
        rifts = runner.read_rifts()
        self.assertEqual(runner.spots, list(RiftRoutes.VIEW_SPOTS))
        self.assertEqual([(r["x"], r["y"], r["kind"]) for r in rifts], [(30, 0, rm.KIND_WILD), (-132, -292, rm.KIND_BATTLE)])
        self.assertEqual(world.pressed, [], "スティックもボタンも、地図の上では動かさない")
        self.assertEqual(runner.closed, 2)
        runner.spots.clear()
        self.assertEqual([e["id"] for e, _r in runner.visible()], [1])

    def test_spot_for_points_outside_the_two_is_read_too(self):
        """定点2か所に映らない地点（#0・#63・#74）が登録されている時だけ、それが映る移動スポットでも読む。"""
        for ids, more in (((1, 2), []), ((1, 74), ["JUSTICE_DOJO"]), ((0, 63, 74), ["JUSTICE_DOJO", "HANSAM_HOUSE"])):
            runner, _world = self.make([((0, 0), []), ((0, 0), [])] + [((0, 0), [{"x": 700, "y": 300, "kind": rm.KIND_WILD}])] * 2)
            runner.points = [entry(i, moves=None) for i in ids]
            rifts = runner.read_rifts()
            self.assertEqual([runner.spots, len(rifts)], [list(RiftRoutes.VIEW_SPOTS) + more, int(bool(more))])
        runner, _world = self.make([((0, 0), [])] * 2)                   # 行く地点を渡した時は、その地点のためにだけ寄る
        runner.points = [entry(i) for i in (0, 1, 74)]
        runner.read_rifts({1})
        self.assertEqual(runner.spots, list(RiftRoutes.VIEW_SPOTS))

    def test_trouble_at_the_extra_spot_does_not_stop_the_rest(self):
        """定点に映らない地点のための移動スポットへ行けない・読めない・見つかった時も、読めた分で続ける。夜になった時（その時の画面も）は、朝からやり直す。"""
        for trouble, kept, at_read, night in ((None, 1, False, False), (RiftRoutes.Conversation(), 1, False, False), (RiftRoutes.Spotted(), 1, False, False), (RiftRoutes.Stuck("x"), 1, False, False),
                                              (RiftRoutes.NightFell(), None, False, False), (RiftRoutes.Conversation(), None, False, True), (None, None, False, True),
                                              (RiftRoutes.Spotted(), None, False, True), (RiftRoutes.Stuck("x"), None, False, True),
                                              (RiftRoutes.Conversation(), 1, True, False), (RiftRoutes.Conversation(), None, True, True)):
            runner, _world = self.make([((0, 0), [{"x": 700, "y": 300, "kind": rm.KIND_WILD}]), ((0, 0), [])])
            runner.points, recovered, travel, read = [entry(i) for i in (0, 1)], [], runner.travel, runner.read_view
            runner._recover, runner.night_now = lambda: recovered.append(1), lambda: night and bool(recovered)      # 会話の画面などでは、立て直してからでないと夜と分からない

            def go(spot):
                if spot in RiftRoutes.VIEW_SPOTS:
                    return travel(spot)
                runner.spots.append(spot)
                if at_read:
                    return True
                if trouble is not None:
                    raise trouble
                return False                                             # その移動スポットが無い・札を確かめられない

            def view():
                if at_read and len(runner.spots) > len(RiftRoutes.VIEW_SPOTS):      # 着いたのに、地図を読めない
                    raise trouble
                return read()
            runner.travel, runner.read_view = go, view
            if kept is None:
                with self.assertRaises(RiftRoutes.NightFell):
                    runner.read_rifts()
                continue
            self.assertEqual([len(runner.read_rifts()), len(recovered)], [kept, 1], trouble)
            self.assertEqual(runner.spots, list(RiftRoutes.VIEW_SPOTS) + ["HANSAM_HOUSE"] * (2 if trouble is None else 1))

    def test_position_is_read_again_when_unclear(self):
        runner, _world = self.make([((0, 0), []), ((0, 0), [])], scores=[0.1, 0.9, 0.9])
        self.assertEqual(runner.read_rifts(), [])

    def test_unreadable_map_is_closed(self):
        runner, _world = self.make([((0, 0), [])], scores=[0.1] * 3)
        with self.assertRaises(RiftRoutes.Conversation):
            runner.read_rifts()
        self.assertEqual(runner.closed, 1)
        runner, _world = self.make([((0, 0), [])], scores=[0.1] * 3)
        self.assertEqual(runner.visible(), [], "visible は例外を外へ出さない")
        self.assertIn("読めない", runner.reason, "出ていないのとは区別できる")

    def test_map_that_does_not_open(self):
        runner, _world = self.make([((0, 0), [])], opened=False)
        self.assertEqual(runner.visible(), [])
        self.assertIn("読めない", runner.reason)

    def test_spot_that_cannot_be_reached(self):
        runner, _world = self.make([((0, 0), [])])
        runner.travel = lambda spot: False
        self.assertEqual(runner.visible(), [])
        self.assertIn("読めない", runner.reason)

    def test_nothing_is_out(self):
        runner, _world = self.make([((0, 0), []), ((0, 0), [])])
        runner.reason = "前の理由"
        self.assertEqual([runner.visible(), runner.reason], [[], ""])

    def test_lost_video_is_told(self):
        runner, _world = self.make([((0, 0), [])])

        def lost(spot):
            raise RiftRoutes.StopRun("映像を取得できない")
        runner.travel = lost
        self.assertEqual([runner.visible(), runner.reason], [[], "映像を取得できない"])


class RecoverTests(unittest.TestCase):
    def test_does_not_raise(self):
        for error in (RiftRoutes.Stuck("x"), RiftRoutes.Conversation(), RiftRoutes.Spotted()):
            world = MenuWorld()
            runner = RiftRoutes.FixedRunner(world, points=[], screen=MenuScreen(), log=lambda text: None)

            def fail(error=error):
                raise error
            runner.clear_comments = runner.escape = fail
            world.kind = "talk"
            runner._recover()
            world.kind, world.spotted = "field", True
            runner._recover()

    def test_map_is_closed_before_the_conversation(self):
        world = MenuWorld()
        runner = RiftRoutes.FixedRunner(world, points=[], screen=MenuScreen(), log=lambda text: None)
        world.kind = "map"
        with mock.patch.object(rm, "skip_comments", lambda command, timeout: world.kind == "field"):
            runner.clear_comments()
        self.assertEqual(world.pressed, ["B"])

    def test_conversation_that_does_not_end(self):
        world = MenuWorld()
        runner = RiftRoutes.FixedRunner(world, points=[], screen=MenuScreen(), log=lambda text: None)
        with mock.patch.object(rm, "skip_comments", lambda command, timeout: False):
            with self.assertRaises(RiftRoutes.Stuck):
                runner.clear_comments()

    def test_zone_result_is_advanced_with_a(self):
        world = MenuWorld()
        screen = MenuScreen()
        screen.zone_result = lambda frame: world.pressed.count("A") < 2
        runner = RiftRoutes.FixedRunner(world, points=[], screen=screen, log=lambda text: None)
        with mock.patch.object(rm, "skip_comments", lambda command, timeout: True):
            runner.clear_comments()
        self.assertEqual(world.pressed, ["A", "A"])


# ---------------------------------------------------------------- 教え込み
class TeachMathTests(unittest.TestCase):
    def test_push_matches_the_distance(self):
        for gap in (1.5, 3.0, 5.0, 10.0, 13.9, 14.0, 20.0, 30.0):
            ms, dash = teach.push_for(gap)
            self.assertAlmostEqual(teach.reach_of(ms, dash), gap, delta=0.6, msg=str(gap))
        self.assertEqual(teach.push_for(500.0), (teach.MAX_PUSH_MS, True))

    def test_measured_on_the_device(self):
        """11/29 の実機の測定（QUASAR から）。"""
        for ms, dash, moved in ((5000, True, 42.4), (3000, True, 26.2), (900, True, 8.0), (400, True, 3.6),
                                (3000, False, 15.6), (1500, False, 8.5), (800, False, 4.5), (200, False, 1.4)):
            self.assertAlmostEqual(teach.reach_of(ms, dash), moved, delta=1.0, msg=str((ms, dash)))

    def test_headings(self):
        self.assertAlmostEqual(teach.heading_to((0, 0), (10, 0)), 0.0)
        self.assertAlmostEqual(teach.heading_to((0, 0), (0, -10)), 90.0, msg="上（y が小さい方）が 90°")
        self.assertAlmostEqual(teach.turn(10, 350), 20.0)
        self.assertAlmostEqual(teach.turn(350, 10), -20.0)
        self.assertEqual(teach.stick_for(269.96, 0.0), 0.0, "四捨五入で 360.0 にならない")

    def test_loops_are_cut(self):
        walked = [(0, 0), (10, 0), (20, 0), (20, 8), (21, 1), (30, 0)]
        self.assertEqual(teach.without_loops([(float(x), float(y)) for x, y in walked]),
                         [(0.0, 0.0), (10.0, 0.0), (20.0, 0.0), (21.0, 1.0), (30.0, 0.0)], "横へ出た (20, 8) を除く")

    def test_stuck_places_are_cut(self):
        walked = [(0.0, 0.0), (10.0, 0.0), (10.0, 1.0), (11.0, 0.0), (10.0, 1.0), (20.0, 0.0)]
        self.assertEqual(teach.without_loops(walked), [(0.0, 0.0), (10.0, 0.0), (10.0, 1.0), (20.0, 0.0)])

    def test_simplify(self):
        line = [(float(x), 0.0 if x < 50 else (x - 50.0)) for x in range(0, 101, 10)]
        self.assertEqual(teach.simplify(line, 1.0), [(0.0, 0.0), (50.0, 0.0), (100.0, 50.0)])

    def test_target_is_where_the_prompt_appeared(self):
        point = {"dx": 100.0, "dy": 0.0}
        reached = {"end": [96.0, 1.0], "approach": {"step": "arrived"}}
        self.assertEqual(teach.target_of(point, reached, (90.0, 0.0)), (96.0, 1.0))
        self.assertEqual(teach.target_of(point, dict(reached, end=[80.0, 1.0]), (90.0, 0.0)), (97.0, 0.0),
                         "離れすぎた終点は使わず、ひずみの手前")
        self.assertEqual(teach.target_of(point, dict(reached, approach={"step": "arrived", "circle": "arrived"}), (90.0, 0.0)), (97.0, 0.0),
                         "回り込みで届いた回の end は、A が出なかった所なので使わない")
        self.assertEqual(teach.target_of(point, dict(reached, approach={"step": "arrived", "end_unread": True}), (90.0, 0.0)), (97.0, 0.0),
                         "段差の前で長く押して A が出たのに位置を読めなかった回の end は、押す前（段の下）なので使わない（F109）")
        self.assertEqual(teach.target_of(point, {}, (90.0, 0.0)), (97.0, 0.0))

    def test_every_registered_point_has_a_line(self):
        """登録した58か所の全部に、試す折れ線がある（記録の形の違いで落ちない）。"""
        points = json.loads((HERE / "data" / "catalog.json").read_text(encoding="utf-8"))["points"]
        origins = {o["key"]: o for o in json.loads((HERE / "data" / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None}
        rows = teach.sources()
        for item in RiftRoutes.load():
            row = rows[item["id"]]
            if not row.get("trail"):
                continue                                   # 手で届いた1か所。道の地図から作る
            lines = teach.lines_for(points[item["id"]], row, origins)
            self.assertTrue(lines, item["id"])
            for origin, line in lines:
                self.assertEqual(origin, row["origin"], "届いた時の移動スポットの跡は、その移動スポットから")
                end = line[-1]
                gap = math.hypot(end[0] - points[item["id"]]["dx"], end[1] - points[item["id"]]["dy"])
                self.assertLessEqual(gap, 12.0, item["id"])


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        (self.dir / "results" / "replay").mkdir(parents=True)
        (self.dir / "data").mkdir()

    def lines(self, name, rows):
        (self.dir / name).write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")

    def test_newest_walk_wins(self):
        self.lines("data/donut_results.jsonl", [{"id": 1, "how": "donut_select", "origin": "A"}, {"id": 2, "how": "donut_select", "origin": "A"}])
        self.lines("results/results.jsonl", [{"id": 1, "outcome": "donut_select", "origin": "B", "trail": [[1, 1]]},
                                             {"id": 1, "outcome": "blocked", "origin": "C", "trail": [[2, 2]]}])
        self.lines("results/replay/results.jsonl", [{"id": 1, "outcome": "donut_select", "origin": "D", "trail": [[3, 3]]},
                                                    {"id": 2, "outcome": "donut_select", "origin": "E", "taught": "x"}])
        rows = teach.sources(self.dir / "results", self.dir / "data")
        self.assertEqual([rows[1]["origin"], rows[2]["origin"]], ["D", "A"], "固定移動の再生の行（歩いた跡が無い）は使わない")

    def test_cameras(self):
        (self.dir / "data" / "cameras.json").write_text(json.dumps({"A": 10.0, "B": 20.0}), encoding="utf-8")
        rows = {1: {"origin": "B", "camera": 99.0}, 2: {"origin": "C", "camera": 30.0}, 3: {"origin": "D"}}
        self.assertEqual(teach.known_cameras({"cameras": {"A": 11.0}}, rows, self.dir / "data"), {"A": 11.0, "B": 20.0, "C": 30.0})


class FakeMap:
    """survey.map_position の代わり（1px 単位で読む）。"""

    def __init__(self, world):
        self.world, self.reads, self.closed = world, 0, 0

    def map_position(self):
        self.reads += 1
        if self.closed:
            self.closed -= 1
            raise core.Conversation()
        return (float(round(self.world.position[0])), float(round(self.world.position[1])))


class NoDanger:
    @staticmethod
    def on_roof(yes):
        pass

    @staticmethod
    def gap(point):
        return 1e9

    @staticmethod
    def line(a, b):
        return 1e9

    @staticmethod
    def path(start, line):
        return 1e9


class ZoneAt:
    """x がこの値以上の所がゾーン。"""

    def path(self, start, line):
        return min(self.gap(p) for p in [start] + list(line))

    def __init__(self, x):
        self.x = x

    def on_roof(self, yes):
        pass

    def gap(self, point):
        return max(0.0, self.x - point[0])

    def line(self, a, b):
        return min(self.gap(a), self.gap(b))


class KindTests(unittest.TestCase):
    """ひずみの種類（地図のアイコンと、そばの札）。実機の画面（F090）。"""

    SPOTS = {"map_kinds.png": {rm.KIND_WILD: ((661, 234), (1084, 167), (512, 494), (719, 655), (922, 474)), rm.KIND_BATTLE: ((934, 207),),
                               rm.KIND_UNKNOWN: ((1043, 326), (888, 449))},
             "map_day.png": {rm.KIND_WILD: ((709, 143), (314, 184), (656, 243), (64, 273), (708, 352), (260, 414), (868, 653), (234, 648), (596, 695)),
                             rm.KIND_BATTLE: ((374, 239), (558, 279), (341, 427), (537, 664))},
             "map_card.png": {rm.KIND_WILD: ((641, 362), (729, 698), (415, 669), (903, 598)), rm.KIND_BATTLE: ((744, 533),),
                              rm.KIND_UNKNOWN: ((852, 648),)},
             "map_open_needs_a.png": {rm.KIND_WILD: ((554, 95), (414, 110), (307, 199), (718, 228), (252, 383), (913, 80)),
                                      rm.KIND_BATTLE: ((1137, 234), (1005, 377)), rm.KIND_UNKNOWN: ((796, 114),)},
             "map_night.png": {rm.KIND_UNKNOWN: ((447, 471),)}}

    def test_icons_are_found(self):
        """地図の画面から、重なったもの・端のもの・札や帯で一部が隠れたものも含めて、ひずみを見つけて種類まで読む（実機の画面5枚）。
        map_open_needs_a の (796, 114) は、「!」の印が重なったピンク。種類は分からないが、緑とは読まない。"""
        for name, kinds in self.SPOTS.items():
            icons = rm.detect(cv2.imread(str(HERE / "fixtures" / name)))
            for kind, spots in kinds.items():
                for x, y in spots:
                    near = [i for i in icons if math.hypot(i["x"] - x, i["y"] - y) <= 5.0]
                    self.assertEqual([i["kind"] for i in near], [kind], (name, x, y))
            self.assertEqual(len(icons), sum(len(spots) for spots in kinds.values()), (name, icons))

    def test_overlapped_icons_were_lost(self):
        """直す前の探し方（黒い円の塊だけ）では、重なった緑と「?」の両方と、画面の下の端のものを見落としていた。"""
        frame = cv2.imread(str(HERE / "fixtures" / "map_kinds.png"))
        with mock.patch.object(rm, "_icons_by_picture", lambda frame: []):
            self.assertEqual(sorted((i["x"], i["y"]) for i in rm.detect(frame)), [(512, 494), (661, 234), (934, 207), (1084, 167)])

    def test_no_icons_where_there_are_none(self):
        """ひずみのアイコンが無い画面（フィールド・会話・ドーナツの前）では、見本でも見つからない。"""
        for name in ("field_level.png", "field_hansam.png", "in_range_full.png", "dialog_plain.png", "day_shadow.png", "night_field_2.png", "spotted.png"):
            frame = cv2.imread(str(HERE / "fixtures" / name))
            if frame.shape[:2] == (720, 1280):
                self.assertEqual(rm._icons_by_picture(frame), [], name)

    def test_other_icons_are_not_taken_for_green(self):
        """見本に無い種類のアイコン（虹色の見本を外して試す）を、緑・ピンク・「?」と読まない。"""
        for name, x, y in (("map_kinds.png", 1043, 326), ("map_card.png", 852, 648), ("map_night.png", 447, 471)):
            with mock.patch.object(rm, "ICON_PICTURES", tuple(p for p in rm.ICON_PICTURES if p[1] != "icon_mega.png")):
                icons = rm._icons_by_picture(cv2.imread(str(HERE / "fixtures" / name)))
            self.assertEqual([i for i in icons if math.hypot(i["x"] - x, i["y"] - y) <= 20.0], [], name)

    def test_kind_that_disagrees(self):
        """塊の色と見本で種類が食い違う時は、緑でない方にする。"""
        frame = cv2.imread(str(HERE / "fixtures" / "map_kinds.png"))
        spot = {"x": 661, "y": 234}
        for found, want in ((rm.KIND_UNKNOWN, rm.KIND_UNKNOWN), (rm.KIND_BATTLE, rm.KIND_BATTLE), (rm.KIND_WILD, rm.KIND_WILD)):
            with mock.patch.object(rm, "_icons_by_picture", lambda frame: [dict(spot, kind=found)]):
                self.assertEqual([i["kind"] for i in rm.detect(frame) if i["x"] == 661], [want])
        for color, want in ((rm.KIND_OTHER, rm.KIND_WILD), (rm.KIND_BATTLE, rm.KIND_BATTLE), (rm.KIND_UNKNOWN, rm.KIND_UNKNOWN)):
            with mock.patch.object(rm, "_icons_by_picture", lambda frame: [dict(spot, kind=rm.KIND_WILD)]), mock.patch.object(rm, "_classify", lambda *args: color):
                self.assertEqual([i["kind"] for i in rm.detect(frame) if i["x"] == 661], [want])

    def test_icons_on_the_map(self):
        hsv = cv2.cvtColor(cv2.imread(str(HERE / "fixtures" / "map_kinds.png")), cv2.COLOR_BGR2HSV)
        for kind, spots in ((rm.KIND_WILD, ((661, 234), (1084, 167), (512, 494), (719, 655), (922, 474))), (rm.KIND_BATTLE, ((934, 207),)),
                            (rm.KIND_UNKNOWN, ((1043, 326), (888, 449)))):
            for x, y in spots:
                self.assertEqual(rm._classify(hsv, x, y), kind, (x, y))

    def test_cards(self):
        def load(name):
            image = cv2.imread(str(HERE / "fixtures" / name))
            return image if image.shape[1] == 1280 else cv2.resize(image, (1280, 720), interpolation=cv2.INTER_CUBIC)
        screen = RiftRoutes.Screen()
        unknown = load("card_unknown_137.jpg")
        self.assertEqual(screen.card_kind(unknown), rm.KIND_UNKNOWN)
        self.assertTrue(screen.door(unknown), "A の表示は出ている")
        self.assertFalse(screen.in_range(unknown), "A は押さない")
        for name in ("in_range_full.png", "in_range_23.jpg", "card_no_prompt_17.jpg"):
            self.assertEqual(screen.card_kind(load(name)), rm.KIND_WILD, name)
        self.assertIsNone(screen.card_kind(load("field_level.png")))

    def test_question_mark_is_not_a_target(self):
        point = {"id": 1, "x": 0.0, "y": 0.0}
        self.assertEqual(RiftRoutes.match([{"x": 0.0, "y": 0.0, "kind": rm.KIND_UNKNOWN}], [point]), [])


class EndOnlyTests(unittest.TestCase):
    def test_other_origins_end_where_the_prompt_was_seen(self):
        """別の移動スポットからの道でも、A が出た位置を終点にする（ひずみの手前で止まらない）。"""
        row = {"origin": "A", "end": [50.0, 3.0], "approach": {"step": "arrived"}, "trail": [[1, 1, 0, 0, 0, 0]], "camera": 3}
        self.assertEqual(teach.end_only(row), {"end": [50.0, 3.0], "approach": {"step": "arrived"}})
        self.assertEqual(teach.target_of({"dx": 50.0, "dy": 0.0}, teach.end_only(row), (0.0, 0.0)), (50.0, 3.0))
        self.assertEqual(teach.end_only({"origin": "A"}), {})

    def test_lines_of_other_origins_use_it(self):
        row = {"origin": "A", "end": [50.0, 3.0], "approach": {"step": "arrived"}}
        asked, origins = [], {"A": {"dx": 0.0, "dy": 0.0}, "B": {"dx": 100.0, "dy": 0.0}}

        def roomy(survey, point, origin, given, blocks=()):
            asked.append((origin["dx"], given.get("end")))
            return [(50.0, 3.0)]
        with mock.patch.object(teach, "roomy_line", roomy), mock.patch.object(teach, "road_line", lambda *args: None), \
                mock.patch.object(teach, "near_origins", lambda *args: ["B"]), mock.patch.object(teach, "room_of", lambda *args: 0):
            lines = teach.lines_for({"dx": 50.0, "dy": 0.0}, row, origins, survey=mock.Mock())
        self.assertEqual(asked, [(0.0, [50.0, 3.0]), (100.0, [50.0, 3.0])])
        self.assertEqual([name for name, _line in lines], ["A", "B"])


class TeachWalkTests(unittest.TestCase):
    def make(self, camera=40.0, guess=None, walls=(), safety=None):
        world = World(start=(0.0, 0.0), camera=camera, walls=walls)
        runner = WorldRunner(world, [])
        survey = FakeMap(world)
        cameras = {"QUASAR": camera if guess is None else guess, "CENTER_BERU": camera}
        origins = {"QUASAR": {"dx": 0.0, "dy": 0.0}, "CENTER_BERU": {"dx": 0.0, "dy": 0.0}, "CAFE_SOLEIL": {"dx": 0.0, "dy": 0.0},
                   "RACINE": {"dx": 50.0, "dy": 0.0}}
        return teach.Teacher(runner, survey, safety or NoDanger(), origins, cameras, log=lambda text: None), world, runner, survey

    def teach(self, teacher, line, point=None, origin="QUASAR", **kwargs):
        goal = point or (line[-1][0] + 3.0, line[-1][1])
        return teacher.teach({"dx": goal[0], "dy": goal[1]}, [(origin, line)], **kwargs)

    def test_proof_does_not_search_around(self):
        """決めた固定移動をその場で確かめる時は、まわりまでは探さない（探して届いたものを、正しい終点とみなさない）。"""
        teacher, _world, runner, _survey = self.make()
        seen = []
        runner.go = lambda item, unconfirmed=False, search=True: seen.append((item["id"], unconfirmed, search)) or "no_prompt"
        result = {"origin": "QUASAR", "moves": [[90.0, 900, True]], "final": 90.0, "nudges": 6, "search": 1}
        teacher.prove({"id": 5}, result)
        self.assertEqual([seen, result["proof"]], [[(5, True, False)], "no_prompt"])

    def test_proof_tilts_the_view_of_the_point(self):
        """視点を下へ向ける地点は、その場で確かめる時も下を向く。決め直す時は、前の記録の印を使う。"""
        teacher, world, runner, _survey = self.make()
        seen, result = [], {"origin": "QUASAR", "moves": [[90.0, 900, True]], "final": 90.0, "nudges": 6}
        go = runner.go
        runner.go = lambda item, unconfirmed=False, search=True: seen.append(item["pitch"]) or "no_prompt"
        teacher.prove({"id": 5}, dict(result))
        teacher.pitch = -1
        teacher.prove({"id": 5}, dict(result))
        teacher.prove({"id": 5}, dict(result, pitch=1))
        self.assertEqual(seen, [0, -1, 1])
        runner.go, teacher.pitch = go, 1
        first = self.teach(teacher, [(40.0, 0.0)])
        world.rift, world.rift_tilt = (43.0, -2.0, 4.0), -1
        self.assertEqual(teacher.refine({"dx": 43.0, "dy": 0.0, "id": 5}, dict(first, pitch=-1), (40.0, 0.0), 0.0, [])["donut"], "donut_select")
        self.assertEqual(teacher.pitch, -1)
        self.assertNotEqual(teacher.refine({"dx": 43.0, "dy": 0.0, "id": 5}, first, (40.0, 0.0), 0.0, [])["donut"], "donut_select")
        self.assertEqual(teacher.pitch, 0, "前の地点の印を残さない")

    def test_taught_moves_reach_without_reading(self):
        teacher, world, runner, _survey = self.make()
        result = self.teach(teacher, [(40.0, 0.0), (40.0, 30.0)])
        self.assertIsInstance(result, dict, result)
        world.position = world.start
        runner.play(result["moves"])
        self.assertLessEqual(math.hypot(world.position[0] - 40.0, world.position[1] - 30.0), 2.5)
        self.assertTrue(all(move[1] <= teach.MAX_PUSH_MS for move in result["moves"]))

    def test_moves_remember_how_far_they_went(self):
        """1手ごとに、実際に動いた向きと距離を残す（見つかった時に来た道を戻るため）。"""
        teacher, world, runner, _survey = self.make()
        result = self.teach(teacher, [(40.0, 0.0), (40.0, 30.0)])
        position = world.start
        for stick, px in (move[3:5] for move in result["moves"]):
            position = teach.ahead(position, stick + result["camera"] - 90, px)
        self.assertLessEqual(math.hypot(position[0] - 40.0, position[1] - 30.0), 3.0)
        runner.travel("QUASAR")
        runner.play(result["moves"])
        self.assertEqual(runner.walked, [tuple(move[3:5]) for move in result["moves"]])
        teacher, world, runner, _survey = self.make(walls=[(8.0, -90.0, 22.0, 90.0)])
        moves = []
        with self.assertRaises(teach.Blocked):
            teacher.step(moves, (0.0, 0.0), (60.0, 0.0), 40.0)
        self.assertAlmostEqual(moves[0][4], 7.75, delta=1.0)
        self.assertAlmostEqual(runner.walked[-1][1], 7.75, delta=1.0)

    def test_wrong_camera_guess_is_corrected(self):
        """カメラの向きの見込みが 20° ずれていても、動いた向きから直して着く。"""
        teacher, _world, _runner, _survey = self.make(camera=40.0, guess=60.0)
        result = self.teach(teacher, [(40.0, 0.0), (40.0, 30.0)])
        self.assertIsInstance(result, dict, result)
        self.assertAlmostEqual(result["camera"], 40.0, delta=6.0)

    def test_unknown_camera_is_measured_first(self):
        teacher, _world, runner, _survey = self.make(camera=200.0)
        result = self.teach(teacher, [(40.0, 0.0), (40.0, 30.0)], origin="CAFE_SOLEIL")
        self.assertIsInstance(result, dict, result)
        self.assertAlmostEqual(teacher.cameras["CAFE_SOLEIL"], 200.0, delta=8.0)
        self.assertEqual(runner.warps[:2], ["CAFE_SOLEIL", "CAFE_SOLEIL"], "測った後はワープし直す")

    def test_unknown_camera_near_a_zone_is_not_walked(self):
        teacher, world, _runner, _survey = self.make(safety=ZoneAt(10.0))
        self.assertIn("カメラ", self.teach(teacher, [(0.0, 5.0)], origin="CAFE_SOLEIL"))
        self.assertEqual(world.inputs, [])

    def test_arrival_at_a_different_place_is_not_used(self):
        """登録と違う所に出る移動スポット（37m ずれてゾーンの中だった前例がある）は、歩かない。"""
        teacher, world, _runner, _survey = self.make()
        teacher.cameras["RACINE"] = 40.0
        self.assertIn("登録と違う", self.teach(teacher, [(40.0, 0.0)], origin="RACINE"))
        self.assertEqual(world.inputs, [])

    def test_a_is_pressed_only_when_the_prompt_is_there(self):
        """ひずみが出ていて A の表示が出た時だけ、A を1回押してドーナツ選択まで見る（選ばず B）。出ていない時は押さない。"""
        teacher, world, _runner, _survey = self.make()
        world.rift = (43.0, 0.0, 4.0)
        result = self.teach(teacher, [(40.0, 0.0)], rift_there=True)
        self.assertEqual([result["prompt_seen"], result["donut"]], [True, "donut_select"])
        self.assertEqual([i for i in world.inputs if isinstance(i, str)], ["A", "B"])
        self.assertEqual(world.kind, "field")
        teacher, world, _runner, _survey = self.make()
        result = self.teach(teacher, [(40.0, 0.0)])
        self.assertEqual([result["prompt_seen"], result["donut"]], [None, None], "ひずみが出ていない朝は、A を確かめに行かない")
        self.assertNotIn("A", world.inputs)
        teacher, world, runner, _survey = self.make()
        world.rift, original = (43.0, 0.0, 4.0), runner.approach

        def approach(item, search=False):
            world.card = rm.KIND_BATTLE
            return original(item)
        runner.approach = approach
        result = self.teach(teacher, [(40.0, 0.0)], rift_there=True)
        self.assertEqual([result["proof"], result["donut"]], ["other_rift", None], "ピンク・虹色の札なら押さない")
        self.assertNotIn("A", world.inputs)

    def test_donut_screen_that_cannot_be_left_is_recovered(self):
        teacher, world, runner, _survey = self.make()
        world.rift = (43.0, 0.0, 4.0)

        def stuck(stay=False, room=0):
            raise RiftRoutes.Stuck("ドーナツ選択から戻れない")
        runner.press_a = stuck
        result = self.teach(teacher, [(40.0, 0.0)], rift_there=True)
        self.assertEqual([result["proof"], result["donut"]], ["stuck", None], "決まった入力は残す")

    def test_way_without_the_prompt_is_used_only_when_nothing_else(self):
        """ひずみが出ているのに A の表示が出ない道は後回し（近いだけでは合格にしない）。"""
        teacher, world, _runner, _survey = self.make()
        world.rift = (60.0, 0.0, 4.0)
        lines = [("QUASAR", [(40.0, 0.0)]), ("QUASAR", [(57.0, 0.0)])]
        result = teacher.teach({"dx": 60.0, "dy": 0.0}, lines, rift_there=True)
        self.assertEqual([result["variant"], result["prompt_seen"]], [2, True])
        teacher, world, _runner, _survey = self.make()
        world.rift = (90.0, 0.0, 4.0)
        result = teacher.teach({"dx": 60.0, "dy": 0.0}, lines[:1], rift_there=True)
        self.assertEqual([result["variant"], result["prompt_seen"]], [1, False])

    def test_goes_around_a_post(self):
        teacher, _world, _runner, _survey = self.make(walls=[(18.0, -1.5, 22.0, 1.5)])
        result = self.teach(teacher, [(45.0, 0.0)])
        self.assertIsInstance(result, dict, result)

    def test_dead_end_is_given_up(self):
        teacher, world, _runner, survey = self.make(walls=[(18.0, -60.0, 22.0, 60.0)])
        result = self.teach(teacher, [(45.0, 0.0)])
        self.assertIsInstance(result, str)
        self.assertIn("進めない", result)
        self.assertLess(len(world.inputs), 60, "押し続けない")
        self.assertLess(survey.reads, 60)

    def test_push_toward_a_zone_is_not_pressed(self):
        teacher, world, _runner, _survey = self.make(safety=ZoneAt(30.0))
        result = self.teach(teacher, [(45.0, 0.0)])
        self.assertIn("ゾーン", result)
        self.assertEqual(world.inputs, [], "押した先がゾーンなら押さない")

    def test_position_near_a_zone_is_not_taken(self):
        """滑ってゾーンのそばへ出たら、その道は決まりにしない。"""
        teacher, world, _runner, _survey = self.make(safety=ZoneAt(60.0))
        world.after_move = lambda w: setattr(w, "position", (58.5, 0.0)) if len(w.inputs) == 1 else None
        self.assertIn("ゾーン", self.teach(teacher, [(0.0, 30.0)]))

    def test_around_does_not_go_toward_a_zone(self):
        """横を回る時は、ゾーンの無い側へ出る。両側ともゾーンなら回らない。"""

        class ZoneNorth:
            def __init__(self, both=False):
                self.both = both

            def gap(self, point):
                return max(0.0, min(point[1] + 8.0, 8.0 - point[1] if self.both else 1e9))

            def line(self, a, b):
                return min(self.gap(a), self.gap(b))

        teacher, world, _runner, _survey = self.make(safety=ZoneNorth())
        moves = []
        place = teacher.around(moves, (0.0, 0.0), 0.0, 40.0, 1)
        self.assertGreater(place[1], 0.0, "北（y が小さい方）はゾーンなので南へ")
        teacher, world, _runner, _survey = self.make(safety=ZoneNorth(both=True))
        with self.assertRaises(teach.Unsafe):
            teacher.around([], (0.0, 0.0), 0.0, 40.0, 1)

    def test_steps_forward_are_limited_near_a_zone(self):
        teacher, _world, _runner, _survey = self.make(safety=ZoneAt(46.0))
        result = self.teach(teacher, [(40.0, 0.0)], point=(43.0, 0.0))
        self.assertIsInstance(result, dict, result)
        self.assertEqual(result["nudges"], 2, "40 から 43（ゾーンの 3px 手前）までの2回だけ")
        teacher, _world, _runner, _survey = self.make()
        self.assertEqual(self.teach(teacher, [(40.0, 0.0)])["nudges"], RiftRoutes.NUDGES)

    def test_battle_rift_on_the_way(self):
        teacher, world, _runner, _survey = self.make()
        world.card = rm.KIND_BATTLE
        self.assertIn("ピンク", self.teach(teacher, [(40.0, 0.0)]))

    def test_end_that_does_not_match_is_not_taken(self):
        """教えた時と、固定移動だけの時の終点が大きく違えば、決まりにしない。"""
        teacher, world, runner, _survey = self.make()
        count = {"n": 0}
        original = runner.travel

        def travel(spot):
            count["n"] += 1
            ok = original(spot)
            if count["n"] >= 2:
                world.position = (world.start[0] + 60.0, world.start[1])     # 固定移動の回だけ始まりがずれる
            return ok
        runner.travel = travel
        result = self.teach(teacher, [(40.0, 0.0)])
        self.assertIsInstance(result, str)
        self.assertIn("終点が合わない", result)

    def test_someone_in_the_way_once_is_not_added_to_the_moves(self):
        """1回だけ人に当たってずれた時は、入力を足さずに確かめ直す。"""
        teacher, world, runner, _survey = self.make()
        count = {"n": 0}
        original = runner.play

        def play(moves):
            original(moves)
            count["n"] += 1
            if count["n"] == 1:
                world.position = (world.position[0] - 9.0, world.position[1] + 4.0)
        runner.play = play
        result = self.teach(teacher, [(40.0, 0.0)])
        self.assertIsInstance(result, dict, result)
        self.assertGreater(result["errors"][0], teach.CHECK_PX)
        self.assertLessEqual(max(result["errors"][1:]), teach.CHECK_PX)
        self.assertEqual(count["n"], teach.STABLE_TRIES, "ばらついた時は、回数を増やして割合を見る")
        self.assertEqual(result["stability"], 0.8)
        self.assertEqual(len(result["moves"]), 2, "入力は足さない")

    def test_end_that_changes_every_time_is_given_up(self):
        teacher, world, runner, _survey = self.make()
        count = {"n": 0}
        original = runner.play

        def play(moves):
            original(moves)
            count["n"] += 1
            world.position = (world.position[0] - 5.0 * count["n"], world.position[1])
        runner.play = play
        self.assertIsInstance(self.teach(teacher, [(40.0, 0.0)]), str)
        self.assertEqual(count["n"], 3, "外れが3回なら決まりにしない")

    def test_same_difference_every_time_is_made_up(self):
        """固定移動の時だけ毎回 5px 手前で止まる（続けて押す時の差など）→ 着いた所から足りない分を足して決まる。"""
        teacher, world, runner, _survey = self.make()
        original = runner.play

        def play(moves):
            original(moves[:len(first)])
            world.position = (world.position[0] - 5.0, world.position[1])
            original(moves[len(first):])
        first = []
        walk = teacher.walk_path

        def walk_path(position, line, camera):
            moves, end, cam, touches = walk(position, line, camera)
            first.extend([] if first else moves)
            return moves, end, cam, touches
        teacher.walk_path = walk_path
        runner.play = play
        result = self.teach(teacher, [(40.0, 0.0)])
        self.assertIsInstance(result, dict, result)
        self.assertGreater(len(result["moves"]), len(first))

    def test_made_up_part_does_not_go_into_a_zone(self):
        """足りない分を足す時も、ゾーンへ向かうなら足さない。"""
        teacher, world, runner, _survey = self.make(safety=ZoneAt(42.0))
        original = runner.play

        def play(moves):
            original(moves)
            world.position = (world.position[0] - 12.0, world.position[1])
        runner.play = play
        self.assertIsInstance(self.teach(teacher, [(40.0, 0.0)], point=(44.0, 0.0)), str)

    def test_spotted_while_teaching_is_told(self):
        teacher, world, _runner, _survey = self.make()
        world.after_move = lambda w: setattr(w, "kind", "spotted")
        with self.assertRaises(RiftRoutes.Spotted):
            self.teach(teacher, [(40.0, 0.0)])

    def test_map_that_cannot_open(self):
        """地図を開けない時: 見つかっている・会話ならその例外、何でもなければ読めないとして次の道へ（全体が落ちない）。"""
        teacher, world, _runner, survey = self.make()
        survey.closed = 1
        self.assertIsInstance(self.teach(teacher, [(40.0, 0.0)]), dict, "1回だけなら、読み直して続ける")
        teacher, world, _runner, survey = self.make()
        survey.closed = 100
        self.assertIn("読めない", self.teach(teacher, [(40.0, 0.0)]))
        for kind, error in (("spotted", RiftRoutes.Spotted), ("talk", RiftRoutes.Conversation)):
            teacher, world, runner, survey = self.make()
            survey.closed = 100
            runner.travel = lambda spot, w=world, k=kind: setattr(w, "kind", k) or True
            with self.assertRaises(error):
                self.teach(teacher, [(40.0, 0.0)])

    def test_wrong_spot_is_not_walked(self):
        teacher, world, runner, _survey = self.make()
        runner.travel_ok = False
        self.assertIn("移動スポット", self.teach(teacher, [(40.0, 0.0)]))
        self.assertEqual(world.inputs, [])

    def test_trouble_at_the_very_end_keeps_the_moves(self):
        """2回確かめた後の寄せで見つかった・夜になった時も、決まった入力は残す（終点がばらつく道でも、別の道へ進まない）。"""
        for kind, proof in (("spotted", "spotted_stuck"), ("night", "night"), ("talk", "event")):
            for stability in (1.0, 0.8):
                teacher, world, runner, _survey = self.make()
                world.rift, seen = (43.0, 0.0, 4.0), []
                original, confirm = runner.approach, teacher.confirm

                def approach(item, search=False, kind=kind, world=world, original=original, seen=seen):
                    world.kind = kind
                    seen.append(1)
                    return original(item)
                runner.approach = approach
                teacher.confirm = lambda *args, confirm=confirm, stability=stability: confirm(*args)[:3] + (stability,)
                runner.clear_comments = lambda world=world: setattr(world, "kind", "field")
                lines = [("QUASAR", [(40.0, 0.0)])] + ([("QUASAR", [(30.0, 20.0), (40.0, 0.0)])] if kind != "talk" else [])
                result = teacher.teach({"dx": 43.0, "dy": 0.0}, lines, rift_there=True)
                self.assertEqual([result["proof"], result["variant"], result["donut"], result["prompt_seen"]], [proof, 1, None, None])
                self.assertTrue(seen)

    def test_decided_moves_are_not_lost_by_what_comes_later(self):
        """終点がばらつくが届く道が決まった後、別の道を試す間に夜・見つかった・会話になっても、決まった入力を残す。"""
        for error, proof in ((RiftRoutes.NightFell(), "night"), (RiftRoutes.Spotted(), "spotted"), (RiftRoutes.Conversation(), "event"), (RiftRoutes.Stuck("x"), "event")):
            teacher, world, runner, _survey = self.make()
            confirm, walk = teacher.confirm, teacher.walk_path
            teacher.confirm = lambda *args, confirm=confirm: confirm(*args)[:3] + (0.8,)
            walks = []

            def walk_path(position, line, camera, walk=walk, walks=walks, error=error):
                walks.append(1)
                if len(walks) == 2:
                    raise error
                return walk(position, line, camera)
            teacher.walk_path = walk_path
            lines = [("QUASAR", [(40.0, 0.0)]), ("QUASAR", [(30.0, 20.0), (40.0, 0.0)])]
            result = teacher.teach({"dx": 43.0, "dy": 0.0}, lines)
            self.assertIsInstance(result, dict, error)
            self.assertEqual([result["proof"], result["stability"], len(walks)], [proof, 0.8, 2])
            teacher, world, runner, _survey = self.make()
            teacher.walk_path = mock.Mock(side_effect=error)
            with self.assertRaises(type(error)):                 # まだ何も決まっていなければ、そのまま知らせる
                teacher.teach({"dx": 43.0, "dy": 0.0}, lines)

    def test_small_shift_while_teaching_is_accepted(self):
        """教え込みの時は、許し（2.5px）の内のずれなら足さない（終点の座標そのものに数m の誤差がある）。"""
        teacher, world, runner, _survey = self.make()
        original = runner.play

        def play(moves):
            original(moves)
            world.position = (world.position[0] - 2.0, world.position[1])
        runner.play = play
        result = self.teach(teacher, [(40.0, 0.0)])
        self.assertEqual([len(result["moves"]), result["errors"], result["stability"]], [2, [2.0, 2.0], 1.0])

    def test_moves_of_a_wrong_camera_guess(self):
        """カメラの見込みが 20° ずれていても、戻る向きは押した向きそのもの（当たっていない手）。"""
        teacher, world, runner, _survey = self.make(camera=40.0, guess=60.0)
        result = self.teach(teacher, [(40.0, 0.0), (40.0, 30.0)])
        for move in result["moves"]:
            self.assertAlmostEqual(teach.turn(move[3], move[0]), 0.0, delta=0.2)

    def test_added_moves_must_not_run_over_into_a_zone(self):
        """毎回同じだけ足りないので足した分は、当たり方が変わって足りていた時に行き過ぎる。その先がゾーンなら使わない（11/29 #143）。"""
        for zone, taught in ((200.0, True), (64.0, False)):
            teacher, world, runner, _survey = self.make(safety=ZoneAt(zone))
            original = runner.play

            def play(moves, original=original, world=world):
                original(moves)
                world.position = (world.position[0] - 16.0, world.position[1])       # 入力だけで行くと、毎回 16px 足りない
            runner.play = play
            result = self.teach(teacher, [(50.0, 0.0)], point=(53.0, 0.0))
            self.assertEqual(isinstance(result, dict), taught, result)
            if not taught:
                self.assertIn("行き過ぎる", result)

    def test_way_that_touches_something_is_used_only_when_nothing_else(self):
        """柱に当たりながら着く道は後回し。当たらない道で決まる。"""
        post = [(18.0, -1.5, 22.0, 1.5)]
        teacher, _world, _runner, _survey = self.make(walls=post)
        result = teacher.teach({"dx": 48.0, "dy": 0.0}, [("QUASAR", [(45.0, 0.0)]), ("QUASAR", [(20.0, 14.0), (45.0, 0.0)])])
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["variant"], result["touches"]], [2, 0])
        teacher, _world, _runner, _survey = self.make(walls=post)
        with mock.patch.object(teach, "EASES", 0):
            result = teacher.teach({"dx": 48.0, "dy": 0.0}, [("QUASAR", [(45.0, 0.0)])])
        self.assertIsInstance(result, dict, result)
        self.assertGreater(result["touches"], 0, "当たった道だと分かるように残す")

    def test_way_is_drawn_again_around_what_it_touched(self):
        """渡された道が全部だめなら、当たった所を避けて引き直した道を試す。当たる所が増えなければ繰り返さない。"""
        wall = [(18.0, -20.0, 22.0, 20.0)]
        teacher, _world, _runner, _survey = self.make(walls=wall)
        asked = []

        def replan(origin, hits):
            asked.append(len(hits))
            return [(20.0, 30.0), (45.0, 0.0)]
        result = teacher.teach({"dx": 48.0, "dy": 0.0}, [("QUASAR", [(45.0, 0.0)])], replan=replan)
        self.assertIsInstance(result, dict, result)
        self.assertEqual(result["touches"], 0)
        self.assertGreater(asked[0], 0, "当たった所を渡す")
        teacher, _world, _runner, _survey = self.make(walls=[(18.0, -90.0, 22.0, 90.0)])
        asked.clear()
        self.assertIsInstance(teacher.teach({"dx": 48.0, "dy": 0.0}, [("QUASAR", [(45.0, 0.0)])], replan=replan), str)
        self.assertLessEqual(len(asked), teach.REPLANS + 1)
        teacher, _world, runner, _survey = self.make()
        runner.travel_ok = False
        asked.clear()
        teacher.teach({"dx": 48.0, "dy": 0.0}, [("QUASAR", [(45.0, 0.0)])], replan=replan)
        self.assertEqual(asked, [], "当たったのではない理由では引き直さない")

    def test_walked_trace_is_moved_away_from_the_wall(self):
        """壁に沿って滑りながら着いた時は、その区間を壁から離した道を次に試す。"""
        wall = [(10.0, -30.0, 40.0, 1.0)]                # 上側の壁。下の端（y=1）に沿って滑る

        def slide(w):
            x, y = w.position
            if 9.0 <= x <= 41.0 and y < 2.0:
                w.position = (min(41.0, x + 14.0), 1.5)

        teacher, world, _runner, _survey = self.make(walls=wall)
        world.after_move = slide
        result = teacher.teach({"dx": 63.0, "dy": 0.0}, [("QUASAR", [(60.0, 0.0)])])
        self.assertIsInstance(result, dict, result)
        self.assertGreaterEqual(result["variant"], 2, "離した道で決まる")
        self.assertEqual(result["touches"], 0)

    def test_two_ends_in_turn_are_not_made_up(self):
        """終点が2か所を行き来する時（11/29 #33・#44）は、足して合わせない。安定した別の道があればそちらで決まる。"""
        teacher, world, runner, _survey = self.make()
        count = {"n": 0}
        original = runner.play

        def play(moves):
            original(moves)
            if world.position[1] < 10.0:                      # 1通り目の道だけ、2回に1回 20px 手前で止まる
                count["n"] += 1
                if count["n"] % 2:
                    world.position = (world.position[0] - 20.0, world.position[1])
        runner.play = play
        result = teacher.teach({"dx": 63.0, "dy": 30.0}, [("QUASAR", [(60.0, 0.0)]), ("QUASAR", [(30.0, 25.0), (60.0, 30.0)])])
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["variant"], result["stability"]], [2, 1.0])
        teacher, world, runner, _survey = self.make()
        count["n"], original = 0, runner.play
        runner.play = lambda moves: play(moves)
        world_ref = world

        def play(moves):
            original(moves)
            count["n"] += 1
            if count["n"] % 2 == 0:
                world_ref.position = (world_ref.position[0] - 20.0, world_ref.position[1])
        result = teacher.teach({"dx": 63.0, "dy": 0.0}, [("QUASAR", [(60.0, 0.0)])])
        self.assertIsInstance(result, dict, "ほかに無ければ、割合つきで残す")
        self.assertEqual([result["stability"], len(result["moves"])], [0.6, 2])

    def test_time_for_one_point_is_limited(self):
        teacher, world, runner, _survey = self.make(walls=[(18.0, -90.0, 22.0, 90.0)])
        lines = [("QUASAR", [(45.0, float(y))]) for y in range(0, 120, 8)]
        with mock.patch.object(teach, "POINT_SECONDS", 30.0):
            teacher.teach({"dx": 48.0, "dy": 0.0}, lines)
        self.assertLess(len(runner.warps), 4)

    def test_does_not_keep_pushing_against_a_wall_at_the_end(self):
        """終点のすぐ手前で壁に付いたら、そこを終点にする（11/29 #4 で同じ所を9回押し続けた）。動かなかった押しは残さない。"""
        wall = [(42.0, -20.0, 60.0, 20.0)]
        teacher, world, runner, _survey = self.make(walls=wall)
        moves, end, _camera, _touches = teacher.walk_path((0.0, 0.0), [(44.5, 0.0)], 40.0)
        self.assertLessEqual(len(world.inputs), 2 + teach.IDLE_PUSHES, "同じ所で押し続けない")
        self.assertLessEqual(len(moves), 2, "動かなかった押しは残さない")
        self.assertAlmostEqual(end[0], 42.0, delta=1.0)
        teacher, world, runner, _survey = self.make(walls=wall)
        result = self.teach(teacher, [(44.5, 0.0)], point=(48.0, 0.0))
        self.assertIsInstance(result, dict, result)
        self.assertAlmostEqual(result["target"][0], 42.0, delta=1.0)
        world.position = world.start
        runner.play(result["moves"])
        self.assertLessEqual(abs(world.position[0] - result["target"][0]), teach.CHECK_PX)

    def test_stretches_without_touching_are_joined(self):
        """前半だけ通れた道と後半だけ通れた道があれば、当たらなかった区間をつないだ道で決まる（11/29 #135・#143）。"""
        walls = [(13.0, -2.0, 17.0, 2.0), (36.0, 6.0, 42.0, 12.0)]          # 1通り目の前半と、2通り目の後半にある物
        teacher, _world, _runner, _survey = self.make(walls=walls)
        lines = [("QUASAR", [(30.0, 0.0), (60.0, 0.0)]), ("QUASAR", [(15.0, 14.0), (30.0, 0.0), (45.0, 14.0), (60.0, 0.0)])]
        with mock.patch.object(teach, "EASES", 0):
            result = teacher.teach({"dx": 63.0, "dy": 0.0}, lines)
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["touches"], result["variant"]], [0, 3])
        again = teacher.teach({"dx": 63.0, "dy": 0.0}, lines)
        self.assertEqual([again["touches"], again["variant"]], [0, 1], "次に教える時は、つないだ道から試す")

    def test_trails(self):
        trails = teach.Trails()
        self.assertIsNone(trails.line((0.0, 0.0), (30.0, 0.0)))
        trails.learn([((0.0, 0.0), (10.0, 0.0), 0.0, False, 10.0), ((11.0, 1.0), (30.0, 0.0), 0.0, False, 20.0),
                      ((10.0, 0.0), (10.0, 20.0), 270.0, True, 30.0)])
        self.assertEqual(trails.line((0.0, 0.0), (30.0, 0.0)), [(10.0, 0.0), (30.0, 0.0)], "ほぼ同じ所は1つにする")
        self.assertIsNone(trails.line((0.0, 0.0), (10.0, 20.0)), "当たった区間は使わない")
        self.assertIsNone(trails.line((0.0, 0.0), (40.0, 0.0)))
        trails.learn([((0.0, 1.0), (3.0, 1.0), 3.0, True, 9.0)])            # 同じ所から同じ向きへ押して当たった
        self.assertIsNone(trails.line((0.0, 0.0), (30.0, 0.0)))
        trails = teach.Trails()
        trails.learn([((0.0, 0.0), (20.0, 12.0), 0.0, False, 24.0)])
        self.assertEqual(trails.edges, [], "押した向きと違う方へ滑った区間は使わない")
        trails.learn([((0.0, 0.0), (3.0, 2.0), 0.0, False, 7.0)])
        self.assertEqual(trails.edges, [], "短い押しで、見込みより短い区間も使わない")
        trails.learn([((0.0, 0.0), (6.0, 0.0), 0.0, False, 7.0)])
        self.assertEqual(len(trails.edges), 1)

    def test_joined_way_keeps_away_from_pink_rifts(self):
        """この朝に使わない道（ピンク・虹色のひずみのそば）は、つないだ道・壁から離した道・引き直した道でも試さない。"""
        teacher, _world, _runner, _survey = self.make()
        teacher.trails.add((0.0, 0.0), (30.0, 0.0))
        teacher.trails.add((30.0, 0.0), (60.0, 0.0))
        asked = []
        teacher.avoid = lambda origin, line: asked.append((origin, line)) or any(abs(p[0] - 30.0) < 1.0 and abs(p[1]) < 1.0 for p in line)
        result = teacher.teach({"dx": 63.0, "dy": 0.0}, [("QUASAR", [(30.0, 20.0), (60.0, 0.0)])])
        self.assertIsInstance(result, dict, result)
        self.assertTrue(asked)
        walked = [(0.0, 0.0)]
        for stick, px in (move[3:5] for move in result["moves"]):
            walked.append(teach.ahead(walked[-1], stick + result["camera"] - 90, px))
        self.assertTrue(any(abs(y - 20.0) < 3.0 for _x, y in walked), "渡された道（遠回り）を歩く")
        teacher.avoid = None
        result = teacher.teach({"dx": 63.0, "dy": 0.0}, [("QUASAR", [(30.0, 20.0), (60.0, 0.0)])])
        self.assertEqual(len(result["moves"]), 2, "避ける必要が無い朝は、つないだ道から試す")

    def test_reading_that_jitters_is_not_taken_for_progress(self):
        """終点のそばで壁に付き、地図の読みだけが 1px 揺れる時も、同じ所で押し続けない（11/29 20:14 #117 で6回押した）。"""
        wall = [(42.0, -20.0, 60.0, 20.0)]
        teacher, world, runner, survey = self.make(walls=wall)
        original, count = survey.map_position, {"n": 0}

        def jitter():
            x, y = original()
            count["n"] += 1
            return (x, y + (count["n"] % 2))
        survey.map_position = jitter
        moves, _end, _camera, _touches = teacher.walk_path((0.0, 0.0), [(44.5, 0.0)], 40.0)
        self.assertLessEqual(len(world.inputs), 3 + teach.IDLE_PUSHES)
        self.assertLessEqual(len(moves), 3)

    def test_number_of_ways_is_limited(self):
        teacher, _world, runner, _survey = self.make(walls=[(18.0, -90.0, 22.0, 90.0)])
        lines = [("QUASAR", [(45.0, float(y))]) for y in range(0, 120, 8)]
        self.assertIsInstance(teacher.teach({"dx": 48.0, "dy": 0.0}, lines), str)
        self.assertLessEqual(len(runner.warps), teach.MAX_WAYS + teach.TOUCHY_TRIES * teach.STABLE_TRIES)

    def test_other_origins_are_tried_before_the_limit(self):
        """届いた時の移動スポットの出る所に障害物がある時（11/29 #143）、上限までそこからの道だけを試さない。"""
        teacher, _world, runner, _survey = self.make(walls=[(18.0, -90.0, 22.0, 90.0)])
        lines = [("QUASAR", [(45.0, float(y))]) for y in range(0, 120, 8)] + [("CENTER_BERU", [(-30.0, 0.0)])]
        result = teacher.teach({"dx": -33.0, "dy": 0.0}, lines)
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["origin"], result["variant"]], ["CENTER_BERU", teach.OWN_WAYS + 1])
        self.assertLess(teach.OWN_WAYS, teach.MAX_WAYS)

    def test_known_hits_are_avoided_from_the_start(self):
        """前に見つけた当たる所が渡されたら、避けて引き直した道から試す。"""
        teacher, _world, _runner, _survey = self.make(walls=[(18.0, -20.0, 22.0, 20.0)])
        asked = []

        def replan(origin, hits):
            asked.append((origin, list(hits)))
            return [(20.0, 30.0), (45.0, 0.0)]
        result = teacher.teach({"dx": 48.0, "dy": 0.0}, [("QUASAR", [(45.0, 0.0)])], replan=replan, hits=[(20.0, 0.0)])
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["variant"], result["touches"], asked[0]], [1, 0, ("QUASAR", [(20.0, 0.0)])])

    def test_sliding_does_not_change_the_camera(self):
        """壁に当たって動いた向きが変わっても、カメラの向きの見込みを狂わせない。"""
        teacher, world, _runner, _survey = self.make()

        def slide(w):
            if len(w.inputs) == 1:
                w.position = (20.0, 8.0)             # 34px 進むはずが、滑って 21px しか動かない
        world.after_move = slide
        _moves, _end, camera, touches = teacher.walk_path((0.0, 0.0), [(60.0, 0.0)], 40.0)
        self.assertGreaterEqual(touches, 1)
        self.assertAlmostEqual(camera, 40.0, delta=3.0)

    def test_another_way_is_tried_when_the_first_is_blocked(self):
        """1通り目が行き止まりなら、次の道（別の移動スポットからのものも）を試し、決まった方の移動スポットを残す。"""
        teacher, _world, runner, _survey = self.make(walls=[(18.0, -60.0, 22.0, 60.0)])
        result = teacher.teach({"dx": -33.0, "dy": 0.0}, [("QUASAR", [(45.0, 0.0)]), ("CENTER_BERU", [(-30.0, 0.0)])])
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["origin"], result["variant"]], ["CENTER_BERU", 2])
        self.assertEqual(runner.warps[-1], "CENTER_BERU")


class LiftTeachTests(unittest.TestCase):
    """エレベーターで上がる地点の固定移動を決める（F062）。"""

    PANEL = (22.0, -6.0)

    def make(self, states=("ready",), roof_camera=100.0, rift=(27.0, -6.0), walls=(), safety=None):
        world = World(start=(0.0, 0.0), camera=40.0, walls=walls)
        runner, survey = WorldRunner(world, []), FakeMap(world)
        world.lift, world.roof_camera, world.rift_floor, world.rift = self.PANEL + (2.0,), roof_camera, 1, rift + (3.0,)
        origins = {"QUASAR": {"dx": 0.0, "dy": 0.0}, "CAFE": {"dx": 0.0, "dy": 0.0}}
        teacher = teach.Teacher(runner, survey, safety or NoDanger(), origins, {"QUASAR": 40.0, "CAFE": 40.0}, log=lambda text: None)
        teacher.headings = lambda: (world.camera, world.camera)
        left, calls = list(states), []

        def approach_panel(info):
            calls.append(world.position)
            state = left.pop(0) if len(left) > 1 else left[0]
            if state == "ready":
                world.position, world.camera = self.PANEL, 75.0
            return state
        survey.approach_panel = approach_panel
        return teacher, world, runner, calls

    LINES = [("QUASAR", [(20.0, 0.0)])]
    POINT = {"dx": 27.0, "dy": -6.0, "id": 1}

    def test_ground_moves_the_ride_and_the_view_on_the_roof(self):
        """足元まで歩く → 操作盤の前を測る → そこまでの入力を決める → 2回乗って、上がった所と視点の向きを測る。その記録で、コマンドと同じ流れで届く。"""
        teacher, world, runner, calls = self.make()
        result = teacher.teach_lift(self.POINT, self.LINES)
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["lift"]["camera"], result["roof"], result["roof_target"], result["origin"]], [100.0, [], [22.0, -6.0], "QUASAR"])
        self.assertAlmostEqual(result["lift"]["final"], teach.stick_for(75.0, 40.0), delta=1.0)
        self.assertAlmostEqual(result["final"], teach.stick_for(0.0, 100.0), delta=0.1)
        self.assertLessEqual(teach.distance(result["target"], self.PANEL), 2.0)
        self.assertEqual([len(calls), result["donut"], teach.view_of(result)], [1, None, 100.0])
        self.assertEqual(runner.go(dict(result, id=1), unconfirmed=True), "donut_select")
        self.assertEqual(world.floor, 1)

    CORNER = [(29.5, -30.0, 33.0, 30.0), (0.0, -12.0, 33.0, -8.5)]       # 東の壁・北の壁
    CLOSING = [(0.0, 3000), (180.0, 725), (90.0, 2000)]                  # 東の壁に当てる → 西へ少し → 北の壁まで

    def stray(self, world, offsets):
        """ワープのたびに、着く所が横（東西）へずれる。"""
        left, arrive = list(offsets), world.arrive

        def shifted():
            arrive()
            world.position = (world.position[0] + (left.pop(0) if left else 0.0), world.position[1])
        world.arrive = shifted

    def test_closing_moves_reach_the_panel_from_anywhere_near(self):
        """人が決めた、壁に当てて位置をそろえる押しで台へ入る（11/30 E14）。操作盤を探さない。足元で着く所が ±3 ずれても、台に乗れる。
        それが無いと、同じずれで決まりにならない。"""
        for offsets in ((0.0, 3.0, -3.0, 2.0, -2.0, 3.0, -3.0, 1.0), ()):
            teacher, world, runner, calls = self.make(walls=self.CORNER)
            self.stray(world, offsets)
            world.lift, world.lift_heading = (25.4, -8.0, 2.0), 90.0
            result = teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING)
            self.assertIsInstance(result, dict, result)
            self.assertEqual([calls, result["touches"], result["roof"], result["origin"], result["lift"]["camera"]], [[], 0, [], "QUASAR", 100.0])
            self.assertIs(result["closed"], True, "壁に当てて滑る区間は、ほかの地点の道に使わない")
            self.assertEqual([(teach.turn(move[0] + result["camera"] - 90, heading) < 1.0, move[1], move[2]) for move, (heading, _ms) in zip(result["moves"][-3:], self.CLOSING)],
                             [(True, ms, False) for _heading, ms in self.CLOSING])
            self.assertEqual(result["lift"]["final"], teach.stick_for(90.0, result["camera"]))
            self.assertEqual([len(move) for move in result["moves"]], [5] * len(result["moves"]), "逃げる時に使う、実際に動いた向きと距離も残す")
            self.assertLessEqual(teach.distance(RiftRoutes.path_of((0.0, 0.0), result["moves"], result["camera"])[-1], result["target"]), 3.0)
            world.rift = (27.0, -6.0, 6.0)
            self.assertEqual(runner.go(dict(result, id=1), unconfirmed=True), "donut_select")
        teacher, world, _runner, _calls = self.make()
        self.stray(world, (0.0, 3.0, -3.0, 3.0, -3.0, 3.0, -3.0, 3.0))
        self.assertIn("終点が合わない", teacher.teach_lift(self.POINT, self.LINES))

    def test_ride_that_is_missed_once_is_tried_again(self):
        """乗る確かめの途中で、人に当たるなどで乗れない回があっても、LIFT_MISSES 回までやり直す。位置と画面を残す。超えたら、その道はだめ。"""
        for misses in (0, 1, teach.LIFT_MISSES, teach.LIFT_MISSES + 1):
            teacher, world, runner, _calls = self.make(walls=self.CORNER)
            world.lift, world.lift_heading = (25.4, -8.0, 2.0), 90.0
            kept, shots, ride, left = [], [], runner.ride, [misses]
            teacher.log, teacher.on_miss = kept.append, shots.append

            def missed(lift):
                if left[0]:
                    left[0] -= 1
                    raise RiftRoutes.Missed("出ない")
                ride(lift)
            runner.ride = missed
            result = teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING)
            told = [text for text in kept if "乗れない" in text]
            if misses <= teach.LIFT_MISSES:
                self.assertIsInstance(result, dict, result)
                self.assertEqual([result["variant"], result["lift"]["camera"], len(told), shots], [1, 100.0, misses, [1] * misses])
            else:
                self.assertEqual([result["variant"], len(told), len(shots)], [2, misses, misses], "その道をあきらめて、もう一度歩くところから")
            if told:
                self.assertIn("(25, -8)", told[0])
        self.assertEqual(teach.LIFT_MISSES, 2)
        teacher, world, runner, _calls = self.make(walls=self.CORNER)
        world.lift = (10.0, 20.0, 1.0)
        self.assertIsNone(teacher.on_miss)
        self.assertIn("出ない", teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING), "画面を残す先が無くても落ちない")

    def test_sliding_along_the_wall_is_kept_for_the_way_back(self):
        """壁に当たって滑った押しは、押した向きではなく、実際に動いた向きと距離を残す（見つかった時に、来た道を戻るため）。"""
        teacher, world, _runner, _calls = self.make(walls=self.CORNER)
        world.lift, world.lift_heading = (25.4, -8.0, 2.0), 90.0

        def slide(w):
            if w.inputs[-1][2] == 3000:
                w.position = (w.position[0], w.position[1] + 8.0)       # 東の壁に沿って、南へ滑る
        world.after_move = slide
        result = teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING)
        self.assertIsInstance(result, dict, result)
        stick, px = result["moves"][-3][3:5]
        self.assertLess(abs(teach.turn(stick + result["camera"] - 90, teach.heading_to((20.0, 0.0), (29.25, 8.0)))), 12.0)
        self.assertAlmostEqual(px, teach.distance((20.0, 0.0), (29.25, 8.0)), delta=2.0)
        self.assertLessEqual(teach.distance(RiftRoutes.path_of((0.0, 0.0), result["moves"], result["camera"])[-1], result["target"]), 3.0)

    def test_closing_moves_for_points_on_the_ground(self):
        """エレベーターを使わない地点も、人が決めた押し（壁に当てて位置をそろえる）で終えられる。着く所が ±3 ずれても、同じ終点になる。操作盤は探さない・乗らない。"""
        teacher, world, runner, calls = self.make(walls=self.CORNER)
        self.stray(world, (0.0, 3.0, -3.0, 2.0, -2.0, 3.0, -3.0))
        world.floor, world.rift_floor, world.rift = 0, 0, (25.4, -10.0, 4.0)
        result = teacher.teach_closed(self.POINT, self.LINES, self.CLOSING, facing=80.0, rift_there=True)
        self.assertIsInstance(result, dict, result)
        self.assertEqual([calls, result.get("lift"), result["donut"], result["stability"], result["variant"]], [[], None, "donut_select", 1.0, 1])
        self.assertIs(result["closed"], True, "壁に当てて終えた印（ほかの地点の道には使わない）")
        self.assertEqual(result["final"], teach.stick_for(80.0, result["camera"]))
        self.assertEqual([move[1] for move in result["moves"][-3:]], [ms for _heading, ms in self.CLOSING])
        teacher, world, runner, _calls = self.make(walls=self.CORNER)
        self.assertIsNone(teacher.teach_closed(self.POINT, self.LINES, self.CLOSING)["donut"], "ひずみが出ていない朝は、終点だけを確かめる")
        self.assertNotIn("A", world.inputs)
        teacher, world, runner, _calls = self.make(walls=self.CORNER + [(10.0, -3.0, 11.0, 3.0)])
        result = teacher.teach_closed(self.POINT, self.LINES, self.CLOSING)
        self.assertEqual([result.count(teach.BUMPED) + result.count("進めない"), len(runner.warps)], [teach.LIFT_WALKS, teach.LIFT_WALKS], "止められた道は使わない")
        self.assertEqual(teacher.teach_closed(self.POINT, [], self.CLOSING), "試す道が無い")

        class Danger(NoDanger):
            @staticmethod
            def line(a, b):
                return 0.0 if b[0] > 30.0 else 1e9
        teacher, world, _runner, _calls = self.make(walls=self.CORNER, safety=Danger())
        why = teacher.teach_closed(self.POINT, self.LINES, self.CLOSING)
        self.assertEqual([teach.NEAR_EDGE in why, "ゾーンか危険な場所のそば" in why], [True, True])
        self.assertTrue(all(i[2] != 3000 for i in world.inputs if isinstance(i, tuple) and len(i) > 2), "断った押しは送らない")

        class Near(NoDanger):                                            # 壁に当てる前の道そのものが危険な時は、一時的な理由にしない
            @staticmethod
            def line(a, b):
                return 0.0 if b[0] > 5.0 else 1e9
        teacher, world, _runner, _calls = self.make(walls=self.CORNER, safety=Near())
        self.assertNotIn(teach.NEAR_EDGE, teacher.teach_closed(self.POINT, self.LINES, self.CLOSING))
        teacher, world, _runner, _calls = self.make()                    # 壁が無く、終点が合わない
        self.stray(world, (0.0, 3.0, -3.0) * 20)
        self.assertIn("終点が合わない", teacher.teach_closed(self.POINT, self.LINES, [(90.0, 500)]))

    def test_steps_forward_are_counted_again_with_the_new_zones(self):
        """塗り分けを直す前に決めた「前へ出てよい歩数」を、今の塗り分けで数え直す（#91）。減らすだけで、増やさない。屋上の地点は数えない。"""
        class Danger(NoDanger):
            @staticmethod
            def line(a, b):
                return 0.0 if b[1] > 20.0 else 1e9                       # y > 20 はゾーン
        teacher, _world, _runner, _calls = self.make(safety=Danger())
        south, item = 270.0, {"camera": 90.0, "final": 270.0, "nudges": 6, "target": [0.0, 18.5]}
        table = {"points": {"91": dict(item), "5": dict(item, target=[0.0, 0.0]), "6": dict(item, nudges=1), "7": dict(item, target=[0.0, 30.0], lift={"camera": 1.0}),
                            "8": dict(item, nudges=0), "9": dict(item, final=90.0), "10": {"nudges": 4, "final": 1.0}, "11": dict(item, target=[0.0, 19.9]),
                            "12": dict(item, target=[0.0, 19.9], nudges=0), "13": dict(item, target=[0.0, 19.9], nudges=1), "14": {"final": 1.0, "target": [0.0, 0.0], "camera": 1.0}}}
        done = {11: {"ahead": [1, 2, 2], "nudges": [1, 2, 2, 14]}, 12: {"ahead": [0, 2], "nudges": [0, 2]}, 13: {"ahead": [], "nudges": [5]}, 5: {"ahead": [1], "nudges": [1]}}
        self.assertEqual((item["final"] + item["camera"] - 90) % 360, south)
        self.assertEqual(teach.limit_nudges(table, teacher, done), [11, 12, 13, 91])
        self.assertEqual({k: v.get("nudges") for k, v in table["points"].items()}, {"91": 1, "5": 6, "6": 1, "7": 6, "8": 0, "9": 6, "10": 4, "11": 2, "12": 2, "13": 0, "14": None})
        self.assertEqual(teach.limit_nudges(table, teacher, done), [], "届いた回に出た歩数（11・12 は 2歩）より下へは減らさない。減らしすぎたものは戻す")

    def test_far_miss_is_not_added_at_a_dropped_point(self):
        """飛び降りる地点では、入力だけの再生が2回とも 4px より離れた同じ所で終わっても、そこから歩いて足さない（手すりを越えなかった回。
        上の段でも同じ座標に立てるので、足すと違う段が「決まり」になる。12/1 確認役）。4px まで・飛び降りない地点は、今までどおり足す。"""
        for gap, drop, added in ((8.1, 1, False), (4.4, 1, False), (3.5, 1, True), (8.1, None, True), (41.0, None, False)):
            teacher, _world, _runner, _calls = self.make()
            ends, walked = [(gap, 0.0)] * 2 + [(0.0, 0.0)] * 9, []
            teacher.drop, teacher.replay = drop, lambda origin, moves, ends=ends: ends.pop(0)
            teacher.walk_path = lambda start, line, camera, walked=walked: walked.append((start, line)) or ([[90.0, 500, False, 90.0, 3.0]], (0.0, 0.0), camera, 0)
            done = teacher.confirm("QUASAR", [[90.0, 1000, False, 90.0, 5.0]], (0.0, 0.0), 90.0)
            self.assertEqual([bool(walked), done[0] is not None, done[3]], [added, added, 1.0 if added else 0.0], (gap, drop))

    def test_closed_end_must_be_near_the_point(self):
        """壁に当てて終えた所が、地点から離れている・ひずみの方の向きと合わない時は、決まりにしない（12/1 #117: 手すりを越えず、テラスの上の 10px 離れた所で「決まり」になった）。"""
        self.assertEqual([teach.CLOSED_PX, teach.CLOSED_NEAR, teach.CLOSED_TURN], [8.0, 4.0, 100.0])
        end = (25.4, -8.3)                                               # この押しで終わる所
        for goal, facing, why in (((27.0, -6.0), None, None), ((end[0], end[1] - 7.6), None, None), ((end[0], end[1] - 8.9), None, "離れている"),
                                  ((end[0] + 6.0, end[1]), 80.0, None), ((end[0] + 6.0, end[1]), 180.0, "向きが合わない"), ((end[0] + 3.0, end[1]), 180.0, None)):
            teacher, world, runner, _calls = self.make(walls=self.CORNER)
            result = teacher.teach_closed({"dx": goal[0], "dy": goal[1], "id": 1}, self.LINES, self.CLOSING, facing=facing)
            if why is None:
                self.assertIsInstance(result, dict, (goal, facing, result))
            else:
                self.assertIn(why, result)
                self.assertEqual(len(runner.warps), teach.LIFT_WALKS, "入力だけの再生までは行かない")

    def test_drop_while_teaching(self):
        """飛び降りる地点: 飛び降り始める手の番号を残し、その後は来た道を覚えない（教える間も、入力だけの再生でも、A の確かめでも）。"""
        teacher, world, runner, _calls = self.make(walls=self.CORNER)
        seen, go = [], runner.go
        runner.go = lambda item, unconfirmed=False, search=True: seen.append(item["drop"]) or go(item, unconfirmed=unconfirmed, search=search)
        world.floor, world.rift_floor, world.rift = 0, 0, (25.4, -10.0, 4.0)
        result = teacher.teach_closed(self.POINT, self.LINES, self.CLOSING, facing=80.0, rift_there=True, drop=True)
        self.assertIsInstance(result, dict, result)
        walk = len(result["moves"]) - len(self.CLOSING)
        self.assertEqual([result["drop"], seen, runner.walked, runner.keep_way, result["donut"]], [walk, [walk], [], False, "donut_select"])
        self.assertEqual([len(move) for move in result["moves"]], [5] * len(result["moves"]))
        del seen[:]
        result = teacher.teach_closed(self.POINT, self.LINES, self.CLOSING, facing=80.0, rift_there=True)
        self.assertEqual(["drop" in result, seen, teacher.drop], [False, [None], None], "前の地点の分を残さない")
        self.assertTrue(runner.walked)
        teacher, world, runner, _calls = self.make(walls=self.CORNER)
        pushes = []

        def spotted(w):                                                  # 飛び降りた後（3つの押しの2つ目）で見つかる
            pushes.append(w.inputs[-1])
            if w.inputs[-1][2] == self.CLOSING[1][1]:
                w.kind = "spotted"
        world.after_move = spotted
        with self.assertRaises(RiftRoutes.Spotted):
            teacher.teach_closed(self.POINT, self.LINES, self.CLOSING, drop=True)
        count = len(pushes)
        runner.escape()
        self.assertEqual(len(pushes), count, "来た道を走らない")
        first = teacher.teach_closed(self.POINT, [], self.CLOSING, drop=True)
        self.assertEqual([first, teacher.drop], ["試す道が無い", None])

    def test_refining_a_dropped_point(self):
        teacher, world, runner, _calls = self.make(walls=self.CORNER)
        world.floor, world.rift_floor, world.rift = 0, 0, (25.4, -10.0, 4.0)
        old = teacher.teach_closed(self.POINT, self.LINES, self.CLOSING, facing=80.0, drop=True)
        seen, play = [], runner.play
        runner.play = lambda moves, drop=None: seen.append(drop) or play(moves, drop)
        result = teacher.refine(self.POINT, old, tuple(old["target"]), 90.0, [])
        self.assertIsInstance(result, dict)
        self.assertEqual(set(seen), {old["drop"]}, "入力だけの再生も、A の確かめも")
        del seen[:]
        teacher.refine(self.POINT, {k: v for k, v in old.items() if k != "drop"}, tuple(old["target"]), 90.0, [])
        self.assertEqual([set(seen), teacher.drop], [{None}, None])

    def test_bumped_walk_is_not_used_with_closing_moves(self):
        """足元まで何かに止められながら歩いた入力は使わず、同じ道をもう一度歩く（人が歩いていることがある）。続けば理由を返す（次の朝にまた試す）。
        見込みより少し短く動いただけなら使う（地図の読みは 1px 揺れる。12/1 は 16px のうち 14px で使わず、4回とも決まらなかった）。"""
        self.assertEqual(teach.BUMP, 0.6)
        for short, used in ((20.0 * (teach.BUMP + 0.03), True), (20.0 * (teach.BUMP - 0.06), False)):
            teacher, world, runner, _calls = self.make(walls=self.CORNER)
            world.lift, world.lift_heading = (25.4, -8.0, 2.0), 90.0

            def drag(w, short=short):                                   # 1手目が、見込みより短い
                if len(w.inputs) == 1:
                    w.position = (short, 0.0)
            world.after_move = drag
            result = teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING)
            self.assertIsInstance(result, dict, result)
            self.assertEqual(result["variant"], 1 if used else 2, short)
        teacher, world, runner, _calls = self.make(walls=self.CORNER)
        world.lift, world.lift_heading = (25.4, -8.0, 2.0), 90.0
        walls, arrive = list(world.walls), world.arrive
        world.walls.append((10.0, -1.0, 11.0, 1.0))                     # 道の途中に人が立っている

        def leave():
            arrive()
            if len(runner.warps) >= 2:
                world.walls[:] = walls
        world.arrive = leave
        result = teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING)
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["variant"], result["touches"]], [2, 0])
        teacher, world, runner, _calls = self.make(walls=self.CORNER + [(10.0, -3.0, 11.0, 3.0)])
        result = teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING)
        self.assertEqual([result.count(teach.BUMPED) + result.count("進めない"), len(runner.warps)], [teach.LIFT_WALKS, teach.LIFT_WALKS])
        teacher, world, runner, calls = self.make(states=("no_prompt",))
        teacher.teach_lift(self.POINT, self.LINES)
        self.assertEqual(len(runner.warps), 1, "決まった押しが無い時は、同じ道を繰り返さない")

    def test_closing_moves_keep_away_from_zones(self):
        """台へ入る押しも、押した先がゾーンか危険な場所のそばなら押さない。"""
        class Danger(NoDanger):
            @staticmethod
            def line(a, b):
                return 0.0 if b[0] > 30.0 else 1e9
        teacher, world, _runner, _calls = self.make(walls=self.CORNER, safety=Danger())
        world.lift = (25.4, -8.0, 2.0)
        result = teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING)
        self.assertIn("ゾーンか危険な場所のそば", result)
        self.assertNotIn(("walk", 180.0, 725), [(i[0], round(i[1]), i[2]) for i in world.inputs if isinstance(i, tuple)])
        self.assertNotIn("A", world.inputs)

    def test_closing_moves_that_do_not_reach_the_panel(self):
        """決まった押しの後に「調べる」が出なければ、理由を返す（A は押さない）。"""
        teacher, world, _runner, _calls = self.make(walls=self.CORNER)
        world.lift = (10.0, 20.0, 1.0)
        self.assertIn("出ない", teacher.teach_lift(self.POINT, self.LINES, closing=self.CLOSING))
        self.assertNotIn("A", world.inputs)

    def test_interruptions_while_looking_for_the_panel(self):
        """操作盤を探す間の見つかった・会話・夜は、コマンドの側の割り込みとして知らせる（全体を落とさない）。歩いた分を足す入力先を使い、終われば元に戻す。"""
        for error, expected in ((core.Spotted(), RiftRoutes.Spotted), (core.Conversation(), RiftRoutes.Conversation), (core.NightFell(), RiftRoutes.NightFell), (None, None)):
            for traced in (object(), None):
                teacher, world, runner, _calls = self.make()
                survey, seen, find = teacher.survey, [], teacher.survey.approach_panel
                survey.console = world
                teacher.trace = None if traced is None else lambda traced=traced: traced

                def approach_panel(info, survey=survey, seen=seen, error=error, find=find):
                    seen.append(survey.console)
                    if error is not None:
                        raise error
                    return find(info)
                survey.approach_panel = approach_panel
                if error is None:
                    self.assertIsInstance(teacher.teach_lift(self.POINT, self.LINES), dict)
                else:
                    with self.assertRaises(expected):
                        teacher.teach_lift(self.POINT, self.LINES)
                self.assertEqual([seen, survey.console is world], [[world if traced is None else traced], True])

    def test_view_is_unknown_after_it_was_read(self):
        """視点の向きを読むと視点が回る。回した後の向きは、分からないものとして歩く（次に押す前に L で合わせる）。"""
        teacher, world, runner, _calls = self.make()
        runner.start_walk()
        teacher.headings = lambda: (12.0, 99.0)
        self.assertEqual([teacher.view_heading(), runner.view], [12.0, None])

    def test_rift_that_is_there_is_checked(self):
        """ひずみが出ている朝は、コマンドと同じ流れ（乗って上がる）で A まで確かめる。まわりまでは探さない。"""
        teacher, _world, runner, _calls = self.make()
        go, seen = runner.go, []
        runner.go = lambda item, unconfirmed=False, search=True: seen.append((bool(item.get("lift")), search)) or go(item, unconfirmed=unconfirmed, search=search)
        result = teacher.teach_lift(self.POINT, self.LINES, rift_there=True)
        self.assertEqual([result["donut"], result["proof"], seen], ["donut_select", "donut_select", [(True, False)]])

    def test_reasons(self):
        """操作盤が見つからない・乗れない・上がった所の視点が2回で違う・読めない時は、次の道を試し、だめなら理由を返す。"""
        teacher, _world, _runner, calls = self.make(states=("no_prompt", "ready"))
        result = teacher.teach_lift(self.POINT, self.LINES + [("CAFE", [(20.0, 1.0)])])
        self.assertEqual([result["origin"], len(calls)], ["CAFE", 2])
        teacher, _world, _runner, calls = self.make(states=("no_pillar",))
        result = teacher.teach_lift(self.POINT, self.LINES)
        self.assertIn("出ない", result)
        teacher, world, _runner, calls = self.make(states=("no_prompt",))
        world.lift = (20.0, 0.0, 50.0)
        self.assertIn("出ない", teacher.teach_lift(self.POINT, self.LINES), "操作盤の前まで行けていない")
        teacher, world, _runner, _calls = self.make()
        world.ride_time = None
        self.assertIn("上がらない", teacher.teach_lift(self.POINT, self.LINES))
        for views, good in (((100.0, 119.0), True), ((100.0, 121.0), False), ((355.0, 5.0), True), ((100.0, None), False), ((None, 100.0), False)):
            teacher, world, _runner, _calls = self.make()
            left = [75.0] + list(views)
            teacher.headings = lambda: (left.pop(0), 0.0)
            result = teacher.teach_lift(self.POINT, self.LINES)
            self.assertEqual(isinstance(result, dict), good, views)
            if good:
                self.assertAlmostEqual(abs(teach.turn(result["lift"]["camera"], views[0])), abs(teach.turn(views[1], views[0])) / 2.0, delta=0.2)
        teacher, _world, _runner, _calls = self.make()
        teacher.headings = lambda: (None, None)
        self.assertIn("出ない", teacher.teach_lift(self.POINT, self.LINES), "操作盤の方の向きを読めない")
        self.assertEqual(teacher.teach_lift(self.POINT, []), "試す道が無い")

    def test_roof_part_is_added(self):
        """屋上で☆へ寄って測った A の位置まで、上がった所からの入力を足す。地上の入力と乗る所は変えない。屋上で歩いた所は、地上の道に使わない。"""
        teacher, world, runner, _calls = self.make(rift=(40.0, -20.0))
        point = {"dx": 40.0, "dy": -20.0, "id": 1}
        old = teacher.teach_lift(point, self.LINES)
        self.assertEqual(runner.go(dict(old, id=1), unconfirmed=True), "no_prompt", "上がった所からは遠い")
        before, why = len(teacher.trails.edges), []
        result = teacher.refine(point, old, (38.0, -18.0), 45.0, why)
        self.assertEqual([result["donut"], result["moves"], result["lift"], result["target"], result["camera"]],
                         ["donut_select", old["moves"], old["lift"], old["target"], old["camera"]], why)
        self.assertTrue(result["roof"])
        self.assertLessEqual(teach.distance(result["roof_target"], (38.0, -18.0)), 2.0)
        self.assertAlmostEqual(result["final"], teach.stick_for(45.0, 100.0), delta=3.0)
        self.assertEqual([teacher.prefix, len(teacher.trails.edges), world.floor], [None, before, 1])
        self.assertEqual(runner.go(dict(result, id=1), unconfirmed=True, search=False), "donut_select")
        again = teacher.refine(point, result, (38.0, -18.0), 60.0, [])
        self.assertEqual([again["moves"], again["roof"], again["lift"]], [result["moves"], result["roof"], result["lift"]], "足すものが無い時は、向きだけを直す")
        self.assertAlmostEqual(again["final"], teach.stick_for(60.0, 100.0), delta=3.0)

    PUSHES = [(0.0, 2000, None), (90.0, 3000, None)]                     # 上がった所 (22,-6) から東へ、次に北へ

    def test_pushes_on_the_roof_are_used_as_they_are(self):
        """人が決めた屋上の押しは、区切らずにそのまま使う（12/1 #125: 段差を区切って歩くと、越える回数が回ごとに変わる）。入力だけで合うか確かめ、終点とひずみの方の向きを残す。"""
        point = {"dx": 40.0, "dy": -22.0, "id": 1}
        for there, donut in ((False, None), (True, "donut_select")):
            teacher, world, runner, _calls = self.make(rift=(35.0, -21.5))
            result = teacher.teach_lift(point, self.LINES, rift_there=there, pushes=self.PUSHES, facing=20.0)
            self.assertIsInstance(result, dict, result)
            self.assertEqual([[round(teach.turn(m[0] + 100.0 - 90, h)), m[1], m[2], len(m)] for m, (h, _ms, _p) in zip(result["roof"], self.PUSHES)], [[0, ms, False, 5] for _h, ms, _p in self.PUSHES])
            end = (22.0 + teach.reach_of(2000, False), -6.0 - teach.reach_of(3000, False))
            self.assertLessEqual(teach.distance(result["roof_target"], end), 1.0)
            self.assertEqual([result["donut"], result["stability"], len(result["errors"]), result["lift"]["camera"], teacher.prefix], [donut, 1.0, 2, 100.0, None])
            self.assertAlmostEqual(result["final"], teach.stick_for(20.0, 100.0), delta=0.1)
            self.assertLessEqual(teach.distance(result["target"], self.PANEL), 2.0, "地上の終点は変えない")
            self.assertEqual(runner.go(dict(result, id=1), unconfirmed=True), "donut_select")
        teacher, world, _runner, _calls = self.make(rift=(35.0, -21.5))
        result = teacher.teach_lift(dict(point, dy=-30.0), self.LINES, pushes=self.PUSHES)
        self.assertAlmostEqual(result["final"], teach.stick_for(teach.heading_to(result["roof_target"], (40.0, -30.0)), 100.0), delta=1.0, msg="向きが無ければ、地点の方")
        self.assertEqual(world.inputs.count("A"), 5, "乗るのは、上がった所の確かめ2回・測る1回（視点を読むために回したので、乗り直す）・入力だけの確かめ2回")

    def climber(self, rift=None, **kwargs):
        """屋上の押し（PUSHES）の終点にはしごがあり、登った上（階 2）にひずみがある。はしごの方は北（90°）、登った所の視点は 70°。"""
        end = (22.0 + teach.reach_of(2000, False), -6.0 - teach.reach_of(3000, False))
        teacher, world, runner, calls = self.make(rift=rift or (end[0] + 8.0, end[1]), **kwargs)
        world.ladder, world.ladder_heading, world.top_camera, world.rift_floor = end + (2.0,), 90.0, 70.0, 2
        return teacher, world, runner, end

    TOP = [(0.0, 1500, None)]                                            # 登った所から東へ

    def test_ladder_on_the_roof_is_climbed_and_checked(self):
        """屋上の押しの先のはしごを2回登って確かめ、登った後の押しも入力だけで合うか確かめる（F098）。その記録で、コマンドと同じ流れで届く。"""
        for there, donut in ((False, None), (True, "donut_select")):
            teacher, world, runner, end = self.climber()
            point = {"dx": end[0] + 8.0, "dy": end[1], "id": 1}
            result = teacher.teach_lift(point, self.LINES, rift_there=there, pushes=self.PUSHES, facing=10.0, ladder=90.0, top=self.TOP)
            self.assertIsInstance(result, dict, result)
            self.assertEqual([result["donut"], result["climb"]["camera"], len(result["roof"]), len(result["top"]), teacher.prefix, result.get("roof_drop")], [donut, 70.0, 2, 1, None, None])
            self.assertAlmostEqual(result["climb"]["final"], teach.stick_for(90.0, 100.0), delta=0.1)
            self.assertAlmostEqual(result["final"], teach.stick_for(10.0, 70.0), delta=0.1, msg="登った所の視点から見た、ひずみの方")
            self.assertLessEqual(teach.distance(result["roof_target"], end), 1.0)
            self.assertLessEqual(teach.distance(result["top_target"], (end[0] + teach.reach_of(1500, False), end[1])), 1.0)
            self.assertLessEqual(teach.distance(result["target"], self.PANEL), 2.0, "地上の終点は変えない")
            self.assertEqual([teach.view_of(result), result["lift"]["camera"]], [70.0, 100.0])
            self.assertEqual(runner.go(dict(result, id=1), unconfirmed=True), "donut_select")
            self.assertEqual(world.floor, 2)
        teacher, world, runner, end = self.climber(rift=(21.0, -20.0))
        self.assertEqual(teacher.teach_lift({"dx": 21.0, "dy": -20.0, "id": 1}, self.LINES, pushes=self.PUSHES, ladder=90.0, top=self.TOP, top_view=72.0)["climb"]["camera"], 72.0, "測ってある視点を使う")

    def test_top_that_is_not_drawn_is_left_open(self):
        """登った後の押しがまだ無い地点は、登った所までを決める（向きは地点の方）。ひずみが出ている朝に、はしごの上だけを決め直せる（屋上までの入力は変えない）。"""
        teacher, world, runner, end = self.climber()
        point = {"dx": end[0] + 8.0, "dy": end[1], "id": 1}
        old = teacher.teach_lift(point, self.LINES, pushes=self.PUSHES, ladder=90.0)
        self.assertIsInstance(old, dict, old)
        self.assertEqual([old["top"], old["donut"]], [[], None])
        self.assertLessEqual(teach.distance(old["top_target"], end), 1.0)
        self.assertAlmostEqual(old["final"], teach.stick_for(0.0, 70.0), delta=3.0)
        world.rift = (end[0] + 20.0, end[1], 3.0)
        self.assertEqual(runner.go(dict(old, id=1), unconfirmed=True), "no_prompt", "登った所からは遠い")
        world.rift = (end[0] + 8.0, end[1], 3.0)
        lines = [(end[0] + 1.0, end[1] - 8.0)]
        for top_lines in ({}, {1: lines}):
            teacher.top_lines, places = top_lines, []
            world.after_move = lambda w, places=places: places.append((w.position, w.floor))
            done = teacher.refine(point, old, (end[0] + 6.0, end[1]), 0.0, [])
            self.assertIsInstance(done, dict)
            self.assertEqual([done[k] for k in ("moves", "lift", "roof", "climb", "roof_target", "target", "camera")], [old[k] for k in ("moves", "lift", "roof", "climb", "roof_target", "target", "camera")])
            self.assertTrue(done["top"])
            self.assertEqual([done["donut"], done.get("drop"), teacher.prefix, teacher.via], ["donut_select", None, None, []])
            self.assertLessEqual(teach.distance(done["top_target"], (end[0] + 6.0, end[1])), 2.0)
            near = min(teach.distance(p, lines[0]) for p, floor in places if floor == 2)
            self.assertEqual(near <= 2.5, bool(top_lines), "はしごの上の経由点を通る")
            self.assertFalse(any(move[2] for move in done["top"]), "屋根では走らない")
        again = teacher.refine(point, done, tuple(done["top_target"]), 30.0, [])
        self.assertEqual([again["top"], again["roof"]], [done["top"], done["roof"]])
        self.assertAlmostEqual(again["final"], teach.stick_for(30.0, 70.0), delta=3.0)

    def flyer(self, rift=None, **kwargs):
        """屋上の経由点（ROOF）の終点から東（0°）へグライドで渡れる。渡った所（階 2）から、東にひずみがある。"""
        end = self.ROOF[-1]
        teacher, world, runner, calls = self.make(**kwargs)
        teacher.roof_lines = {1: [list(p) for p in self.ROOF]}
        start = teach.ahead(end, 0.0, teach.reach_of(RiftRoutes.GLIDE_ALIGN, False))
        world.glide_from, world.glide_heading, world.glide_to, world.rift_floor = start + (3.5,), 0.0, (end[0] + 14.0, end[1]), 2
        world.rift = (rift or (end[0] + 40.0, end[1])) + (3.0,)
        self.land = [(end[0] + 9.0, end[1] - 6.0), (end[0] + 20.0, end[1] - 6.0), (end[0] + 20.0, end[1] + 6.0), (end[0] + 9.0, end[1] + 6.0)]
        return teacher, world, runner, end

    ROOF = [(25.0, -14.0, 2.5), (30.0, -22.0, 2.0)]                      # 上がった所 (22,-6) の近くから、屋上の経由点

    def test_glide_to_the_next_building_is_taught(self):
        """屋上の経由点を歩いて飛び出す所までの入力を決め、2回渡って、着いた所と視点の向きが合えば決まり（F098）。渡った先は、ひずみが出ている朝に、経由点（top_lines）を通って決め直せる。その記録で、コマンドと同じ流れで届く。"""
        teacher, world, runner, end = self.flyer()
        point = {"dx": end[0] + 40.0, "dy": end[1], "id": 1}
        go, runner.go = runner.go, mock.Mock(side_effect=AssertionError("渡った先の入力がまだ無いのに、A を確かめに行った"))
        old = teacher.teach_lift(point, self.LINES, rift_there=True, facing=None, glide=0.0, land=self.land)
        runner.go = go
        self.assertIsInstance(old, dict, old)
        self.assertEqual([old["climb"]["glide"], old["top"], old["donut"], teacher.prefix, teacher.drop], [True, [], None, None, None])
        self.assertTrue(old["roof"])
        self.assertLessEqual(teach.distance(old["roof_target"], end), 2.5)
        self.assertLessEqual(teach.distance(old["top_target"], world.glide_to), 0.6)
        self.assertLessEqual(abs(teach.turn(old["climb"]["camera"], 0.0)), 12.0)
        self.assertAlmostEqual(teach.turn(old["climb"]["final"], teach.stick_for(0.0, old["lift"]["camera"])), 0.0, delta=0.1)
        self.assertAlmostEqual(teach.turn(old["final"], teach.stick_for(0.0, old["climb"]["camera"])), 0.0, delta=2.0)
        self.assertEqual(teach.view_of(old), old["climb"]["camera"])
        self.assertEqual(runner.go(dict(old, id=1), unconfirmed=True), "no_prompt", "渡った所からは遠い")
        near = (end[0] + 22.0, end[1])
        world.rift = near + (3.0,)
        teacher.top_lines = {1: [(end[0] + 17.0, end[1] - 1.0)]}
        done = teacher.refine(dict(point, dx=near[0]), old, (near[0] - 2.0, near[1]), 0.0, [])
        self.assertIsInstance(done, dict)
        self.assertEqual([done[k] for k in ("moves", "lift", "roof", "climb")], [old[k] for k in ("moves", "lift", "roof", "climb")])
        self.assertEqual([bool(done["top"]), done["donut"], teacher.prefix], [True, "donut_select", None])
        self.assertEqual(runner.go(dict(done, id=1), unconfirmed=True), "donut_select")
        self.assertEqual(world.floor, 2)

    def test_glide_that_cannot_be_taught(self):
        """飛び出す所まで行けない・渡れない・着いた所が2回で違う・関数が無い時は、決まりにしない（理由を返す）。途中までの入力と見張りは、元に戻す。"""
        for change, word in (("wall", "進めない"), ("gone", "ZA_ROTOM_GLIDE"), ("moved", "渡った所"), ("ends", "屋上の終点"), ("falls", "渡れない"), ("stays", "渡れない")):
            teacher, world, runner, end = self.flyer(**({"walls": [(26.0, -18.5, 40.0, -17.0)]} if change == "wall" else {}))
            if change == "gone":
                world.no_glide = True
            if change == "falls":                                # 2回とも、通りの同じ所へ落ちる
                world.glide_heading = 90.0
            if change == "stays":                                # 2回とも、柵で元の屋上に残る
                world.glide_to = end
            if change == "moved":
                count, fly = [0], world.rotom_glide

                def shifted(direction, a_count, count=count, fly=fly, world=world, **times):
                    count[0] += 1
                    done = fly(direction, a_count, **times)
                    world.position = (world.position[0] + 4.0 * (count[0] % 2), world.position[1])
                    return done
                world.rotom_glide = shifted
            if change == "ends":
                teacher.confirm = lambda *args, **kwargs: (None, [9.0], 0, 0.0) if teacher.prefix is not None else teach.Teacher.confirm(teacher, *args, **kwargs)
            with mock.patch.object(teach, "LIFT_WALKS", 1):
                result = teacher.teach_lift({"dx": end[0] + 40.0, "dy": end[1], "id": 1}, self.LINES, glide=0.0, land=self.land)
            self.assertIsInstance(result, str, change)
            self.assertIn(word, result)
            self.assertEqual([teacher.prefix, teacher.drop], [None, None], change)

    def test_one_fall_is_tried_again(self):
        """渡れない回があっても、LIFT_MISSES 回まではやり直す（風・人などの、その回だけのこと）。"""
        for misses, good in ((teach.LIFT_MISSES, True), (teach.LIFT_MISSES + 1, False)):
            teacher, world, runner, end = self.flyer()
            fly, left, told = world.rotom_glide, [misses], []
            teacher.log = told.append

            def missed(direction, a_count, fly=fly, left=left, world=world, **times):
                heading, world.glide_heading = world.glide_heading, 90.0 if left[0] else 0.0
                left[0] -= bool(left[0])
                return fly(direction, a_count, **times)
            world.rotom_glide = missed
            with mock.patch.object(teach, "LIFT_WALKS", 1):
                result = teacher.teach_lift({"dx": end[0] + 40.0, "dy": end[1], "id": 1}, self.LINES, glide=0.0, land=self.land)
            self.assertEqual([isinstance(result, dict), len([t for t in told if "渡れない" in t and "回目" in t])], [good, misses])

    def test_moves_after_the_glide_stay_away_from_the_zones(self):
        """渡れずに通りへ落ちた時に、渡った後の入力をそのまま押すと、ゾーン・危険な場所へ近づくものは、決まりにしない（壁は無いものとみる）。"""
        teacher, world, runner, end = self.flyer()
        point = {"dx": end[0] + 22.0, "dy": end[1], "id": 1}
        old = teacher.teach_lift(point, self.LINES, glide=0.0, land=self.land)
        world.rift = (end[0] + 22.0, end[1], 3.0)
        seen, line, camera = [], teacher.safety.line, old["climb"]["camera"]
        teacher.safety.line = lambda a, b: seen.append((a, b)) or line(a, b)
        self.assertTrue(teacher.fall_safe(old, [[90.0, 1000, False], [0.0, 2000, True]], 45.0))
        self.assertEqual([len(seen), teach.FALL_PX], [6, (4.0, 12.0)], "縁の下・向かいの壁のあたりの2か所から、入力2つと前へ出る分")
        for k, fall in enumerate(teach.FALL_PX):
            a, b, c = seen[3 * k:3 * k + 3]
            self.assertLessEqual(teach.distance(a[0], teach.ahead(tuple(old["roof_target"]), camera, teach.reach_of(RiftRoutes.GLIDE_ALIGN, False) + fall)), 0.1)
            self.assertLessEqual(teach.distance(a[1], teach.ahead(a[0], camera, teach.reach_of(1000, False))), 0.1)
            self.assertLessEqual(teach.distance(b[1], teach.ahead(a[1], camera - 90.0, teach.reach_of(2000, True))), 0.1)
            self.assertLessEqual(teach.distance(c[1], teach.ahead(b[1], camera - 45.0, teach.reach_of(RiftRoutes.NUDGE_MS, False) * RiftRoutes.NUDGES)), 0.1)
        teacher.safety.line = lambda a, b: 2.9
        self.assertFalse(teacher.fall_safe(old, [[90.0, 1000, False]], 90.0))
        for bad in range(6):                                                   # どの区間が近くても断る
            count = []
            teacher.safety.line = lambda a, b, bad=bad, count=count: count.append(1) or (2.9 if len(count) == bad + 1 else 9.0)
            self.assertFalse(teacher.fall_safe(old, [[90.0, 1000, False], [0.0, 2000, True]], 45.0), bad)
        teacher.safety.line, why = line, []
        given = []
        with mock.patch.object(teach.Teacher, "fall_safe", lambda self, old, moves, final: given.append((moves, final)) and False):
            self.assertIsNone(teacher.refine(point, old, (end[0] + 20.0, end[1]), 30.0, why))
        self.assertEqual([len(given), bool(given[0][0]), abs(teach.turn(given[0][1], teach.stick_for(30.0, camera))) < 3.0], [1, True, True], "渡った後の入力と、ひずみの方の向き")
        self.assertIn("落ちた", why[-1])
        self.assertIsInstance(teacher.refine(point, old, (end[0] + 20.0, end[1]), 0.0, []), dict)

    def test_ladder_that_cannot_be_climbed(self):
        """登れない回があれば LIFT_MISSES 回までやり直し、続けば理由を返す。登った所・視点の向きが2回で違う・向きを読めない時も、決まりにしない。見張り（on_roof）と途中までの入力は、必ず元に戻す。"""
        point = {"dx": 40.0, "dy": -22.0, "id": 1}
        for misses, good in ((teach.LIFT_MISSES, True), (teach.LIFT_MISSES + 1, False)):
            teacher, world, runner, _end = self.climber()
            climb, left, told = runner.climb, [misses], []
            teacher.log = told.append

            def missed(ladder, climb=climb, left=left):
                if left[0]:
                    left[0] -= 1
                    raise RiftRoutes.Missed("はしごの「のぼる」が出ない")
                climb(ladder)
            runner.climb = missed
            with mock.patch.object(teach, "LIFT_WALKS", 1):
                result = teacher.teach_lift(point, self.LINES, pushes=self.PUSHES, ladder=90.0, top=self.TOP)
            self.assertEqual([isinstance(result, dict), len([t for t in told if "登れない" in t])], [good, misses])
            if not good:
                self.assertIn("のぼる", result)
            self.assertEqual([teacher.prefix, teacher.drop], [None, None])
        for views, good in (((70.0, 89.0), True), ((70.0, 91.0), False), ((70.0, None), False)):
            flags = []

            class Watch(NoDanger):
                @staticmethod
                def on_roof(yes, flags=flags):
                    flags.append(yes)
            teacher, world, _runner, _end = self.climber(safety=Watch())
            left = list(views)
            teacher.headings = lambda world=world, left=left: (left.pop(0), 0.0) if world.floor == 2 and left else (world.camera, world.camera)
            with mock.patch.object(teach, "LIFT_WALKS", 1):
                result = teacher.teach_lift(point, self.LINES, pushes=self.PUSHES, ladder=90.0)
            self.assertEqual([isinstance(result, dict), teacher.prefix, flags[-1]], [good, None, False], views)
            if good:
                self.assertEqual(result["climb"]["camera"], 79.5)
        teacher, world, runner, _end = self.climber()
        climb, count = runner.climb, [0]

        def shifted(ladder):
            climb(ladder)
            count[0] += 1
            world.position = (world.position[0] + (6.0 if count[0] % 2 else 0.0), world.position[1])
        runner.climb = shifted
        with mock.patch.object(teach, "LIFT_WALKS", 1):
            self.assertIn("2回で違う", teacher.teach_lift(point, self.LINES, pushes=self.PUSHES, ladder=90.0))

    def test_ladder_is_left_clean_when_it_is_cut_short(self):
        """はしごの上で夜になった・見つかった時も、見張り（on_roof）と途中までの入力を必ず元に戻す。"""
        point = {"dx": 40.0, "dy": -22.0, "id": 1}
        for kind, error in (("night", RiftRoutes.NightFell), ("spotted", RiftRoutes.Spotted)):
            flags = []

            class Watch(NoDanger):
                @staticmethod
                def on_roof(yes, flags=flags):
                    flags.append(yes)
            teacher, world, _runner, _end = self.climber(safety=Watch())

            def cut(w, kind=kind):
                if w.floor == 2:
                    w.kind = kind
            world.after_move = cut
            with self.assertRaises(error):
                teacher.teach_lift(point, self.LINES, pushes=self.PUSHES, ladder=90.0, top=self.TOP)
            self.assertEqual([teacher.prefix, teacher.drop, flags[-1], True in flags], [None, None, False, True], kind)

    def test_ladder_that_is_missed_while_replaying_is_tried_again(self):
        """はしごの上の分を決める間に登れない回があれば、ワープからやり直す（1回の再生につき LIFT_MISSES 回まで）。"""
        for misses in (1, teach.LIFT_MISSES, teach.LIFT_MISSES + 1):
            teacher, world, runner, end = self.climber()
            point = {"dx": end[0] + 8.0, "dy": end[1], "id": 1}
            old = teacher.teach_lift(point, self.LINES, pushes=self.PUSHES, ladder=90.0)
            climb, left = runner.climb, [misses]

            def missed(ladder, climb=climb, left=left):
                if left[0]:
                    left[0] -= 1
                    raise RiftRoutes.Missed("出ない")
                climb(ladder)
            runner.climb = missed
            if misses <= teach.LIFT_MISSES:
                self.assertEqual(teacher.refine(point, old, (end[0] + 6.0, end[1]), 0.0, [])["donut"], "donut_select")
            else:
                with self.assertRaises(teach.Unreadable):
                    teacher.refine(point, old, (end[0] + 6.0, end[1]), 0.0, [])
            self.assertEqual([teacher.prefix, teacher.via], [None, []])

    def test_way_points_with_a_distance(self):
        """屋上・はしごの上の経由点に、着いたとする距離（3つ目。調査と同じ）があっても落ちず、その距離まで寄る（12/1 確認役18回目: #100・#34 の教え直しで落ちた）。4つ目は使わない。"""
        for lines, near in (([(24.0, -22.0, 1.0)], 1.0), ([(24.0, -22.0, 4.0, 2200)], 4.0), ([(24.0, -22.0)], core.ROOF_NEAR_PX)):
            teacher, world, runner, _calls = self.make(rift=(40.0, -22.0))
            point = {"dx": 40.0, "dy": -6.0, "id": 1}
            old = teacher.teach_lift(point, self.LINES)
            teacher.roof_lines, places = {1: lines}, []
            world.after_move = lambda w, places=places: places.append((w.position, w.floor))
            result = teacher.refine(point, old, (38.0, -22.0), 0.0, [])
            self.assertIsInstance(result, dict, lines)
            closest = min(teach.distance(p, (24.0, -22.0)) for p, floor in places if floor)
            self.assertLessEqual(closest, near, lines)
            self.assertEqual([teacher.via, teacher.prefix, teacher.drop], [[], None, None])
        teacher, world, runner, end = self.climber()
        point = {"dx": end[0] + 8.0, "dy": end[1], "id": 1}
        old = teacher.teach_lift(point, self.LINES, pushes=self.PUSHES, ladder=90.0)
        teacher.top_lines = {1: [(end[0] + 1.0, end[1] - 8.0, 1.0)]}
        self.assertEqual(teacher.refine(point, old, (end[0] + 6.0, end[1]), 0.0, [])["donut"], "donut_select")
        for prefix, near in ((([], {}), 1.0), (None, teach.VERTEX_PX)):      # 地上の折れ線では使わない
            teacher, world, _runner, _calls = self.make()
            world.position, teacher.prefix = (0.0, 0.0), prefix
            teacher.walk_path((0.0, 0.0), [(2.0, 0.0, 1.0), (2.0, -20.0)], 40.0)
            first = [i for i in world.inputs if isinstance(i, tuple)][0]
            self.assertEqual(abs(teach.turn((first[1] + 40.0 - 90) % 360, 0.0)) < 20.0, near == 1.0, prefix)

    def test_ladder_over_a_thin_line(self):
        """はしごの足元・登った所の位置も、屋上用の見張りで読む（地上の塗り分けの細い線のそばでも決まる）。終われば地上用へ戻す。"""
        safety = self.LineOverTheRoof()
        self.PANEL = (22.0, -3.0)
        teacher, world, runner, end = self.climber(safety=safety)
        world.lift = (22.0, -3.0, 4.0)
        ride = runner.ride

        def up(lift):
            ride(lift)
            world.position = (22.0, -6.0)
        runner.ride = up
        result = teacher.teach_lift({"dx": end[0] + 8.0, "dy": end[1], "id": 1}, self.LINES, pushes=self.PUSHES, ladder=90.0, top=self.TOP)
        self.assertIsInstance(result, dict, result)
        self.assertEqual([len(result["top"]), safety.up], [1, False])

    def test_edge_of_the_roof_is_dropped_from(self):
        """屋上の縁から落ち始める押し（drop）からは、来た道を覚えない。測る時も、入力だけの確かめも、記録にも残す。A の確かめでは roof_drop として使う。決め直しても残る。"""
        point = {"dx": 40.0, "dy": -22.0, "id": 1}
        teacher, world, runner, _calls = self.make(rift=(35.0, -21.5))
        seen, forget, play = [], runner.forget_way, runner.play
        runner.forget_way = lambda: seen.append("忘れる") or forget()
        runner.play = lambda moves, drop=None: seen.append(drop) or play(moves, drop)
        result = teacher.teach_lift(point, self.LINES, rift_there=True, pushes=self.PUSHES, facing=20.0, roof_drop=1)
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["roof_drop"], result.get("drop"), result["donut"], teacher.drop], [1, None, "donut_select", None])
        self.assertEqual([seen.count("忘れる"), seen.count(1)], [1 + 2 + 1, 2 + 1], "測る1回・入力だけの確かめ2回・A の確かめ1回")
        self.assertFalse(runner.keep_way)
        del seen[:]
        go, items = runner.go, []
        runner.go = lambda item, *args, **kwargs: items.append((item.get("roof_drop"), item.get("drop"))) or go(item, *args, **kwargs)
        done = teacher.refine(point, result, tuple(result["roof_target"]), 40.0, [])
        self.assertEqual([done["roof_drop"], done.get("drop"), done["roof"], set(seen) - {None, "忘れる"}, set(items)], [1, None, result["roof"], {1}, {(1, None)}], "A の確かめにも、屋上の印だけを渡す")
        self.assertEqual([teacher.drop, teacher.prefix, teacher.via], [None, None, []], "決め直した後に、印を残さない")
        teacher, world, runner, _calls = self.make(rift=(35.0, -21.5))
        runner.forget_way = mock.Mock(side_effect=AssertionError("忘れた"))
        plain = teacher.teach_lift(point, self.LINES, rift_there=True, pushes=self.PUSHES, facing=20.0)
        self.assertEqual([plain["donut"], "roof_drop" in plain], ["donut_select", False])

    def test_pushes_on_the_roof_that_do_not_fit(self):
        """屋上の終点が合わない・危険な場所へ向かう・位置を読めない時は、決まりにしない（次の道へ）。屋上の見張り（on_roof）は、必ず戻す。"""
        point = {"dx": 40.0, "dy": -22.0, "id": 1}
        teacher, world, _runner, _calls = self.make()
        count = [0]

        def drift(w, count=count):
            if w.floor and w.inputs[-1][2] == 3000:
                count[0] += 1
                w.position = (w.position[0] + (9.0 if count[0] % 2 else -9.0), w.position[1])
        world.after_move = drift
        self.assertIn("屋上の終点が合わない", teacher.teach_lift(point, self.LINES, pushes=self.PUSHES))
        flags = []

        class Edge(NoDanger):
            @staticmethod
            def on_roof(yes):
                flags.append(yes)

            @staticmethod
            def line(a, b):
                return 0.0 if flags and flags[-1] and b[0] > 30.0 else 1e9
        teacher, world, _runner, _calls = self.make(safety=Edge())
        why = teacher.teach_lift(point, self.LINES, pushes=self.PUSHES)
        self.assertEqual(["屋上" in why, "ゾーンか危険な場所のそば" in why, flags[-1]], [True, True, False])
        self.assertTrue(all(i[2] != 2000 for i in world.inputs if isinstance(i, tuple) and len(i) > 2), "断った押しは送らない")
        self.assertIsNone(teacher.prefix)

    def test_pushes_on_the_roof_stop_at_a_wrong_place(self):
        """押すたびに、測ってある所（着く所）に着いたか確かめる。離れていたら（段差を越えない・縁から落ちた）、残りを押さずに決まりにしない。
        足元までの道は、決まるまで LIFT_WALKS 回歩き直す。"""
        point, first = {"dx": 40.0, "dy": -22.0, "id": 1}, (22.0 + teach.reach_of(2000, False), -6.0)
        end = (first[0], first[1] - teach.reach_of(3000, False))
        for off, ok in ((0.0, True), (teach.ROOF_OFF_PX - 1.0, True), (teach.ROOF_OFF_PX + 1.5, False)):
            pushes = [(0.0, 2000, (first[0], first[1] + off)), (90.0, 3000, end)]
            teacher, world, _runner, _calls = self.make(rift=(35.0, -21.5))
            result = teacher.teach_lift(point, self.LINES, pushes=pushes, facing=20.0)
            sent = [i[2] for i in world.inputs if isinstance(i, tuple) and len(i) > 2 and i[2] in (2000, 3000)]
            if ok:
                self.assertIsInstance(result, dict, result)
                self.assertEqual(sent, [2000, 3000] * 3, "測る1回と、入力だけの確かめ2回")
            else:
                self.assertIn("屋上で違う所に着いた", result)
                self.assertEqual(sent, [2000] * teach.LIFT_WALKS, "残りは押さない")
            self.assertIsNone(teacher.prefix)
        teacher, world, _runner, _calls = self.make(rift=(35.0, -21.5))
        result = teacher.teach_lift(point, self.LINES, pushes=[(0.0, 2000, first), (90.0, 3000, (end[0], end[1] - 6.0))])
        self.assertIn("屋上で違う所に着いた", result, "最後の押しの後も確かめる")

    def test_roof_is_left_clean_when_it_is_cut_short(self):
        """屋上で夜になった・見つかった・位置を読めない時も、屋上の見張り（on_roof）と地上の入力（prefix）を必ず元に戻す。"""
        point = {"dx": 40.0, "dy": -22.0, "id": 1}
        for kind, error in (("night", RiftRoutes.NightFell), ("spotted", RiftRoutes.Spotted), (None, None)):
            flags = []

            class Watch(NoDanger):
                @staticmethod
                def on_roof(yes):
                    flags.append(yes)
            teacher, world, _runner, _calls = self.make(safety=Watch(), rift=(35.0, -21.5))

            def cut(w, kind=kind, teacher=teacher):
                if w.floor and w.inputs[-1][2] == 2000:
                    if kind is None:
                        teacher.survey.closed = 99                           # 地図を開けない（位置を読めない）
                    else:
                        w.kind = kind
            world.after_move = cut
            if error is None:
                self.assertIn("屋上: ", teacher.teach_lift(point, self.LINES, pushes=self.PUSHES))
            else:
                with self.assertRaises(error):
                    teacher.teach_lift(point, self.LINES, pushes=self.PUSHES)
            self.assertEqual([teacher.prefix, flags[-1], True in flags], [None, False, True], kind)

    def test_view_on_the_roof_is_the_measured_one(self):
        """上がった所の視点の向きは、測ってある値（view）を使う（読みは1回ごとに 10 度ほど違う）。大きく違えば押さない。"""
        point = {"dx": 40.0, "dy": -22.0, "id": 1}
        for view, used in ((100.0 + teach.ROOF_VIEW - 5.0, True), (100.0 + teach.ROOF_VIEW + 5.0, False), (None, True)):
            teacher, world, _runner, _calls = self.make(rift=(35.0, -21.5))
            result = teacher.teach_lift(point, self.LINES, pushes=self.PUSHES, facing=20.0, roof_view=view)
            sent = [i[2] for i in world.inputs if isinstance(i, tuple) and len(i) > 2 and i[2] in (2000, 3000)]
            if used:
                self.assertIsInstance(result, dict, result)
                camera = 100.0 if view is None else view
                self.assertEqual([result["lift"]["camera"], teach.view_of(result), [m[0] for m in result["roof"]]], [camera, camera, [teach.stick_for(h, camera) for h, _ms, _p in self.PUSHES]])
                self.assertAlmostEqual(result["final"], teach.stick_for(20.0, camera), delta=0.1)
            else:
                self.assertIn("上がった所の視点の向きが違う", result)
                self.assertEqual(sent, [])

    def test_pushes_on_the_roof_are_tried_again_from_the_ground(self):
        """屋上の押しがある時は、足元で「調べる」が出ない回があっても、LIFT_WALKS 回まで歩き直す。押しが無ければ1回だけ。"""
        point = {"dx": 40.0, "dy": -22.0, "id": 1}
        for pushes, decided in ((self.PUSHES, True), ((), False)):
            teacher, _world, _runner, calls = self.make(states=("none", "none", "ready"), rift=(35.0, -21.5))
            result = teacher.teach_lift(point, self.LINES, pushes=pushes, facing=20.0)
            self.assertEqual([isinstance(result, dict), len(calls)], [decided, 3 if decided else 1])

    def test_way_points_on_the_roof_are_not_skipped(self):
        """屋上では、近い経由点（4px 未満）も飛ばさずに寄る（#6: 煙突の壁の角は前の点から 3.8px）。地上の道は今までどおり。"""
        for prefix, first in ((([], {}), 0.0), (None, 57.4)):
            teacher, world, _runner, _calls = self.make()
            world.position, teacher.prefix = (0.0, 0.0), prefix
            teacher.walk_path((0.0, 0.0), [(3.4, 0.0), (6.4, -10.0)], 40.0)
            walked = [i for i in world.inputs if isinstance(i, tuple)]
            heading = (walked[0][1] + 40.0 - 90) % 360
            self.assertLessEqual(abs(teach.turn(heading, first)), 3.0, prefix)
        self.assertLess(core.ROOF_NEAR_PX, 3.4)
        self.assertLess(3.4, teach.VERTEX_PX)

    def test_no_side_steps_on_the_roof(self):
        """屋上で止められたら、同じ向きへ押し直すだけ（横へ回り込むと縁から落ちる）。決まった回数で、その道をあきらめる。地上では今までどおり回り込む。"""
        wall = [(4.0, -50.0, 6.0, 50.0)]
        for prefix, roof in ((([], {}), True), (None, False)):
            teacher, world, _runner, _calls = self.make(walls=wall)
            world.position, teacher.prefix = (0.0, 0.0), prefix
            with self.assertRaises(teach.Blocked):
                teacher.walk_path((0.0, 0.0), [(20.0, 0.0)], 40.0)
            headings = [(i[1] + 40.0 - 90) % 360 for i in world.inputs if isinstance(i, tuple)]
            side = [h for h in headings if abs(teach.turn(h, 0.0)) > 30.0]
            self.assertEqual(bool(side), not roof)
            if roof:
                self.assertLessEqual(len(headings), 10)
                self.assertGreaterEqual(len(headings), 1 + teach.ROOF_BLOCKS)
        step = [0]                                                           # 段差: 2回押すと越える
        teacher, world, _runner, _calls = self.make()
        world.position, teacher.prefix = (0.0, 0.0), ([], {})

        def seam(w):
            if 4.0 <= w.position[0] <= 10.0 and step[0] < 2:
                step[0] += 1
                w.position = (4.0, 0.0)
        world.after_move = seam
        _moves, end, _camera, touches = teacher.walk_path((0.0, 0.0), [(20.0, 0.0)], 40.0)
        self.assertLessEqual(teach.distance(end, (20.0, 0.0)), 2.0)
        self.assertGreaterEqual(touches, 1)

    def test_no_push_from_a_place_near_an_edge(self):
        """ゾーン・危険な場所のそばからは、離れていく押しでも、屋上でも押さない（#28 の例外は、塗り分けを直して要らなくなった）。"""
        class Edge(NoDanger):
            @staticmethod
            def gap(point):
                return 2.0 + point[1] * -0.5                                 # 北（y が小さい方）ほど離れている

            @staticmethod
            def line(a, b):
                return min(Edge.gap(a), Edge.gap(b))
        for prefix in (([], {}), None):
            for heading in (90.0, 270.0, 0.0):
                teacher, world, _runner, _calls = self.make(safety=Edge())
                world.position, teacher.prefix = (0.0, 0.0), prefix
                with self.assertRaises(teach.Unsafe):
                    teacher.push([], (0.0, 0.0), teach.stick_for(heading, 40.0), 1000, False, 40.0)
                self.assertEqual([i for i in world.inputs if isinstance(i, tuple)], [])

    def test_proof_is_skipped_when_the_roof_is_not_decided(self):
        """屋上の入力がまだ無く、上がった所から地点が遠い時は、ドーナツ選択まで行く確かめを省く（12/1 #101: 2分むだになった）。近ければ確かめる。"""
        for dx, rift, proved in ((27.0, (27.0, -6.0), True), (22.0 + teach.ROOF_PROVE_PX + 2.0, (27.0, -6.0), False)):
            teacher, world, runner, _calls = self.make(rift=rift)
            asked, go = [], runner.go
            runner.go = lambda *args, **kwargs: asked.append(1) or go(*args, **kwargs)
            result = teacher.teach_lift({"dx": dx, "dy": -6.0, "id": 1}, self.LINES, rift_there=True)
            self.assertIsInstance(result, dict, result)
            self.assertEqual([bool(asked), result["donut"]], [proved, "donut_select" if proved else None], dx)

    def test_roof_part_goes_by_the_way_points(self):
        """屋上の経由点がある地点（コの字の屋上など）は、決める時も経由点を通る。屋上では1回に少しずつ歩く。経由点は、次の地点へ残さない。"""
        point, corner = {"dx": 40.0, "dy": -6.0, "id": 1}, (24.0, -22.0)
        for lines, by_corner in (({1: [list(corner)]}, True), ({2: [list(corner)]}, False)):
            teacher, world, runner, _calls = self.make(rift=(40.0, -22.0))
            old = teacher.teach_lift(point, self.LINES)
            teacher.roof_lines, places = lines, []
            world.after_move = lambda w, places=places: places.append((w.position, w.floor))
            result = teacher.refine(point, old, (38.0, -22.0), 0.0, [])
            self.assertIsInstance(result, dict)
            roof = [p for p, floor in places if floor]
            self.assertEqual(min(teach.distance(p, corner) for p in roof) <= 2.5, by_corner)
            self.assertLessEqual(max(move[1] for move in result["roof"]), teach.push_for(core.ROOF_STEP_PX)[0])
            self.assertEqual([any(move[2] for move in result["roof"]), teacher.via, teacher.prefix], [False, [], None], "屋上では走らない")
            again = teacher.refine(point, result, (38.0, -22.0), 10.0, [])
            self.assertEqual(again["roof"], result["roof"], "もう決まっている分には、経由点を足さない")
            world.rift = (50.0, -22.0, 3.0)
            more = teacher.refine(point, result, (48.0, -22.0), 0.0, [])
            self.assertEqual([more["donut"], more["roof"][:len(result["roof"])]], ["donut_select", result["roof"]])
            path, at = [], tuple(result["roof_target"])
            for angle, ms, dash in (move[:3] for move in more["roof"][len(result["roof"]):]):
                at = teach.ahead(at, angle + 100.0 - 90, teach.reach_of(ms, dash))
                path.append(at)
            self.assertGreater(min(teach.distance(p, corner) for p in path), 12.0, "先へ足すだけ（経由点へ戻らない）")

        class Courtyard(NoDanger):
            """上がった所からまっすぐ歩くと落ちる（経由点を通る道は通れる）。"""

            @staticmethod
            def line(a, b):
                return 0.0 if min(teach.distance(p, (30.0, -14.0)) for p in teach.samples(a, b)) < 4.0 else 1e9
        for lines, good in (({1: [list(corner)]}, True), ({}, False)):
            teacher, world, _runner, _calls = self.make(rift=(40.0, -22.0), safety=Courtyard())
            old = teacher.teach_lift(point, self.LINES)
            teacher.roof_lines = lines
            if good:
                self.assertIsInstance(teacher.refine(point, old, (38.0, -22.0), 0.0, []), dict)
            else:
                with self.assertRaises(teach.Unsafe):
                    teacher.refine(point, old, (38.0, -22.0), 0.0, [])
            self.assertEqual([teacher.via, teacher.prefix], [[], None])

    def test_ride_that_fails_while_refining(self):
        teacher, world, _runner, _calls = self.make()
        old = teacher.teach_lift(self.POINT, self.LINES)
        world.ride_time = None
        with self.assertRaises(teach.Unreadable):
            teacher.refine(self.POINT, old, (25.0, -6.0), 0.0, [])
        self.assertIsNone(teacher.prefix)

    def test_ride_that_is_missed_while_refining_is_tried_again(self):
        """屋上の分を決める間に乗れない回があれば、ワープからやり直す（1回の再生につき LIFT_MISSES 回まで）。"""
        for misses in (1, teach.LIFT_MISSES, teach.LIFT_MISSES + 1):
            teacher, _world, runner, _calls = self.make(rift=(40.0, -20.0))
            point = {"dx": 40.0, "dy": -20.0, "id": 1}
            old = teacher.teach_lift(point, self.LINES)
            ride, left, told = runner.ride, [misses], []
            teacher.log = told.append

            def missed(lift, ride=ride, left=left):
                if left[0]:
                    left[0] -= 1
                    raise RiftRoutes.Missed("出ない")
                ride(lift)
            runner.ride, before = missed, len(runner.warps)
            if misses <= teach.LIFT_MISSES:
                result = teacher.refine(point, old, (38.0, -18.0), 45.0, [])
                self.assertEqual([result["donut"], len([t for t in told if "乗れない" in t])], ["donut_select", misses])
            else:
                with self.assertRaises(teach.Unreadable):
                    teacher.refine(point, old, (38.0, -18.0), 45.0, [])
                self.assertEqual(len(runner.warps) - before, teach.LIFT_MISSES + 1)
            self.assertIsNone(teacher.prefix)
        teacher, _world, runner, _calls = self.make()
        before = len(runner.warps)
        teacher.replay("QUASAR", [])
        self.assertEqual(len(runner.warps) - before, 1, "地上の再生は1回だけ")

    class LineOverTheRoof(NoDanger):
        """屋上の上がった所のそば（y が -4 より北）に、地上の塗り分けの細い線がある。屋上の位置を見る間（on_roof）は無い。"""

        def __init__(self):
            self.up, self.log = False, []

        def on_roof(self, yes):
            self.up = yes
            self.log.append(yes)

        def gap(self, point):
            return 1e9 if self.up or point[1] > -4.0 else 1.0

        def line(self, a, b):
            return min(self.gap(a), self.gap(b))

    def test_thin_lines_are_ignored_on_the_roof(self):
        """上がった所の位置・前へ出てよい回数・屋上の道は、屋上用の見張りで決める。終われば（途中で切れても）地上用へ戻す。"""
        safety = self.LineOverTheRoof()
        teacher, world, _runner, _calls = self.make(safety=safety)
        world.lift = (22.0, -3.0, 4.0)                                  # 台は線の手前。上がった所は線のすぐそば
        self.PANEL = (22.0, -3.0)
        ride = teacher.runner.ride

        def up(lift):
            ride(lift)
            world.position = (22.0, -6.0)
        teacher.runner.ride = up
        result = teacher.teach_lift(self.POINT, self.LINES)
        self.assertIsInstance(result, dict, result)
        self.assertEqual([result["roof_target"], result["nudges"], safety.up, safety.log], [[22.0, -6.0], RiftRoutes.NUDGES, False, [True, False] * 3])
        del safety.log[:]
        done = teacher.refine(self.POINT, result, (24.0, -7.0), 0.0, [])
        self.assertIsInstance(done, dict)
        self.assertEqual([safety.up, safety.log], [False, [True, False]])
        del safety.log[:]
        world.ride_time = None
        with self.assertRaises(teach.Unreadable):
            teacher.refine(self.POINT, result, (24.0, -7.0), 0.0, [])
        self.assertEqual([safety.up, safety.log], [False, [True, False]])
        teacher, world, _runner, _calls = self.make()
        world.lift = (20.0, 0.0, 50.0)
        safety = self.LineOverTheRoof()
        teacher.safety = safety
        teacher.headings = lambda: (None, None) if safety.up else (75.0, 75.0)
        self.assertIn("2回で違う", teacher.teach_lift(self.POINT, self.LINES))
        self.assertFalse(safety.up)

    def test_roof_is_not_searched_around(self):
        safe = mock.Mock(gap=lambda point: 900.0)
        self.assertEqual([teach.search_allowed(safe, {"target": [1.0, 2.0]}), teach.search_allowed(safe, {"target": [1.0, 2.0], "lift": {"final": 0.0, "camera": 0.0}})], [1, 0])
        self.assertEqual([teach.view_of({"camera": 30}), teach.view_of({"camera": 30, "lift": {"camera": 120}})], [30.0, 120.0])
        self.assertEqual(teach.view_of({"camera": 30, "lift": {"camera": 120}, "climb": {"final": 1.0, "camera": 70}}), 70.0, "はしごを登った所の視点")


class TeachRunTests(unittest.TestCase):
    """教え込み全体の流れ: 落ちずに次へ進む。"""

    class FakeTeacher:
        def __init__(self, script):
            self.world = World()
            self.runner = WorldRunner(self.world, [entry(i) for i in (1, 2, 3)])
            self.runner.rifts = []
            self.console, self.origins, self.cameras = self.world, {"QUASAR": {"dx": 0.0, "dy": 0.0}}, {}
            self.script, self.calls = script, []

        def teach(self, point, lines, rift_there=False, replan=None, hits=()):
            self.calls.append((point["dx"], rift_there))
            self.replan = replan
            action = self.script.get(point["dx"], ["ok"])
            step = action.pop(0) if action else "ok"
            if isinstance(step, Exception):
                raise step
            return step if step != "ok" else {"origin": "QUASAR", "moves": [[0.0, 100, False]], "camera": 1.0, "errors": [], "touches": 0,
                                              "stability": 1.0, "seconds": 1.0, "prompt_seen": False}

    def make(self, script=None, ids=(1, 2, 3)):
        teacher = self.FakeTeacher(script or {})
        table = {"points": {}, "failed": {}}
        written = []
        points = {i: {"dx": i, "dy": 0.0} for i in ids}
        rows = {i: {"origin": "QUASAR"} for i in ids}

        def run(make_lines=lambda point, row: [("QUASAR", [(10.0, 0.0)])], rifts=None, **kwargs):
            return teach.run_teaching(teacher, [entry(i) for i in ids], points, rows, table, make_lines,
                                      lambda t: written.append(json.dumps(t)), lambda text: None, start_rifts=rifts, **kwargs)
        return teacher, table, run, written

    def test_all_points(self):
        teacher, table, run, written = self.make()
        self.assertEqual(run(), "完了")
        self.assertEqual(sorted(table["points"]), ["1", "2", "3"])
        self.assertEqual(table["cameras"], {"QUASAR": 1.0})
        self.assertGreaterEqual(len(written), 3, "1か所ごとに書く")

    def test_reason_is_kept_and_goes_on(self):
        teacher, table, run, _written = self.make({1: ["進めない"]})
        run()
        self.assertEqual(table["failed"]["1"]["why"], "進めない")
        self.assertEqual(sorted(table["points"]), ["2", "3"])

    def test_spotted_is_not_tried_again(self):
        """見つかったら、その地点の検証は続けずに次へ進む（ユーザー指定 11/23）。"""
        teacher, table, run, _written = self.make({1: [RiftRoutes.Spotted(), "ok"]})
        self.assertEqual(run(), "完了")
        self.assertEqual(table["failed"]["1"]["why"], "見つかった")
        self.assertEqual([c[0] for c in teacher.calls], [1, 2, 3])

    def test_spotted_three_points_in_a_row_stops_and_is_recorded(self):
        teacher, table, run, _written = self.make({i: [RiftRoutes.Spotted()] for i in (1, 2, 3)})
        self.assertIn("見つかる", run())
        self.assertEqual(sorted(table["failed"]), ["1", "2", "3"], "次の起動で同じ地点から止まらないように残す")

    def test_conversation_is_tried_again_then_given_up(self):
        teacher, table, run, _written = self.make({1: [RiftRoutes.Conversation(), "ok"], 2: [RiftRoutes.Conversation() for _ in range(9)]})
        self.assertEqual(run(), "完了")
        self.assertIn("1", table["points"])
        self.assertEqual(table["failed"]["2"]["why"], "割り込みが続いた")
        self.assertIn("3", table["points"])

    def test_night_goes_back_to_morning_and_tries_again(self):
        teacher, table, run, _written = self.make({1: [RiftRoutes.NightFell(), "ok"]})
        run()
        self.assertIn("1", table["points"])
        self.assertEqual(teacher.runner.mornings, 2)

    def test_trouble_while_going_back_to_morning(self):
        """朝に戻す途中で見つかる・会話になる・ベンチに座れない時も、落ちずにやり直す。続けば止める（理由を返す）。"""
        for trouble in (RiftRoutes.Spotted(), RiftRoutes.Conversation(), RiftRoutes.Stuck("x")):
            teacher, table, run, _written = self.make()
            teacher.runner.morning_kinds = [trouble]
            self.assertEqual(run(), "完了")
            self.assertEqual(len(table["points"]), 3)
        teacher, table, run, written = self.make()
        teacher.runner.morning_kinds = [RiftRoutes.Spotted()] * 9
        self.assertIn("朝に戻せない", run())
        self.assertTrue(written)

    def test_battle_rift_nearby_is_postponed(self):
        """ピンク・虹色のひずみのそばを通る道は使わず後回し。残りが全部後回しなら、朝にして並びを変える。"""
        teacher, table, run, _written = self.make()
        battle = [{"x": 62.0, "y": 3.0, "kind": rm.KIND_BATTLE}]

        def lines(point, row):
            return [("QUASAR", [(60.0, 0.0)] if point["dx"] == 1 else [(0.0, 200.0)])]
        self.assertEqual(run(make_lines=lines, rifts=battle), "完了")
        self.assertEqual([c[0] for c in teacher.calls], [2, 3, 1])
        self.assertEqual(teacher.runner.mornings, 1)
        self.assertIn("1", table["points"])

    def test_battle_rift_that_stays_is_given_up(self):
        teacher, table, run, _written = self.make(ids=(1,))
        teacher.runner.rifts = [{"x": 12.0, "y": 3.0, "kind": rm.KIND_UNKNOWN}]
        self.assertEqual(run(), "完了")
        self.assertIn("ピンク", table["failed"]["1"]["why"])
        self.assertEqual(teacher.calls, [])

    def test_other_way_is_used_when_one_is_near_a_battle_rift(self):
        teacher, table, run, _written = self.make(ids=(1,))
        used = []
        original = teacher.teach
        teacher.teach = lambda point, lines, **kwargs: used.append(lines) or original(point, lines, **kwargs)
        run(make_lines=lambda point, row: [("QUASAR", [(60.0, 0.0)]), ("QUASAR", [(0.0, 200.0)])],
            rifts=[{"x": 62.0, "y": 3.0, "kind": rm.KIND_BATTLE}])
        self.assertEqual(used, [[("QUASAR", [(0.0, 200.0)])]])

    def test_replanned_way_avoids_battle_rifts(self):
        teacher, _table, run, _written = self.make(ids=(1,))
        ways = {"near": [(60.0, 0.0)], "far": [(0.0, 200.0)]}
        run(make_lines=lambda point, row: [("QUASAR", ways["far"])], rifts=[{"x": 62.0, "y": 3.0, "kind": rm.KIND_BATTLE}],
            make_replan=lambda point, row, origin, hits: ways[hits])
        self.assertIsNone(teacher.replan("QUASAR", "near"))
        self.assertEqual(teacher.replan("QUASAR", "far"), ways["far"])

    def test_rift_that_is_out_is_told_to_the_teacher(self):
        teacher, _table, run, _written = self.make(ids=(1, 2))
        run(rifts=[{"x": 30.0, "y": 0.0, "kind": rm.KIND_WILD}])
        self.assertEqual(teacher.calls, [(1, True), (2, False)])

    def test_stop_and_lost_bridge(self):
        for error in (RiftRoutes.StopRun("時間の上限"), core.StopSurvey("入力を送れない")):
            teacher, table, run, written = self.make({2: [error]})
            self.assertIn(str(error), run())
            self.assertEqual(sorted(table["points"]), ["1"])
            self.assertTrue(written)

    def test_point_without_a_record(self):
        teacher, table, run, _written = self.make()
        teacher.origins = {}
        run()
        self.assertEqual(len(table["failed"]), 3)
        self.assertEqual(teacher.calls, [])


class EasedLineTests(unittest.TestCase):
    def test_slid_part_is_moved_to_the_open_side(self):
        # 東へ押した向き（左=北の壁に当たって）より南へ滑った: 壁は左（北）。南（y が大きい方）へ離す
        track = [((0.0, 0.0), (10.0, 0.0), 0.0, False), ((10.0, 0.0), (30.0, 2.0), 20.0, True), ((30.0, 2.0), (60.0, 0.0), 0.0, False)]
        line = teach.eased_line(track, (62.0, 0.0))
        self.assertEqual(line[-1], (62.0, 0.0))
        inside = [p for p in line if 5.0 < p[0] < 40.0]
        self.assertTrue(inside)
        for x, y in inside:
            self.assertGreaterEqual(y, 2.5, line)
        # 反対側の壁
        track = [((0.0, 0.0), (10.0, 0.0), 0.0, False), ((10.0, 0.0), (30.0, -2.0), 340.0, True), ((30.0, -2.0), (60.0, 0.0), 0.0, False)]
        for x, y in [p for p in teach.eased_line(track, (62.0, 0.0)) if 5.0 < p[0] < 40.0]:
            self.assertLessEqual(y, -2.5)

    def test_going_back_is_cut(self):
        track = [((0.0, 0.0), (20.0, 0.0), 0.0, False), ((20.0, 0.0), (20.0, 0.0), 0.0, True), ((16.0, 6.0), (20.0, 12.0), 300.0, False),
                 ((20.0, 12.0), (40.0, 0.0), 30.0, False)]
        line = teach.eased_line(track, (40.0, 0.0))
        self.assertEqual(line[-1], (40.0, 0.0))
        self.assertLessEqual(len(line), 4)

    def test_nothing_walked(self):
        self.assertIsNone(teach.eased_line([], (1.0, 1.0)))


class SafetyTests(unittest.TestCase):
    """教え込みで使う折れ線は、ワイルドゾーン・危険な場所へ近づかない。"""

    class Road:
        def __init__(self):
            self.danger = np.zeros((core.ORIGIN * 2, core.ORIGIN * 2), bool)
            self.danger[core.ORIGIN + 20:core.ORIGIN + 40, core.ORIGIN + 20:core.ORIGIN + 40] = True
            self.roof_danger = self.danger.copy()
            self.danger[core.ORIGIN + 100:core.ORIGIN + 140, core.ORIGIN + 20:core.ORIGIN + 22] = True      # 細い線

    def test_thin_lines_count_only_on_the_ground(self):
        """屋上の位置を見る間だけ、塗り分けに写り込んだ細い線を除く。"""
        safety = teach.Safety(self.Road())
        self.assertLess(safety.gap((21.0, 120.0)), 1.0)
        safety.on_roof(True)
        self.assertGreater(safety.gap((21.0, 120.0)), 50.0)
        self.assertLess(safety.gap((30.0, 30.0)), 1.0, "ゾーンそのものは、屋上でも見張る")
        safety.on_roof(False)
        self.assertLess(safety.gap((21.0, 120.0)), 1.0)

    def test_distance_to_danger(self):
        safety = teach.Safety(self.Road())
        self.assertLess(safety.path((0.0, 30.0), [(60.0, 30.0)]), 1.0, "通り抜ける")
        self.assertAlmostEqual(safety.path((0.0, 10.0), [(60.0, 10.0)]), 10.0, delta=1.0)
        self.assertEqual(safety.gap((5000.0, 0.0)), 0.0, "地図の外は危険とみなす")

    def test_search_is_allowed_only_away_from_danger(self):
        """まわりを歩いて探すのは、終点から SEARCH_ROOM 以内にゾーン・危険な場所が無い地点だけ（実機の終点のずれは最大 31px）。表に入れて、変わった時だけ知らせる。"""
        safety = teach.Safety(self.Road())
        table = {"points": {"1": {"target": [81.0, 30.0]}, "2": {"target": [75.0, 30.0]}, "3": {"target": None}, "4": {}, "5": {"target": [5000.0, 0.0]}}}
        self.assertTrue(teach.put_search(table, safety))
        self.assertEqual({k: v["search"] for k, v in table["points"].items()}, {"1": 1, "2": 0, "3": 0, "4": 0, "5": 0})
        self.assertFalse(teach.put_search(table, safety), "変わらなければ False")
        table["points"]["2"]["target"] = [120.0, 30.0]
        self.assertTrue(teach.put_search(table, safety))
        self.assertEqual(table["points"]["2"]["search"], 1)

    def test_dangerous_lines_are_left_out(self):
        class Survey:
            road = self.Road()
            origins = {}
        origins = {"A": {"dx": 0.0, "dy": 30.0}}
        row = {"trail": [[20, 30], [40, 30], [57, 30]], "origin": "A"}
        good = [(0.0, 10.0), (60.0, 10.0), (60.0, 27.0)]
        with mock.patch.multiple(teach, road_line=lambda *a: good, roomy_line=lambda *a: None, near_origins=lambda *a: [], room_of=lambda *a: 0):
            lines = teach.lines_for({"dx": 60.0, "dy": 30.0}, row, origins, Survey, teach.Safety(Survey.road))
        self.assertEqual(lines, [("A", good)], "ゾーンを通る跡は使わず、道の地図だけ")


class RoomTests(unittest.TestCase):
    """壁から離れた道を選ぶ。"""

    class Road:
        """幅 100px の広場の中に、縦の壁（x=-2〜2、y=-30〜10）がある。下（y=10 より下）を回れば抜けられる。"""
        STEPS = core.RoadMap.STEPS

        def __init__(self):
            size = core.ORIGIN * 2 // core.SC
            self.grid = np.zeros((size, size), bool)
            x0, y0 = self.cell(-50, -30)
            x1, y1 = self.cell(50, 30)
            self.grid[y0:y1, x0:x1] = True
            x0, y0 = self.cell(-2, -30)
            x1, y1 = self.cell(2, 10)
            self.grid[y0:y1, x0:x1] = False
            self.height, self.width = self.grid.shape
            self.danger = np.zeros((core.ORIGIN * 2, core.ORIGIN * 2), bool)

        @staticmethod
        def cell(x, y):
            return int((x + core.ORIGIN) // core.SC), int((y + core.ORIGIN) // core.SC)

        @staticmethod
        def world(cx, cy):
            return cx * core.SC - core.ORIGIN + core.SC / 2.0, cy * core.SC - core.ORIGIN + core.SC / 2.0

        def snap(self, x, y, radius, grid=None):
            return self.cell(x, y)

    def test_line_keeps_away_from_the_wall(self):
        class Survey:
            road = self.Road()
        line = teach.roomy_line(Survey, {"dx": 30.0, "dy": 0.0}, {"dx": -30.0, "dy": 0.0}, {})
        self.assertTrue(line)
        start = (-30.0, 0.0)
        for a, b in zip([start] + line[:-1], line):
            self.assertGreaterEqual(teach.narrowest(Survey.road, a, b), 3.5, (a, b))
        self.assertLessEqual(len(line), 5)
        self.assertAlmostEqual(math.hypot(line[-1][0] - 30.0, line[-1][1]), 3.0, delta=0.5)

    def test_line_keeps_away_from_what_it_touched(self):
        class Survey:
            road = self.Road()
        first = teach.roomy_line(Survey, {"dx": 30.0, "dy": 0.0}, {"dx": -30.0, "dy": 0.0}, {})
        block = (0.0, 20.0)
        self.assertLess(min(math.hypot(p[0] - block[0], p[1] - block[1]) for a, b in zip([(-30.0, 0.0)] + first[:-1], first)
                            for p in teach.samples(a, b)), teach.HIT_RADIUS, "前の道はそこを通っていた")
        again = teach.roomy_line(Survey, {"dx": 30.0, "dy": 0.0}, {"dx": -30.0, "dy": 0.0}, {}, [block])
        self.assertTrue(again)
        self.assertGreater(min(math.hypot(p[0] - block[0], p[1] - block[1]) for a, b in zip([(-30.0, 0.0)] + again[:-1], again)
                               for p in teach.samples(a, b)), teach.HIT_RADIUS - 1.5)

    def test_order_is_by_room(self):
        road = self.Road()
        near = [(0.0, 11.0), (30.0, 0.0)]
        wide = [(0.0, 20.0), (30.0, 0.0)]
        start = (-30.0, 0.0)
        self.assertLess(teach.room_of(road, start, wide), teach.room_of(road, start, near))


class TeachTableTests(unittest.TestCase):
    def test_todo(self):
        points = [{"id": i} for i in (1, 2, 3, 4)]
        table = {"points": {"1": {}}, "failed": {"2": {"why": "x"}}}
        self.assertEqual([p["id"] for p in teach.wanted_points(points, table, None, False)], [3, 4])
        self.assertEqual([p["id"] for p in teach.wanted_points(points, table, None, True)], [2, 3, 4])
        self.assertEqual([p["id"] for p in teach.wanted_points(points, table, [1, 2], False)], [1, 2], "番号を指定すれば教え直す")

    def test_written_and_read_back(self):
        place = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(place), True)
        path = place / "fixed_moves.json"
        table = teach.read_moves(path)
        table["points"]["1"] = {"moves": [[1.0, 100, False]]}
        teach.write_moves(table, path)
        self.assertEqual(teach.read_moves(path)["points"]["1"]["moves"], [[1.0, 100, False]])
        self.assertEqual([p.name for p in place.iterdir()], ["fixed_moves.json"])

    def test_write_waits_while_it_is_read(self):
        place = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, str(place), True)
        path, count = place / "fixed_moves.json", {"n": 0}
        original = teach.os.replace

        def replace(a, b):
            count["n"] += 1
            if count["n"] < 3:
                raise PermissionError()
            original(a, b)
        with mock.patch.object(teach.os, "replace", replace), mock.patch.object(teach.time, "sleep", lambda s: None):
            teach.write_moves(teach.read_moves(path), path)
        self.assertTrue(path.exists())


class ReplayToolTests(unittest.TestCase):
    """replay_registered.py: どの地点を、どの順で再生するか・何を「届いた」と数えるか。"""

    def setUp(self):
        self.points = [dict(entry(i), taught="t") for i in (1, 2, 3)]

    @staticmethod
    def counts(**mornings):
        return {int(k[1:]): {"mornings": set(range(v)), "fails": 0, "interrupted": 0, "last": "donut_select"}
                for k, v in mornings.items()}

    def test_fewest_replays_first_and_confirmed_left_out(self):
        wanted, order = replay_tool.choose(self.points, self.counts(p1=2, p3=3), None)
        self.assertEqual(sorted(wanted), [1, 2])
        self.assertLess(order[2], order[1])

    def test_failing_point_goes_behind(self):
        """届かない・見つかる地点が、毎朝の先頭を取り続けない。"""
        counts = {2: {"mornings": set(), "fails": 2, "interrupted": 1, "last": "no_prompt"}}
        _wanted, order = replay_tool.choose(self.points, counts, None)
        self.assertGreater(order[2], order[1])

    def test_failed_last_time_is_still_wanted(self):
        counts = self.counts(p1=3)
        counts[1]["last"] = "no_prompt"
        wanted, _order = replay_tool.choose(self.points, counts, None)
        self.assertIn(1, wanted, "最後の再生で届かなかった地点は、確かめた扱いにしない")

    def test_points_without_moves_and_only(self):
        self.points[0]["moves"] = None
        self.assertEqual(replay_tool.choose(self.points, {}, None)[0], [2, 3])
        self.assertEqual(replay_tool.choose(self.points, {}, [3, 99])[0], [3])

    def check(self, outcome, position):
        def read():
            if position == "closed":
                raise core.Conversation()
            return position
        return replay_tool.checked({"id": 1, "outcome": outcome}, dict(entry(1), taught="t"), read, core.Conversation, 14.0)

    def test_place_is_checked(self):
        self.assertEqual(self.check("donut_select", (31.0, 2.0))["outcome"], "donut_select")
        self.assertEqual(self.check("donut_select", (60.0, 2.0))["outcome"], "wrong_place", "別のひずみの A")
        self.assertEqual(self.check("donut_select", None)["outcome"], "position_unknown", "位置を読めない回は数えない")
        self.assertEqual(self.check("donut_select", "closed")["outcome"], "position_unknown")
        row = self.check("no_prompt", "closed")
        self.assertEqual([row["outcome"], row["end"], row["taught"]], ["no_prompt", None, "t"], "届かなかった回は位置を読まない")


class SampleTests(unittest.TestCase):
    def test_sample_command_is_loaded(self):
        from Commands.PythonCommands.Pokemon_Template.ZA import ZA_RiftRouteSample as sample
        self.assertIn("登録地点", sample.ZARiftRouteSample.NAME)

    def test_sample_uses_confirmed_points_by_default(self):
        from Commands.PythonCommands.Pokemon_Template.ZA import ZA_RiftRouteSample as sample
        self.assertIn("confirmed_only = True", Path(sample.__file__).read_text(encoding="utf-8"))


class RotomGlideTests(unittest.TestCase):
    """ZA_story の ZA_ROTOM_GLIDE を、作り直さずに読み出す（12/1 22:58 ユーザー指示「いや、ZA_ROTOM_GLIDEをつかって」・F098）。"""
    TEXT = '''class Other:
    def ZA_before(self):
        raise AssertionError("読み出さない")

class ZA_story_Base:
    def ZA_ROTOM_GLIDE(self, dir, a_count, a_wait=0.5):
        self.hold(Direction(Stick.LEFT, dir))

        self.pressRep(Button.A, repeat=a_count, wait=a_wait)
    ######## 説明
    def after(self):
        raise AssertionError("読み出さない")
'''

    class Pad:
        def __init__(self):
            self.calls = []

        def hold(self, control, wait=0.1):
            self.calls.append(("hold", control.stick, control.angle_for_show, control.mag))

        def pressRep(self, control, repeat, duration=0.1, interval=0.1, wait=0.1):
            self.calls.append(("press", control, repeat, duration, interval, wait))

        def holdEnd(self, control):
            self.calls.append(("end", control.stick, control.angle_for_show))

    def write(self, text):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        path = Path(folder) / "story.py"
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return str(path)

    def test_command_calls_the_function(self):
        """コマンドが ZA_ROTOM_GLIDE を持っていれば、それをそのまま呼ぶ。無ければ、読み出した関数をそのコマンドで呼ぶ。読み出せなければ False。"""
        times = {"a_duration": 0.05, "a_interval": 0.05, "a_wait": 1.6}
        command = mock.Mock(spec=["ZA_ROTOM_GLIDE"])
        self.assertEqual([RiftRoutes.CommandConsole(command).can_glide(), RiftRoutes.CommandConsole(command).rotom_glide(90.0, 16, **times)], [True, True])
        command.ZA_ROTOM_GLIDE.assert_called_once_with(90.0, 16, **times)
        pad = self.Pad()
        self.assertEqual([RiftRoutes.CommandConsole(pad).can_glide(), RiftRoutes.CommandConsole(pad).rotom_glide(90.0, 16, **times)], [True, True])
        self.assertEqual(pad.calls, [("hold", Stick.LEFT, 90.0, 1.0), ("press", Button.A, 16, 0.05, 0.05, 1.6), ("end", Stick.LEFT, 90.0)])
        pad = self.Pad()
        with mock.patch.object(RiftRoutes, "load_rotom_glide", lambda: None):
            self.assertEqual([RiftRoutes.CommandConsole(pad).can_glide(), RiftRoutes.CommandConsole(pad).rotom_glide(90.0, 16), pad.calls], [False, False, []])
            self.assertIs(RiftRoutes.CommandConsole(command).can_glide(), True, "ZA_story のコマンドなら、読み出さなくてよい")
        for error in (TypeError, AttributeError, NameError):     # 引数・使う部品の違う ZA_story。押しっぱなしを離す
            command = mock.Mock(spec=["ZA_ROTOM_GLIDE", "keys"])
            command.ZA_ROTOM_GLIDE.side_effect = error
            self.assertIs(RiftRoutes.CommandConsole(command).rotom_glide(90.0, 16), False)
            command.keys.replace_hold.assert_called_once_with([])

    def test_only_that_function_is_read(self):
        pad = self.Pad()
        RiftRoutes.load_rotom_glide(self.write(self.TEXT))(pad, 90, 7, a_wait=1.6)
        self.assertEqual(pad.calls, [("hold", Stick.LEFT, 90, 1.0), ("press", Button.A, 7, 0.1, 0.1, 1.6)])

    def test_missing_or_ambiguous(self):
        """ファイルが無い・文字が壊れている・その名前の関数が無い／2つある時は、使わない（None）。"""
        self.assertIsNone(RiftRoutes.load_rotom_glide(self.write(self.TEXT) + ".none"))
        self.assertIsNone(RiftRoutes.load_rotom_glide(self.write(b"\xff\xfe\x80")))
        self.assertIsNone(RiftRoutes.load_rotom_glide(self.write(self.TEXT.replace("ZA_ROTOM_GLIDE", "ZA_ROTOM_GLIDE2"))))
        self.assertIsNone(RiftRoutes.load_rotom_glide(self.write(self.TEXT + self.TEXT)))
        self.assertIsNone(RiftRoutes.load_rotom_glide(self.write(self.TEXT.replace("repeat=a_count, wait=a_wait)", "repeat="))), "書きかけ")
        self.assertIsNone(RiftRoutes.load_rotom_glide(self.write(self.TEXT.replace("a_wait=0.5", "a_wait=NO_SUCH_NAME"))), "ほかの名前を使う")
        self.assertIsNone(RiftRoutes.load_rotom_glide(self.write(self.TEXT.replace("a_wait=0.5", "a_wait=(0.5).NO_SUCH"))), "無い部品を使う")
        self.assertIsNone(RiftRoutes.load_rotom_glide(self.write(self.TEXT.replace("a_wait=0.5", "a_wait=0.5 + ''"))), "種類の違うもの")

    def test_the_real_one(self):
        """本物の ZA_story.py から読み出せ、倒したまま A を連打して離す。"""
        pad, glide = self.Pad(), RiftRoutes.load_rotom_glide()
        self.assertIsNotNone(glide)
        glide(pad, 90.0, 16, a_duration=0.05, a_interval=0.05, a_wait=1.6)
        self.assertEqual(pad.calls, [("hold", Stick.LEFT, 90.0, 1.0), ("press", Button.A, 16, 0.05, 0.05, 1.6), ("end", Stick.LEFT, 90.0)])



class WatchTests(unittest.TestCase):
    """手で行く地点（F105）: 一覧の読み書き、出たら地図でカーソルを合わせて止まる案内のコマンド（固定移動のコマンドと巡回は止まらない）。"""

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="watch_tests_"))
        self.addCleanup(shutil.rmtree, str(self.dir), True)
        self.path = self.dir / "watch_rifts.json"

    def write(self, points, raw=None):
        self.path.write_text(raw if raw is not None else json.dumps({"_note": "x", "points": points}, ensure_ascii=False), encoding="utf-8")
        return str(self.path)

    @staticmethod
    def point(index, x, y, **extra):
        return dict({"id": index, "x": x, "y": y, "stop": True, "group": "見込みが低い", "why": "w", "near": "n", "image": "watch/{}.png".format(index),
                     "video": "", "done": "", "note": ""}, **extra)

    def test_read_and_broken_files(self):
        """無い・書きかけ・形が違う時は (None, 理由)。読めた時は理由が空。"""
        watch = RiftRoutes.RiftWatch
        self.assertEqual(watch.read(str(self.dir / "none.json")), (None, "手で行く地点の一覧が無い"))
        data, why = watch.read(self.write([], raw='{"points": [ {"id": 1,'))
        self.assertEqual([data, why.startswith("手で行く地点の一覧を読めない")], [None, True], "書きかけ")
        for bad in ('{"points": {}}', '[]', '{"points": [{"id": "1", "x": 0, "y": 0}]}', '{"points": [{"id": 1, "x": "0", "y": 0}]}',
                    '{"points": [{"id": true, "x": 0, "y": 0}]}', '{"points": [{"id": 1, "x": 0}]}'):
            self.assertEqual(watch.read(self.write([], raw=bad)), (None, "手で行く地点の一覧の形が違う"), bad)
        data, why = watch.read(self.write([self.point(9, 10.0, 20.0)]))
        self.assertEqual([why, data["points"][0]["id"]], ["", 9])
        self.assertEqual(watch.load_active(str(self.dir / "none.json")), ([], "手で行く地点の一覧が無い"))
        self.path.write_text(json.dumps({"points": [self.point(9, 10.0, 20.0)]}, ensure_ascii=False), encoding="utf-8-sig")
        data, why = watch.read(str(self.path))
        self.assertEqual([why, data["points"][0]["id"]], ["", 9], "手で直して BOM が付いた一覧も読む")

    def test_hits_only_checked_green_rifts_nearby(self):
        watch = RiftRoutes.RiftWatch
        points = [self.point(9, 0.0, 0.0), self.point(3, 100.0, 0.0), self.point(5, 200.0, 0.0, stop=False), self.point(7, 300.0, 0.0, stop="yes")]
        rifts = [{"x": 13.0, "y": 0.0, "kind": rm.KIND_WILD}, {"x": 100.0, "y": 14.5, "kind": rm.KIND_WILD}, {"x": 200.0, "y": 0.0, "kind": rm.KIND_WILD},
                 {"x": 300.0, "y": 0.0, "kind": rm.KIND_WILD}]
        self.assertEqual([p["id"] for p, _r in watch.hits(rifts, points)], [9], "14px より遠い・チェックが外れている・true でないものでは止めない")
        rifts.append({"x": 99.0, "y": 1.0, "kind": rm.KIND_WILD})
        self.assertEqual([(p["id"], r["x"]) for p, r in watch.hits(rifts, points)], [(3, 99.0), (9, 13.0)], "番号順・一番近いひずみ")
        for kind in (rm.KIND_BATTLE, rm.KIND_UNKNOWN, rm.KIND_OTHER):
            self.assertEqual(watch.hits([{"x": 0.0, "y": 0.0, "kind": kind}], points), [], "ピンク・虹色・「?」では止めない")
        self.assertEqual(watch.view_spots([self.point(1, 0, 0, view="JUSTICE_DOJO"), self.point(2, 0, 0, view="JUSTICE_DOJO"),
                                           self.point(3, 0, 0, view="HANSAM_HOUSE", stop=False), self.point(4, 0, 0, view="")]), ["JUSTICE_DOJO"])
        odd = [self.point(1, 0, 0, view="WILD_ZONE_9"), self.point(2, 0, 0, view="CAFE_X"), self.point(3, 0, 0, view="HANSAM_HOUSE"),
               self.point(4, 0, 0, view=["JUSTICE_DOJO"]), self.point(5, 0, 0, view="BATTLE_ZONE", stop=False), self.point(6, 0, 0, view="")]
        self.assertEqual(watch.view_spots(odd), ["HANSAM_HOUSE"], "知らない名前・文字でないものは使わない")
        self.assertEqual(watch.bad_views(odd), ["CAFE_X", "WILD_ZONE_9", "['JUSTICE_DOJO']"], "止める地点の、使えない名前（空は数えない）")
        self.assertEqual(watch.describe(self.point(9, 1.4, -2.6, near="ハンサムハウスから北へ 89m")), "#9 (1, -3) ハンサムハウスから北へ 89m")

    def test_save_and_link_video(self):
        """動画を紐づけると止めなくなる。書く時は別の名前に書いてから置き換える。"""
        watch = RiftRoutes.RiftWatch
        path = self.write([self.point(9, 0.0, 0.0)])
        data, _why = watch.read(path)
        point = data["points"][0]
        self.assertFalse(watch.link_video(point, "  "))
        self.assertEqual([point["stop"], point["video"]], [True, ""], "空の時は変えない")
        self.assertTrue(watch.link_video(point, " D:/Recording/9.mp4 ", when="2026-12-02 22:00"))
        self.assertEqual([point["stop"], point["video"], point["done"]], [False, "D:/Recording/9.mp4", "2026-12-02 22:00"])
        watch.save(data, path)
        self.assertFalse(Path(path + ".new").exists())
        again, _why = watch.read(path)
        self.assertEqual(again["points"][0]["video"], "D:/Recording/9.mp4")
        self.assertEqual(watch.load_active(path), ([], ""), "動画を紐づけた地点では止まらない")
        watch.unlink_video(again["points"][0])
        watch.set_stop(again["points"][0], 1)
        self.assertEqual([again["points"][0]["video"], again["points"][0]["done"], again["points"][0]["stop"]], ["", "", True])
        with mock.patch.object(watch.os, "replace", side_effect=OSError("使われている")), self.assertRaises(OSError):
            watch.save(again, path)
        self.assertEqual(watch.read(path)[0]["points"][0]["video"], "D:/Recording/9.mp4", "書けなかった時は、前の一覧のまま")

    def test_show_puts_the_cursor_on_the_rift(self):
        """地図を開いて、カーソルをそのひずみに合わせる（ピンは既定では立てない）。開けない・合わない時は False（押し続けない）。"""
        watch, calls = RiftRoutes.RiftWatch, []
        with mock.patch.object(rm, "open_view", lambda command: calls.append("open") or True), \
                mock.patch.object(rm, "focus", lambda command, x, y: calls.append(("focus", x, y)) or True), \
                mock.patch.object(rm, "set_pin", lambda command: calls.append("pin") or True), \
                mock.patch.object(rm, "close_view", lambda command: self.fail("地図は開いたまま")):
            self.assertTrue(watch.show(object(), {"x": 5.0, "y": 6.0}))
            self.assertEqual(calls, ["open", ("focus", 5.0, 6.0)])
            calls.clear()
            self.assertTrue(watch.show(object(), {"x": 5.0, "y": 6.0}, pin=True))
            self.assertEqual(calls, ["open", ("focus", 5.0, 6.0), "pin"])
        with mock.patch.object(rm, "open_view", lambda command: False), mock.patch.object(rm, "focus", lambda *args: self.fail("開けないのに合わせない")):
            self.assertFalse(watch.show(object(), {"x": 5.0, "y": 6.0}))
        tries = []
        with mock.patch.object(rm, "open_view", lambda command: True), mock.patch.object(rm, "focus", lambda command, x, y: tries.append(1) or False), \
                mock.patch.object(rm, "set_pin", lambda command: self.fail("合っていないのにピンを立てない")):
            self.assertFalse(watch.show(object(), {"x": 5.0, "y": 6.0}, pin=True))
        self.assertEqual(len(tries), watch.FOCUS_TRIES, "合わなければ決まった回数で終える")

    def runner(self, points, rifts):
        world = World(start=(0.0, 0.0), camera=90.0)
        items = [entry(i) for i in (1, 2)]
        runner = WorldRunner(world, items)
        runner.rifts = [{"x": item["x"], "y": item["y"], "kind": rm.KIND_WILD} for item in items] + list(rifts)
        runner.watch_file = self.write(points)
        lines, visited = [], []
        runner.log = lines.append
        runner.go = lambda item, stay=False, unconfirmed=False: visited.append(item["id"]) or "donut_select"
        return runner, visited, lines

    GREEN = [{"x": 505.0, "y": 0.0, "kind": rm.KIND_WILD}]

    @staticmethod
    def watching(runner):
        """地図を読むと、その runner に出ているひずみを返す（定点に映らない地点の移動スポットも受け取る）。"""
        runner.read_rifts = lambda wanted=None, more=(): runner.rifts
        return runner

    def test_watch_for_stops_at_a_checked_point_and_shows_it(self):
        """案内のコマンド: 止める地点のひずみが出ていたら、地図でカーソルを合わせて止まる（登録地点へは行かない）。固定移動のコマンドの run は止まらない。"""
        shown = []
        with mock.patch.object(RiftRoutes.RiftWatch, "show", lambda command, rift, pin=False: shown.append((rift["x"], pin)) or True):
            runner, visited, lines = self.runner([self.point(9, 500.0, 0.0), self.point(4, 600.0, 0.0)], self.GREEN + [{"x": 601.0, "y": 0.0, "kind": rm.KIND_WILD}])
            hit = self.watching(runner).watch_for(mornings=3)
            self.assertEqual([visited, shown, hit["id"], hit["ids"], hit["shown"], runner.watch_hit is hit], [[], [(601.0, False)], 4, [4, 9], True, True],
                             "番号の小さい方を地図で示し、ほかに出ているものも残す")
            self.assertEqual([runner.reason, runner.mornings], ["手で行く地点 #4 のひずみが出ている（地図を開いてカーソルを合わせた）", 1])
            self.assertEqual(runner.world.inputs[-1], "neutral")
            self.assertTrue(any("手で行く地点のひずみが出ている: [4, 9]" in text for text in lines))
            runner, visited, _lines = self.runner([self.point(9, 500.0, 0.0)], self.GREEN)
            self.watching(runner).watch_for(mornings=1, pin=True)
            self.assertEqual(shown[-1], (505.0, True), "pin を渡せばピンも立てる")
            runner, visited, _lines = self.runner([self.point(9, 500.0, 0.0)], self.GREEN)
            self.assertEqual([r["id"] for r in runner.run()], [1, 2], "固定移動のコマンドの run は、一覧の地点が出ていても止まらない（今までどおり）")
            self.assertIsNone(runner.watch_hit)
            none_left, not_out = "止める手で行く地点が無い（一覧で全部外れている・届いて登録された）", "朝2回の間、手で行く地点のひずみは出なかった"
            for points, rifts, why in (([self.point(9, 500.0, 0.0, stop=False)], self.GREEN, none_left),
                                       ([self.point(9, 500.0, 0.0, video="a.mp4", stop=False)], self.GREEN, none_left),
                                       ([self.point(9, 500.0, 0.0)], [{"x": 505.0, "y": 0.0, "kind": rm.KIND_BATTLE}], not_out),
                                       ([self.point(9, 500.0, 0.0)], [], not_out)):
                runner, visited, _lines = self.runner(points, rifts)
                self.assertIsNone(self.watching(runner).watch_for(mornings=2), (points, rifts))
                self.assertEqual([visited, runner.reason, runner.watch_hit], [[], why, None], (points, rifts))
        self.assertEqual(len(shown), 2)
        with mock.patch.object(RiftRoutes.RiftWatch, "show", lambda command, rift, pin=False: False):
            runner, visited, _lines = self.runner([self.point(9, 500.0, 0.0)], self.GREEN)
            hit = self.watching(runner).watch_for(mornings=3)
            self.assertEqual([visited, hit["shown"], runner.reason, runner.mornings], [[], False, "手で行く地点 #9 のひずみが出ている（地図でカーソルを合わせられなかった）", 1],
                             "合わせられなくても止まる（押し続けない・次の朝へ進まない）")

    def test_watch_for_ends_without_a_good_list(self):
        """案内のコマンド: 一覧が無い・書きかけ・形が違う時は、朝にせず、理由を出して終わる（理由は1回だけ出す）。"""
        for raw, why in ((None, "手で行く地点の一覧が無い"), ('{"points": [', "手で行く地点の一覧を読めない"), ('{"points": 3}', "手で行く地点の一覧の形が違う")):
            runner, visited, lines = self.runner([], [])
            if raw is None:
                Path(runner.watch_file).unlink()
            else:
                Path(runner.watch_file).write_text(raw, encoding="utf-8")
            self.assertIsNone(self.watching(runner).watch_for(mornings=2), raw)
            self.assertEqual([visited, runner.mornings, runner.reason.startswith(why)], [[], 0, True], (raw, runner.reason))
            self.assertEqual(len([t for t in lines if "手で行く地点では止めない" in t]), 1, raw)

    def test_list_changes_are_read_every_morning(self):
        """一覧の画面で変えた分は、次の朝から効く（朝ごとに読み直す）。"""
        runner, visited, _lines = self.runner([self.point(7, 900.0, 0.0)], self.GREEN)
        self.watching(runner)
        original = runner.to_morning

        def morning():
            if runner.mornings == 1:
                self.write([self.point(7, 900.0, 0.0), self.point(9, 500.0, 0.0)])
            return original()
        runner.to_morning = morning
        with mock.patch.object(RiftRoutes.RiftWatch, "show", lambda command, rift, pin=False: True):
            hit = runner.watch_for(mornings=5)
        self.assertEqual([visited, hit["id"], runner.mornings], [[], 9, 3])

    def test_watch_spots_are_read_too(self):
        """定点2か所に映らない地点（view）のために、その移動スポットでも地図を読む（同じ所は1回だけ・定点は読み直さない）。"""
        runner = RiftRoutes.FixedRunner(MenuWorld(), points=[entry(74, moves=None)], screen=MenuScreen(), log=lambda text: None)
        spots = []
        runner.travel = lambda spot: spots.append(spot) or True
        runner.read_view = lambda: []
        runner.read_rifts(more=["JUSTICE_DOJO", "HANSAM_HOUSE", "CAFE_TOTO"])
        self.assertEqual(spots, list(RiftRoutes.VIEW_SPOTS) + ["JUSTICE_DOJO", "HANSAM_HOUSE"])
        runner, _visited, _lines = self.runner([self.point(64, 500.0, 0.0, view="JUSTICE_DOJO")], self.GREEN)
        seen = []
        runner.read_rifts = lambda wanted=None, more=(): seen.append((sorted(wanted), list(more))) or runner.rifts
        with mock.patch.object(RiftRoutes.RiftWatch, "show", lambda command, rift, pin=False: True):
            runner.watch_for(mornings=2)
        self.assertEqual([seen, runner.watch_hit["id"]], [[([], ["JUSTICE_DOJO"])], 64])

    def test_watch_for_waits_for_mornings(self):
        """案内のコマンド: 止める地点のひずみが出るまで、朝にしては地図を読む（登録地点のためには読まない）。出たら地図で示して返す。"""
        shown = []
        with mock.patch.object(RiftRoutes.RiftWatch, "show", lambda command, rift, pin=False: shown.append(pin) or True):
            runner, visited, _lines = self.runner([self.point(9, 500.0, 0.0)], [])
            seen, mornings = [], [[], [], self.GREEN]
            runner.read_rifts = lambda wanted=None, more=(): seen.append((wanted, list(more))) or mornings.pop(0)
            hit = runner.watch_for(mornings=5, pin=True)
            self.assertEqual([hit["id"], runner.mornings, len(seen), shown, visited, seen[0]], [9, 3, 3, [True], [], (set(), [])])
            self.assertIn("#9", runner.reason)
            self.assertEqual(runner.world.inputs[-1], "neutral")
            runner, _visited, _lines = self.runner([self.point(9, 500.0, 0.0)], [])
            runner.read_rifts = lambda wanted=None, more=(): []
            self.assertIsNone(runner.watch_for(mornings=3))
            self.assertEqual([runner.mornings, runner.reason], [3, "朝3回の間、手で行く地点のひずみは出なかった"])
            runner, _visited, _lines = self.runner([self.point(9, 500.0, 0.0, stop=False)], [])
            self.assertIsNone(runner.watch_for(mornings=3))
            self.assertEqual([runner.mornings, runner.reason], [0, "止める手で行く地点が無い（一覧で全部外れている・届いて登録された）"])
            runner, _visited, _lines = self.runner([], [])
            Path(runner.watch_file).unlink()
            self.assertIsNone(runner.watch_for(mornings=3))
            self.assertEqual([runner.mornings, runner.reason], [0, "手で行く地点の一覧が無い"])
            runner, _visited, _lines = self.runner([self.point(64, 500.0, 0.0, view="JUSTICE_DOJO")], [])
            seen = []
            runner.read_rifts = lambda wanted=None, more=(): seen.append(list(more)) or []
            runner.watch_for(mornings=1, now=True)
            self.assertEqual([seen, runner.mornings], [[["JUSTICE_DOJO"]], 0], "定点に映らない地点の移動スポットでも読む。now なら、最初の1回は朝にしない")
            runner, _visited, _lines = self.runner([self.point(9, 500.0, 0.0)], [])        # つまずいた朝は数えずにやり直す。続けば止める
            runner.morning_kinds = [RiftRoutes.Conversation()] * RiftRoutes.PROBLEM_LIMIT
            recovered = []
            runner._recover = lambda: recovered.append(1)
            self.assertIsNone(runner.watch_for(mornings=2))
            self.assertEqual([runner.reason, len(recovered)], ["想定外の画面が{}回続いた".format(RiftRoutes.PROBLEM_LIMIT), RiftRoutes.PROBLEM_LIMIT - 1])
            runner, _visited, _lines = self.runner([self.point(9, 500.0, 0.0)], [])
            runner.should_stop = lambda: "停止の指示"
            self.assertIsNone(runner.watch_for(mornings=2))
            self.assertEqual(runner.reason, "停止の指示")
        self.assertEqual(shown, [True])

    def test_unknown_view_names_are_not_visited(self):
        """一覧の view が知らない名前（ゾーンの名前など）の時は、そこへは行かずに続ける（止める判定はする）。理由は1回だけ出す。"""
        runner = RiftRoutes.FixedRunner(MenuWorld(), points=[entry(74, moves=None)], screen=MenuScreen(), log=lambda text: None)
        spots = []
        runner.travel = lambda spot: spots.append(spot) or True
        runner.read_view = lambda: []
        runner.read_rifts(more=["WILD_ZONE_9", "JUSTICE_DOJO", "BATTLE_ZONE_1"])
        self.assertEqual(spots, list(RiftRoutes.VIEW_SPOTS) + ["JUSTICE_DOJO"], "read_rifts も知らない名前へは行かない")
        runner, visited, lines = self.runner([self.point(9, 500.0, 0.0, view="WILD_ZONE_9")], [])
        seen = []
        runner.read_rifts = lambda wanted=None, more=(): seen.append(list(more)) or runner.rifts
        self.assertIsNone(runner.watch_for(mornings=2))
        self.assertEqual([seen, visited, runner.reason], [[[], []], [], "朝2回の間、手で行く地点のひずみは出なかった"], "案内のコマンドも知らない名前へは行かない")
        self.assertEqual(len([t for t in lines if "使えない移動スポットがある（WILD_ZONE_9" in t]), 1, "理由は1回だけ")
        with mock.patch.object(RiftRoutes.RiftWatch, "show", lambda command, rift, pin=False: True):
            runner, visited, _lines = self.runner([self.point(9, 500.0, 0.0, view="WILD_ZONE_9")], self.GREEN)
            self.watching(runner).watch_for(mornings=2)
            self.assertEqual([visited, runner.watch_hit["id"]], [[], 9], "止める判定はする")

    def test_reached_points_do_not_stop(self):
        """登録データに入った地点（調査で届いた地点）では、一覧のチェックが残っていても止まらない。"""
        first = entry(1)
        with mock.patch.object(RiftRoutes.RiftWatch, "show", lambda command, rift, pin=False: self.fail("登録地点では止めない")):
            runner, _visited, _lines = self.runner([self.point(1, first["x"], first["y"])], [])
            runner.read_rifts = lambda wanted=None, more=(): runner.rifts
            self.assertIsNone(runner.watch_for(mornings=2))
            self.assertEqual([runner.mornings, runner.reason], [0, "止める手で行く地点が無い（一覧で全部外れている・届いて登録された）"])

    def test_watch_for_keeps_the_last_list_while_it_cannot_be_read(self):
        """案内のコマンド: 途中の朝で一覧を一時的に読めない時（書き換えの途中など）は、前に読めた一覧で続ける（理由は1回だけ出す）。"""
        with mock.patch.object(RiftRoutes.RiftWatch, "show", lambda command, rift, pin=False: True):
            runner, _visited, lines = self.runner([self.point(9, 500.0, 0.0)], [])
            mornings = [[], [], self.GREEN]

            def read(wanted=None, more=()):
                if len(mornings) == 3:
                    Path(runner.watch_file).write_text('{"points": [', encoding="utf-8")
                elif len(mornings) == 2:
                    Path(runner.watch_file).write_text(json.dumps({"points": [self.point(9, 500.0, 0.0)]}), encoding="utf-8-sig")
                return mornings.pop(0)
            runner.read_rifts = read
            hit = runner.watch_for(mornings=5)
        self.assertEqual([hit["id"], runner.mornings], [9, 3])
        self.assertEqual(len([t for t in lines if "手で行く地点の一覧を読めない" in t]), 1)

    def test_watch_for_goes_to_morning_after_a_trouble(self):
        """now で最初の回につまずいた（夜になっていた など）時は、次は朝にしてから読む（ベンチへ行かずに読み直し続けない）。"""
        runner, _visited, _lines = self.runner([self.point(9, 500.0, 0.0)], [])
        calls = []

        def read(wanted=None, more=()):
            calls.append(runner.mornings)
            if len(calls) == 1:
                raise RiftRoutes.NightFell()
            return []
        runner.read_rifts = read
        runner._recover = lambda: None
        self.assertIsNone(runner.watch_for(mornings=1, now=True))
        self.assertEqual([calls, runner.reason], [[0, 1], "朝1回の間、手で行く地点のひずみは出なかった"])

    def test_commands(self):
        from Commands.PythonCommands.Pokemon_Template.ZA import ZA_RiftRouteSample as route_sample
        from Commands.PythonCommands.Pokemon_Template.ZA import ZA_RiftWatchSample as watch_sample
        self.assertIn("手で行く地点", watch_sample.ZARiftWatchSample.NAME)
        text = Path(route_sample.__file__).read_text(encoding="utf-8")
        self.assertNotIn("watch", text, "固定移動のコマンドは変えない（手で行く地点は別のコマンド。12/3 ユーザー指定）")
        tour = (HERE / "fixed_tour.py").read_text(encoding="utf-8")
        self.assertNotIn("RiftWatch", tour, "巡回は手で行く地点の一覧を使わない（止まらない）")
        import inspect
        self.assertEqual([name for name in inspect.signature(RiftRoutes.FixedRunner.run).parameters if "watch" in name or name == "pin"], [], "固定移動の run に止める指定は無い")
        guide = Path(watch_sample.__file__).read_text(encoding="utf-8")
        self.assertIn("runner.watch_for(", guide)
        self.assertIn("RiftRoutes.load()", guide, "案内のコマンドは、登録データに入った地点を除く")
        self.assertIn('hasattr(runner, "watch_for")', guide, "古い部品のままなら、押さずに理由を出して終わる")

    def test_commands_with_an_old_riftroutes(self):
        """PokeCon が古い RiftRoutes（v67）を読み込んだままでも、固定移動のコマンドは今までどおり動き、案内のコマンドは押さずに理由を出して終わる。"""
        import contextlib
        import io
        from Commands.PythonCommands.Pokemon_Template.ZA import ZA_RiftRouteSample as route_sample
        from Commands.PythonCommands.Pokemon_Template.ZA import ZA_RiftWatchSample as watch_sample

        class OldRunner:                                  # v67 の FixedRunner の形（watch_for・watch_hit が無い）
            def __init__(self, console, points=None, should_stop=None, hours=None, log=print, screen=None):
                self.reason = "指定の朝の回数まで行った"

            def run(self, only=None, mornings=1, limit=None, order=None, on_result=None, confirmed_only=True):
                return [{"id": 3, "outcome": "donut_select"}]

            def ended_normally(self):
                return True

        class Command:
            finished = 0

            def finish(self):
                Command.finished += 1

        out = io.StringIO()
        with mock.patch.object(RiftRoutes, "FixedRunner", OldRunner), contextlib.redirect_stdout(out):
            route_sample.ZARiftRouteSample.do(Command())
            watch_sample.ZARiftWatchSample.do(Command())
        text = out.getvalue()
        self.assertIn("[ひずみ] 結果 #3 donut_select", text)
        self.assertIn("PokeCon を起動し直してから使ってください", text)
        self.assertNotIn("予定どおりには終わっていません", text)
        self.assertEqual(Command.finished, 2)

    def test_the_list_in_the_template(self):
        """入っている一覧: 番号が重ならず、座標は catalog と同じ、場所の画像がある。view は地図を読める移動スポット。"""
        data, why = RiftRoutes.RiftWatch.read()
        self.assertEqual(why, "")
        ids = [p["id"] for p in data["points"]]
        self.assertEqual(len(ids), len(set(ids)))
        catalog = json.loads((HERE / "data" / "catalog.json").read_text(encoding="utf-8"))["points"]
        folder = Path(RiftRoutes.RiftWatch.watch_path()).parent
        for point in data["points"]:
            self.assertLessEqual(math.hypot(point["x"] - catalog[point["id"]]["dx"], point["y"] - catalog[point["id"]]["dy"]), 0.1, point["id"])
            self.assertTrue((folder / point["image"]).exists(), point["id"])
            self.assertIn(point.get("view", "JUSTICE_DOJO"), ("JUSTICE_DOJO", "HANSAM_HOUSE"), point["id"])

    def test_discarded_points_do_not_stop(self):
        """敵に見つかる箇所（危険な範囲の #53・58・59・64）は破棄。出ても止めない（F107・12/3 ユーザー「敵に見つかる箇所は破棄でよい」）。"""
        data, why = RiftRoutes.RiftWatch.read()
        self.assertEqual(why, "")
        stops = {point["id"] for point in RiftRoutes.RiftWatch.active(data["points"])}
        for index in (53, 58, 59, 64, 95):
            self.assertNotIn(index, stops)
        groups = {point["id"]: point.get("group") for point in data["points"]}
        self.assertEqual([groups[index] for index in (53, 58, 59, 64)], ["破棄"] * 4)

    def test_points_inside_zones_do_not_stop(self):
        """ゾーンの境の地点のうち、ゾーン内として外した所（F113・12/4 ユーザー「今の場所はゾーン内」→「6か所とも外す」）は、出ても止めない。
        一覧にあるのは #86・114・128・139・151 の5か所（#119 は巡回が試していたので一覧に無い）。"""
        data, why = RiftRoutes.RiftWatch.read()
        self.assertEqual(why, "")
        stops = {point["id"] for point in RiftRoutes.RiftWatch.active(data["points"])}
        groups = {point["id"]: point.get("group") for point in data["points"]}
        for index in (86, 114, 119, 128, 139, 151):
            self.assertNotIn(index, stops)
        self.assertEqual([groups.get(index) for index in (86, 114, 128, 139, 151)], ["ゾーン内"] * 5)
        self.assertNotIn(119, groups)


if __name__ == "__main__":
    unittest.main(verbosity=1)
