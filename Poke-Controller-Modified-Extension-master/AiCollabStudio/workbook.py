"""作業フォルダー（collab.json・coverage.json・workbook.json）の読み書き。

- coverage.json: 差し込みが作る場面の一覧（作り直してよい。人も AI も手で書かない）
- workbook.json: 人と AI が書く、場面ごとの状態・方針・メモ・質問・試行
場面は「安定キー」で結びつけるので、coverage を作り直しても workbook の記録は残る。
書き込みは毎回「最新を読み直す → その場面だけ変える → 一時ファイルから置き換え」で、
GUI と CLI が同時に別の場面を書いても消し合わない。
"""
import datetime
import json
import os
import time

STATUS_LEVELS = ["未分析", "方針あり", "実装済み", "オフライン確認", "実機1回", "実機安定", "要ユーザー録画"]
COLORS = ("green", "yellow", "red")
COLOR_NAMES = {"green": "緑", "yellow": "黄", "red": "赤"}
BOOK_SCHEMA = "ai_collab_workbook/1"


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def load_json(path, default=None):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_json_atomic(path, data):
    tmp = "%s.tmp%d" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:  # Windows で読み込み中だと置き換えに失敗することがある
            time.sleep(0.05 * (i + 1))
    os.replace(tmp, path)


class FileLock(object):
    def __init__(self, path, timeout=10.0, stale=30.0):
        self.path, self.timeout, self.stale = path, timeout, stale

    def __enter__(self):
        deadline = time.time() + self.timeout
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                os.write(fd, str(os.getpid()).encode("ascii"))
                os.close(fd)
                return self
            except FileExistsError:
                try:
                    if time.time() - os.path.getmtime(self.path) > self.stale:
                        os.remove(self.path)
                        continue
                except OSError:
                    pass
                if time.time() > deadline:
                    raise TimeoutError("workbook のロックが取れません: %s" % self.path)
                time.sleep(0.05)

    def __exit__(self, *exc):
        try:
            os.remove(self.path)
        except OSError:
            pass


def scene_key(scene):
    if scene.get("key"):
        return scene["key"]
    boundary = scene.get("boundary")
    if boundary == "autosave" and (scene.get("restart") or {}).get("key"):
        return scene["restart"]["key"]
    if boundary == "start":
        return "start"
    return "%s@%.1f" % (boundary or "scene", float(scene.get("start", 0.0)))


def scene_group(scene):
    if scene.get("group"):
        return scene["group"]
    steps = scene.get("legacy_steps") or []
    return steps[0].rsplit("_", 1)[0] if steps else ""


def new_entry():
    return {"status": STATUS_LEVELS[0], "policy": "", "notes": [], "questions": [], "attempts": [],
            "patches": [], "history": [], "updated_at": None}


class Workspace(object):
    def __init__(self, path):
        self.dir = os.path.abspath(path)
        self.config_path = os.path.join(self.dir, "collab.json")
        self.config = load_json(self.config_path, {}) or {}
        self.coverage_path = os.path.join(self.dir, "coverage.json")
        self.workbook_path = os.path.join(self.dir, "workbook.json")
        self.lock_path = self.workbook_path + ".lock"
        self.packets_dir = os.path.join(self.dir, "packets")
        self.attempt_limit = int(self.config.get("attempt_limit", 3))
        self.reload()

    # ---- 読み込み
    def reload(self):
        self.coverage = load_json(self.coverage_path, {"scenes": []}) or {"scenes": []}
        self.scenes = self.coverage.get("scenes", [])
        seen = {}
        for sc in self.scenes:
            key = scene_key(sc)
            if key in seen:
                seen[key] += 1
                key = "%s#%d" % (key, seen[key])
            else:
                seen[key] = 1
            sc["key"] = key
            sc.setdefault("group", scene_group(sc))
        self.by_id = {sc["id"]: sc for sc in self.scenes}
        self.by_key = {sc["key"]: sc for sc in self.scenes}
        self.reload_book()

    def reload_book(self):
        self.book = load_json(self.workbook_path, None) or {"schema": BOOK_SCHEMA, "scenes": {}}
        self.book.setdefault("scenes", {})
        self.book_mtime = os.path.getmtime(self.workbook_path) if os.path.exists(self.workbook_path) else 0.0

    def book_changed_on_disk(self):
        mtime = os.path.getmtime(self.workbook_path) if os.path.exists(self.workbook_path) else 0.0
        return mtime != self.book_mtime

    def video_path(self):
        return self.config.get("video") or self.coverage.get("video")

    def entry(self, scene):
        e = new_entry()
        e.update(self.book["scenes"].get(scene["key"], {}))
        return e

    def status(self, scene):
        return self.entry(scene)["status"]

    def resolve(self, ref):
        ref = str(ref).strip()
        if ref in self.by_id:
            return self.by_id[ref]
        if ref in self.by_key:
            return self.by_key[ref]
        if ref.isdigit() and ("S%03d" % int(ref)) in self.by_id:
            return self.by_id["S%03d" % int(ref)]
        raise KeyError("場面が見つかりません: %s" % ref)

    def groups(self):
        out = []
        for sc in self.scenes:
            if sc["group"] not in out:
                out.append(sc["group"])
        return out

    def matches(self, scene, colors=None, statuses=None, group=None, text=None):
        if colors and scene.get("prediction") not in colors:
            return False
        e = self.entry(scene)
        if statuses:
            if "未完了" in statuses:
                if e["status"] == "実機安定":
                    return False
            elif e["status"] not in statuses:
                return False
        if group and scene["group"] != group:
            return False
        if text:
            hay = " ".join([scene["id"], scene["key"], " ".join(scene.get("legacy_steps") or []), e["policy"]] +
                           [g.get("reason", "") for g in scene.get("segments", [])] +
                           [n.get("text", "") for n in e["notes"]])
            if text.lower() not in hay.lower():
                return False
        return True

    def filtered(self, **filters):
        return [sc for sc in self.scenes if self.matches(sc, **filters)]

    def neighbor(self, ref, direction=1, **filters):
        """ref の次（direction=1）／前（-1）の、条件に合う場面。ref が None なら最初（最後）。"""
        order = self.scenes if direction > 0 else list(reversed(self.scenes))
        passed = ref is None
        current = self.resolve(ref)["id"] if ref is not None else None
        for sc in order:
            if not passed:
                passed = sc["id"] == current
                continue
            if self.matches(sc, **filters):
                return sc
        return None

    def orphans(self):
        return sorted(k for k in self.book["scenes"] if k not in self.by_key)

    def unanswered(self):
        out = []
        for sc in self.scenes:
            for q in self.entry(sc)["questions"]:
                if not q.get("answer"):
                    out.append((sc, q))
        return out

    def report(self):
        table = {c: {s: 0 for s in STATUS_LEVELS} for c in COLORS}
        for sc in self.scenes:
            table[sc.get("prediction", "green")][self.status(sc)] += 1
        need_rec = [sc["id"] for sc in self.scenes if self.status(sc) == "要ユーザー録画"]
        return {"scenes": len(self.scenes), "table": table, "need_recording": need_rec,
                "unanswered": [(sc["id"], q["id"], q["text"]) for sc, q in self.unanswered()],
                "orphans": self.orphans()}

    # ---- 書き込み（毎回最新を読み直し、その場面だけ変える）
    def _update(self, scene, fn):
        with FileLock(self.lock_path):
            book = load_json(self.workbook_path, None) or {"schema": BOOK_SCHEMA, "scenes": {}}
            book.setdefault("scenes", {})
            e = new_entry()
            e.update(book["scenes"].get(scene["key"], {}))
            result = fn(e)
            e["updated_at"] = now()
            e["scene_id"] = scene["id"]
            book["scenes"][scene["key"]] = e
            write_json_atomic(self.workbook_path, book)
        self.reload_book()
        return result

    def set_fields(self, ref, by="user", status=None, policy=None):
        scene = self.resolve(ref)
        if status is not None and status not in STATUS_LEVELS:
            raise ValueError("状態は %s のどれか: %s" % ("・".join(STATUS_LEVELS), status))

        def fn(e):
            for field, value in (("status", status), ("policy", policy)):
                if value is not None and e[field] != value:
                    e["history"].append({"at": now(), "by": by, "field": field, "before": e[field]})
                    e[field] = value
        self._update(scene, fn)

    def add_note(self, ref, text, by="user"):
        self._update(self.resolve(ref), lambda e: e["notes"].append({"at": now(), "by": by, "text": text}))

    def ask(self, ref, text, by="ai", frames=()):
        def fn(e):
            qid = "q%d" % (len(e["questions"]) + 1)
            e["questions"].append({"id": qid, "at": now(), "by": by, "text": text,
                                   "frames": [float(t) for t in frames], "answer": None})
            return qid
        return self._update(self.resolve(ref), fn)

    def answer(self, ref, qid, text, by="user"):
        def fn(e):
            for q in e["questions"]:
                if q["id"] == qid:
                    q["answer"] = text
                    q["answered_at"] = now()
                    q["answered_by"] = by
                    return True
            raise KeyError("質問が見つかりません: %s" % qid)
        return self._update(self.resolve(ref), fn)

    def add_attempt(self, ref, result, by="ai", packet=None, note=None):
        """試行を記録。続けて失敗した回数が上限に届いたら「要ユーザー録画」にする（変えた状態を返す）。"""
        if result not in ("ok", "fail"):
            raise ValueError("result は ok か fail")
        limit = self.attempt_limit

        def fn(e):
            e["attempts"].append({"at": now(), "by": by, "result": result, "packet": packet, "note": note})
            streak = 0
            for a in reversed(e["attempts"]):
                if a["result"] != "fail":
                    break
                streak += 1
            if result == "fail" and streak >= limit and e["status"] not in ("実機安定", "要ユーザー録画"):
                e["history"].append({"at": now(), "by": "auto", "field": "status", "before": e["status"],
                                     "reason": "AI の試行が %d 回続けて失敗" % streak})
                e["status"] = "要ユーザー録画"
                return e["status"]
            return None
        return self._update(self.resolve(ref), fn)

    def write_coverage(self, data):
        if os.path.exists(self.coverage_path):
            os.replace(self.coverage_path, os.path.join(self.dir, "coverage.prev.json"))
        write_json_atomic(self.coverage_path, data)
        self.reload()


def seg_text(g):
    return "%7.1f-%7.1f %-8s %-6s %s" % (g["start"], g["end"], g["kind"], g["prediction"], g["reason"])
