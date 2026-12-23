"""差し替え録画（PokeCon の「操作記録」）の取り込み、編集リスト（composition.json）、再生確認の依頼と結果。

元録画は書き換えない。composition.json には「元録画のこの区間 → 差し替え録画のこの区間」だけを書く。
差し替えが再生確認で続けて 3 回通ったら、その差し替えを「採用」にし、場面を「実機安定」にする。
"""
import datetime
import glob
import json
import os
import uuid

from workbook import FileLock, load_json, now, write_json_atomic

COMP_SCHEMA = "ai_collab_composition/1"
FORBIDDEN_BUTTONS = {"HOME", "CAPTURE"}
STABLE_RUNS = 3


class RecordingSession(object):
    """操作記録のフォルダー（session.json・inputs.jsonl・動画）。"""

    def __init__(self, path):
        self.path = os.path.abspath(path)
        self.meta = load_json(os.path.join(self.path, "session.json"), {}) or {}
        self.inputs_path = os.path.join(self.path, "inputs.jsonl")
        if not os.path.exists(self.inputs_path):
            raise IOError("inputs.jsonl がありません（操作記録の「完了・結合」の後のフォルダーを選んでください）: %s" % self.path)
        self.video_path = self._find_video()

    def _find_video(self):
        preferred = os.path.join(self.path, "recording_clean.mp4")
        if os.path.exists(preferred):
            return preferred
        for value in (self.meta.get("outputs") or {}).values():
            if isinstance(value, str) and value.lower().endswith((".mp4", ".avi")) and "overlay" not in value.lower():
                full = value if os.path.isabs(value) else os.path.join(self.path, value)
                if os.path.exists(full):
                    return full
        videos = [p for p in glob.glob(os.path.join(self.path, "*.mp4")) if "overlay" not in os.path.basename(p).lower()]
        return sorted(videos)[0] if videos else None

    @property
    def session_id(self):
        return self.meta.get("session_id") or os.path.basename(self.path)

    @property
    def duration(self):
        value = self.meta.get("active_duration")
        if value:
            return float(value)
        last = 0.0
        for p in self._read():
            last = p["time"]
        return last

    def _read(self):
        with open(self.inputs_path, encoding="utf-8") as f:
            for line in f:
                p = json.loads(line)
                if p.get("kind") == "input":
                    yield {"time": float(p["time"]), "buttons": list(p.get("buttons") or []),
                           "hat": p.get("hat") or "CENTER", "left_stick": p.get("left_stick"),
                           "right_stick": p.get("right_stick")}

    def packets(self, t0, t1):
        """[t0, t1] の入力を、t0 からの相対時刻の状態の列にする（t0 の時点で押されていた状態を先頭に入れる）。
        HOME / CAPTURE は取り除く。"""
        out, before = [], None
        for p in self._read():
            if p["time"] < t0:
                before = p
                continue
            if p["time"] > t1:
                break
            out.append(p)
        if before is not None and (not out or out[0]["time"] > t0):
            out.insert(0, dict(before, time=t0))
        result = []
        for p in out:
            buttons = [b for b in p["buttons"] if b not in FORBIDDEN_BUTTONS]
            result.append({"t": round(p["time"] - t0, 4), "buttons": buttons, "hat": p["hat"],
                           "left_stick": p["left_stick"], "right_stick": p["right_stick"]})
        return result


# ---- composition.json
def composition_path(ws):
    return os.path.join(ws.dir, "composition.json")


def load_composition(ws):
    data = load_json(composition_path(ws), None) or {"schema": COMP_SCHEMA, "base": None, "patches": {}}
    data.setdefault("patches", {})
    return data


def _update_composition(ws, fn):
    with FileLock(composition_path(ws) + ".lock"):
        data = load_composition(ws)
        if not data.get("base"):
            data["base"] = {"video": ws.video_path(), "recording": ws.coverage.get("recording")}
        result = fn(data)
        write_json_atomic(composition_path(ws), data)
    return result


def patches_for(ws, scene):
    data = load_composition(ws)
    return [p for p in data["patches"].values() if p.get("scene_key") == scene["key"]]


def get_patch(ws, pid):
    patch = load_composition(ws)["patches"].get(pid)
    if patch is None:
        raise KeyError("差し替えが見つかりません: %s" % pid)
    return patch


def add_patch(ws, scene_ref, session_dir, base_range=None, patch_range=None, by="user", note=None):
    scene = ws.resolve(scene_ref)
    session = RecordingSession(session_dir)
    base_range = [float(x) for x in (base_range or (scene["start"], scene["end"]))]
    patch_range = [float(x) for x in (patch_range or (0.0, session.duration))]

    def fn(data):
        pid = "p%d" % (1 + max([int(k[1:]) for k in data["patches"] if k[1:].isdigit()] or [0]))
        data["patches"][pid] = {
            "id": pid, "scene_key": scene["key"], "scene_id": scene["id"], "status": "確認待ち",
            "base_range": base_range, "patch": {"session": session.path, "session_id": session.session_id,
                                                "video": session.video_path, "range": patch_range},
            "created_at": now(), "by": by, "note": note, "replays": []}
        return pid
    pid = _update_composition(ws, fn)
    ws._update(scene, lambda e: e["patches"].append(pid) if pid not in e["patches"] else None)
    return pid


def set_ranges(ws, pid, base_range=None, patch_range=None):
    def fn(data):
        patch = data["patches"].get(pid)
        if patch is None:
            raise KeyError("差し替えが見つかりません: %s" % pid)
        if base_range is not None:
            patch["base_range"] = [float(x) for x in base_range]
        if patch_range is not None:
            patch["patch"]["range"] = [float(x) for x in patch_range]
        patch["status"] = "確認待ち"
        patch["replays"] = []  # 区間を変えたら再生確認はやり直し
    _update_composition(ws, fn)


def record_replay(ws, pid, result, by="ai"):
    """再生確認の結果を差し替えと場面の試行に記録する。続けて 3 回通ったら採用・実機安定。変えた状態を返す。"""
    ok = bool(result.get("ok"))

    def fn(data):
        patch = data["patches"][pid]
        patch["replays"].append({"at": now(), "ok": ok, "status": result.get("status"),
                                 "start_score": result.get("start_score"), "end_score": result.get("end_score"),
                                 "result": result.get("result_path")})
        streak = 0
        for r in reversed(patch["replays"]):
            if not r["ok"]:
                break
            streak += 1
        if streak >= STABLE_RUNS:
            patch["status"] = "採用"
        elif not ok:
            patch["status"] = "確認待ち"
        return patch
    patch = _update_composition(ws, fn)
    note = "差し替え %s の再生確認: %s（開始 %s・終わり %s）" % (
        pid, result.get("status"), _fmt(result.get("start_score")), _fmt(result.get("end_score")))
    ws.add_attempt(patch["scene_key"], "ok" if ok else "fail", by=by, packet=result.get("result_path"), note=note)
    if patch["status"] == "採用":
        ws.set_fields(patch["scene_key"], by="auto", status="実機安定")
        return "採用"
    return None


def _fmt(value):
    return "-" if value is None else "%.2f" % value


# ---- 再生確認の依頼
def build_replay_request(ws, plugin, pid, request_path, threshold=None, end_wait=5.0):
    """差し替えの入力と、開始・終わりの参照コマ（差し替え録画から）を書いた依頼ファイルを作る。"""
    from frames import VideoReader, write_jpeg
    patch = get_patch(ws, pid)
    session = RecordingSession(patch["patch"]["session"])
    p0, p1 = patch["patch"]["range"]
    request_id = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    result_dir = os.path.join(ws.packets_dir, "replays", pid, request_id)
    os.makedirs(result_dir, exist_ok=True)
    if not session.video_path:
        raise IOError("差し替え録画の動画がありません: %s" % session.path)
    reader = VideoReader(session.video_path)
    try:
        start = reader.frame_at(p0 + 0.05)
        end = reader.frame_at(max(p0, p1 - 0.05))
    finally:
        reader.close()
    if start is None or end is None:
        raise IOError("差し替え録画から参照コマを取れません: %s" % session.video_path)
    write_jpeg(os.path.join(result_dir, "start_ref.jpg"), start, quality=92)
    write_jpeg(os.path.join(result_dir, "end_ref.jpg"), end, quality=92)
    packets = session.packets(p0, p1)
    threshold = float(threshold if threshold is not None else ws.config.get("replay_threshold", 0.8))
    request = {"schema": "ai_collab_replay_request/1", "request_id": request_id, "patch_id": pid,
               "scene_key": patch["scene_key"], "created_at": now(), "packets": packets,
               "duration": round(p1 - p0, 3), "start_ref": os.path.join(result_dir, "start_ref.jpg"),
               "end_ref": os.path.join(result_dir, "end_ref.jpg"), "region": plugin.compare_region(),
               "threshold": threshold, "end_wait": float(end_wait), "result_dir": result_dir}
    os.makedirs(os.path.dirname(request_path), exist_ok=True)
    write_json_atomic(request_path, request)
    return request
