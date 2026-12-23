# -*- coding: utf-8 -*-
"""登録した固定移動だけで異次元のひずみへ行き、届くか確かめる起動ファイル（F068）。主画面だけを動かす。

コマンドから使う部品（Pokemon_Template/ZA/RiftRoutes.py の FixedRunner）を、ブリッジ経由でそのまま動かす。
別の朝ごとに届いた回数を数え、登録データ（reached_rifts.json）の replays に書く。

使い方（Poke-Controller-Modified-Extension-master で）:
    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\replay_registered.py --limit 3
    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\replay_registered.py --hours 3
止める: tools\\za_rift_survey\\stop.flag を作る、または Ctrl+C
結果: tools\\za_rift_survey\\results\\replay\\results.jsonl（1行が1回）、届かなかった時の画面は results\\replay\\shots
"""
import argparse
import json
import math
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (REPO / "SerialController", REPO, HERE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import make_registry                            # noqa: E402
from run_survey import LOCK, RUNNING, STOP      # noqa: E402

PLACE = HERE / "results" / "replay"


def choose(points, counts, only):
    """行く地点の番号と順位。固定移動があり、まだ確かめていない地点だけ。行った回数の少ない順
    （届かない・中断する地点も1回と数えるので、毎朝の先頭を取り続けない）。"""
    wanted, order = [], {}
    for point in points:
        index = point["id"]
        info = counts.get(index, {"mornings": (), "fails": 0, "interrupted": 0, "last": None})
        order[index] = len(info["mornings"]) + info["fails"] + info["interrupted"]
        if not point.get("moves") or (only is not None and index not in only):
            continue
        if len(info["mornings"]) >= make_registry.CONFIRM_REPLAYS and info["last"] == make_registry.REACHED:
            continue
        wanted.append(index)
    return wanted, order


def checked(result, entry, read_position, closed, limit):
    """記録する行。届いた時は、地図で今の位置を読んで、目的の地点のそばか確かめる（別のひずみの A を数えない）。
    位置を読めない時は「届いた」に数えない。"""
    row = dict(result, taught=entry["taught"], at=time.strftime("%Y-%m-%d %H:%M:%S"), end=None)
    if row["outcome"] == make_registry.REACHED:
        try:
            row["end"] = read_position()
        except closed:                            # 地図を開けない
            pass
        if row["end"] is None:
            row["outcome"] = "position_unknown"
        elif math.hypot(row["end"][0] - entry["x"], row["end"][1] - entry["y"]) > limit:
            row["outcome"] = "wrong_place"
    return row


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="登録した固定移動だけでひずみへ行き、届くか確かめる")
    parser.add_argument("--hours", type=float, default=3.0, help="時間の上限（既定 3 時間）")
    parser.add_argument("--mornings", type=int, default=100, help="朝にする回数の上限")
    parser.add_argument("--limit", type=int, default=None, help="行く地点数の上限（試運転用）")
    parser.add_argument("--only", default="", help="地点の番号（カンマ区切り）。無ければ固定移動がある地点の全部")
    parser.add_argument("--pid", default=None, help="PokeCon が複数ある時の対象")
    parser.add_argument("--profile", default=None, help="PokeCon が複数ある時の対象")
    args = parser.parse_args(argv)
    if LOCK.exists():
        print("実機ロック中なので開始しません。")
        return 3

    from survey_console import alone

    return alone(RUNNING, lambda: drive(args))


def drive(args):
    """調べる・教える・確かめる（主画面だけ）。"""
    import tempfile
    import cv2
    import pokecon_ctl as ctl
    import survey_core as core
    from survey_console import BridgeConsole
    from Commands.PythonCommands.Pokemon_Template.ZA import RiftRoutes

    if STOP.exists():
        STOP.unlink()
    target = ctl.choose_target(argparse.Namespace(pid=args.pid, profile=args.profile))
    console = BridgeConsole(ctl.Client(target, timeout=15.0), LOCK, errors=(ctl.RequestFailed, ctl.Unreachable))
    console.neutral(reset=True)                   # 主画面だけ。副画面には触らない

    def should_stop():
        return "停止の指示" if STOP.exists() else ("実機ロックが有効になった" if LOCK.exists() else None)

    def log(text):
        print("{} {}".format(time.strftime("%H:%M:%S"), text), flush=True)

    make_registry.main([])                        # 教えた固定移動を登録データへ入れてから始める
    runner = RiftRoutes.FixedRunner(console, should_stop=should_stop, hours=args.hours, log=log)
    survey = core.Survey(console, results=tempfile.mkdtemp(prefix="replay_fixed_"), hours=args.hours + 1.0)
    (PLACE / "shots").mkdir(parents=True, exist_ok=True)
    only = [int(text) for text in args.only.split(",") if text.strip()] or None
    taught = {p["id"]: p.get("taught") for p in runner.points}
    wanted, order = choose(runner.points, make_registry.replay_counts(make_registry.rows_of(PLACE / "results.jsonl"), taught), only)
    wanted, outcomes = set(wanted), []
    log("対象 {} か所: {}".format(len(wanted), sorted(wanted)))

    def note(entry, result):
        """1回ごとに記録する。"""
        row = checked(result, entry, survey.map_position, core.Conversation, RiftRoutes.MATCH_PX)
        outcomes.append(row["outcome"])
        if row["outcome"] != make_registry.REACHED:
            frame = console.frame()
            cv2.imwrite(str(PLACE / "shots" / "{}.jpg".format(entry["id"])), cv2.resize(frame, (640, 360)))
        make_registry.append_row(PLACE / "results.jsonl", row)
        order[entry["id"]] = order.get(entry["id"], 0) + 1
        counts = make_registry.replay_counts(make_registry.rows_of(PLACE / "results.jsonl"), taught)
        wanted.clear()
        wanted.update(choose(runner.points, counts, only)[0])

    for _ in range(2):                            # 画面が暗くなっていたら起こす（L は害が無い）
        console.press("L", 120)
        console.sleep(1.0)
    try:
        runner.run(only=wanted, mornings=args.mornings, limit=args.limit, order=order, on_result=note, confirmed_only=False)
    except KeyboardInterrupt:
        console.neutral()
        runner.reason = "Ctrl+C"
    except core.StopSurvey as exc:                # ブリッジから入力を送れない・映像が取れない
        runner.reason = str(exc)
    finally:
        make_registry.main([])                    # 再生の回数を登録データへ反映する
    log("固定移動: {} 回のうち {} 回届いた（位置も確かめた）。終わった理由: {}".format(
        len(outcomes), outcomes.count(make_registry.REACHED), runner.reason))
    return 0


if __name__ == "__main__":
    sys.exit(main())
