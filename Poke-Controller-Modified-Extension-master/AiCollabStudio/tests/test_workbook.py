import json
import os
import shutil
import tempfile
import unittest

from helpers import SCENES, make_workspace

import workbook as wb


class WorkbookTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ws = make_workspace(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_keys_and_groups(self):
        self.assertEqual([sc["key"] for sc in self.ws.scenes], ["start", "auto_1_STORY_001_040000", "blank@70.0"])
        self.assertEqual([sc["group"] for sc in self.ws.scenes], ["1_STORY", "1_STORY", "2_STORY"])
        self.assertEqual(self.ws.resolve("3")["id"], "S003")
        self.assertEqual(self.ws.resolve("auto_1_STORY_001_040000")["id"], "S002")

    def test_set_fields_keeps_history_and_checks_status(self):
        self.ws.set_fields("S003", by="ai", status="方針あり", policy="押し込みで")
        e = self.ws.entry(self.ws.resolve("S003"))
        self.assertEqual((e["status"], e["policy"]), ("方針あり", "押し込みで"))
        self.assertEqual([h["field"] for h in e["history"]], ["status", "policy"])
        with self.assertRaises(ValueError):
            self.ws.set_fields("S003", status="完了")

    def test_attempt_limit_moves_to_user_recording(self):
        self.assertIsNone(self.ws.add_attempt("S003", "fail"))
        self.assertIsNone(self.ws.add_attempt("S003", "fail"))
        self.assertEqual(self.ws.add_attempt("S003", "fail"), "要ユーザー録画")
        self.assertEqual(self.ws.status(self.ws.resolve("S003")), "要ユーザー録画")

    def test_ok_resets_failure_streak(self):
        for result in ("fail", "fail", "ok", "fail", "fail"):
            self.assertIsNone(self.ws.add_attempt("S001", result))
        self.assertEqual(self.ws.status(self.ws.resolve("S001")), "未分析")

    def test_records_follow_key_after_rebuild(self):
        self.ws.add_note("S003", "台の角で止まる")
        rebuilt = json.loads(json.dumps(SCENES))
        for i, sc in enumerate(rebuilt):
            sc["id"] = "S%03d" % (i + 10)
        rebuilt = rebuilt[1:]  # 最初の場面は消える
        self.ws.write_coverage({"scenes": rebuilt})
        self.ws.add_note("S011", "保存の後")
        self.ws.write_coverage({"scenes": rebuilt[1:]})  # 保存の場面も消える
        moved = self.ws.resolve("blank@70.0")
        self.assertEqual(moved["id"], "S012")
        self.assertEqual(self.ws.entry(moved)["notes"][0]["text"], "台の角で止まる")
        self.assertEqual(self.ws.orphans(), ["auto_1_STORY_001_040000"])
        self.assertTrue(os.path.exists(os.path.join(self.tmp, "coverage.prev.json")))

    def test_two_writers_do_not_overwrite_each_other(self):
        other = wb.Workspace(self.tmp)
        self.ws.add_note("S001", "GUI から")
        other.add_note("S003", "CLI から")
        fresh = wb.Workspace(self.tmp)
        self.assertEqual(fresh.entry(fresh.resolve("S001"))["notes"][0]["text"], "GUI から")
        self.assertEqual(fresh.entry(fresh.resolve("S003"))["notes"][0]["text"], "CLI から")
        self.assertTrue(self.ws.book_changed_on_disk())
        self.assertFalse(os.path.exists(self.ws.lock_path))

    def test_filters_and_neighbor(self):
        self.assertEqual([sc["id"] for sc in self.ws.filtered(colors=["red", "yellow"])], ["S001", "S003"])
        self.assertEqual(self.ws.neighbor(None, 1, colors=["red", "yellow"])["id"], "S001")
        self.assertEqual(self.ws.neighbor("S001", 1, colors=["red", "yellow"])["id"], "S003")
        self.assertEqual(self.ws.neighbor("S003", -1, colors=["red", "yellow"])["id"], "S001")
        self.assertIsNone(self.ws.neighbor("S003", 1, colors=["red"]))
        self.assertEqual(self.ws.neighbor(None, -1)["id"], "S003")
        self.ws.set_fields("S001", status="実機安定")
        self.assertEqual([sc["id"] for sc in self.ws.filtered(statuses=["未完了"])], ["S002", "S003"])
        self.assertEqual([sc["id"] for sc in self.ws.filtered(group="2_STORY")], ["S003"])
        self.assertEqual([sc["id"] for sc in self.ws.filtered(text="折れ")], ["S003"])

    def test_questions_and_report(self):
        qid = self.ws.ask("S003", "どこで曲がる？", frames=[100.5])
        self.assertEqual(qid, "q1")
        self.assertEqual(self.ws.report()["unanswered"], [("S003", "q1", "どこで曲がる？")])
        self.ws.answer("S003", "q1", "台の北の角")
        report = self.ws.report()
        self.assertEqual(report["unanswered"], [])
        self.assertEqual(report["table"]["red"]["未分析"], 1)
        with self.assertRaises(KeyError):
            self.ws.answer("S003", "q9", "x")


if __name__ == "__main__":
    unittest.main()
