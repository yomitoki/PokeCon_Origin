#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""画像検知の「余裕」（一致度と閾値の差）を Commands 実行中に集計する。

判定には関与しない。呼び出し側は record() に結果を渡すだけで、失敗しても検知は続く。

- 一致が続いた区間ごとに最高の一致度を取り、閾値との差が小さい区間を「ぎりぎり一致」と数える。
  表示の出始め・消え際は一致度が閾値を横切るので、1 回ごとの最小値ではなく区間の最高値で見る。
- 不一致のまま終わった区間（その後に一致へ変わらなかった）の最高値が閾値のすぐ下なら
  「惜しい不一致」と数える。画面には出ていたのに拾えなかった可能性がある。
- 集計は SerialController/DetectionMargin/margin_<開始日>_<pid>.json に保存する。
  30 日より古い自分のファイルは起動時に消す。
- 環境変数 POKECON_DETECTION_MARGIN=0 で記録を止める。

一覧: .venv314\\Scripts\\python.exe SerialController\\DetectionMarginLog.py --days 7
"""
from __future__ import annotations

import argparse
import atexit
import datetime
import glob
import json
import math
import os
import sys
import threading
import time

BAND = 0.03            # 閾値との差がこれ未満なら「ぎりぎり」「惜しい」
RUN_GAP_SECONDS = 2.0  # 同じ画像の確認がこれ以上空いたら別の区間として扱う
FLUSH_SECONDS = 30.0
KEEP_DAYS = 30
FILE_PREFIX = "margin_"


def default_directory():
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "DetectionMargin")


def enabled():
    return os.environ.get("POKECON_DETECTION_MARGIN", "1").strip().lower() not in (
        "0", "off", "false", "no")


def _new_entry(command, name, template):
    return {
        "command": command, "name": name, "template": template,
        "threshold": None, "checks": 0, "hits": 0,
        "hit_runs": 0, "weak_hit_runs": 0, "min_hit_margin": None,
        "miss_runs": 0, "near_miss_runs": 0, "min_miss_margin": None,
        "first_time": None, "last_time": None,
        # 進行中の区間（保存時は _folded で集計へ畳み込む）
        "_matched": None, "_margin": None,
    }


def _close_run(entry, followed_by_hit):
    matched, margin = entry["_matched"], entry["_margin"]
    entry["_matched"] = entry["_margin"] = None
    if matched is None or margin is None:
        return
    if matched:
        entry["hit_runs"] += 1
        if margin < BAND:
            entry["weak_hit_runs"] += 1
        if entry["min_hit_margin"] is None or margin < entry["min_hit_margin"]:
            entry["min_hit_margin"] = margin
    elif not followed_by_hit:
        # 一致へ変わった直前の不一致は表示の出始めなので数えない
        entry["miss_runs"] += 1
        if margin < BAND:
            entry["near_miss_runs"] += 1
        if entry["min_miss_margin"] is None or margin < entry["min_miss_margin"]:
            entry["min_miss_margin"] = margin


def _folded(entry):
    copy = dict(entry)
    _close_run(copy, followed_by_hit=False)
    return {key: value for key, value in copy.items() if not key.startswith("_")}


class MarginRecorder:
    def __init__(self, directory=None, flush_seconds=FLUSH_SECONDS, clock=time.time):
        self.directory = directory or default_directory()
        self.flush_seconds = float(flush_seconds)
        self._clock = clock
        self._lock = threading.Lock()
        self._entries = {}
        self._dirty = False
        self._started = clock()
        self._last_flush = self._started
        self._writing = False
        self.path = os.path.join(self.directory, "{}{}_{}.json".format(
            FILE_PREFIX, datetime.datetime.fromtimestamp(self._started).strftime("%Y%m%d"),
            os.getpid()))

    def record(self, command, name, template, score, threshold, matched):
        try:
            score, threshold = float(score), float(threshold)
        except (TypeError, ValueError):
            return
        if not (math.isfinite(score) and math.isfinite(threshold)):
            return
        matched = bool(matched)
        # 一致なら閾値より上の幅、不一致なら下の幅（どちらも大きいほど余裕がある）
        margin = (score - threshold) if matched else (threshold - score)
        now = self._clock()
        key = (str(command), str(name), str(template))
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = self._entries[key] = _new_entry(*key)
                entry["first_time"] = now
            if entry["_matched"] is not None:
                if now - entry["last_time"] >= RUN_GAP_SECONDS:
                    _close_run(entry, followed_by_hit=False)
                elif entry["_matched"] != matched:
                    _close_run(entry, followed_by_hit=matched)
            if entry["_matched"] is None:
                entry["_matched"], entry["_margin"] = matched, margin
            elif matched:
                entry["_margin"] = max(entry["_margin"], margin)   # 区間の最高の一致度
            else:
                entry["_margin"] = min(entry["_margin"], margin)   # 閾値に最も近づいた値
            entry["checks"] += 1
            entry["hits"] += 1 if matched else 0
            entry["threshold"] = threshold
            entry["last_time"] = now
            self._dirty = True
            due = (now - self._last_flush >= self.flush_seconds) and not self._writing
            if due:
                self._writing = True
                self._last_flush = now
        if due:
            # Commands のスレッドを止めないよう、書き込みは別スレッドで行う
            threading.Thread(target=self._flush_async, name="DetectionMarginFlush",
                             daemon=True).start()

    def snapshot(self):
        with self._lock:
            entries = [_folded(entry) for entry in self._entries.values()]
        return {"schema_version": 1, "pid": os.getpid(), "band": BAND,
                "started": self._started, "updated": self._clock(), "entries": entries}

    def _flush_async(self):
        try:
            self.flush()
        finally:
            self._writing = False

    def flush(self):
        with self._lock:
            if not self._dirty:
                return False
            self._dirty = False
        data = self.snapshot()
        try:
            os.makedirs(self.directory, exist_ok=True)
            temporary = self.path + ".writing"
            with open(temporary, "w", encoding="utf-8") as stream:
                json.dump(data, stream, ensure_ascii=False)
            os.replace(temporary, self.path)
        except OSError:
            return False
        return True


def prune_old_files(directory, keep_days=KEEP_DAYS, now=None):
    """自分が作った margin_*.json のうち、古いものだけを消す。"""
    limit = (time.time() if now is None else now) - keep_days * 86400.0
    removed = []
    for path in glob.glob(os.path.join(directory, FILE_PREFIX + "*.json")):
        try:
            if os.path.getmtime(path) < limit:
                os.remove(path)
                removed.append(path)
        except OSError:
            continue
    return removed


_recorder = None
_recorder_lock = threading.Lock()


def recorder():
    global _recorder
    if _recorder is None:
        with _recorder_lock:
            if _recorder is None:
                created = MarginRecorder()
                prune_old_files(created.directory)
                atexit.register(created.flush)
                _recorder = created
    return _recorder


def _started_by_test_runner():
    """unittest / pytest から起動されたか。テストの検知を本番の記録に混ぜないため。"""
    main = sys.modules.get("__main__")
    path = str(getattr(main, "__file__", "") or "").replace("\\", "/").lower()
    return ("/unittest/" in path or "pytest" in path
            or os.path.basename(path).startswith("test_"))


def record(command, name, template, score, threshold, matched):
    """検知 1 回分を記録する。例外は外へ出さない。"""
    if not enabled():
        return
    try:
        if _recorder is None and _started_by_test_runner():
            return
        command_name = command if isinstance(command, str) else type(command).__name__
        recorder().record(command_name, name, template, score, threshold, matched)
    except Exception:
        pass


def flush():
    if _recorder is not None:
        _recorder.flush()


# ---- 一覧 ----

def load_entries(directory, days=7, now=None):
    limit = (time.time() if now is None else now) - float(days) * 86400.0
    merged = {}
    for path in sorted(glob.glob(os.path.join(directory, FILE_PREFIX + "*.json"))):
        try:
            with open(path, "r", encoding="utf-8") as stream:
                data = json.load(stream)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or float(data.get("updated") or 0) < limit:
            continue
        for row in data.get("entries") or []:
            key = (row.get("command"), row.get("name"), row.get("template"))
            total = merged.get(key)
            if total is None:
                merged[key] = dict(row)
                continue
            for field in ("checks", "hits", "hit_runs", "weak_hit_runs",
                          "miss_runs", "near_miss_runs"):
                total[field] = int(total.get(field) or 0) + int(row.get(field) or 0)
            for field in ("min_hit_margin", "min_miss_margin"):
                values = [value for value in (total.get(field), row.get(field)) if value is not None]
                total[field] = min(values) if values else None
            if (row.get("last_time") or 0) >= (total.get("last_time") or 0):
                total["threshold"], total["last_time"] = row.get("threshold"), row.get("last_time")
    return list(merged.values())


def risky_entries(entries, band=BAND):
    """余裕が band 未満の画像を、余裕の小さい順に返す。"""
    rows = []
    for entry in entries:
        margins = [value for value in (entry.get("min_hit_margin"), entry.get("min_miss_margin"))
                   if value is not None]
        if margins and min(margins) < band:
            rows.append((min(margins), entry))
    return [entry for _, entry in sorted(rows, key=lambda row: row[0])]


def format_report(entries, band=BAND, limit=50):
    risky = risky_entries(entries, band)
    lines = ["記録された画像 {} 件 / 余裕 {:.3f} 未満 {} 件".format(len(entries), band, len(risky))]
    if not risky:
        return "\n".join(lines)
    lines.append("一致の余裕=一致区間の最高値-閾値の最小 / 不一致の余裕=閾値-不一致区間の最高値の最小")
    lines.append("{:>8} {:>8} {:>6} {:>10} {:>10}  {}".format(
        "一致余裕", "不一致余裕", "閾値", "ぎりぎり", "惜しい", "画像"))

    def number(value):
        return "-" if value is None else "{:.3f}".format(value)

    for entry in risky[:limit] if limit > 0 else risky:
        lines.append("{:>8} {:>8} {:>6} {:>10} {:>10}  [{}] {}{}".format(
            number(entry.get("min_hit_margin")), number(entry.get("min_miss_margin")),
            number(entry.get("threshold")),
            "{}/{}".format(entry.get("weak_hit_runs") or 0, entry.get("hit_runs") or 0),
            "{}/{}".format(entry.get("near_miss_runs") or 0, entry.get("miss_runs") or 0),
            entry.get("command"), entry.get("name"),
            "" if entry.get("template") in (None, "", entry.get("name"))
            else " ({})".format(os.path.basename(str(entry.get("template"))))))
    if 0 < limit < len(risky):
        lines.append("… ほか {} 件（--limit 0 で全件）".format(len(risky) - limit))
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="画像検知の余裕が小さい画像を一覧にする")
    parser.add_argument("--dir", default=default_directory(), help="記録フォルダー")
    parser.add_argument("--days", type=float, default=7, help="何日前までの記録を見るか")
    parser.add_argument("--band", type=float, default=BAND, help="この値未満の余裕を表示する")
    parser.add_argument("--limit", type=int, default=50, help="表示件数（0 は全件）")
    options = parser.parse_args(argv)
    print(format_report(load_entries(options.dir, options.days), options.band, options.limit))
    return 0


if __name__ == "__main__":
    sys.exit(main())
