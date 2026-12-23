# -*- coding: utf-8 -*-
"""固定移動を、朝ごとに出ているひずみで確かめながら仕上げる（F068）。主画面だけを動かす。

朝ごとの流れ:
    1. 朝にして、定点2か所で出ているひずみを読む
    2. 固定移動がある地点で、ひずみが出ているもの: 固定移動だけで行き、A を押してドーナツ選択が出るか確かめる（選ばず B で戻る）
       着いたのに A の表示が出ない時は、今いる所から☆へ寄って（調査プログラムの寄せ）A が出る実際の位置を地図で測り、
       そこから見たひずみの方の向きをミニマップの視点の扇で測る。位置が違えば入力を足して、同じなら向きだけを決め直す。
       入力か向きが変わった時は、別の朝の回数を 0 から数え直す
    3. 固定移動がまだ無い地点で、ひずみが出ているもの: 教える（その場で A とドーナツ選択まで確かめられる）
    4. 残りの、固定移動がまだ無い地点: 夜になるまで教える（A の確認は、出ている朝に 2 で行う）
    5. 残りの時間: エレベーターで上がる地点（まだ届いていない）で、ひずみが出ているものを、調査プログラムの動きで試す（F062）
    6. 夜になったら次の朝へ
見つかった地点は、その朝はもう行かない。ピンク・虹色のひずみが近い道は使わない。
破棄した地点（data/discarded.json。敵に見つかるなど）には行かず、教えず、調査の動きでも試さず、その固定移動の道をほかの地点にも使わない（F107）。
ワイルドゾーンの中の地点（data/wz_points.json の inside と、境のうちゾーン内として外した judged_inside）は、調査の動きで試さない（F113）。
想定外の画面が続いたら、その朝を切り上げて朝からやり直し、それでも続けば止める。

使い方（Poke-Controller-Modified-Extension-master で）:
    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\run_tour.py --hours 8    （落ちたら立て直して続ける。普段はこちら）
    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\fixed_tour.py --hours 8
止める: tools\\za_rift_survey\\stop.flag を作る、または Ctrl+C
直した版に入れ替える: tools\\za_rift_survey\\swap.flag を作る（次の朝の切れ目で、run_tour.py が新しい版で始め直す）
結果: data\\fixed_moves.json（固定移動）、results\\replay\\results.jsonl（1行が1回）、登録データ reached_rifts.json
"""
import argparse
import json
import math
import sys
import time
import zlib
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (REPO / "SerialController", REPO, HERE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import make_registry                                                                 # noqa: E402
import replay_registered as replay_tool                                              # noqa: E402
import survey_core as core                                                           # noqa: E402
import teach_fixed as teach                                                          # noqa: E402
from run_survey import LOCK, RUNNING, STOP                                           # noqa: E402
from survey_console import ConnectionLost, alone                                     # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftMap as rm                # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftRoutes                   # noqa: E402

REFINE_LIMIT = 3                  # 寄せ直しを試す回数（地点ごと。割り込みで途中になった回は数えない）
TEACH_TRIES = 3                   # 会話などの割り込みで途中になった地点を、教え直す回数（1つの朝に教えるのは1回だけ）
SPOTTED_LIMIT = 3                 # 見つかることが続いたら止める回数
TROUBLE_LIMIT = 3                 # 想定外の画面・移動できないことが、地点をまたいで続いたら、その朝を切り上げる回数
BAD_MORNINGS = 3                  # 切り上げた朝が続いたら止める回数
TEMPORARY = ("移動スポットを確かめられない", "地図で位置を読めない", "着いた位置が登録と違う", "見つかった", "ピンク・虹色のひずみ", "割り込みが続いた", teach.BUMPED, teach.OFF_GOAL, teach.NEAR_EDGE, "渡れない", "渡った所", "屋上の終点が合わない", "ZA_ROTOM_GLIDE", "A の表示が出ているので")
HAND_AGAIN = TEMPORARY + (teach.OFF_SIDE, teach.OFF_END)      # 人が決めた道では、終えた所・再生の終点が合わない時も（手すりを越えられない回がある）
TEMPORARY_TRIES = 3               # 一時的な理由（TEMPORARY）で決められなかった地点を、次の朝にまた試す回数
CUT_SHORT = teach.SPOTTED_ENDS + ("night", "stuck", "event", "travel_failed", "other_rift")      # ドーナツ選択の確かめが、入力のせいではなく終わった時
NOT_SEEN = ("travel_failed", "pin_failed", "position_unknown")      # A が出る所を測れなかった（寄せ直しの回数に数えない）
GLIDE_OFF = 6.0                   # グライドで渡った後の入力の終点（教えた時）から、これより離れていたら、渡れていないとみる
FAR_NUDGES = 4                    # 前へこれだけ出てやっと A が出た地点は、A が出た所を終点に決め直す（届く回と届かない回が出るため: 11/30 #15・#44）
#                                   （確かめ済みの地点と、ほかの朝は少ない回数で届いた地点は除く）
REFINE_AFTER = 2                  # 別の朝に届いたことがある入力は、続けてこれだけ届かなかった時だけ決め直す（その朝だけのずれで変えない）
MISS_LIMIT = 3                    # 寄せ直しを使い切った地点へ、行っても届かないことがこれだけ続いたら、今回はもう行かない
DIM_LEVEL = 150                   # 画面の一番明るい所（上位 0.1%）。普通の画面は 251 以上、長く入力が無く Switch が暗くした画面は 72〜74（11/30 実機）
INPUT_WAIT = 15.0                 # 入力が届くのを待つ間、試す間隔（秒）
DIM_WAIT = 400.0                  # 入力が届いていないなら、これだけ待つ間に画面が暗くなる（Switch は約5分で暗くする）
MARKS = ("lift", "roof", "roof_drop", "climb", "top", "pitch", "drop")      # 固定移動の中身で変わる印（登録の地点に残っているものは使わない）
HAND_LIMIT = 12                   # 人が決めた道が、同じ中身のまま決まらなかった回数（起動をまたいで数える）。これで試した印を付け、もう教えない（人に当たるなど、道のせいでない回も入るので多め）
KEPT = ("ground", "pitch", "closed", "drop")      # 決め直した後も残す、人が決めたことの印
LIFT_PX, LIFT_ORIGINS = 320.0, 3  # エレベーターの足元まで歩く移動スポットの、直線の距離の上限と数
LOOK_ENDS = ("blocked", "behind_building", "star_lost", "no_star", "timeout", "above", "no_route", "origin_stuck", "prompt_lost", "elevator_failed")      # 止まった所でまわりを見ておく終わり方
EXTRA_TRIES = 2                   # まだ届いていない地点（エレベーターで上がる地点）を、1回の実行で試す回数
EXTRA_SECONDS = 720.0             # 1つの朝に、それらを試し始める時間の上限（秒）
BY_HAND = HERE / "data" / "fixed_lines.json"      # 届きにくい地点の、人が地図を見て決めた道
SWAP = HERE / "swap.flag"         # 置くと、次の朝の切れ目で終わる（run_tour.py が、直した版で始め直す）
SWAP_CODE = 75                    # その時の終了コード
SWAPPED = "直した版に入れ替える"
LOST_CODE = 76                    # 入力を送れなくなって（PokeCon を開き直した など）終わった時の終了コード。run_tour.py がつなぎ直す
DATA_CODE = 2                     # 破棄した地点の一覧（data/discarded.json）が無い・読めないので始めなかった時の終了コード。run_tour.py は始め直さずに終わる
LOST_LIMIT = 60.0                 # 入力を送れないまま、これだけ待っても戻らなければ終わる（秒）
LOADED = time.time()              # この版を読み込んだ時刻。これより前に置かれた停止・入れ替えの指示は、前の実行のもの

FAN_CENTER = (120, 120)           # ミニマップの中の主人公の位置
FAN_RADII = (14, 40)              # 視点の扇を読む、中心からの距離（px）
FAN_TURN_MS = 1500                # 扇を読むために視点を回す長さ
FAN_WIDTH = 50                    # 扇の幅（度）
FAN_MIN = 25.0                    # 扇の青さの差がこれより小さければ、読めなかったことにする（実機は 58〜86）
PX_PER_DEG = 17.8                 # 画面の横のずれ（px）と角度。視点は 450ms で 45°、1ms で 1.78px 動く（調査プログラムの測定）
TURN_DEG_PER_MS, FINE_DEG_PER_MS = 0.1, 0.029       # 右スティックで視点が回る速さ（倒し切り・0.4）


def fan_headings(before, after):
    """視点を回す前後の2枚から、前と後の視点の向き（地図の角度）を読む。読めない方は None。
    ミニマップの視点の扇は青く、地図は動かないので、2枚の差には前の扇と後の扇だけが残る（11/29 実機4枚で誤差 9° 以内）。"""
    def blue(frame):
        soft = cv2.GaussianBlur(frame, (0, 0), 1.0).astype(np.float32)
        return soft[:, :, 0] - soft[:, :, 2]
    diff, (cx, cy), (near, far) = blue(before) - blue(after), FAN_CENTER, FAN_RADII
    values = []
    for angle in range(0, 360, 2):
        dx, dy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        values.append(float(np.mean([diff[int(round(cy - r * dy)), int(round(cx + r * dx))] for r in range(near, far)])))
    window = np.ones(FAN_WIDTH // 2) / (FAN_WIDTH // 2)
    smooth = np.convolve(np.array(values * 3), window, mode="same")[len(values):2 * len(values)]
    found = []
    for profile in (smooth, -smooth):
        best = int(np.argmax(profile))
        found.append(float(best * 2) if profile[best] >= FAN_MIN else None)
    return found[0], found[1]


def view_headings(console):
    """視点の向き（地図の角度）を、視点を回して読む。(回す前の向き, 回した後の向き)。読めない方は None。"""
    before = console.frame()
    console.stick("R", 0, FAN_TURN_MS)
    console.sleep(0.5)
    return fan_headings(before, console.frame())


class Traced:
    """調査プログラムの寄せが押す入力を、そのまま送りながら、runner の歩いた道と視点の向きに足す（見つかった時に来た道を戻るため）。"""

    def __init__(self, console, runner, on_a=None):
        self._console, self._runner, self._on_a = console, runner, on_a

    def __getattr__(self, name):
        return getattr(self._console, name)

    def _walked(self, angle, px):
        runner = self._runner
        if runner.view is not None:
            runner.facing = (angle + runner.view) % 360
            if runner.keep_way:                          # 飛び降りた後は、来た道を覚えない（見つかっても走らない）
                runner.walked.append((runner.facing, px))

    def stick(self, side, angle, ms, mag=1.0):
        self._console.stick(side, angle, ms, mag=mag)
        runner = self._runner
        if side == "L":
            self._walked(angle, RiftRoutes.reach_of(ms, False) * min(1.0, mag))
        elif runner.view is not None:
            runner.view = (runner.view - ms * (TURN_DEG_PER_MS if mag > 0.7 else FINE_DEG_PER_MS) * math.cos(math.radians(angle))) % 360

    def dash(self, angle, ms):
        self._console.dash(angle, ms)
        self._walked(angle, RiftRoutes.reach_of(ms, True))

    def press(self, name, ms=150):
        if name == "A":                                  # ひずみの A の前に、見つかった・会話・夜でないことを確かめる
            frame, screen = self._console.frame(), self._runner.screen
            if screen.is_spotted(frame):
                raise core.Spotted()
            if not screen.is_field(frame):
                raise core.Conversation()
            if screen.is_night(frame) and self._runner.still_night():
                raise core.NightFell()
            if not screen.in_range(frame):               # 通り過ぎて、押す前に A の表示が消えた（11/30 21:15 #20）
                return
            if self._on_a is not None:
                self._on_a(frame)
        self._console.press(name, ms)
        if name == "L":                                  # 視点が主人公の向きに合う
            self._runner.view = 0.0 if self._runner.facing is None else (self._runner.facing - 90.0) % 360


def read_view(console, runner, camera):
    """視点の向きを読み（視点を回す）、runner.view を読んだ値に直す。回す前の視点の向き（地図の角度）を返す。読めなければ None。"""
    before, after = view_headings(console)
    runner.view = None if after is None else (after - camera) % 360
    return before


def rift_direction(survey, console, runner, camera):
    """今いる所から見たひずみの方の向き（地図の角度）。視点の向きと、画面に映っている☆・ひずみ本体の横のずれから読む。分からなければ None。"""
    reading = survey.sight(console.frame())
    before = read_view(console, runner, camera)
    if before is None:
        return None
    return (before - ((reading[0] - 640) / PX_PER_DEG if reading is not None else 0.0)) % 360


def not_crossed(assist, moves):
    """屋上のはしご・グライドの先の地点（F098）なのに、エレベーターで上がった所までの入力しかない。"""
    climb = moves.get("climb") or {}
    return bool(moves.get("lift")) and ((assist.get("ladder") is not None and not climb) or (assist.get("glide") is not None and not climb.get("glide")))


def foot_line(assist, name, line, end, lead):
    """エレベーターの足元 end までの道。人が書いた道（via）があれば、その移動スポットからはそれを使う（広い階段・植え込みの口など、道の計算では決まらない所）。
    初めの点までは、道の計算 lead(点) で行く（つながらなければ、まっすぐ）。"""
    if not assist.get("via") or name != assist.get("origin"):
        return line
    places = [(float(point[0]), float(point[1])) for point in assist["via"]]
    return list(lead(places[0]) or places[:1]) + places[1:] + [end]


def locate(survey, runner, index, moves, on_a=None):
    """移動スポットでひずみにピンを立て、固定移動の終点から☆へ寄って、A の表示が出る所を探す（調査プログラムの寄せ）。
    A を押してドーナツ選択まで確かめ、B で戻る。(結果, A が出た位置, そこから見たひずみの方の向き)。
    ピンは移動スポットで立てる（ひずみのすぐそばだと、地図で今の位置の印に隠れて合わせられない: 11/29 #31）。
    寄せた後は（届いても届かなくても、見つかっても）視点の向きを読み直し、歩いた道も実際の位置に直す（runner が来た道を戻れるように）。
    on_a(画面) は、A を押す直前の画面を残す時に呼ぶ。"""
    assist = getattr(survey, "assists", {}).get(index) or {}
    if not_crossed(assist, moves):
        runner.log("  はしごを登る・グライドで渡る入力がまだ無いので、寄せない")      # 上がった所から☆の方へ出ると、縁から落ちる
        return "no_climb", None, None
    survey.approach, survey.last_position, survey.rift_ok, survey.on_roof = {}, None, False, bool(moves.get("lift"))
    survey.here, survey.here_camera, survey.last_trail = None, 0.0, []
    console, camera, walked = survey.console, teach.view_of(moves), None
    try:
        if not runner.travel(moves["origin"]):
            return "travel_failed", None, None
        if not survey.set_pin(index):
            runner.log("  ピンを立てられない: {}".format(getattr(survey, "pin_reason", None)))
            return "pin_failed", None, None
        for left in range(teach.LIFT_MISSES, -1, -1):
            try:
                runner.play_all(moves)
                break
            except RiftRoutes.Missed as exc:             # エレベーターに乗れなかった（人に止められたなど）。決まった回数までやり直す
                runner.log("  {}".format(exc))
                if not left or not runner.travel(moves["origin"]):
                    return "travel_failed", None, None
        start = survey.map_position()
        if start is None:
            return "position_unknown", None, None
        if (moves.get("climb") or {}).get("glide"):              # グライドで渡れていない（落ちた・飛べなかった）時は、☆へ寄らない
            over = teach.distance(start, tuple(moves["top_target"])) <= GLIDE_OFF if moves.get("top") else bool(assist.get("land")) and core.in_area(assist["land"], start)
            if not over:
                runner.log("  渡れていない {}".format(start))
                return "not_over", None, None
        walked, survey.console = list(runner.walked), Traced(console, runner, on_a)
        roof = assist.get("roof") if moves.get("lift") and not moves.get("roof") else None
        if moves.get("climb") and not moves.get("top"):          # はしごの上・渡った先
            roof = assist.get("over" if moves["climb"].get("glide") else "top")
        if roof:                                         # コの字の屋上など。☆へまっすぐ歩くと中庭へ落ちる
            state, place = survey.walk_roof(roof)
            runner.log("  屋上の経由点: {} {}".format(state, place))
            if state not in ("near", "arrived"):
                return ("position_unknown" if state == "unknown" else state), None, None
            start = place
            walked = list(runner.walked)
        outcome, star, pitch = survey.finish(index, start)
        survey.console, facing = console, None
        runner.log("  寄せ: 始まり{} ☆の距離{} 見上げ{} {}".format(start, star, pitch, survey.approach))
        if outcome == make_registry.REACHED:
            facing = rift_direction(survey, console, runner, camera)
        else:
            read_view(console, runner, camera)
        place = survey.map_position()
        if place is not None and runner.keep_way:
            runner.walked = walked + [(teach.stick_for(teach.heading_to(start, place), camera), teach.distance(start, place))]
        if outcome != make_registry.REACHED:
            return outcome, None, None
        return (outcome, place, facing) if place is not None else ("position_unknown", None, None)
    except (core.Spotted, core.Conversation) as exc:
        survey.console = console
        if isinstance(exc, core.Spotted) or runner.screen.is_spotted(console.frame()):       # 見つかっていると、地図は開かない
            if walked is not None:
                read_view(console, runner, camera)
                last = survey.last_position              # 寄せの途中で読んだ位置（壁で動かなかった押しを、動いたことにしない）
                if last is not None and runner.keep_way:
                    runner.walked = walked + [(teach.stick_for(teach.heading_to(start, last), camera), teach.distance(start, last))]
            raise RiftRoutes.Spotted()
        raise RiftRoutes.Conversation()
    except core.NightFell:
        raise RiftRoutes.NightFell()
    except core.StopSurvey as exc:
        if "戻れない" in str(exc):                       # ドーナツ選択から戻れない。全体は止めず、立て直して次へ進む
            raise RiftRoutes.Stuck(str(exc))
        raise
    finally:
        survey.console = console


def read_by_hand(path):
    """人が決めた道。{地点番号: {"lines": [(移動スポット, 折れ線)], "close": 最後に壁に当てて位置をそろえる押し（エレベーターでは、足元から台へ入る押し）
    [(地図の向き, 長さ)], "ground": エレベーターを使わない, "pitch": 視点を下（-1）・上（1）へ向ける（0 は水平のまま）, "drop": close の始めで飛び降りる, "roof": エレベーターで上がった後の押し [(地図の向き, 長さ, 着く所か None)], "view": その時の視点の向きか None,
    "roof_drop": 屋上の縁から落ち始める押しの番号か None, "ladder": 屋上のはしごの方の地図の向きか None, "top": 登った後の押し, "top_view": その時の視点の向きか None, "facing": ひずみの方の向きか None,
    "mark": 中身の印（説明文 why は入れない）, "marks": 同じ中身とみなす印（前の版の、説明文を入れた印も）}}。"""
    if not path.exists():
        return {}

    def mark(item):
        return zlib.crc32(json.dumps(item, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    return {int(key): {"lines": [(origin, [(float(x), float(y)) for x, y in line]) for origin, line in item["lines"]], "facing": item.get("facing"),
                       "close": [(float(heading), int(ms)) for heading, ms in item.get("close") or []], "ground": bool(item.get("ground")),
                       "roof": [(float(p[0]), int(p[1]), (float(p[2]), float(p[3])) if len(p) > 2 else None) for p in item.get("roof") or []], "view": item.get("view"),
                       "roof_drop": item.get("roof_drop"), "ladder": item.get("ladder"), "top_view": item.get("top_view"),
                       "top": [(float(p[0]), int(p[1]), (float(p[2]), float(p[3])) if len(p) > 2 else None) for p in item.get("top") or []],
                       "pitch": int(item.get("pitch") or 0), "drop": bool(item.get("drop") and item.get("close")), "mark": mark({k: v for k, v in item.items() if k != "why"}),
                       "marks": {mark({k: v for k, v in item.items() if k != "why"}), mark(item)}}
            for key, item in json.loads(path.read_text(encoding="utf-8"))["points"].items()}


def new_ways(by_hand, table):
    """人が決めた道のうち、まだ試していない中身のもの（地点番号の集合）。前に決められなかった記録があれば消して、教えられるようにする。"""
    fresh = {i for i, item in by_hand.items() if (table.get("by_hand") or {}).get(str(i)) not in item["marks"]}
    for index in fresh:
        table["failed"].pop(str(index), None)
    return fresh


def put_back_kept(table):
    """前の実行が、教え直した入力の確かめの途中で終わっていた（落ちた）時は、届いたことのある前の固定移動に戻し、その道をまた試せるようにする。戻す分があれば True。"""
    kept = table.pop("kept", None) or {}
    for name, old in kept.items():
        if (table["points"].get(name) or {}).get("donut") != make_registry.REACHED:
            table["points"][name] = old
            (table.get("by_hand") or {}).pop(name, None)
    return bool(kept)


def drop_discarded(runner, log):
    """破棄した地点（F107・ユーザー「敵に見つかる箇所は破棄でよい」）を、登録の地点から外す。破棄した地点の番号の集合を返す。
    入れ替えの直後は、前の版が書いた登録（破棄した地点も入っている）を読むので、巡回の側でも外す。
    破棄の一覧が無い・読めない時は ValueError（巡回を始めない。黙って破棄した地点へ行かない）。"""
    gone = make_registry.discarded()
    dropped = sorted(p["id"] for p in runner.points if p["id"] in gone)
    if dropped:
        log("破棄した地点には行かない: {}".format(dropped))
    runner.points = [p for p in runner.points if p["id"] not in gone]
    return set(gone)


def around(console, path, read_position):
    """今の所で視点を1周回して、見えるものを1枚に並べて残す（届かなかった所で、ひずみがどこに見えるかを後で確かめるため）。位置も書く。歩かない。"""
    tiles = []
    for _ in range(RiftRoutes.LOOKS):
        tiles.append(cv2.resize(console.frame(), (480, 270)))
        console.stick("R", 0, RiftRoutes.LOOK_MS)
        console.sleep(RiftRoutes.LOOK_WAIT)
    half = len(tiles) // 2
    sheet = np.vstack([np.hstack(tiles[:half]), np.hstack(tiles[half:2 * half])])
    try:
        place = read_position()
    except core.Conversation:                            # 地図を開けない
        place = None
    if place is not None:
        cv2.putText(sheet, "({:.0f}, {:.0f})".format(*place), (8, sheet.shape[0] - 10), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (0, 0, 255), 2)
    cv2.imwrite(str(path), sheet)


def path_points(origin, moves):
    """固定移動で通る位置の見積もり（移動スポットから、押した向きと距離をつないだもの）。"""
    return RiftRoutes.path_of((origin["dx"], origin["dy"]), moves["moves"], moves["camera"], moves.get("target"))


def temporary(why):
    """決められなかった理由が、一時的なもの（移動できない・見つかった・人に止められた など。道のせいではない）か。"""
    return "進めない" not in why and any(word in why for word in TEMPORARY)


class Trouble(Exception):
    """想定外の画面・移動できないことが続いた。その朝を切り上げる。"""


class NoMorning(RiftRoutes.StopRun):
    """朝に戻せない（会話・画面が閉じられない、入力が届かない など）。"""


class Tour:
    """朝ごとの確かめと教え込み。実機・記録の部分は、渡された関数で行う（テストでは差し替える）。"""

    def __init__(self, teacher, table, points, rows, make_lines, make_replan, write, record, find, history, log, only=None, refresh=None):
        self.teacher, self.runner, self.table = teacher, teacher.runner, table
        self.points, self.rows = points, rows
        self.make_lines, self.make_replan = make_lines, make_replan
        self.write, self.record, self.find, self.history, self.log = write, record, find, history, log
        self.only, self.refresh = only, refresh
        self.lost_input = None                           # つまずいた後に、入力が届いていないせいかを確かめて待つ関数（待った時は True）
        self.swap = None                                 # 直した版に入れ替える指示が出ているか
        self.drawn_in = set()                            # A が出た所を終点に決め直すのを、この回で試した地点
        self.relearn = set()                             # 今の固定移動を使わずに教え直す地点（決まるまで、前のものは表に残す）
        self.by_hand = {}                                # 人が決めた道（read_by_hand）
        self.drops = set()                               # 人が「飛び降りる」と決めた地点（道が使えない時も）
        self.glides = {}                                 # 屋上からグライドで隣の建物へ渡る地点（F098）→ (飛ぶ地図の向き, 着くはずの範囲)。エレベーターの道でだけ教える
        self.ladders = set()                             # 屋上のはしごを登る地点（F098）。人がはしごまでの入力を決めるまでは教えない・行かない（上がった所から☆の方へ出ると、縁から落ちる）
        self.lift_lines = None                           # エレベーターで上がる地点の、エレベーターの足元までの道（地点番号 → [(移動スポット, 折れ線)]）
        self.use_lines = lambda index: None              # 道を作る前に呼ぶ（地点番号）。手当てのある地点だけ、地図の濃い線（壁・柵）を避ける
        self.explore, self.extras, self.extra_tries = None, [], {}       # まだ届いていない地点を試す関数（地点番号 → 結果の行）・その地点・試した回数
        self.rifts = []                                  # この朝に出ているひずみ
        self.refined, self.breaks, self.halted, self.misses = {}, {}, {}, {}      # 地点ごとの回数: 寄せ直し・教え込みの割り込み・寄せ直しの割り込み・届かない
        self.spotted, self.troubles, self.bad_mornings = 0, 0, 0

    # -------------------------------------------------------- 対象
    def moves_of(self, index):
        """今使う固定移動（教え直す地点・飛び降りる地点なのに印（drop）の無い古いもの・はしごの地点なのに登る入力の無いものは None）。"""
        moves = None if index in self.relearn else self.table["points"].get(str(index))
        if moves and index in self.ladders and not moves.get("climb"):
            return None
        if moves and index in self.glides and not (moves.get("climb") or {}).get("glide"):
            return None
        if moves and index in self.drops and moves.get("drop") is None:
            return None                                  # 見つかった時に、違う段の道を走ることがある
        return moves

    def worked(self, index):
        """前の固定移動が、ドーナツ選択まで届いたことがあるか（飛び降りる地点なのに印の無い古いものは除く）。"""
        old = self.table["points"].get(str(index))
        if not old or (index in self.drops and old.get("drop") is None):
            return False
        info = self.history().get(index)
        return old.get("donut") == make_registry.REACHED or bool(info and info["mornings"])

    def entry(self, point):
        """登録の地点に、今の固定移動を入れたもの（登録の側に残っている前の固定移動の印は使わない）。"""
        return dict({k: v for k, v in point.items() if k not in MARKS}, **(self.moves_of(point["id"]) or {"moves": None}))

    def confirmed(self, index):
        moves, info = self.moves_of(index), self.history().get(index)
        return bool(moves and info and len(info["mornings"]) >= make_registry.CONFIRM_REPLAYS and info["last"] == make_registry.REACHED)

    def wanted(self):
        """まだ仕上がっていない地点の番号（寄せ直しを使い切って届かないことが続いた地点は除く）。"""
        return [p["id"] for p in self.runner.points if (self.only is None or p["id"] in self.only) and not self.confirmed(p["id"])
                and self.rows.get(p["id"], {}).get("origin") in self.teacher.origins and self.misses.get(p["id"], 0) < MISS_LIMIT]

    def teachable(self, index):
        """固定移動がまだ無く、これから教える地点か（道が無いと分かった地点は除く。一時的な理由なら、次の朝にまた試す）。"""
        failed = self.table["failed"].get(str(index))
        if index in self.ladders and (self.by_hand.get(index) or {}).get("ladder") is None:
            return False
        return not self.moves_of(index) and self.breaks.get(index, 0) < TEACH_TRIES and (failed is None or 0 < failed.get("temporary", 0) < TEMPORARY_TRIES)

    def catalog(self, index):
        """調査の地図の地点（番号を入れたもの）。"""
        return dict(self.points[index], id=index)

    def battle_on(self, points):
        """その位置の並びが、この朝のピンク・虹色のひずみのそばを通るか。分からない時（points が空）は、通るとみなす。"""
        bad = [(r["x"], r["y"]) for r in self.rifts if r["kind"] in (rm.KIND_BATTLE, rm.KIND_UNKNOWN)]
        if not points:
            return bool(bad)
        lines = list(zip(points, points[1:])) or [(points[0], points[0])]
        return any(teach.distance(p, b) < teach.BATTLE_PX for a, c in lines for p in teach.samples(a, c) for b in bad)

    def order(self, index):
        """行った回数の少ない順（届かない・中断した回も1回と数える）。"""
        info = self.history().get(index)
        return (len(info["mornings"]) + info["fails"] + info["interrupted"]) if info else 0

    # -------------------------------------------------------- 1地点
    def visit(self, point, number, seen, started):
        """出ている地点へ固定移動だけで行き、A とドーナツ選択まで確かめる。続けられる時は True（夜になったら False）。"""
        index, entry = point["id"], self.entry(point)
        origin = self.teacher.origins.get(entry["origin"])
        if self.battle_on(path_points(origin, entry) if origin is not None else []):
            self.log("#{} ピンク・虹色のひずみが道の近くにあるので、この朝は行かない".format(index))
            return True
        outcome = self.runner.go(entry, unconfirmed=True)
        if outcome == "stopped":
            raise RiftRoutes.StopRun(self.runner.reason)
        result = dict(self.runner.detail, id=index, outcome=outcome, run=started, morning=number, morning_seen=seen)
        row = self.record(entry, result)
        self.log("#{} {} (ワープ{}回目・寄せ{}回{})".format(index, row["outcome"], result.get("attempts"), result.get("nudges"),
                                                  "・A の表示: {}".format(result["scene"]) if result.get("scene") else ""))
        if outcome == "night":
            return False
        if outcome in teach.SPOTTED_ENDS:
            self.count_spotted()
            return True
        if outcome in ("stuck", "event", "travel_failed"):
            self.trouble(outcome)
            return True
        if outcome == "no_prompt":
            info = self.history().get(index)
            if info and info["mornings"] and info["streak"] < REFINE_AFTER:      # 今の入力で別の朝に届いている。1回だけの失敗では変えない
                self.log("  前の朝は届いているので、入力は変えずに別の朝にもう一度確かめる")
                self.calm()
                return True
            return self.refine(point)                    # 続けて数えているものは、寄せ直しが普通に終わった時に 0 に戻す
        if row["outcome"] == "position_unknown" and self.runner.screen.is_spotted(self.runner.console.frame()):
            self.count_spotted()                         # 届いた直後に見つかって、地図が開かない
            return True
        self.calm()
        if row["outcome"] == make_registry.REACHED:
            self.misses.pop(index, None)
            if self.table["points"][str(index)].pop("refine_note", None) is not None:
                self.write(self.table)
            if row.get("end") and result.get("scene") != "search" and self.far(index, result.get("nudges") or 0):
                return self.draw_in(point, row["end"])           # 探して届いた回（search）は、ひずみの方の向きが分からないので決め直さない
        elif outcome != "other_rift":                    # 別の所の A・位置を読めない・ドーナツ選択が出ない（緑でないひずみだった時は数えない）
            self.miss(index)
        return True

    def far(self, index, nudges):
        """前へ何回も出てやっと届いた地点か。確かめ済みの地点と、同じ入力でほかの朝は少ない回数で届いた地点（その朝だけのずれ）は除く。"""
        info = self.history().get(index)
        return nudges >= FAR_NUDGES and index not in self.drawn_in and not self.confirmed(index) and (
            info is None or info["fails"] > 0 or all(n >= FAR_NUDGES for n in info["nudges"]))

    def draw_in(self, point, place):
        """前へ何回も出てやっと A が出た地点: A が出た所 place を終点に決め直す。決められなければ前のまま。夜になったら False。"""
        index, old = point["id"], self.moves_of(point["id"])
        self.drawn_in.add(index)
        self.log("  前へ何回も出てやっと A が出たので、A が出た所 {} を終点に決め直す".format(place))
        why = []
        try:
            result = self.teacher.refine(self.catalog(index), old, place, (float(old["final"]) + teach.view_of(old) - 90) % 360, why)
        except (teach.Blocked, teach.Unsafe) as exc:
            result = None
            why.append(str(exc))
        except RiftRoutes.NightFell:
            return False
        except RiftRoutes.Spotted:
            self.runner._recover()
            self.count_spotted()
            return True
        except (RiftRoutes.Conversation, RiftRoutes.Stuck, teach.Unreadable) as exc:
            self.trouble("{} {}".format(type(exc).__name__, exc))
            return True
        proof = None if result is None else result.pop("proof", None)
        if proof in teach.SPOTTED_ENDS:
            self.count_spotted()
            return True
        if proof == "night":
            return False
        if proof in ("stuck", "event", "travel_failed"):
            self.trouble(proof)
            return True
        if result is None or result["donut"] != make_registry.REACHED:
            self.log("  前のままにする（{}）".format("・".join(why) or proof))
        else:
            self.table["points"][str(index)] = self.keep(old, dict(result, rift_place=[round(place[0], 1), round(place[1], 1)]))
            self.log("  決め直した: {}手 ずれ{} 安定さ{} {}".format(len(result["moves"]), result["errors"], result["stability"], result["donut"]))
            self.write(self.table)
        return True

    def miss(self, index):
        """届かない。続けば、今回はもう行かない。"""
        self.misses[index] = self.misses.get(index, 0) + 1
        if self.misses[index] >= MISS_LIMIT:
            self.log("  #{} は{}回続けて届かないので、今回はもう行かない".format(index, MISS_LIMIT))

    def count_spotted(self):
        """見つかった。その地点の検証は、この朝は続けない（1つの朝に同じ地点へ行くのは1回だけ）。地点をまたいで続いたら止める。"""
        self.spotted += 1
        self.log("  見つかった（{}回続けて）".format(self.spotted))
        if self.spotted >= SPOTTED_LIMIT:
            raise RiftRoutes.StopRun("見つかることが{}回続いた".format(self.spotted))
        self.runner._recover()

    def trouble(self, why, counts=None, index=None):
        """想定外の画面・移動できないこと。地点をまたいで続いたら、その朝を切り上げる。counts は地点ごとの回数（割り込みで途中になった回数）。
        夜になった時の画面だった時は、数えずに次の朝へ進む。"""
        self.runner._recover()
        if self.runner.night_now():
            self.log("  夜になった時の画面だった（{}）".format(why))
            raise RiftRoutes.NightFell()
        self.troubles += 1
        if counts is not None:
            counts[index] = counts.get(index, 0) + 1
        self.log("  想定外（{}回続けて）: {}".format(self.troubles, why))
        if self.troubles >= TROUBLE_LIMIT:
            raise Trouble(why)

    def calm(self):
        """普通に1か所終わった。"""
        self.troubles = self.spotted = self.bad_mornings = 0

    def refine(self, point):
        """着いたのに A の表示が出ない地点: A が出る実際の位置を測り、そこまでの入力を足して決め直す。夜になったら False。"""
        index, old, catalog = point["id"], self.moves_of(point["id"]), self.catalog(point["id"])
        if self.refined.get(index, 0) >= REFINE_LIMIT or self.halted.get(index, 0) >= TEACH_TRIES:
            self.log("  寄せ直しは{}回試した（途中で終わったのは{}回）ので、今回はしない".format(self.refined.get(index, 0), self.halted.get(index, 0)))
            self.miss(index)
            self.calm()
            return True
        if self.battle_on([(float(catalog["dx"]), float(catalog["dy"]))]):
            self.log("  ピンク・虹色のひずみが近いので、寄せ直しはしない")
            self.calm()
            return True
        try:
            outcome, place, facing = self.find(index, old)
            self.log("  ☆へ寄った: {} 位置{} ひずみの方の向き{}".format(outcome, place, None if facing is None else round(facing)))
            if outcome in NOT_SEEN:
                self.trouble(outcome, self.halted, index)
                return True
            if place is not None and teach.distance(place, (float(catalog["dx"]), float(catalog["dy"]))) > RiftRoutes.MATCH_PX:
                outcome, place = "別のひずみ", None
            if place is None:
                self.refined[index] = self.refined.get(index, 0) + 1
                old["refine_note"] = "☆へ寄っても A まで届かない（{}）".format(outcome)
                self.write(self.table)
                self.calm()
                return True
            self.table.setdefault("seen", {})[str(index)] = {      # 測れた A の位置と向き。教え直す時にも使う
                "place": [round(place[0], 1), round(place[1], 1)], "facing": None if facing is None else round(facing),
                "at": time.strftime("%Y-%m-%d %H:%M")}
            self.write(self.table)
            why = []
            try:
                result = self.teacher.refine(catalog, old, place, facing, why)
            except (teach.Blocked, teach.Unsafe) as exc:
                why.append(str(exc))
                result = None
            if result is None and not old.get("lift"):   # 途中に何かある。位置が合っている時（A が出ないだけ）は、道を変えない
                self.log("  まっすぐは足せない（{}）。A が出た所へ、当たった所を避けて行く道を教える".format("・".join(why)))
                result = self.go_around(catalog, old, place, facing, why)
                if result is None:                       # 避けて行く道も無い。当たりながらでも、終点が合うなら使う
                    self.log("  避けて行く道も無い。当たりながら足した入力を確かめる")
                    try:
                        result = self.teacher.refine(catalog, old, place, facing, why, touchy=True)
                    except (teach.Blocked, teach.Unsafe) as exc:
                        why.append(str(exc))
        except RiftRoutes.NightFell:
            return False
        except RiftRoutes.Spotted:
            self.runner._recover()
            self.halt(index)
            self.count_spotted()
            return True
        except (RiftRoutes.Conversation, RiftRoutes.Stuck, teach.Unreadable) as exc:
            self.trouble("{} {}".format(type(exc).__name__, exc), self.halted, index)
            return True
        proof = None if result is None else result.pop("proof", None)
        if proof in teach.SPOTTED_ENDS:
            self.halt(index)
            self.count_spotted()
            return True
        if proof == "night":
            return False
        if proof in ("stuck", "event", "travel_failed"):
            self.trouble(proof, self.halted, index)
            return True
        if proof == "shifted":                           # 終点がずれる朝。入力は変えない（別の朝にもう一度）
            self.log("  {}。入力は変えない".format("・".join(why)))
            self.halt(index)
            self.calm()
            return True
        self.refined[index] = self.refined.get(index, 0) + 1
        self.calm()
        if result is None or result["donut"] != make_registry.REACHED:
            old["refine_note"] = "A が出た所へ決め直しても A まで届かない（{}）".format("・".join(why) or proof)
            self.log("  {}".format(old["refine_note"]))
        else:
            result.pop("refine_note", None)
            self.misses.pop(index, None)
            same = result["taught"] == old["taught"]
            self.table["points"][str(index)] = self.keep(old, dict(result, rift_place=[round(place[0], 1), round(place[1], 1)]))
            self.log("  {}: {}手 ずれ{} 安定さ{} {}".format("入力は前のまま" if same else "決め直した", len(result["moves"]), result["errors"],
                                                     result["stability"], result["donut"]))
        self.write(self.table)
        return True

    @staticmethod
    def keep(old, result):
        """決め直した後も、人が決めたこと（エレベーターを使わない地点・視点を下へ向ける地点・壁に当てて終える入力）を残す。"""
        return dict(result, **{key: old[key] for key in KEPT if old.get(key)})

    def halt(self, index):
        """寄せ直しが割り込みで途中になった（続けば、今回はその地点の寄せ直しをしない）。"""
        self.halted[index] = self.halted.get(index, 0) + 1

    def go_around(self, catalog, old, place, facing, why):
        """A が出た所 place まで、歩いて見つけた当たる所を避けて行く固定移動を教える（壁の反対側などに回る時）。だめなら None。"""
        if old.get("closed") or old.get("drop") is not None or (self.by_hand.get(catalog["id"]) or {}).get("close"):
            why.append("壁に当てて終える地点・飛び降りる地点は、回り込みの道にしない")
            return None
        target, row = self.goal(place, {"origin": old["origin"]})
        self.use_lines(catalog["id"])
        lines = [(o, line) for o, line in self.make_lines(target, row) if not teach.battle_near(self.rifts, self.teacher.origins, o, line)]
        replan = None
        if self.make_replan is not None:
            def replan(origin, hits):
                line = self.make_replan(target, row, origin, hits)
                return None if line is None or teach.battle_near(self.rifts, self.teacher.origins, origin, line) else line
        result = self.teacher.teach(catalog, lines, rift_there=True, replan=replan, hits=list(self.teacher.hits), facing=facing)
        if isinstance(result, dict):
            return result
        why.append(result)
        return None

    @staticmethod
    def goal(place, row):
        """A が出た所 place を終点にして道を作るための (地点, 記録)。届いた回の歩いた跡があれば、それも使う。"""
        return {"dx": place[0], "dy": place[1]}, dict(row, end=[place[0], place[1]], approach={"step": "arrived"})

    def teach_one(self, point, rifts, there):
        """固定移動がまだ無い地点を教える（前に A の位置を測れていれば、そこを終点にする）。夜になったら False。"""
        index = point["id"]
        row, catalog, seen, facing = self.rows[index], self.catalog(index), (self.table.get("seen") or {}).get(str(index)), None
        target, hand = catalog, self.by_hand.get(index)
        if self.breaks.get(index, 0) >= TEACH_TRIES:
            return True
        self.log("#{} {} を教える{}".format(index, row["origin"], "（ひずみが出ている）" if there else ""))
        if hand:
            facing = hand["facing"]
            self.log("  人が決めた道で教える")
        elif seen:
            (target, row), facing = self.goal(seen["place"], row), seen["facing"]
            self.log("  前に測った A の位置 {} を終点にする".format(seen["place"]))
        result = None
        lifted = make_registry.lifted(row) and self.lift_lines is not None and not (hand or {}).get("ground")
        if index in self.drops and (lifted or not (hand or {}).get("drop")):      # ほかの道・エレベーターでは、飛び降りる所の印が付かないので、教えても使えない
            self.fail(index, "飛び降りる地点なのに、人が決めた道を使えない")
            self.relearn.discard(index)
            self.log("  飛び降りる地点なのに、人が決めた道を使えない")
            return True
        if index in self.ladders and (not lifted or (hand or {}).get("ladder") is None):      # ほかの道では、登る入力が付かないので、教えても使えない
            self.fail(index, "はしごの地点なのに、人が決めた屋上の押しとはしごを使えない")
            self.relearn.discard(index)
            self.log("  はしごの地点なのに、人が決めた屋上の押しとはしごを使えない")
            return True
        if index in self.glides and not lifted:
            self.fail(index, "グライドで渡る地点なのに、エレベーターの道を使えない")
            self.relearn.discard(index)
            self.log("  グライドで渡る地点なのに、エレベーターの道を使えない")
            return True
        self.teacher.pitch, self.teacher.drop = (hand or {}).get("pitch") or 0, None
        self.use_lines(index)
        try:
            self.runner.to_field()
            lines = hand["lines"] if hand else (self.lift_lines(index) if lifted else self.make_lines(target, row))
            usable = [(o, line) for o, line in lines if not teach.battle_near(rifts, self.teacher.origins, o, line)]
            if lines and not usable:
                self.log("  ピンク・虹色のひずみが近いので後回し")
                return True
            replan = None
            if self.make_replan is not None and not hand:
                def replan(origin, hits):
                    line = self.make_replan(target, row, origin, hits)
                    return None if line is None or teach.battle_near(rifts, self.teacher.origins, origin, line) else line
            if lifted:
                result = self.teacher.teach_lift(catalog, usable, rift_there=there, closing=(hand or {}).get("close") or (),
                                                 **({"pushes": hand["roof"], "facing": hand["facing"], "roof_view": hand.get("view"), "roof_drop": hand.get("roof_drop"),
                                                     "ladder": hand.get("ladder"), "top": hand.get("top") or (), "top_view": hand.get("top_view")} if (hand or {}).get("roof") else {}),
                                                 **({"glide": self.glides[index][0], "land": self.glides[index][1]} if index in self.glides else {}))
            elif (hand or {}).get("close"):
                result = self.teacher.teach_closed(catalog, usable, hand["close"], facing=facing, rift_there=there, **({"drop": True} if hand.get("drop") else {}))
            else:
                result = self.teacher.teach(catalog, usable, rift_there=there, replan=replan, facing=facing)
        except RiftRoutes.NightFell:
            return False
        except RiftRoutes.Spotted:
            self.runner._recover()
            if not self.table["points"].get(str(index)):
                self.fail(index, "見つかった")
            else:                                            # 前の固定移動がある地点を教え直している。見つかることが続けば、前のものを使う
                self.breaks[index] = self.breaks.get(index, 0) + 1
                self.give_up_relearn(index)
            self.count_spotted()
            return True
        except (RiftRoutes.Conversation, RiftRoutes.Stuck) as exc:
            try:
                self.trouble("{} {}".format(type(exc).__name__, exc), self.breaks, index)
            finally:                                         # その朝を切り上げる時も
                self.give_up_relearn(index)
            return True
        name, proof, old = str(index), None, None
        again = hand and not isinstance(result, dict) and (bool(hand.get("roof")) or any(word in result for word in HAND_AGAIN))      # 人に止められたなど。「進めない」と混ざっていても、次の朝にまた試す（回数は限る）
        if isinstance(result, dict):
            proof = result.pop("proof", None)
            old = self.table["points"][name] if self.worked(index) else None      # 届いたことのある前の固定移動
        spent, cut = False, old is not None and proof in CUT_SHORT   # 使い切った（下で決める）・新しい入力の確かめが途中で終わった（前のものを残して、次の朝にまた試す）
        if again:                                                    # 起動し直すたびに、同じ失敗を繰り返さない（12/1 確認役）
            tries = self.table.setdefault("hand_tries", {})
            count = tries.get(name) or [hand["mark"], 0]
            tries[name] = [hand["mark"], (count[1] if count[0] == hand["mark"] else 0) + 1]
            spent = tries[name][1] >= HAND_LIMIT
            if spent:
                self.table.setdefault("by_hand", {})[name] = hand["mark"]
        elif hand and isinstance(result, dict):
            self.table.get("hand_tries", {}).pop(name, None)         # 決まった
        if hand and not again and not cut:
            self.table.setdefault("by_hand", {})[name] = hand["mark"]        # この道は試した（決まらなくても、同じ道では教え直さない）
        if cut:
            self.breaks[index] = self.breaks.get(index, 0) + 1
            self.give_up_relearn(index)
            self.log("  確かめが途中で終わったので、届いたことのある前の固定移動を残す（{}）".format(proof))
        elif isinstance(result, dict):
            for key in ("ground", "pitch"):                  # 届いた時はエレベーターだったが地上の道で届く・視点を下へ向ける
                if (hand or {}).get(key):
                    result[key] = hand[key]
            if old is not None and result["donut"] != make_registry.REACHED:      # 届くまでは、前のものも表に残す（途中で落ちた時は、次に起動した時に戻す）
                self.table.setdefault("kept", {})[name] = old
            self.table["points"][name] = result
            self.relearn.discard(index)
            self.table["failed"].pop(name, None)
            self.table.setdefault("cameras", {})[result["origin"]] = result["camera"]
            self.teacher.cameras[result["origin"]] = result["camera"]
            self.log("  決まり: {}手 {:.0f}秒 ずれ{} 安定さ{} 当たり{} A の表示 {} {}".format(
                len(result["moves"]), result["seconds"], result["errors"], result["stability"], result["touches"],
                result["prompt_seen"], result["donut"] or ""))
        else:
            self.fail(index, result, again)
            if spent:                                        # 固定移動が無い地点でも、起動し直した後に、同じ道では教えない（道を直せばまた教える）
                self.table["failed"][name].pop("temporary", None)
                self.table["failed"][name]["given_up"] = True
                self.relearn.discard(index)                  # 届いたことのある前の固定移動があれば、この起動でもそれを使う
                self.log("  同じ道で{}回決まらなかったので、道を直すまで教えない".format(HAND_LIMIT))
            self.breaks[index] = self.breaks.get(index, 0) + bool(again)
            if not again:
                self.relearn.discard(index)                  # 教え直せない。前のものがあれば、それを使う
            self.give_up_relearn(index)
            self.log("  決められない: {}".format(result))
        self.write(self.table)
        if proof in teach.SPOTTED_ENDS:
            self.count_spotted()
            return True
        if proof == "night":
            return False
        if proof in ("stuck", "event", "travel_failed") or (not isinstance(result, dict) and TEMPORARY[0] in result):
            self.trouble(proof or result)
            return True
        if isinstance(result, dict) and there and not cut and result["donut"] != make_registry.REACHED and proof != "other_rift":
            tried = self.refined.get(index, 0)
            try:
                return self.refine(point)                    # ひずみが出ているのに A まで届いていない。その場で寄せ直す
            finally:
                self.put_back(name, old, index if self.refined.get(index, 0) == tried < REFINE_LIMIT else None)      # 見つかった・夜・会話・終点がずれる朝などで、寄せ直しが途中で切れた
        self.calm()
        return True

    def put_back(self, name, old, later=None):
        """教え直した入力でドーナツ選択まで届かなければ、届いたことのある前の固定移動（old。無ければ None）に戻す。
        later は、寄せ直しが途中で切れた地点の番号: 試した印も消して、次の朝（起動し直した時も）にまた教え直す。続けば、この回では前の固定移動を使う。"""
        if old is None:
            return
        kept = self.table.get("kept") or {}
        kept.pop(name, None)
        if not kept:
            self.table.pop("kept", None)
        if (self.table["points"].get(name) or {}).get("donut") != make_registry.REACHED:
            self.table["points"][name] = old
            self.log("  教え直した入力では届かないので、届いたことのある前の固定移動に戻した")
            if later is not None:
                (self.table.get("by_hand") or {}).pop(name, None)
                self.breaks[later] = self.breaks.get(later, 0) + 1
                self.relearn.add(later)
                self.give_up_relearn(later)
                self.log("  寄せ直しが途中で切れた（{}）".format("次の朝にまた教え直す" if later in self.relearn else "続いたので、今回は前の固定移動を使う"))
        self.write(self.table)                               # 印を消したものを、1回で書く（書く前に落ちても、kept から戻る）

    def give_up_relearn(self, index):
        """教え直しが途中で切れることが続いた地点は、この回では前の固定移動を使う（次に起動した時に、また教え直す）。
        届いたことのある前の固定移動がある地点は、1回少なくあきらめる（見つかることが SPOTTED_LIMIT 回続くと、調査の全体が止まるため）。"""
        if self.breaks.get(index, 0) >= TEACH_TRIES - int(self.worked(index)):
            self.relearn.discard(index)

    def fail(self, index, why, again=False):
        """決められなかった理由を残す。移動できない・見つかったなど一時的な理由は、次の朝にまた試せるように回数を数える。"""
        before = (self.table["failed"].get(str(index)) or {}).get("temporary", 0)
        entry = {"why": why, "at": time.strftime("%Y-%m-%d %H:%M")}
        if again or temporary(why):
            entry["temporary"] = before + 1
        self.table["failed"][str(index)] = entry
        self.write(self.table)

    # -------------------------------------------------------- 全体
    def run(self, mornings=200, now=False):
        """朝ごとに流す。now なら、最初の1回は朝にせず、今出ているひずみで始める（届いても、別の朝には数えない）。"""
        runner = self.runner
        started = time.strftime("%Y-%m-%d %H:%M:%S")
        try:
            for number in range(1, mornings + 1):
                runner.check_stop()
                if self.swap is not None and self.swap():
                    return SWAPPED
                if self.refresh is not None:
                    try:
                        self.refresh()
                    except (OSError, ValueError) as exc:     # 登録データが使われている・人が決めた道の書きかけ。次の朝にまた書く
                        self.log("  登録データを書けない: {}".format(exc))
                wanted = set(self.wanted())
                more = self.explore is not None and any(self.extra_tries.get(i, 0) < EXTRA_TRIES for i in self.extras)      # まだ届いていない地点が残っている
                if not wanted and not more:
                    left = sorted(i for i, count in self.misses.items() if count >= MISS_LIMIT and not self.confirmed(i))
                    return "残りは、今回はもう行かない地点だけ {}".format(left) if left else "全部仕上がった"
                if not more and not any(self.moves_of(i) or self.teachable(i) for i in wanted):
                    return "残りは、固定移動を決められない地点だけ"
                try:
                    rifts, seen = morning(runner, self.log, rest=not (now and number == 1))
                except NoMorning as exc:
                    if self.lost_input is not None and self.lost_input(DIM_WAIT):
                        continue                             # 入力が届いていなかった。届くようになったので、朝からやり直す
                    self.bad_mornings += 1
                    if self.bad_mornings >= BAD_MORNINGS:
                        return str(exc)
                    self.log("  朝に戻せないので、やり直す（{}回目）".format(self.bad_mornings))
                    runner._recover()
                    continue
                self.rifts = rifts
                self.teacher.avoid = lambda origin, line, now=rifts: teach.battle_near(now, self.teacher.origins, origin, line)
                here = {p["id"] for p, _r in RiftRoutes.match(rifts, runner.points)}
                by_id = {p["id"]: p for p in runner.points}
                ready = sorted((i for i in here & wanted if self.moves_of(i)), key=lambda i: (self.order(i), i))
                fresh = sorted(i for i in here & wanted if self.teachable(i))
                later = sorted(i for i in wanted - here if self.teachable(i) and not self.worked(i))      # 届いたことのある入力を教え直すのは、ひずみが出ていて確かめられる朝だけ
                self.log("朝{}（{}）: 出ている登録地点 {} / 確かめる {} / 教える {} / 残り {}".format(
                    number, "朝の画面を見た" if seen else "昼のまま", sorted(here), ready, fresh, len(later)))
                try:
                    if not self.day(ready, fresh, later, by_id, number, seen, started):
                        self.log("  夜になったので、次の朝へ")
                    self.bad_mornings = 0                    # 切り上げずに終わった朝（行く地点が無かった朝も）
                except Trouble as exc:
                    if self.lost_input is not None and self.lost_input(0.0):
                        self.troubles = 0
                        continue
                    self.bad_mornings, self.troubles = self.bad_mornings + 1, 0
                    if self.bad_mornings >= BAD_MORNINGS:
                        return "想定外が続いた（{}）".format(exc)
                    self.log("  想定外が続いたので、この朝は切り上げて朝からやり直す")
                    runner._recover()
            return "指定の朝の回数まで行った"
        except ConnectionLost:
            raise
        except (RiftRoutes.StopRun, core.StopSurvey) as exc:
            return str(exc)
        finally:
            try:
                self.teacher.console.neutral()
            finally:
                self.write(self.table)

    def day(self, ready, fresh, later, by_id, number, seen, started):
        """1つの朝の分。夜になったら False。"""
        try:
            for index in ready:
                if not self.visit(by_id[index], number, seen, started):
                    return False
            for index in fresh:
                if not self.teach_one(by_id[index], self.rifts, True):
                    return False
            for index in later:
                if not self.teach_one(by_id[index], self.rifts, False):
                    return False
            return self.try_extras()
        except RiftRoutes.NightFell:
            return False

    # -------------------------------------------------------- まだ届いていない地点
    def extras_here(self):
        """この朝に緑で出ている、まだ届いていない地点（試した回数の少ない順）。ピンク・虹色・「?」のひずみが近い地点は除く。"""
        green = [(r["x"], r["y"]) for r in self.rifts if r["kind"] == rm.KIND_WILD]
        out = []
        for index in self.extras:
            place = (float(self.points[index]["dx"]), float(self.points[index]["dy"]))
            if (self.extra_tries.get(index, 0) < EXTRA_TRIES and any(teach.distance(place, g) <= RiftRoutes.MATCH_PX for g in green)
                    and not self.battle_on([place])):
                out.append(index)
        return sorted(out, key=lambda i: (self.extra_tries.get(i, 0), i))

    def look_further(self):
        """定点2か所の地図に映らない地点がまだ残っている時だけ、MORE_SPOTS の移動スポットでも地図を読み、この朝に出ているひずみに足す。"""
        for spot, ids in RiftRoutes.MORE_SPOTS:
            if any(i in self.extras and self.extra_tries.get(i, 0) < EXTRA_TRIES for i in ids):
                self.runner.to_field()
                if self.runner.travel(spot):
                    self.rifts = RiftRoutes.merge(self.rifts, self.runner.read_view())
                else:
                    self.log("  {} へ移動できないので、その近くのひずみは読まない".format(spot))

    def try_extras(self):
        """確かめる地点を回り終えた朝の残りの時間に、まだ届いていない地点を試す。夜になったら False。"""
        started = self.runner.console.now()
        if self.explore is not None:
            try:
                self.look_further()
            except (core.NightFell, RiftRoutes.NightFell):
                return False
            except (core.Spotted, RiftRoutes.Spotted):
                self.count_spotted()
            except (core.Conversation, RiftRoutes.Conversation, RiftRoutes.Stuck) as exc:
                self.trouble("{} {}".format(type(exc).__name__, exc))
        extras = self.extras_here() if self.explore is not None else []
        for index in extras:
            if self.runner.console.now() - started > EXTRA_SECONDS:
                break
            self.extra_tries[index] = self.extra_tries.get(index, 0) + 1
            self.log("まだ届いていない #{} を試す".format(index))
            try:
                self.runner.to_field()
                self.runner.start_walk()                 # 調査プログラムが移動するので、前の地点から歩いて来た道は使えない（見つかった時に、その道を走らない）
                row = self.explore(index)
            except (core.NightFell, RiftRoutes.NightFell):
                return False
            except (core.Spotted, RiftRoutes.Spotted):
                self.count_spotted()
                continue
            except (core.Conversation, RiftRoutes.Conversation, RiftRoutes.Stuck) as exc:
                self.trouble("{} {}".format(type(exc).__name__, exc))
                continue
            except core.StopSurvey as exc:
                if not any(word in str(exc) for word in ("戻れない", "会話が終わらない")):      # 停止の指示・時間の上限・映像なし
                    raise
                self.trouble(str(exc))
                continue
            self.log("  #{} {}".format(index, row["outcome"]))
            if row["outcome"] == make_registry.REACHED:
                self.extras.remove(index)
            if row["outcome"] in teach.SPOTTED_ENDS:
                self.count_spotted()
            elif row["outcome"] == "event":
                self.trouble("event")
            else:
                self.calm()
        return True


def left_over(flag):
    """前の実行の時に置かれたまま残っている指示か（この版を読み込んだ後に置かれたものは、この実行への指示）。"""
    try:
        return flag.stat().st_mtime <= LOADED
    except OSError:
        return False


def read_target(path):
    """前につないだ PokeCon（pid・profile）。無い・読めない時は空。"""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def dimmed(frame):
    """長い間入力が届かず、Switch が画面を暗くしているか（文字や印の白も暗くなる）。"""
    return float(np.percentile(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), 99.9)) < DIM_LEVEL


def wait_for_input(console, log, should_stop, until):
    """入力が届くまで待つ。L（害が無い）を押しても画面が暗いままなら、入力は届いていない。
    USB が付き直した後、PokeCon の主画面のつながりが古いままで、送った入力がどこにも届かないことがあった（11/30 05:52）。
    映像が取れない間も待つ。シリアルを開き直している間など、入力を送れない時は LOST_LIMIT 秒まで待つ（戻らなければ ConnectionLost）。
    停止・入れ替えの指示、時間の上限（until）なら RiftRoutes.StopRun。"""
    told, lost = None, None
    while True:
        why = "L を押しても画面が暗いまま"
        try:
            console.press("L", 120)
            lost = None
            console.sleep(1.0)
            if not dimmed(console.frame()):
                if told is not None:
                    log("入力が届くようになったので続ける")
                return
        except ConnectionLost as exc:
            lost = console.now() if lost is None else lost
            if console.now() - lost > LOST_LIMIT:
                raise
            why = str(exc)
        except core.StopSurvey as exc:
            if "映像" not in str(exc):
                raise RiftRoutes.StopRun(str(exc))
            why = str(exc)
        now, reason = console.now(), should_stop() or (SWAPPED if SWAP.exists() else None)
        if reason or now >= until:
            raise RiftRoutes.StopRun(reason or "入力が届かない")
        if told is None or now - told >= 600.0:
            log("入力が届いていない（{}）。届くまで待つ".format(why))
            told = now
        console.sleep(INPUT_WAIT)


def lost_input(console, log, should_stop, until, wait):
    """つまずいた後に、入力が届いていないせいかを確かめ、そうなら届くまで待つ（その時は True）。届いている時は False。
    届いていなければ、L を押し続けても Switch は約5分で画面を暗くするので、wait 秒まで暗くなるのを待つ。
    暗転の1枚と取り違えないように、間を空けた2枚で見る。"""
    limit = console.now() + wait
    while not should_stop():
        if dimmed(console.frame()):
            console.sleep(2.0)
            if dimmed(console.frame()):
                wait_for_input(console, log, should_stop, until)
                return True
        if console.now() >= limit:
            return False
        console.press("L", 120)
        console.sleep(INPUT_WAIT)
    return False


def morning(runner, log, rest=True):
    """朝に戻して（rest の時）、出ているひずみを読む。([ひずみ], 朝の画面を見たか)。途中でつまずいても落ちずにやり直す（3回まで）。"""
    for _ in range(3):
        try:
            runner.to_field()
            seen = rest and runner.to_morning() == "morning"
            return runner.read_rifts(), seen
        except RiftRoutes.TROUBLES as exc:
            log("  朝に戻す途中: {} {}".format(type(exc).__name__, exc))
            runner._recover()
    raise NoMorning("朝に戻せない")


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="固定移動を、朝ごとに出ているひずみで確かめながら仕上げる")
    parser.add_argument("--hours", type=float, default=8.0)
    parser.add_argument("--mornings", type=int, default=300)
    parser.add_argument("--only", default="", help="地点の番号（カンマ区切り）")
    parser.add_argument("--now", action="store_true", help="最初の1回は朝にせず、今出ているひずみで始める")
    parser.add_argument("--forget", default="", help="今の固定移動を使わずに教え直す地点の番号（カンマ区切り）。測れた A の位置は使う")
    parser.add_argument("--again", action="store_true", help="run_tour.py が始め直した時（停止の指示を消さない）")
    parser.add_argument("--pid", default=None)
    parser.add_argument("--profile", default=None)
    args = parser.parse_args(argv)
    if LOCK.exists():
        print("実機ロック中なので開始しません。")
        return 3
    return alone(RUNNING, lambda: drive(args))


def drive(args):
    """調べる・教える・確かめる（主画面だけ）。"""

    import http.client
    import tempfile
    import pokecon_ctl as ctl
    from survey_console import BridgeConsole

    if args.again and STOP.exists():
        print("停止の指示があるので、始め直しません。")
        return 0
    for flag in (STOP, SWAP):
        if left_over(flag):
            flag.unlink()
    place = replay_tool.PLACE
    (place / "shots").mkdir(parents=True, exist_ok=True)
    memo = place / "target.json"                      # 最初につないだ PokeCon。始め直した時は、同じ profile にだけつなぐ（開き直すと pid は変わる）
    profile = read_target(memo).get("profile") if args.again else None
    try:
        target = ctl.choose_target(argparse.Namespace(pid=None if profile else args.pid, profile=profile or args.profile))
    except ctl.Unreachable as exc:
        print("PokeCon につながらない: {}".format(exc), flush=True)
        return LOST_CODE
    memo.write_text(json.dumps({"pid": target.get("pid"), "profile": target.get("profile")}), encoding="utf-8")
    console = BridgeConsole(ctl.Client(target, timeout=15.0), LOCK,
                            errors=(ctl.RequestFailed, ctl.Unreachable, http.client.HTTPException, OSError))
    console.neutral(reset=True)                       # 主画面だけ。副画面には触らない

    def should_stop():
        return "停止の指示" if STOP.exists() else ("実機ロックが有効になった" if LOCK.exists() else None)

    def log(text):
        print("{} {}".format(time.strftime("%H:%M:%S"), text), flush=True)

    runner = RiftRoutes.FixedRunner(console, should_stop=should_stop, hours=args.hours, log=log)
    try:
        gone = drop_discarded(runner, log)            # 入れ替えの直後は、前の版が書いた登録（破棄した地点も入っている）を読む
    except ValueError as exc:
        log("破棄した地点の一覧を読めないので、始めない: {}".format(exc))
        return DATA_CODE
    survey = core.Survey(console, results=tempfile.mkdtemp(prefix="fixed_tour_"), hours=args.hours + 1.0, should_stop=should_stop)
    origins, table, rows, safety = survey.origins, teach.read_moves(), teach.sources(), teach.Safety(survey.road)
    if put_back_kept(table):
        log("前の実行が、教え直した入力の確かめの途中で終わっていたので、届いたことのある前の固定移動に戻した")
        teach.write_moves(table)
    forget = {int(t) for t in args.forget.split(",") if t.strip()}
    for index in sorted(forget):
        log("#{} の固定移動を教え直す".format(index))
        table["failed"].pop(str(index), None)
    hand = read_by_hand(BY_HAND)
    for key, failed in table["failed"].items():           # 一時的な理由で決められなかった地点は、起動し直したらまた試す（使い切った道は、直すまで試さない）
        if failed.get("given_up") and int(key) in hand:
            continue
        failed.pop("given_up", None)
        if failed.get("temporary") or (any(word in failed["why"] for word in TEMPORARY) and "進めない" not in failed["why"]):
            failed["temporary"] = 1
    teacher = teach.Teacher(runner, survey, safety, origins, teach.known_cameras(table, rows), log)

    def write(changed):
        teach.put_search(changed, safety)
        teach.write_moves(changed)

    if teach.put_search(table, safety):
        teach.write_moves(table)
    closing = {i for i, item in hand.items() if item["close"]}
    for key, item in table["points"].items():             # 決まった固定移動のうち、何にも当たらない道の区間は、ほかの地点の道にも使える（破棄した地点の道は使わない）
        if item["origin"] in origins and not item.get("touches") and not item.get("closed") and int(key) not in closing and int(key) not in gone and item.get("stability") == 1.0 and all(len(move) >= 5 for move in item["moves"]):
            points = path_points(origins[item["origin"]], item)
            for a, b in zip(points, points[1:]):
                teacher.trails.add(a, b)

    def history():
        taught = {int(k): v.get("taught") for k, v in table["points"].items()}
        return make_registry.replay_counts(make_registry.rows_of(place / "results.jsonl"), taught)

    diag = place / "diag"                             # 届かなかった回・寄せで A が出た時の画面（地点ごとに1枚ずつ。上書き）
    diag.mkdir(parents=True, exist_ok=True)

    def keep_screen(name, frame=None):
        cv2.imwrite(str(diag / "{}.png".format(name)), console.frame() if frame is None else frame)

    teacher.on_miss = lambda index: keep_screen("{}_prove".format(index))

    def on_end(entry, number, outcome):
        """届かなかったワープごとに、終わった所の画面（地点ごとに、何回目かで1枚ずつ。上書き）と位置を残す。"""
        keep_screen("{}_end{}".format(entry.get("id"), number))
        try:
            place = survey.map_position()
        except core.Conversation:                         # 地図を開けない（見つかった・会話）。この後の手順で確かめる
            place = None
        except ConnectionLost:                            # 入力を送れない。全体を終わらせず、つながるまで待つ（run_tour）
            raise
        except core.StopSurvey as exc:
            raise RiftRoutes.StopRun(str(exc))
        log("    {}回目のワープ: {} 位置{} 前へ{}回".format(number, outcome, place, runner.detail.get("nudges")))
        if place is None:                                 # 地図が開いたままかもしれない。次のワープの前に、フィールドへ戻す
            runner.to_field()

    runner.on_end = on_end

    def record(entry, result):
        row = replay_tool.checked(result, entry, survey.map_position, core.Conversation, RiftRoutes.MATCH_PX)
        make_registry.append_row(place / "results.jsonl", row)
        if row["outcome"] != make_registry.REACHED:
            cv2.imwrite(str(place / "shots" / "{}.jpg".format(entry["id"])), cv2.resize(console.frame(), (640, 360)))
            keep_screen("{}_visit".format(entry["id"]))
        if row["outcome"] == "no_prompt":
            around(console, diag / "{}_around.png".format(entry["id"]), survey.map_position)
        return row

    def make_lines(point, row):
        return teach.lines_for(point, row, origins, survey, safety)

    teacher.headings = lambda: view_headings(console)
    teacher.trace = lambda: Traced(console, runner)
    survey.headings = lambda: view_headings(survey.console)
    teacher.roof_lines = {i: item["roof"] for i, item in survey.assists.items() if item.get("roof")}
    teacher.top_lines = {i: item.get("over") or item["top"] for i, item in survey.assists.items() if item.get("over") or item.get("top")}

    def lift_lines(index):
        """エレベーターの足元までの、壁から離した道（近い移動スポットから LIFT_ORIGINS か所）。ゾーン・危険な場所の近くを通るものは使わない。"""
        place = (survey.assists.get(index) or {}).get("elevator")
        cell = None if place is None else survey.road.snap(float(place[0]), float(place[1]), 12)
        out = []
        for name, spot in origins.items() if cell is not None else ():
            start = (float(spot["dx"]), float(spot["dy"]))
            if teach.distance(start, place) <= LIFT_PX:
                x, y = survey.road.world(*cell)
                line = teach.roomy_line(survey, {"dx": x, "dy": y}, spot, {"origin": name})
                line = foot_line(survey.assists.get(index) or {}, name, line, (x, y), lambda spot, start=spot, name=name: teach.roomy_line(survey, {"dx": spot[0], "dy": spot[1]}, start, {"origin": name}))
                if line and safety.path(start, line) >= teach.SAFE_PX:
                    out.append((sum(teach.distance(a, b) for a, b in zip([start] + list(line[:-1]), line)), name, line))
        return [(name, line) for _length, name, line in sorted(out)[:LIFT_ORIGINS]]

    def make_replan(point, row, origin, hits):
        line = teach.roomy_line(survey, point, origins[origin], row if origin == row["origin"] else teach.end_only(row), hits)
        start = (float(origins[origin]["dx"]), float(origins[origin]["dy"]))
        return line if line and safety.path(start, line) >= teach.SAFE_PX else None

    only = [int(t) for t in args.only.split(",") if t.strip()] or None
    tour = Tour(teacher, table, survey.points, rows, make_lines, make_replan, write, record,
                lambda index, moves: locate(survey, runner, index, moves, lambda frame: keep_screen("{}_A".format(index), frame)), history, log, only=only,
                refresh=lambda: make_registry.main([]))
    tour.by_hand = {i: dict(item, lines=[(name, line) for name, line in item["lines"] if name in origins
                                         and safety.path((float(origins[name]["dx"]), float(origins[name]["dy"])), line) >= teach.SAFE_PX])
                    for i, item in hand.items()}
    tour.by_hand = {i: item for i, item in tour.by_hand.items() if item["lines"]}      # ゾーン・危険な場所に近い道は使わない
    tour.drops = {i for i, item in hand.items() if item["drop"]}
    tour.ladders = {i for i, item in survey.assists.items() if item.get("ladder") is not None}
    tour.glides = {i: (float(item["glide"]), item["land"]) for i, item in survey.assists.items() if item.get("glide") is not None}
    tour.relearn = (forget | new_ways(tour.by_hand, table)) & {int(k) for k in table["points"]}
    until = console.now() + args.hours * 3600.0
    tour.lost_input = lambda wait: lost_input(console, log, should_stop, until, wait)
    tour.swap, tour.lift_lines, tour.use_lines = SWAP.exists, lift_lines, survey.use_lines
    changed = teach.limit_nudges(table, teacher, history())
    if changed:
        log("塗り分けと、届いた回の歩数に合わせて、前へ出てよい歩数を変えた: {}".format(changed))
        teach.write_moves(table)
    explorer = core.Survey(console, results=HERE / "results", hours=args.hours + 1.0, should_stop=should_stop)
    reached = {row["id"] for row in explorer.rows if row.get("outcome") == make_registry.REACHED}
    explorer.headings = lambda: view_headings(console)

    def explore(index):
        """まだ届いていない地点を調査の動きで試す。届かなければ、止まった所でまわり一周の画面を残す（歩かない）。"""
        row = explorer.survey_target(index)
        if row["outcome"] in LOOK_ENDS and row.get("origin"):      # 移動先を決められなかった時は、ワープしていない（関係の無い所の画面になる）
            around(console, diag / "{}_extra.png".format(index), explorer.map_position)
        return row

    explore.survey = explorer
    tour.explore, tour.extras = explore, sorted(i for i, item in explorer.assists.items() if (item.get("elevator") or item.get("again")) and i not in reached and i not in gone and i not in explorer.zone_points)
    log("調査の動きで試す、まだ届いていない地点（ゾーンの中・破棄・届いた地点を除く）: {}".format(tour.extras))
    log("仕上がっていない地点 {} か所 / 固定移動あり {} か所".format(len(tour.wanted()), len(table["points"])))
    reason, code = "想定外の例外", 0
    try:
        wait_for_input(console, log, should_stop, until)               # 画面が暗くなっていたら起こす。入力が届かなければ、届くまで待つ
        reason = tour.run(args.mornings, args.now)
        while reason.startswith("映像を取得できない"):                 # 映像の機器が付き直した後など。戻るまで待って、朝からやり直す
            wait_for_input(console, log, should_stop, until)
            reason = tour.run(args.mornings)
    except ConnectionLost as exc:
        reason, code = str(exc), LOST_CODE
    except RiftRoutes.StopRun as exc:
        reason = str(exc)
    except KeyboardInterrupt:
        console.neutral()
        reason = "Ctrl+C"
    finally:
        try:
            make_registry.main([])
        except Exception as exc:                          # 終了コード（入れ替え・つなぎ直し）を、登録データの失敗で変えない
            log("登録データを作れない: {!r}".format(exc))
    log("終了: {}。固定移動あり {} か所 / 決められない {} か所".format(reason, len(table["points"]), len(table["failed"])))
    return SWAP_CODE if reason == SWAPPED else code


if __name__ == "__main__":
    sys.exit(main())
