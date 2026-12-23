# -*- coding: utf-8 -*-
"""届いた異次元のひずみの地点と、その固定移動を、コマンドから使える登録データにまとめる（F068）。

元の記録:
    results/results.jsonl          この調査プログラムで届いた回（画面を見ながら歩く方式）
    data/donut_results.jsonl       その前の調べで届いた回
    data/fixed_moves.json          実機で決めた固定移動（teach_fixed.py）
    results/replay/results.jsonl   固定移動だけで、別の朝に行った結果（fixed_tour.py・replay_registered.py）
    data/discarded.json            破棄した地点（敵に見つかるなど。F107）。届いていても登録に入れない。無い・読めない時は作らない
出力:
    SerialController/Template/ZA_Template/rift_map/reached_rifts.json
       （コマンド側の Pokemon_Template/ZA/RiftRoutes.py が読む）

状態（status）: no_moves（固定移動がまだ無い）→ taught（実機で決めたが、A までは未確認）→ replayed_n（固定移動で届いた朝の数）
→ confirmed（別の3つの朝に届き、最後の再生も届いている）。
届いた＝A のあとドーナツ選択の画面が出た（donut_select）。
"""
import argparse
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
for path in (HERE.parents[1] / "SerialController", HERE.parents[1]):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from Commands.PythonCommands.Pokemon_Template.ZA import RiftRoutes                   # noqa: E402

DATA = HERE / "data"
RESULTS = HERE / "results"
TEMPLATE = HERE.parents[1] / "SerialController" / "Template" / "ZA_Template" / "rift_map"
OUTPUT = TEMPLATE / "reached_rifts.json"
REACHED = "donut_select"
INTERRUPTED = ("night", "spotted", "spotted_stuck", "event", "stuck", "position_unknown", "travel_failed", "other_rift")
#               ↑ 割り込み・着いた位置を確かめられなかった回・移動できなかった回・緑のひずみではなかった回。
#                 届いた回にも、届かなかった回にも数えない
CONFIRM_REPLAYS = 3                             # 別の朝にこれだけ届いたら、確かめた扱い


def rows_of(path):
    """1行が1回の記録。途中で切れた行（書いている最中に落ちた時）は飛ばして知らせる。"""
    if not path.exists():
        return []
    rows = []
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            print("{} の {} 行目を読めないので飛ばす".format(path.name, number), flush=True)
    return rows


def append_row(path, row):
    """1行足す。前の行が途中で切れていたら、改行してから書く（続けて書くと、2行とも読めなくなる）。"""
    text = json.dumps(row, ensure_ascii=False) + "\n"
    if path.exists() and path.stat().st_size:
        with path.open("rb") as handle:
            handle.seek(-1, os.SEEK_END)
            if handle.read(1) != b"\n":
                text = "\n" + text
    with path.open("a", encoding="utf-8") as handle:
        handle.write(text)


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def discarded(data=None):
    """破棄した地点 {地点番号: 理由}（F107・ユーザー「敵に見つかる箇所は破棄でよい」）。登録に入れず、巡回でも行かない。
    data/discarded.json が無い・読めない時は ValueError（黙って破棄した地点へ行かない）。破棄が無い時も {"points": {}} を置く。
    手で直して BOM が付いても読む。"""
    path = (data or DATA) / "discarded.json"
    try:
        return {int(key): str((item or {}).get("why") or "") for key, item in json.loads(path.read_text(encoding="utf-8-sig"))["points"].items()}
    except (OSError, KeyError, TypeError, AttributeError) as exc:      # 壊れた JSON・文字コード違い・番号でないものは、そのまま ValueError
        raise ValueError("{} を読めない: {!r}".format(path.name, exc))


def replay_counts(rows, taught):
    """固定移動の再生の結果を地点ごとにまとめる。taught は {地点番号: 固定移動を決めた日時}。
    今の固定移動と、今の手順（着いた後の視点の合わせ方: RiftRoutes.PROCEDURE）で行った回だけを数える
    （教え直す前・手順を変える前の回や、画面を見て動く方式の回は数えない）。
    朝の画面を見ていない回は、前の朝と同じ並びのことがあるので、届いた朝に数えない。
    {地点番号: {"mornings": 届いた朝, "fails": 届かなかった回数, "streak": 続けて届かなかった回数, "interrupted": 割り込みの回数, "last": 最後の結果,
               "nudges": 届いた回ごとの、前へ出た回数, "ahead": そのうち、まわりを一周せずに届いた回の分}}"""
    found = {}
    for row in rows:
        index, outcome = row["id"], row.get("outcome")
        if row.get("taught") is None or row["taught"] != taught.get(index) or row.get("way") != RiftRoutes.PROCEDURE:
            continue
        info = found.setdefault(index, {"mornings": set(), "fails": 0, "streak": 0, "interrupted": 0, "last": None, "nudges": [], "ahead": []})
        if outcome in INTERRUPTED:
            info["interrupted"] += 1
            continue
        info["last"] = outcome
        if outcome != REACHED:
            info["fails"], info["streak"] = info["fails"] + 1, info["streak"] + 1
            continue
        info["streak"] = 0
        info["nudges"].append(row.get("nudges") or 0)
        if not (row.get("ring") or (row.get("scene") == "search" and (row.get("nudges") or 0) > RiftRoutes.NUDGES)):      # まわりの一周は、前へ出る向きとは限らない（視点を回しただけの回は数える。前の版の行には ring が無い）
            info["ahead"].append(row.get("nudges") or 0)
        if row.get("morning_seen"):
            info["mornings"].add((row.get("run"), row.get("morning")))
    return found


def road(spot, moves):
    """固定移動で通る位置（全体図の px）。分からなければ None。"""
    if not spot or not moves or moves.get("camera") is None:
        return None
    return [[round(x, 1), round(y, 1)] for x, y in RiftRoutes.path_of((spot["dx"], spot["dy"]), moves["moves"], moves["camera"], moves.get("target"))]


def lifted(row):
    """エレベーターで上がって届いた回の記録か（エレベーターまで歩けずに地上で届いた回は含めない）。"""
    lift = row.get("elevator") or {}
    return bool(lift) and lift.get("result", None if "walk" in lift else "pressed") == "pressed"


def build(results=None, data=None):
    """登録データ（dict）。results / data は置き場所（テスト用に差し替えられる）。"""
    results, data = results or RESULTS, data or DATA
    points = load_json(data / "catalog.json")["points"]
    spots = {o["key"]: o for o in load_json(data / "origins.json")}
    labels = {key: spot["label"] for key, spot in spots.items()}
    fixed = load_json(data / "fixed_moves.json")
    taught = {int(k): v for k, v in fixed.get("points", {}).items()}
    failed = {int(k): v for k, v in fixed.get("failed", {}).items()}
    replays = replay_counts(rows_of(results / "replay" / "results.jsonl"), {k: v.get("taught") for k, v in taught.items()})
    drops = {int(k) for k, item in load_json(data / "fixed_lines.json").get("points", {}).items() if item.get("drop") and item.get("close")}      # 人が「飛び降りる」と決めた地点
    gone = discarded(data)                       # 破棄した地点（F107）。届いていても登録に入れない
    entries = {}
    for row in rows_of(results / "results.jsonl"):
        index = row["id"]
        if row.get("outcome") == REACHED:
            entry = entries.setdefault(index, {"source": "survey", "reached": 0, "runs": [], "misses": 0})
            entry.update(reached=entry["reached"] + 1, misses=0, row=row)
            entry["runs"].append(row["at"])
        elif index in entries and row.get("outcome") not in INTERRUPTED:
            entries[index]["misses"] += 1               # 届いた後の回で届かなかった
    for row in rows_of(data / "donut_results.jsonl"):
        if row.get("how") == REACHED and row["id"] not in entries:
            entries[row["id"]] = {"source": "earlier", "reached": 1, "runs": [str(row.get("at"))], "misses": 0, "row": row}

    out = []
    for index in sorted(entries):
        if index in gone:
            continue
        entry, row, moves = entries[index], entries[index]["row"], taught.get(index)
        ground = bool(moves and moves.get("ground"))                             # 届いた時はエレベーターだったが、人が地上の道を決めた
        other = bool(moves) and bool(moves.get("lift")) != (lifted(row) and not ground)
        unmarked = bool(moves) and index in drops and moves.get("drop") is None  # 飛び降りる地点なのに、印の無い古い固定移動（見つかった時に、違う段の道を走ることがある）
        if other or unmarked:                                                    # 届いた時の行き方と、決めた固定移動の形が違う。固定移動なしで登録する
            moves = None
        origin = moves["origin"] if moves else row.get("origin")
        replay = replays.get(index, {"mornings": set(), "fails": 0, "interrupted": 0, "last": None})
        count = len(replay["mornings"])
        if not moves:
            status = "no_moves"
        elif not count:
            status = "taught"
        elif count >= CONFIRM_REPLAYS and replay["last"] == REACHED:
            status = "confirmed"
        else:
            status = "replayed_{}".format(count)
        notes = []
        if entry["source"] == "earlier":
            notes.append("前の調べで届いた" + ("（手で操作。自動では届いていない）" if row.get("at") == "manual" else ""))
        if entry["misses"]:
            notes.append("届いた後の調査では{}回届いていない".format(entry["misses"]))
        if moves and moves.get("touches"):
            notes.append("固定移動の途中で{}回何かに当たる".format(moves["touches"]))
        if moves and (moves.get("stability") or 1.0) < 1.0:
            notes.append("固定移動の終点がばらつく（合った割合 {}）".format(moves["stability"]))
        if moves and moves.get("refine_note"):
            notes.append(moves["refine_note"])
        if lifted(row) and not ground:
            notes.append("エレベーターで屋上へ上がる地点")
        if other:
            notes.append("決めた固定移動は、届いた時と行き方（エレベーター）が違うので使わない")
        if unmarked:
            notes.append("決めた固定移動は、飛び降りる地点の印が無い古いものなので使わない")
        if not moves:
            why = failed.get(index, {}).get("why")
            notes.append("固定移動を決められない: {}".format(why) if why else "固定移動はまだ決めていない")
        out.append({
            "id": index,
            "x": round(float(points[index]["dx"]), 1), "y": round(float(points[index]["dy"]), 1),
            "kinds": points[index].get("kinds"), "stars": points[index].get("stars"),
            "origin": origin, "origin_label": labels.get(origin),
            "moves": moves["moves"] if moves else None,      # [スティックの向き, ms, 走るか, 動いた向き, 動いた距離]。ワープした直後から順に押す
            "path": road(spots.get(origin), moves),          # 固定移動で通る位置（全体図の px）
            "drop": moves.get("drop") if moves else None,    # 手すりなどを越えて飛び降りる地点: 飛び降り始める手の番号
            "pitch": (moves.get("pitch") or 0) if moves else 0,      # 視点を下（-1）・上（1）へ向けないとひずみが映らない地点
            "lift": moves.get("lift") if moves else None,    # エレベーターで屋上へ上がる地点: 操作盤の方の向きと、上がった所の視点の向き
            "roof": moves.get("roof") if moves else None,    # 上がった後の入力
            "roof_drop": moves.get("roof_drop") if moves else None,      # 屋上の縁から落ちる地点: 落ち始める手の番号
            "climb": moves.get("climb") if moves else None,  # 屋上のはしごを登る（glide があれば、グライドで渡る）地点: はしごの方（飛ぶ方）の向きと、登った（渡った）所の視点の向き
            "top": moves.get("top") if moves else None,      # 登った後の入力
            "final": moves["final"] if moves else None,      # ひずみの方の向き（ワープした時の視点で。lift がある地点は、上がった時の視点で）
            "nudges": moves.get("nudges") if moves else None,    # そちらへ出てよい回数（ゾーンのそばでは少ない）
            "search": moves.get("search") if moves else None,    # 見つからない時に、まわりを歩いて探してよいか（1 / 0。ゾーンの近くは 0）
            "touches": moves.get("touches") if moves else None,  # 道の途中で何かに当たる回数（0 でないものは、ずれやすい）
            "stability": moves.get("stability") if moves else None,   # 教えた時に、入力だけで終点が合った割合（1.0 は続けて2回）
            "prompt_seen": moves.get("prompt_seen") if moves else None,   # 教えた時に A の表示を見たか（ひずみが出ていない朝は null か False）
            "donut_taught": moves.get("donut") if moves else None,   # 教えた時に A を押した結果（donut_select=ドーナツ選択まで出た）
            "way": moves.get("way") if moves else None,      # 教えた時に A を確かめた手順の版（RiftRoutes.PROCEDURE と違えば、今の手順では未確認）
            "seconds": moves.get("seconds") if moves else None,
            "taught": moves.get("taught") if moves else None,
            "status": status,
            "replays": count,                       # 固定移動だけで届いた朝の数（0 は未確認）
            "replay_fails": replay["fails"],        # 固定移動で届かなかった回数
            "replay_interrupted": replay["interrupted"],     # 夜・見つかった・会話で中断した回数
            "replay_last": replay["last"],          # 最後の再生の結果（割り込みを除く）
            "source": entry["source"],              # survey=調査プログラム / earlier=前の調べ
            "reached": entry["reached"],            # 調査で届いた回数（画面を見ながら歩く方式）
            "misses_after": entry["misses"],        # 届いた後の調査で届かなかった回数
            "runs": entry["runs"],
            "note": "。".join(notes),
        })
    counts = {}
    for entry in out:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    return {
        "version": 3,
        "note": "異次元のひずみの、届いた地点と固定移動の登録（F068）。tools/za_rift_survey/make_registry.py が作る。手で書き換えない。"
                "replays は固定移動だけで届いた朝の数で、0 は未確認。moves が null の地点は固定移動がまだ無い。"
                "discarded の地点（敵に見つかるなどで破棄した）は points に入れない",
        "reached_points": len(out),
        "with_moves": sum(r["moves"] is not None for r in out),
        "donut_by_moves": sum(r["replays"] > 0 or (r["donut_taught"] == REACHED and r["way"] == RiftRoutes.PROCEDURE) for r in out),
        #                 固定移動だけで（今の手順で）ドーナツ選択まで1回でも届いた地点
        "counts": counts,                                # 状態ごとの件数
        "sources": {"survey": sum(r["source"] == "survey" for r in out), "earlier": sum(r["source"] == "earlier" for r in out)},
        "discarded": [{"id": index, "why": gone[index]} for index in sorted(gone)],      # 破棄した地点（F107）。points に入れない
        "points": out,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="届いたひずみの地点と固定移動を登録データにまとめる")
    parser.add_argument("--output", default=str(OUTPUT))
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    registry = build()
    path = Path(args.output)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")                      # 読まれている途中で書きかけを見せない
    temp.write_text(json.dumps(registry, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    for number in range(10):
        try:
            os.replace(str(temp), str(path))
            break
        except PermissionError:                          # 読まれている瞬間は置き換えられない
            if number == 9:
                raise
            time.sleep(0.3)
    print("登録 {} か所（固定移動あり {}・固定移動だけでドーナツまで届いた {}）{} → {}".format(
        registry["reached_points"], registry["with_moves"], registry["donut_by_moves"], registry["counts"], path.name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
