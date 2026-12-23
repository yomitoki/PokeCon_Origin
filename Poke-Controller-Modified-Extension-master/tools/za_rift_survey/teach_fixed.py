# -*- coding: utf-8 -*-
"""届いた地点の固定移動（決まった入力の並び）を、実機で位置を測りながら決める（F068）。主画面だけを動かす。

1地点の流れ:
    1. 届いた回の歩いた跡と道の地図から、折れ線を作る（壁から離れている順に試す）
    2. 移動スポットへワープし、折れ線の角ごとに地図で位置を読みながら歩く。押した入力をそのまま並べたものが固定移動
    3. もう一度ワープし、位置を読まずに同じ入力だけを押して、終点が合うか確かめる（2回続けて合えば決まり）
    毎回同じだけずれる時は、着いた所から足りない分を歩いて足す。着く所が毎回違う時は決まりにしない。
ひずみが出ている朝は、コマンドと同じ流れ（RiftRoutes.FixedRunner.go）で A を1回押し、ドーナツ選択が出るかも見る（選ばず B で戻る）。
別の朝にも届くかは fixed_tour.py か replay_registered.py で確かめる。

安全: 歩く前の折れ線・押した先・実際の位置・横移動・最後の寄せが、ワイルドゾーンと危険な場所へ近づいたら、その道は決まりにしない。
    見つかったら来た道を戻って離れ、その地点の検証は続けずに次へ進む（ユーザー指定 11/23）。ピンク・虹色のひずみのそばは避ける。
    地図を開けない・会話・夜の時も落ちずに、その地点を決められないとして次へ進む。

使い方（Poke-Controller-Modified-Extension-master で）:
    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\teach_fixed.py --only 44,50
    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\teach_fixed.py --hours 3
止める: tools\\za_rift_survey\\stop.flag を作る、または Ctrl+C
結果: tools\\za_rift_survey\\data\\fixed_moves.json（決まった固定移動と、決められなかった理由）
"""
import argparse
import collections
import heapq
import json
import math
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (REPO / "SerialController", REPO, HERE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import make_registry                                                                 # noqa: E402
import survey_core as core                                                           # noqa: E402
from run_survey import LOCK, RUNNING, STOP                                           # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftMap as rm                # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftRoutes                   # noqa: E402

MOVES = HERE / "data" / "fixed_moves.json"

DASH_SPEED, DASH_LEAD, WALK_SPEED, WALK_LEAD = RiftRoutes.DASH_SPEED, RiftRoutes.DASH_LEAD, RiftRoutes.WALK_SPEED, RiftRoutes.WALK_LEAD
reach_of = RiftRoutes.reach_of
MAX_PUSH_MS = 4000                           # 1回に押し続ける上限。間に見つかった・会話・夜を確かめる
DASH_FROM = 14.0                             # これより遠ければ走る
VERTEX_PX, FINAL_PX = 4.0, 1.5               # 折れ線の角・終点に着いたとする距離
IDLE_PUSHES, REST_PX = 2, 3.5                # 押しても動かないのが続いたらやめる回数。終点がこれ以内なら、そこを終点にする
CHECK_PX = 2.5                               # 固定移動だけで着いた終点のずれの許し
TIGHT_PX = 1.9                               # A が出た位置へ足す時は、毎回これ以上同じ方へずれるなら、許しの内でも直す
TIGHT_SAME = 1.5                             # その時の「同じ方へずれる」（2回の終点の差）
SAME_PX = 3.0                                # 2回の終点がこれ以内なら、毎回同じずれ（足りない分を足して直せる）
EXTEND_PX = 40.0                             # これより大きいずれは足さない（道の途中で引っかかっている）
STABLE_TRIES, EXTENDS = 5, 2                 # 同じ入力で確かめる回数の上限・毎回同じずれの時に足す回数の上限
POINT_SECONDS = 900.0                        # 1地点で、新しい道を試し始める時間の上限
BEFORE_PX = 3.0                              # 届いた位置が無い地点は、ひずみの手前これだけの所を終点にする
SAFE_PX = 5.0                                # 歩く前の折れ線が、ワイルドゾーン・危険な場所へこれより近づくものは使わない
SEARCH_ROOM = 40.0                           # 終点からゾーン・危険な場所までこれだけ離れた地点だけ、見つからない時にまわりを歩いて探す
#                                              （終点のずれ 実測で最大 31 + 着いた所から前へ 7 + まわり 4 px）
LIFT_WALKS = 3                                # 人が決めた入力でエレベーターの台へ入る地点で、足元まで当たらずに歩けるまで、同じ道を歩く回数
ROOF_PROVE_PX = 8.0                            # 上がった所が地点からこれより遠く、屋上の入力がまだ無い時は、ドーナツ選択まで行く確かめを省く（12/1 #101: 2分むだになった）
ROOF_BLOCKS = 3                                # 屋上の経由点へ歩く時に、止められても同じ向きへ押し直す回数（段差は押し直すと越える。横へは回り込まない）
ROOF_OFF_PX = 3.0                              # 人が決めた屋上の押しで、測ってある所からこれより離れて着いたら、残りを押さない
ROOF_VIEW = 15.0                               # 人が決めた屋上の押しで、上がった所の視点の向きが、測ってある値とこれより違えば押さない（度）
OFF_GOAL = "終えた所が地点から離れている"     # 壁に当てて終えた所が違う（手すりを越えなかったなど）。次の朝にまた試す
OFF_SIDE = "終えた所から見た地点の向きが合わない"      # 手すりの手前で止まり、地点のすぐそばで終えた時など（12/1 確認役）。次の朝にまた試す
OFF_END = "終点が合わない"                    # 入力だけの再生で、終点が合わない。人が決めた道だけ、次の朝にまた試す
NEAR_EDGE = "壁に当てる押しの先がゾーンか危険な場所に近い"      # 押す前の位置が数 px 違うだけで断ることがある（12/1 #117）。押さずにやめて、次の朝にまた試す
CLOSED_PX, CLOSED_NEAR, CLOSED_TURN = 8.0, 4.0, 100.0      # 壁に当てて終えた所: 地点からの距離の上限・それより近ければ向きを見ない・ひずみの方の向きとの差の上限
BUMPED = "歩く途中で何かに当たった"            # 人などに止められながら着いた。次の朝にまた試す
BUMP = 0.6                                    # 見込みのこれだけも動かなければ、止められたとみなす（地図の読みは 1px 揺れるので、少し短いだけでは決めない）
LIFT_MISSES = 2                               # エレベーターに乗れなくてもやり直す回数（人に当たるなど）。乗る確かめ・寄せ・屋上の再生のそれぞれで
LIFT_TURN = 20.0                             # エレベーターで上がった所の視点の向きが、2回でこれより違えば決まりにしない（度）
FALL_PX = (4.0, 12.0)                        # グライドで渡れなかった時に落ちる所（飛ぶ向きへ合わせて歩いた所からの距離。縁の下・向かいの壁のあたり）
NEAR_PX = 3.0                                # 実際の位置・押した先が、これより近づいたら決まりにしない
WARP_PX = 10.0                               # ワープした位置が、移動スポットの登録位置からこれより違えば使わない
BATTLE_PX = RiftRoutes.BATTLE_PX             # ピンク・虹色のひずみから、これより近くを通る道は今回は使わない
ROOM_PX = 5.0                                # 道の線は、壁からこれだけ離す（離せない細い所では、離せる分だけ）
TOUCH = 0.92                                 # 見込みのこれだけも動かなければ、何かに当たって滑った
TOUCHY_TRIES = 2                             # 当たりながら着いた道しか無い時に、確かめる道の数
EASES = 2                                    # 当たりながら着いた跡を、壁から離して試す回数（移動スポットごと）
EASE_PX = 3.0                                # 当たって滑った区間を、壁からこれだけ離す
STITCHES = 3                                 # 歩いて当たらなかった区間をつないだ道を試す回数（移動スポットごと）
JOIN_PX = 3.0                                # 区間どうしを、この距離以内ならつなぐ
REPLANS = 2                                  # 当たった所を避けて、届いた時の移動スポットから引き直す回数
MAX_WAYS = 8                                 # 1地点で試す道の数の上限
OWN_WAYS = 5                                 # そのうち、届いた時の移動スポットからの道。残りは別の移動スポットから（出る所に障害物がある時: 11/29 #143）
HIT_AHEAD, HIT_RADIUS = 5.0, 5.0             # 当たった所の少し先を、この半径の壁とみなす
POSTPONE = 3                                 # ピンクのひずみのために後回しにする回数
SAME_FINAL = 10.0                            # ひずみの方の向きの違いがこれ以内で入力も同じなら、決め直しとみなさない（回数を数え直さない）
SPOTTED_ENDS = ("spotted", "spotted_stuck")  # 見つかった（その地点の検証は続けない）


class Blocked(Exception):
    """途中で進めない。"""

    def __init__(self, position, heading):
        super().__init__("進めない ({:.0f}, {:.0f}) 向き {:.0f}".format(position[0], position[1], heading))
        self.position, self.heading = position, heading


class Unsafe(Exception):
    """ゾーンや危険な場所へ近づく。"""


class Unreadable(Exception):
    """地図で位置を読めない・移動先を確かめられない。"""


# ---------------------------------------------------------------- 計算
def distance(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def heading_to(a, b):
    """a から b への向き（地図の角度。0=東、90=北）。"""
    return math.degrees(math.atan2(a[1] - b[1], b[0] - a[0])) % 360


def turn(a, b):
    """向き b から a への差（-180〜180）。"""
    return (a - b + 180) % 360 - 180


def ahead(position, heading, length):
    """その向きへ length 進んだ所。"""
    return position[0] + length * math.cos(math.radians(heading)), position[1] - length * math.sin(math.radians(heading))


def stick_for(heading, camera):
    """地図の向きへ進むスティックの向き（0 以上 360 未満）。"""
    return round((heading - camera + 90) % 360, 1) % 360


def push_for(gap):
    """その距離を動く押し方 (ms, 走るか)。"""
    if gap >= DASH_FROM:
        return int(min(MAX_PUSH_MS, max(300, (gap / DASH_SPEED - DASH_LEAD) * 1000))), True
    return int(min(MAX_PUSH_MS, max(80, (gap / WALK_SPEED - WALK_LEAD) * 1000))), False


def without_loops(points, radius=5.0):
    """戻りや足踏みを除く（同じ所の近くへ後で来ていたら、その間を飛ばす）。"""
    out, i = [points[0]], 0
    while i < len(points) - 1:
        later = [k for k in range(i + 1, len(points)) if distance(points[k], points[i]) <= radius]
        i = max(max(later, default=i), i + 1)
        out.append(points[i])
    return out


def simplify(points, tolerance):
    """折れ線を、tolerance 以内のずれで少ない点にする。"""
    if len(points) < 3:
        return list(points)
    (x1, y1), (x2, y2) = points[0], points[-1]
    length, best, index = distance(points[0], points[-1]), 0.0, 0
    for i in range(1, len(points) - 1):
        x0, y0 = points[i]
        gap = distance(points[0], points[i]) if length < 1e-6 else abs((x2 - x1) * (y1 - y0) - (x1 - x0) * (y2 - y1)) / length
        if gap > best:
            best, index = gap, i
    if best <= tolerance:
        return [points[0], points[-1]]
    return simplify(points[:index + 1], tolerance)[:-1] + simplify(points[index:], tolerance)


def samples(a, b):
    """a から b までを 1px ごとに。"""
    steps = int(distance(a, b)) + 1
    for k in range(steps + 1):
        yield a[0] + (b[0] - a[0]) * k / steps, a[1] + (b[1] - a[1]) * k / steps


def eased_line(track, target):
    """当たりながら着いた時の跡から、当たって滑った区間を壁から EASE_PX 離した折れ線。
    track は1回の押しごとの (始まり, 終わり, 押した向き, 当たったか)。壁は、滑った向きから見て押した向きの側にある。"""
    points = []
    for number, (a, b, heading, touched, *_wanted) in enumerate(track):
        if touched and distance(a, b) >= 3.0:
            slide = heading_to(a, b)
            away = slide - 90 if turn(heading, slide) >= 0 else slide + 90
            a, b = ahead(a, away, EASE_PX), ahead(b, away, EASE_PX)
            if points:
                points[-1] = a
        elif points and distance(points[-1], a) > 4.0:       # 横へ回った後など、前の終わりから離れている
            points.append(a)
        points.append(b)
    if not points:
        return None
    return simplify(without_loops(points, 4.0)[:-1] + [target], 1.0) if len(points) > 1 else [target]


class Trails:
    """歩いて何にも当たらなかった区間（地図の位置）。つなぐと、当たらない道になる（1通り目の前半と2通り目の後半が通れた時など）。"""

    def __init__(self):
        self.edges = []

    def add(self, a, b):
        if distance(a, b) >= 2.0:
            self.edges.append(((float(a[0]), float(a[1])), (float(b[0]), float(b[1]))))

    def learn(self, track):
        """1回の道の、1回の押しごとの (始まり, 終わり, 押した向き, 当たったか, 見込みの距離) から、当たらなかった区間を足す。
        当たった押しと同じ所から同じ向きの区間は、当たらないとは言えないので捨てる。短い区間は、見込みより 2px 以上短ければ使わない。"""
        for a, b, heading, touched, wanted in track:
            if touched:
                self.edges = [(p, q) for p, q in self.edges if distance(p, a) > 2.0 or abs(turn(heading_to(p, q), heading)) > 10]
            elif distance(a, b) > wanted - 2.0 and (distance(a, b) < 5.0 or abs(turn(heading_to(a, b), heading)) <= 15):
                self.add(a, b)

    def line(self, start, target):
        """start から target まで、区間をつないだ折れ線（始点を含まない。最後は target）。つながらなければ None。"""
        nodes = [start, target] + [p for edge in self.edges for p in edge]
        links = [[] for _ in nodes]
        for k in range(len(self.edges)):
            i, j = 2 + 2 * k, 3 + 2 * k
            cost = distance(nodes[i], nodes[j]) + 4.0            # 角が多い道は、その分だけ長いとみる
            links[i].append((j, cost))
            links[j].append((i, cost * 1.2))                     # 逆向きに歩くのは、確かめていない
        for i in range(len(nodes)):
            for j in range(i + 1, len(nodes)):
                gap = distance(nodes[i], nodes[j])
                if gap <= JOIN_PX:
                    links[i].append((j, gap * 2.0 + 0.5))
                    links[j].append((i, gap * 2.0 + 0.5))
        best, before, heap = {0: 0.0}, {}, [(0.0, 0)]
        while heap:
            value, i = heapq.heappop(heap)
            if i == 1:
                break
            if value > best[i]:
                continue
            for j, cost in links[i]:
                if value + cost < best.get(j, 1e12):
                    best[j], before[j] = value + cost, i
                    heapq.heappush(heap, (value + cost, j))
        if 1 not in best:
            return None
        path, i = [], 1
        while i != 0:
            path.append(nodes[i])
            i = before[i]
        line, last = [], start
        for p in reversed(path):                                 # つないだ所（ほぼ同じ位置）は1つにする
            if distance(p, last) > JOIN_PX:
                line.append(p)
                last = p
        if line and distance(line[-1], target) <= JOIN_PX:
            line.pop()
        return line + [target]


class Safety:
    """ワイルドゾーン・危険な場所までの距離（px）。"""

    def __init__(self, road):
        self.ground, self.roof = (cv2.distanceTransform((~mask).astype(np.uint8), cv2.DIST_L2, 5) for mask in (road.danger, road.roof_danger))
        self.far = self.ground

    def on_roof(self, yes):
        """エレベーターで上がった屋上の位置を見る間（yes）は、塗り分けに写り込んだ細い線を除く。"""
        self.far = self.roof if yes else self.ground

    def gap(self, point):
        x, y = int(round(point[0])) + core.ORIGIN, int(round(point[1])) + core.ORIGIN
        if not (0 <= y < self.far.shape[0] and 0 <= x < self.far.shape[1]):
            return 0.0
        return float(self.far[y, x])

    def line(self, a, b):
        return min(self.gap(p) for p in samples(a, b))

    def path(self, start, line):
        return min(self.line(a, b) for a, b in zip([start] + list(line[:-1]), line))


def search_allowed(safety, item):
    """見つからない時に、まわりを歩いて探してよいか（1 / 0。ゾーン・危険な場所の近くでは 0）。"""
    return int(not item.get("lift") and bool(item.get("target")) and safety.gap(item["target"]) >= SEARCH_ROOM)      # 屋上ではまわりへ歩かない


def view_of(item):
    """final の向きの元になる視点の向き（地図）。エレベーターで上がる地点は、上がった所の視点。屋上のはしごを登る地点は、登った所の視点。"""
    return float((item.get("climb") or item.get("lift") or item)["camera"])


def put_search(table, safety):
    """固定移動の表に、まわりを探してよいかを入れる。変わった所があれば True。"""
    changed = False
    for item in table["points"].values():
        allowed = search_allowed(safety, item)
        changed, item["search"] = changed or item.get("search") != allowed, allowed
    return changed


# ---------------------------------------------------------------- 折れ線
def target_of(point, row, last):
    """固定移動の終点。A が出た位置が記録にあればそこ、無ければひずみの手前 BEFORE_PX。
    回り込みで届いた回の end は、回り込む前（A が出なかった所）なので使わない。段差の前で長く押して A が出たのに、
    押した後の位置を読めなかった回（end_unread: F109）の end も、押す前（段の下）なので使わない。"""
    goal, end, approach = (float(point["dx"]), float(point["dy"])), row.get("end"), row.get("approach") or {}
    if (end and approach.get("step") == "arrived" and not approach.get("circle") and not approach.get("end_unread")
            and distance(end, goal) <= 8.0):
        return (float(end[0]), float(end[1]))
    gap = distance(last, goal)
    if gap <= BEFORE_PX:
        return (float(last[0]), float(last[1]))
    scale = (gap - BEFORE_PX) / gap
    return (last[0] + (goal[0] - last[0]) * scale, last[1] + (goal[1] - last[1]) * scale)


def with_target(start, line, point, row):
    """ひずみのそばまで来た折れ線の最後を、固定移動の終点（A が出た位置か、ひずみの手前）に置き換える。"""
    goal = (float(point["dx"]), float(point["dy"]))
    kept = list(line)
    while kept and distance(kept[-1], goal) < 6.0:
        kept.pop()
    return kept + [target_of(point, row, kept[-1] if kept else start)]


def path_of(point, row, origin, tolerance):
    """届いた回の歩いた跡から作る折れ線（始点を含まない。最後が終点）。"""
    start = (float(origin["dx"]), float(origin["dy"]))
    walked = [start] + [(float(t[0]), float(t[1])) for t in (row.get("trail") or []) if distance(t, start) > 1.0]
    final = row.get("final") or []
    if final and not isinstance(final[0], (list, tuple)):      # 前の調べの記録は、1点だけのことがある
        final = [final]
    walked += [(float(p[0]), float(p[1])) for p in final]
    cut = without_loops(walked)
    target = target_of(point, row, cut[-1])
    line = simplify(cut + [target], tolerance)
    return [p for k, p in enumerate(line[1:], 1) if k == len(line) - 1 or distance(p, line[k - 1]) >= 1.0]


def road_line(survey, point, origin, row):
    """道の地図で計算した折れ線。"""
    road = survey.road
    goal, start = road.snap(point["dx"], point["dy"], 12), road.snap(origin["dx"], origin["dy"], 8)
    if goal is None or start is None:
        return None
    dist, parent = road.flood(goal, road.grid)
    if not math.isfinite(float(dist[start[1], start[0]])):
        return None
    here = (float(origin["dx"]), float(origin["dy"]))
    line = []
    for _ in range(400):
        target = road.next_point(here[0], here[1], dist, parent, road.grid)
        if target is None or distance(target, here) < 0.5:
            break
        here = (float(target[0]), float(target[1]))
        line.append(here)
        if road.cell(*here) == goal:
            break
    if not line:
        return None
    start = (float(origin["dx"]), float(origin["dy"]))
    return simplify([start] + with_target(start, line, point, row), 1.5)[1:]


def room_map(road, blocks=()):
    """壁までの距離（px）。blocks は、歩いて見つけた当たる所。"""
    if blocks:
        grid = road.grid.astype(np.uint8)
        for block in blocks:
            cv2.circle(grid, road.cell(block[0], block[1]), max(1, int(round(HIT_RADIUS / core.SC))), 0, -1)
        return cv2.distanceTransform(grid, cv2.DIST_L2, 3) * core.SC
    room = getattr(road, "_room", None)
    if room is None:
        room = road._room = cv2.distanceTransform(road.grid.astype(np.uint8), cv2.DIST_L2, 3) * core.SC
    return room


def room_at(road, point, room=None):
    room = room_map(road) if room is None else room
    cx, cy = road.cell(point[0], point[1])
    return float(room[cy, cx]) if 0 <= cy < room.shape[0] and 0 <= cx < room.shape[1] else 0.0


def narrowest(road, a, b, room=None):
    """a から b へまっすぐ行く時の、壁までの一番短い距離。"""
    return min(room_at(road, p, room) for p in samples(a, b))


def room_of(road, start, line):
    """折れ線の余裕の無さ（壁に近い所の長さ, -壁までの一番短い距離, 区間の数）。小さいほど余裕がある。
    始点と終点のそばは、移動スポットやひずみが壁際にあることが多いので見ない。"""
    points = [start] + list(line)
    total = sum(distance(a, b) for a, b in zip(points, points[1:]))
    walked, low, best = 0.0, 0, 1e9
    for a, b in zip(points, points[1:]):
        for p in samples(a, b):
            if 8.0 <= walked + distance(a, p) <= total - 10.0:
                value = room_at(road, p)
                low += value < 3.0
                best = min(best, value)
        walked += distance(a, b)
    return low, -round(best, 1), len(line)


def roomy_line(survey, point, origin, row, blocks=()):
    """道の地図で、壁（と、歩いて見つけた当たる所）からできるだけ離れて行く折れ線。"""
    road = survey.road
    goal, start = road.snap(point["dx"], point["dy"], 12), road.snap(origin["dx"], origin["dy"], 8)
    if goal is None or start is None:
        return None
    room, best, before, heap = room_map(road, blocks), {goal: 0.0}, {}, [(0.0, goal)]
    while heap:
        value, cell = heapq.heappop(heap)
        if cell == start:
            break
        if value > best[cell]:
            continue
        for dx, dy, cost in road.STEPS:
            near = (cell[0] + dx, cell[1] + dy)
            if 0 <= near[0] < road.width and 0 <= near[1] < road.height and room[near[1], near[0]] > 0:
                candidate = value + cost * (1.0 + 60.0 / (1.0 + float(room[near[1], near[0]])) ** 2)
                if candidate < best.get(near, 1e12):
                    best[near], before[near] = candidate, cell
                    heapq.heappush(heap, (candidate, near))
    if start not in best:
        return None
    cells, cell = [start], start
    while cell != goal:
        cell = before[cell]
        cells.append(cell)
    path = [(float(origin["dx"]), float(origin["dy"]))] + [road.world(*c) for c in cells]
    line, i = [], 0
    while i < len(path) - 1:
        j = len(path) - 1
        while j > i + 1:
            tight = min(room_at(road, q, room) for q in path[i + 1:j + 1])
            if narrowest(road, path[max(i, 1)], path[j], room) >= min(ROOM_PX, tight) * 0.9:
                break
            j -= 1 if j - i < 12 else 3
        i = max(j, i + 1)
        line.append((float(path[i][0]), float(path[i][1])))
    return with_target(path[0], line, point, row)


def near_origins(survey, point, key, count):
    """道のりの短い、ほかの移動スポット。"""
    road = survey.road
    goal = road.snap(point["dx"], point["dy"], 12)
    if goal is None or not count:
        return []
    dist, _parent = road.flood(goal, road.grid)
    found = []
    for name, origin in survey.origins.items():
        if name == key or road.origin_out[int(origin["dy"]) + core.ORIGIN, int(origin["dx"]) + core.ORIGIN]:
            continue
        cell = road.snap(origin["dx"], origin["dy"], 8)
        if cell is not None and math.isfinite(float(dist[cell[1], cell[0]])):
            found.append((float(dist[cell[1], cell[0]]), name))
    return [name for _far, name in sorted(found)[:count]]


def same_line(a, b, tolerance=3.0):
    """ほぼ同じ折れ線か（角の数が同じで、どの角も tolerance 以内）。"""
    return len(a) == len(b) and all(distance(p, q) <= tolerance for p, q in zip(a, b))


def pick(queue, tried, key):
    """次に試す道を queue から取り出す。届いた時の移動スポット key からの道を OWN_WAYS 通り試したら、別の移動スポットを先にする。"""
    if sum(name == key for name, _line in tried) >= OWN_WAYS:
        for number, item in enumerate(queue):
            if item[0] != key:
                del queue[number]
                return item
    return queue.popleft()


def limit_nudges(table, teacher, done):
    """前へ出てよい歩数を、今のゾーンの塗り分けで数え直し、多すぎるものを減らす（塗り分けを直す前に決めたもの）。
    done は再生の結果（make_registry.replay_counts）。今の固定移動で届いた回に出た歩数より下へは減らさない（#91 は終点がゾーンの縁から 2.2px で、
    1〜2歩出て届いている。0 歩では届かない）。下へ減らしてあったものは、その歩数まで戻す。まわりを一周して届いた回の歩数は数えない。変えた地点の番号。"""
    changed = []
    for name, moves in table["points"].items():
        if moves.get("lift") or moves.get("nudges") is None or moves.get("target") is None or moves.get("camera") is None:
            continue                                         # 屋上の地点は、地上のゾーンの余裕では数えない
        used = max((done.get(int(name)) or {}).get("ahead") or [0])
        allowed = teacher.nudges_allowed(tuple(moves["target"]), (float(moves["final"]) + float(moves["camera"]) - 90) % 360)
        count = max(used, min(moves["nudges"], allowed))
        if count != moves["nudges"]:
            moves["nudges"] = count
            changed.append(int(name))
    return sorted(changed)


def walked_smoothly(row):
    """調査で届いた回の跡が、途中で引っかからずに歩けているか（前の調べの跡は、引っかかりの記録が無いので入れない）。"""
    trail = row.get("trail") or []
    return bool(trail) and all(len(t) >= 6 and t[4] <= 1 and not t[5] for t in trail) and "route_sidesteps" not in (row.get("approach") or {})


def end_only(row):
    """届いた回の記録のうち、A が出た位置だけ（別の移動スポットからの道でも、終点は同じ所にする）。"""
    return {name: row[name] for name in ("end", "approach") if name in row}


def lines_for(point, row, origins, survey=None, safety=None, others=2):
    """試す順の (移動スポット, 折れ線)。届いた時の移動スポットからは、引っかからずに歩けた跡 → 壁から離れている順
    （道の地図で壁から離した線・届いた回の跡の少ない点と細かい点・道の地図）。その後に別の移動スポットから。
    ワイルドゾーン・危険な場所へ SAFE_PX より近づく折れ線は使わない。"""
    key, lines = row["origin"], []

    def add(name, line):
        if line and not any(name == other and same_line(line, known) for other, known in lines):
            start = (float(origins[name]["dx"]), float(origins[name]["dy"]))
            if safety is None or safety.path(start, line) >= SAFE_PX:
                lines.append((name, line))

    if survey is not None:
        add(key, roomy_line(survey, point, origins[key], row))
    if row.get("trail"):
        for tolerance in (2.5, 1.2):
            add(key, path_of(point, row, origins[key], tolerance))
    if survey is not None:
        add(key, road_line(survey, point, origins[key], row))
        start = (float(origins[key]["dx"]), float(origins[key]["dy"]))
        smooth = [(key, path_of(point, row, origins[key], tolerance)) for tolerance in (2.5, 1.2)] if walked_smoothly(row) else []
        lines.sort(key=lambda item: (item not in smooth, room_of(survey.road, start, item[1])))
        for name in near_origins(survey, point, key, others):
            add(name, roomy_line(survey, point, origins[name], end_only(row)))
    return lines


# ---------------------------------------------------------------- 実機で教える
class Teacher:
    def __init__(self, runner, survey, safety, origins, cameras, log=print):
        self.runner, self.survey, self.console = runner, survey, runner.console
        self.safety, self.origins, self.cameras, self.log = safety, origins, cameras, log
        self.hits = []                                   # 今の地点で、歩いて見つけた当たる所
        self.trails = Trails()                           # これまでに歩いて、当たらなかった区間（地点をまたいで使う）
        self.on_miss = None                              # A の表示が出なかった時に呼ぶ（地点番号）。画面を残すため
        self.avoid = None                                # この朝に使わない道か（移動スポット, 折れ線）→ 真偽。ピンク・虹色のひずみのそばなど
        self.track = []                                  # 今の道の、1回の押しごとの (始まり, 終わり, 押した向き, 当たったか)
        self.prefix = None                               # 屋上の分を決める時の (地上の入力, エレベーター)。ワープの後、これを済ませてから入力を押す（F062）
        self.trace = None                                # 調査プログラムの寄せの入力を、runner の歩いた道に足す、入力先を作る関数
        self.roof_lines, self.top_lines, self.via = {}, {}, []      # 地点ごとの屋上の経由点・はしごの上の経由点・今決めている屋上の分で使うもの
        self.drop = None                                 # 今の地点の、飛び降り始める手の番号（無ければ None）
        self.pitch = 0                                   # 今の地点で、視点を下（-1）・上（1）へ向けるか（A まで確かめる時に使う）
        self.headings = None                             # 今の視点の向きを読む関数（視点は回る）。(回す前, 回した後)。エレベーターの地点を教える時に使う

    # -------------------------------------------------------- 位置と押し
    def where(self):
        """地図で位置を読む。見つかった・会話の時はその例外、ゾーンのそばなら Unsafe。"""
        for _ in range(2):
            try:
                position = self.survey.map_position()
            except core.Conversation:                    # 地図を開けない
                position, frame = None, self.console.frame()
                if self.runner.screen.is_spotted(frame):
                    raise RiftRoutes.Spotted()
                if not self.runner.screen.is_field(frame):
                    raise RiftRoutes.Conversation()
            if position is not None:
                if self.safety.gap(position) < NEAR_PX:
                    raise Unsafe("ゾーンか危険な場所のそば ({:.0f}, {:.0f})".format(position[0], position[1]))
                return position
            self.console.sleep(0.5)
        raise Unreadable("地図で位置を読めない")

    def look(self):
        """見つかった・会話・夜・停止を確かめる。ピンク・虹色の札が出ていれば近づかない。"""
        frame = self.console.frame()
        self.runner.guard(frame)
        if self.runner.screen.card_kind(frame) in (rm.KIND_BATTLE, rm.KIND_UNKNOWN):
            raise Unsafe("ピンク・虹色のひずみのそば")

    def push(self, moves, position, stick, ms, dash, camera):
        """1回押す。押した先がゾーン・危険な場所へ近づくなら押さずに Unsafe。"""
        end = ahead(position, stick + camera - 90, reach_of(ms, dash))
        if self.safety.line(position, end) < NEAR_PX:
            raise Unsafe("押した先がゾーンか危険な場所のそば ({:.0f}, {:.0f})".format(end[0], end[1]))
        self.look()
        self.runner.push(stick, ms, dash)
        moves.append([stick, ms, dash])
        self.console.sleep(RiftRoutes.SETTLE)
        self.look()
        return end

    def leg(self, moves, position, now, camera, slid):
        """直前の1回で実際に動いた向きと距離を残す（見つかった時に来た道を戻るため）。
        何にも当たっていない時（slid でない）の向きは、押した向きそのもの（カメラの見込みのずれに影響されない）。"""
        px = round(distance(position, now), 1)
        stick = stick_for(heading_to(position, now), camera) if slid and px >= 3.0 else moves[-1][0]
        moves[-1] = moves[-1][:3] + [stick, px]
        if self.runner.keep_way:
            self.runner.walked[-1] = (stick, px)


    def arrive(self, origin):
        """移動スポットへワープし、着いた位置が登録どおりか地図で確かめる。"""
        if not self.runner.travel(origin):
            raise Unreadable("移動スポットを確かめられない {}".format(origin))
        position, spot = self.where(), self.origins[origin]
        if distance(position, (spot["dx"], spot["dy"])) > WARP_PX:
            raise Unreadable("移動スポット {} の着いた位置が登録と違う ({:.0f}, {:.0f})".format(origin, position[0], position[1]))
        return position

    def camera_of(self, origin):
        """ワープした直後のカメラの向き。分からない移動スポットでは、少し歩いて測る（測った後はワープし直す）。"""
        if origin not in self.cameras:
            position = self.arrive(origin)
            for stick in (90.0, 0.0, 180.0, 270.0):
                if self.safety.gap(position) < 15.0:      # 向きが分からないまま歩くので、ゾーンから離れている時だけ
                    raise Unsafe("カメラの向きを測れない（{} はゾーンのそば）".format(origin))
                self.look()
                self.runner.push(stick, 1800)
                self.console.sleep(RiftRoutes.SETTLE)
                now = self.where()
                self.runner.walked[-1] = (stick, round(distance(position, now), 1))
                if distance(now, position) >= 6.0:
                    self.cameras[origin] = round((heading_to(position, now) - stick + 90) % 360, 1)
                    self.log("    {} のカメラの向き {:.0f}".format(origin, self.cameras[origin]))
                    break
                position = now
            else:
                raise Unreadable("{} のカメラの向きを測れない".format(origin))
        return float(self.cameras[origin])

    def step(self, moves, position, target, camera):
        """target へ1回押す。(新しい位置, カメラ, 何かに当たったか)。半分も進めなければ Blocked。"""
        gap = distance(position, target)
        heading = heading_to(position, target)
        ms, dash = push_for(gap if self.prefix is None else min(gap, core.ROOF_STEP_PX))      # 屋上では、縁から落ちないように短く歩く
        self.push(moves, position, stick_for(heading, camera), ms, dash, camera)
        now = self.where()
        moved, wanted = distance(now, position), min(gap, reach_of(ms, dash))
        self.log("    ({:.0f}, {:.0f})→({:.0f}, {:.0f}) {}{}ms 見込み{:.0f} 動いた{:.0f}".format(
            position[0], position[1], now[0], now[1], "走り" if dash else "歩き", ms, reach_of(ms, dash), moved))
        touched = wanted >= 8.0 and moved < wanted * TOUCH
        self.leg(moves, position, now, camera, touched or moved < wanted * 0.5)
        self.track.append((position, now, heading, touched, wanted))
        if touched or (wanted >= 4.0 and moved < wanted * 0.5):
            self.hits.append(ahead(now, heading, HIT_AHEAD))
        if wanted >= 4.0 and moved < wanted * 0.5:
            raise Blocked(now, heading)
        if moved >= 8.0 and not touched:                 # 実際に動いた向きから、カメラの向きを合わせる
            delta = turn(heading_to(position, now), heading)     # （当たって滑った時の向きは使わない）
            if abs(delta) <= 45:
                camera = (camera + delta) % 360
        return now, camera, touched

    def around(self, moves, position, heading, camera, side):
        """進めない所の横を回る: 少し下がって横へ出る。ゾーンへ向かう横へは出ない。(新しい位置)"""
        self.push(moves, position, stick_for(heading + 180, camera), 900, False, camera)
        back = self.where()
        self.leg(moves, position, back, camera, True)
        for angle in (heading + 90 * side, heading - 90 * side):
            if self.safety.line(back, ahead(back, angle, reach_of(1100, False))) >= NEAR_PX:
                self.push(moves, back, stick_for(angle, camera), 1100, False, camera)
                now = self.where()
                self.leg(moves, back, now, camera, True)
                return now
        raise Unsafe("横を回るとゾーンか危険な場所へ向かう")

    def walk_path(self, position, line, camera):
        """折れ線に沿って、地図で位置を読みながら歩く。(入力の並び, 終点, カメラ, 何かに当たった回数)
        屋上（prefix がある時）は、どの点へも調査の歩きと同じ近さ（ROOF_NEAR_PX）まで寄り、止められても横へは回り込まない（縁から落ちる）。"""
        moves, detours, touches, self.track = [], 0, 0, []
        roof = self.prefix is not None
        for index, item in enumerate(line):
            target, last, idle = (item[0], item[1]), index == len(line) - 1, 0
            near = FINAL_PX if last else core.ROOF_NEAR_PX if roof else VERTEX_PX
            if roof and not last and len(item) > 2:          # 屋上の点に書いた、着いたとする距離（調査の歩きと同じ）
                near = float(item[2])
            for _ in range(10 if last else 8):
                gap = distance(position, target)
                if gap <= near:
                    break
                if idle >= IDLE_PUSHES and last and gap <= REST_PX:
                    del moves[-idle:]                    # 終点のすぐ手前で壁に付いた。動かなかった押しは残さない
                    break
                try:
                    if idle >= IDLE_PUSHES:              # 同じ所で押し続けない
                        idle = 0
                        raise Blocked(position, heading_to(position, target))
                    position, camera, touched = self.step(moves, position, target, camera)
                    touches += bool(touched)
                    idle = idle + 1 if distance(position, target) > gap - 0.5 else 0      # 残りが縮まない（地図の読みは 1px 単位で揺れる）
                except Blocked as exc:
                    idle = 0
                    detours, touches = detours + 1, touches + 1
                    if detours > (ROOF_BLOCKS if roof else 4):
                        raise
                    position = exc.position if roof else self.around(moves, exc.position, exc.heading, camera, 1 if detours % 2 else -1)
            else:
                raise Blocked(position, heading_to(position, target))
        return moves, position, camera, touches

    # -------------------------------------------------------- 確かめる
    def replay(self, origin, moves):
        """ワープして、位置を読まずに同じ入力だけを押す。終点の位置。屋上の分（prefix がある時）は、エレベーターに乗れなければやり直す。"""
        for left in range(LIFT_MISSES, -1, -1):
            if not self.runner.travel(origin):
                raise Unreadable("移動スポットを確かめられない {}".format(origin))
            if self.prefix is None:
                break
            try:
                self.runner.play(self.prefix[0])
                self.runner.ride(self.prefix[1])
                if len(self.prefix) > 2:                 # 屋上のはしごの先の分
                    self.runner.play(self.prefix[2])
                    self.runner.cross(self.prefix[3])
                break
            except RiftRoutes.Missed as exc:
                self.log("    乗れない: {}".format(exc))
                if not left:
                    raise Unreadable(str(exc))
        self.runner.play(moves, **({} if self.drop is None else {"drop": self.drop}))
        return self.where()

    def join(self, result):
        """屋上（はしごの上）の分だけの記録に、そこまでの入力とエレベーター（とはしご）を足す。"""
        if self.prefix is None:
            return result
        if len(self.prefix) > 2:
            return dict(result, moves=self.prefix[0], lift=self.prefix[1], roof=self.prefix[2], climb=self.prefix[3], top=result["moves"])
        return dict(result, moves=self.prefix[0], lift=self.prefix[1], roof=result["moves"], **({} if self.drop is None else {"drop": None, "roof_drop": self.drop}))

    @staticmethod
    def stage(old):
        """エレベーターで上がる地点の、決め直す段の名前（入力・視点の向きの元・終点）と、そこまでの入力（replay の前に済ませる分）。"""
        if old.get("climb"):
            return "top", "climb", "top_target", (old["moves"], old["lift"], old.get("roof") or [], old["climb"])
        return "roof", "lift", "roof_target", (old["moves"], old["lift"])

    def refine_roof(self, point, old, place, facing, why, touchy=False):
        """エレベーターで上がる地点: 屋上（はしごがあれば、その上）の分だけを決め直す（そこまでの入力と乗る所は変えない）。"""
        name, base, target, prefix = self.stage(old)
        flat = dict(old, moves=old.get(name) or [], camera=old[base]["camera"], target=old[target], drop=old.get("roof_drop") if name == "roof" else None)
        for key in ("lift", "climb", "roof_drop"):
            flat.pop(key, None)
        self.prefix = prefix
        lines = self.top_lines if name == "top" else self.roof_lines
        self.via = [] if flat["moves"] else [tuple(float(value) for value in item) for item in lines.get(point.get("id")) or []]
        self.safety.on_roof(True)
        try:
            result = self.refine(point, flat, place, facing, why, touchy)
        finally:
            self.prefix, self.via, self.drop = None, [], None
            self.safety.on_roof(False)
        if result is None:
            return None
        if (old.get("climb") or {}).get("glide") and not self.fall_safe(old, result["moves"], result["final"]):
            why.append("渡れずに落ちた時に、渡った後の入力がゾーンに近づく")
            return None
        kept = {key: old[key] for key in ("moves", "lift", "roof", "roof_target", "roof_drop", "climb", "top", "top_target", "target", "camera") if key in old}
        done = dict(result, **kept)
        done.update({name: result["moves"], target: result["target"], "drop": None, "stability": min(old.get("stability") or 1.0, result.get("stability") or 1.0)})
        return done

    def confirm(self, origin, moves, target, camera, tight=False):
        """固定移動だけで、終点が合うか確かめる。(入力の並び, ずれの一覧, 足した手で当たった回数, 安定さ) / 合わなければ (None, ずれの一覧, 0, 0.0)
        続けて2回合えば安定さ 1.0。ばらつく時は同じ入力で STABLE_TRIES 回まで確かめ、合った割合を安定さにする（外れが3回なら決まりにしない）。
        初めの2回が同じ所へずれる時（毎回同じずれ）だけ、着いた所から終点まで地図で位置を読みながら歩き、その分を足して確かめ直す。
        tight の時（A が出た位置へ決め直す時）は、許しの内でも毎回同じ方へ 2px ほどずれるなら、その分を足す
        （足した後に合わなければ、足す前の、許しの内で合っていたものを使う）。"""
        errors, touches, spare = [], 0, None
        for number in range(1 + EXTENDS):
            ends, good, again = [], 0, False
            while len(ends) < STABLE_TRIES:
                end = self.replay(origin, moves)
                error = distance(end, target)
                ends.append(end)
                errors.append(round(error, 1))
                good += error <= CHECK_PX
                self.log("    固定移動の終点 ({:.0f}, {:.0f}) ずれ {:.1f}".format(end[0], end[1], error))
                bad = len(ends) - good
                gap = distance(ends[0], ends[1]) if len(ends) == 2 else None
                near = tight and number < EXTENDS and gap is not None and gap <= TIGHT_SAME and min(errors[-2:]) >= TIGHT_PX
                again = gap is not None and ((gap <= SAME_PX and not good) or near)
                if again:
                    if good == 2:
                        spare = (moves, list(errors), touches, 1.0)
                    break
                if good == 2 and not bad:
                    return moves, errors, touches, 1.0
                if bad >= 3:
                    break
            else:
                return moves, errors, touches, round(good / float(len(ends)), 2)
            if not again or error > (EXTEND_PX if self.drop is None else CLOSED_NEAR):      # ばらついて外れる・遠すぎる（飛び降りる地点では、
                break                                        # 手すりを越えなかった再生を、上の段を歩いて足さない。12/1 確認役）
            over = (2 * target[0] - end[0], 2 * target[1] - end[1])      # 足りないはずの分が足りていた時（当たり方が変わった時）に行き過ぎる所
            try:
                if self.safety.line(target, over) < NEAR_PX:
                    raise Unsafe("足りない分を足すと、当たり方が変わった時にゾーンか危険な場所へ行き過ぎる ({:.0f}, {:.0f})".format(*over))
                added, _end, camera, hits = self.walk_path(end, [target], camera)
            except (Blocked, Unsafe):
                if spare is None:
                    raise
                break
            self.log("    毎回同じずれなので、{}手足す".format(len(added)))
            moves, touches = moves + added, touches + hits
        return spare or (None, errors, 0, 0.0)

    def nudges_allowed(self, place, heading):
        """最後に前へ出てよい回数（ゾーン・危険な場所へ近づかない分だけ）。"""
        length = reach_of(RiftRoutes.NUDGE_MS, False)
        count = 0
        while count < RiftRoutes.NUDGES and self.safety.line(place, ahead(place, heading, length * (count + 1))) >= NEAR_PX:
            count += 1
        return count

    def refine(self, point, old, place, facing, why, touchy=False):
        """A が出た所 place（地図の読み）まで、今の固定移動に足りない分を足して決め直す。だめなら None（理由は why）。
        facing は place から見たひずみの方の向き（分からなければ None）。足すものが無い時は、向きだけを直す。
        足す所で何かに当たる時は、終点がばらつきやすい（11/29 #7）ので、touchy でなければ決め直さない（当たった所は hits に残る）。
        終点が教えた所からずれている朝は、その朝だけのずれかもしれないので足さない（足すと、ずれない朝に行き過ぎる）。"""
        self.pitch, self.drop = old.get("pitch") or 0, old.get("drop")
        if old.get("lift"):
            return self.refine_roof(point, old, place, facing, why, touchy)
        origin, camera, taught_end = old["origin"], float(old["camera"]), old["target"]
        self.hits = []
        end = self.replay(origin, old["moves"])
        if distance(end, taught_end) > CHECK_PX:
            end = self.replay(origin, old["moves"])          # もう一度
            if distance(end, taught_end) > CHECK_PX:
                why.append("この朝は終点が教えた所からずれる ({:.0f}, {:.0f}) ずれ {:.1f}".format(end[0], end[1], distance(end, taught_end)))
                return dict(old, proof="shifted", prompt_seen=None, donut=None)
        if distance(end, place) > FINAL_PX:
            over = (taught_end[0] + place[0] - end[0], taught_end[1] + place[1] - end[1])
            if not self.via and self.safety.line(taught_end, over) < NEAR_PX:
                raise Unsafe("足りない分を足すと、ゾーンか危険な場所へ行き過ぎることがある ({:.0f}, {:.0f})".format(*over))
            more, reached, camera, touches = self.walk_path(end, self.via + [place], camera)
            if self.prefix is None:                          # 屋上で歩いた所は、地上の道に使わない
                self.trails.learn(self.track)
            if more and touches and not touchy:
                why.append("足す所で{}回当たる".format(touches))
                return None
            if more:
                return self.settle(point, old.get("variant"), origin, reached, old["moves"] + more, camera,
                                   (old.get("touches") or 0) + touches, why, facing, True, strict=True)
        heading = facing if facing is not None else (float(old["final"]) + camera - 90) % 360
        result = dict(old, final=stick_for(heading, camera), nudges=self.nudges_allowed(place, heading),
                      target=[round(place[0], 1), round(place[1], 1)])
        if abs(turn(result["final"], float(old["final"]))) > SAME_FINAL or result["nudges"] != old.get("nudges"):
            result["taught"] = time.strftime("%Y-%m-%d %H:%M")       # 手順が変わったので、届いた回数を数え直す
        self.prove(point, result)
        return result

    def prove(self, point, result):
        """ひずみが出ている朝: コマンドと同じ流れ（ワープ → 固定移動 → A）で、ドーナツ選択まで出るか見る。結果は proof・prompt_seen・donut。
        まわりまでは探さない（探して届いたものを、正しい終点とみなさない）。"""
        outcome = self.runner.go(dict({"pitch": self.pitch, "drop": self.drop}, **dict(self.join(result), id=point.get("id"))), unconfirmed=True, search=False)
        if outcome == "stopped":
            raise RiftRoutes.StopRun(self.runner.reason)
        scene = self.runner.detail.get("scene")
        self.log("    固定移動だけで行った: {}{}".format(outcome, "（A の表示: {}・寄せ{}回）".format(scene, self.runner.detail.get("nudges")) if scene else ""))
        pressed = outcome in (make_registry.REACHED, "no_donut_screen", "prompt_lost")
        result["proof"], result["way"] = outcome, RiftRoutes.PROCEDURE
        result["prompt_seen"] = True if pressed else (False if outcome in ("no_prompt", "other_rift") else None)
        result["donut"] = outcome if pressed else None
        if outcome == "no_prompt" and self.on_miss is not None:
            self.on_miss(point.get("id"))
        if outcome in SPOTTED_ENDS + ("event", "stuck"):
            self.runner._recover()

    def settle(self, point, number, origin, place, moves, camera, touches, why, facing=None, rift_there=False, strict=False):
        """決まった入力だけで place に着くか確かめ、着けば記録（dict）にする。着かなければ理由を足して None。
        facing はひずみの方向（分かっている時）。無ければ地点の座標の方向。rift_there の時は、A とドーナツ選択まで確かめる。
        strict の時は、移動先や位置を読めないこと（Unreadable）を、だめな道とみなさずに外へ出す。"""
        try:
            done, errors, more, stability = self.confirm(origin, moves, place, camera, strict)
        except Unreadable as exc:
            if strict:
                raise
            done, errors, more, stability = None, str(exc), 0, 0.0
        except (Blocked, Unsafe) as exc:
            done, errors, more, stability = None, str(exc), 0, 0.0
        if done is None:
            why.append("{} {}".format(OFF_END, errors))
            self.log("    だめ: {}".format(why[-1]))
            return None
        goal = (float(point["dx"]), float(point["dy"]))
        heading = (done[-1][0] + camera - 90) % 360 if distance(place, goal) < 1.5 else heading_to(place, goal)
        if facing is not None:
            heading = facing
        result = {"origin": origin, "moves": done, "final": stick_for(heading, camera), "nudges": self.nudges_allowed(place, heading),
                  "target": [round(place[0], 1), round(place[1], 1)], "camera": round(camera, 1), "errors": errors,
                  "variant": number, "touches": touches + more, "stability": stability,
                  "seconds": round(sum(m[1] for m in done) / 1000.0 + len(done) * RiftRoutes.SETTLE, 1),
                  "taught": time.strftime("%Y-%m-%d %H:%M"), "prompt_seen": None, "donut": None}
        if rift_there:
            self.prove(point, result)
        return result

    def find_panel(self):
        """エレベーターの操作盤の「A 調べる」が出る所まで、光の柱を見て寄る（A は押さない）。(位置, 操作盤の方の向き)。だめなら None。"""
        info, survey, console = {"turns": 0, "pushes": 0, "seen": []}, self.survey, getattr(self.survey, "console", None)
        if self.trace is not None:                       # 歩いた分を runner に足す（見つかった時に来た道を戻るため）
            survey.console = self.trace()
        try:
            state = survey.approach_panel(info)
        except core.Spotted:
            raise RiftRoutes.Spotted()
        except core.Conversation:
            raise RiftRoutes.Conversation()
        except core.NightFell:
            raise RiftRoutes.NightFell()
        finally:
            if self.trace is not None:
                survey.console = console
        self.log("    エレベーター: {} 回す{} 押す{} {}".format(state, info["turns"], info["pushes"], info["seen"][-1:]))
        if state != "ready":
            return None
        place = self.where()
        heading = self.view_heading()
        return None if heading is None else (place, heading)

    def view_heading(self):
        """視点を回して、回す前の視点の向き（地図の角度。読めなければ None）を読む。回した後の視点の向きは、runner には分からないものとする。"""
        self.runner.view = None
        return self.headings()[0]

    def close_in(self, moves, position, closing, camera):
        """足元から台へ入る、決まった押し（人が決めたもの。地図の向きと長さ。壁に当てて位置をそろえる）を足す。押した後の位置。"""
        for heading, ms in closing:
            self.push(moves, position, stick_for(heading, camera), ms, False, camera)
            now = self.where()
            self.leg(moves, position, now, camera, True)
            self.log("    台へ入る: 向き{:.0f} {}ms → ({:.0f}, {:.0f})".format(heading, ms, now[0], now[1]))
            position = now
        return position

    def check_bumps(self):
        """直前に歩いた道で、人などにはっきり止められていれば（見込みの BUMP も動かない）、その入力は使わない。"""
        if any(wanted >= 4.0 and distance(a, b) < wanted * BUMP for a, b, _heading, _touched, wanted in self.track):
            raise Unreadable(BUMPED)

    @staticmethod
    def off_goal(point, end, facing):
        """壁に当てて終えた所が、地点から離れている・ひずみの方の向きと合わない時の理由（合っていれば None）。
        手すりを越えるかどうかなどで、同じ押しでも違う所へ行くことがある（12/1 #117: テラスの上をそのまま歩いて 10px 離れた所で終わった）。
        地点の座標は数 px ずれることがあるので、すぐそばでは向きを見ない。"""
        goal = (float(point["dx"]), float(point["dy"]))
        gap = distance(end, goal)
        if gap > CLOSED_PX:
            return "{} ({:.0f}, {:.0f}) {:.0f}px".format(OFF_GOAL, end[0], end[1], gap)
        if facing is not None and gap > CLOSED_NEAR and abs(turn(facing, heading_to(end, goal))) > CLOSED_TURN:
            return "{} ({:.0f}, {:.0f})".format(OFF_SIDE, end[0], end[1])
        return None

    def teach_closed(self, point, lines, closing, facing=None, rift_there=False, drop=False):
        """人が決めた道の最後を、壁に当てて位置をそろえる押し（closing。[(地図の向き, 長さ)]）で終える地点を教える。
        止められずに歩けた入力だけを使い、入力だけで2回合うか確かめる。成功なら記録（dict）、だめなら理由の文字列。
        facing は、終点から見たひずみの方の向き（無ければ地点の方）。drop は、closing の始めで飛び降りる地点（そこからは来た道を覚えない）。"""
        why, started, self.drop = [], self.console.now(), None
        for number, (origin, line) in enumerate(list(lines) * LIFT_WALKS, 1):
            if self.console.now() - started > POINT_SECONDS:
                break
            self.log("  {}通り目 {}: {}（最後は壁に当てる）".format(number, origin, [(round(x), round(y)) for x, y in line]))
            self.hits, self.track = [], []
            try:
                camera = self.camera_of(origin)
                moves, end, camera, touches = self.walk_path(self.arrive(origin), line, camera)
                self.trails.learn(self.track)
                self.check_bumps()
                if drop:
                    self.drop = len(moves)
                    self.runner.forget_way()
                try:
                    end = self.close_in(moves, end, closing, camera)
                except Unsafe as exc:
                    raise Unreadable("{}（{}）".format(NEAR_EDGE, exc))
                off = self.off_goal(point, end, facing)
                if off is not None:
                    raise Unreadable(off)
                result = self.settle(point, number, origin, end, moves, camera, touches, why, facing=facing, rift_there=rift_there)
            except (Blocked, Unreadable, Unsafe) as exc:
                why.append(str(exc))
                self.log("    だめ: {}".format(why[-1]))
                continue
            if result is not None:
                return dict(result, closed=True, **({"drop": self.drop} if drop else {}))      # 最後の押しは壁に当てて滑る（ほかの地点の道づくりには使わない）
        return " / ".join(why) or "試す道が無い"

    def ride_twice(self, ground, index=None):
        """決まった入力で台へ行き、乗って上がる。2回とも、上がった所と視点の向きが合えば (上がった所, 視点の向き)。合わなければ None。
        乗れない回があれば、その位置と画面を残してやり直す（合わせて LIFT_MISSES 回まで。超えたら、その Missed のまま）。"""
        seen, misses = [], 0
        while len(seen) < 2:
            end = self.replay(ground["origin"], ground["moves"])
            try:
                self.runner.ride({"final": ground["final"]})
            except RiftRoutes.Missed as exc:
                misses += 1
                self.log("    乗れない（{}回目）: ({:.0f}, {:.0f}) {}".format(misses, end[0], end[1], exc))
                if self.on_miss is not None:
                    self.on_miss(index)
                if misses > LIFT_MISSES:
                    raise
                continue
            self.safety.on_roof(True)
            try:
                heading, place = self.view_heading(), self.where()
            finally:
                self.safety.on_roof(False)
            self.log("    上がった所 ({:.0f}, {:.0f}) 視点の向き {}".format(place[0], place[1], None if heading is None else round(heading)))
            if heading is None:
                return None
            seen.append((place, heading))
        (a, first), (b, second) = seen
        if distance(a, b) > CHECK_PX or abs(turn(first, second)) > LIFT_TURN:
            return None
        return a, round((first + turn(second, first) / 2.0) % 360, 1)

    def settle_roof(self, point, old, pushes, facing, why, view=None, drop=None):
        """人が決めた屋上の押し（pushes。上がった所から順に [(地図の向き, 長さ, 着く所か None)]）を、そのまま屋上の入力にする。
        屋根の段差などを短く区切って歩くと、越えるのに要る回数が回ごとに変わって縁から落ちる所で使う（12/1 #125）。
        1回、位置を読みながら押し、入力だけで合うか確かめる。測ってある所（着く所）から離れたら残りを押さない（段差を越えない・縁から落ちた）。
        view は、上がった所の視点の向き（測ってある値。読みは1回ごとに 10 度ほど違うことがあり、長い押しでは何 px も横へずれる）。
        drop は、屋上の縁から落ち始める押しの番号（0 から）。そこからは来た道を覚えない（見つかっても走らない）。
        はしごを登った後の分（old に climb がある時）も、同じように決める。合わなければ None（理由は why）。"""
        name, base, target, _prefix = self.stage(old)
        camera, moves = float(old[base]["camera"]), []
        if view is not None:
            if abs(turn(camera, view)) > ROOF_VIEW:
                why.append("上がった所の視点の向きが違う {:.0f}".format(camera))
                return None
            camera = float(view)
            old = dict(old, **{base: dict(old[base], camera=camera)})
        self.prefix, self.drop = self.stage(old)[3], None
        self.safety.on_roof(True)
        try:
            position = self.replay(old["origin"], [])
            for number, (heading, ms, place) in enumerate(pushes):
                if drop is not None and number == drop:
                    self.runner.forget_way()
                self.push(moves, position, stick_for(heading, camera), ms, False, camera)
                now = self.where()
                self.leg(moves, position, now, camera, True)
                self.log("    屋上: 向き{:.0f} {}ms → ({:.0f}, {:.0f})".format(heading, ms, now[0], now[1]))
                position = now
                if place is not None and distance(position, place) > ROOF_OFF_PX:
                    why.append("屋上で違う所に着いた ({:.0f}, {:.0f})".format(position[0], position[1]))
                    return None
            self.drop = drop
            done, errors, touches, stability = self.confirm(old["origin"], moves, position, camera)
            if done is None:
                why.append("屋上の終点が合わない {}".format(errors))
                return None
            heading = facing if facing is not None else heading_to(position, (float(point["dx"]), float(point["dy"])))
            return dict(old, **{name: done, target: [round(position[0], 1), round(position[1], 1)], "final": stick_for(heading, camera),
                                "nudges": self.nudges_allowed(position, heading), "errors": errors, "touches": (old.get("touches") or 0) + touches,
                                "stability": min(old.get("stability") or 1.0, stability), "taught": time.strftime("%Y-%m-%d %H:%M"),
                                **({} if drop is None else {"roof_drop": drop})})
        finally:
            self.prefix, self.drop = None, None
            self.safety.on_roof(False)

    def climb_twice(self, old, heading, why, land=None):
        """屋上の入力の先のはしご（地図の向き heading の方）を2回登り、登った所と視点の向きが合えば、はしごを足した記録。合わなければ None（理由は why）。
        登れない回は、合わせて LIFT_MISSES 回までやり直す。land（着くはずの範囲）があれば、はしごの代わりに、その向きへグライドで隣の建物へ渡る（範囲の外に着いた回は、渡れない回）。"""
        word = "登" if land is None else "渡"
        ladder, seen, misses = dict({"final": stick_for(heading, float(old["lift"]["camera"]))}, **({} if land is None else {"glide": True})), [], 0
        while len(seen) < 2:
            self.prefix = (old["moves"], old["lift"])
            self.safety.on_roof(True)
            try:
                self.replay(old["origin"], old.get("roof") or [])
            finally:
                self.prefix = None
                self.safety.on_roof(False)
            try:
                self.runner.cross(ladder)
            except RiftRoutes.Missed as exc:
                misses += 1
                self.log("    {}れない（{}回目）: {}".format(word, misses, exc))
                if misses > LIFT_MISSES:
                    why.append(str(exc))
                    return None
                continue
            self.safety.on_roof(True)
            try:
                view, place = self.view_heading(), self.where()
            finally:
                self.safety.on_roof(False)
            self.log("    {}った所 ({:.0f}, {:.0f}) 視点の向き {}".format(word, place[0], place[1], None if view is None else round(view)))
            if view is None:
                why.append("{}った所の視点の向きを読めない".format(word))
                return None
            if land is not None and not core.in_area(land, place):
                misses += 1
                self.log("    渡れない（{}回目）: 着いた所が違う".format(misses))
                if misses > LIFT_MISSES:
                    why.append("渡れない（着いた所 ({:.0f}, {:.0f})）".format(place[0], place[1]))
                    return None
                continue
            seen.append((place, view))
        (a, first), (b, second) = seen
        if distance(a, b) > CHECK_PX or abs(turn(first, second)) > LIFT_TURN:
            why.append("{}った所か視点の向きが、2回で違う".format(word))
            return None
        return dict(old, climb=dict(ladder, camera=round((first + turn(second, first) / 2.0) % 360, 1)), top=[], top_target=[round(a[0], 1), round(a[1], 1)])

    def fall_safe(self, old, moves, final):
        """グライドで渡れずに通りへ落ちた時に、渡った後の入力（と、final の向きへ前へ出る分）をそのまま押しても、ゾーン・危険な場所へ近づかないか
        （壁は無いものとみる。落ちる所は、飛び出す所のすぐ先と、向かいの壁のあたり）。"""
        camera = float(old["climb"]["camera"])
        steps = [(float(move[0]), reach_of(move[1], bool(move[2]))) for move in moves] + [(float(final), reach_of(RiftRoutes.NUDGE_MS, False) * RiftRoutes.NUDGES)]
        for fall in FALL_PX:
            place = ahead(tuple(old["roof_target"]), camera, reach_of(RiftRoutes.GLIDE_ALIGN, False) + fall)
            for angle, length in steps:
                end = ahead(place, camera + angle - 90.0, length)
                if self.safety.line(place, end) < NEAR_PX:
                    return False
                place = end
        return True

    def cross_over(self, point, old, heading, land, facing, why):
        """グライドで隣の建物へ渡る地点（F098）: 屋上の経由点（roof_lines）を、位置を読みながら歩いて、飛び出す所までの入力を決め（入力だけで合うか確かめる）、
        そこから地図の向き heading へ2回渡る。着いた所と視点の向きが合えば決まり。その先の入力は、ひずみが出ている朝に☆へ寄って決める（refine）。合わなければ None（理由は why）。"""
        camera = float(old["lift"]["camera"])
        self.prefix, self.drop = (old["moves"], old["lift"]), None
        self.safety.on_roof(True)
        try:
            line = [tuple(float(value) for value in item) for item in self.roof_lines.get(point.get("id")) or []]
            moves, end, _camera, touches = self.walk_path(self.replay(old["origin"], []), line, camera)
            done, errors, hits, stability = self.confirm(old["origin"], moves, end, camera)
        finally:
            self.prefix = None
            self.safety.on_roof(False)
        if done is None:
            why.append("屋上の終点が合わない {}".format(errors))
            return None
        result = dict(old, roof=done, roof_target=[round(end[0], 1), round(end[1], 1)], errors=errors, touches=(old.get("touches") or 0) + touches + hits,
                      stability=min(old.get("stability") or 1.0, stability), taught=time.strftime("%Y-%m-%d %H:%M"))
        return self.teach_climb(point, result, heading, (), facing, why, land=land)

    def teach_climb(self, point, old, ladder, pushes, facing, why, view=None, land=None):
        """屋上のはしごを登る地点（F098）: はしごを2回登って確かめ、その上の押し（人が決めたもの。無ければ、ひずみが出ている朝に☆へ寄って決める）を入力にする。land があれば、グライドで渡る。"""
        result = self.climb_twice(old, ladder, why, land)
        if result is None:
            return None
        if pushes:
            return self.settle_roof(point, result, pushes, facing, why, view)
        top = result["top_target"]
        ahead_to = facing if facing is not None else heading_to(top, (float(point["dx"]), float(point["dy"])))
        self.safety.on_roof(True)
        try:
            nudges = self.nudges_allowed(top, ahead_to)
        finally:
            self.safety.on_roof(False)
        return dict(result, final=stick_for(ahead_to, float(result["climb"]["camera"])), nudges=nudges)

    def teach_lift(self, point, lines, rift_there=False, closing=(), pushes=(), facing=None, roof_view=None, roof_drop=None, ladder=None, top=(), top_view=None, glide=None, land=None):
        """エレベーターで上がる地点（F062）を教える。lines は試す順の (移動スポット, エレベーターの足元までの折れ線)。
        1. 足元まで、地図で位置を読みながら歩く  2. 光の柱へ寄り、「調べる」が出る所と、その時の向きを測る
        3. そこまでの入力を決め、入力だけで2回合うか確かめる  4. 2回乗って上がり、上がった所と視点の向きが合うか確かめる
        closing（人が決めた、足元から台へ入る押し。[(地図の向き, 長さ)]）がある時は、2 の代わりにそれを押す。台の幅（約 2.5m）より
        再生のばらつきが大きい所では、壁の角に当てて位置をそろえてから入る（11/30 E14）。足元まで止められずに歩けた入力だけを使う。
        pushes（人が決めた屋上の押し。[(地図の向き, 長さ, 着く所か None)]）がある時は、それを屋上の入力にする
        （settle_roof。facing はそこから見たひずみの方の向き、roof_view は上がった所の視点の向き、roof_drop は縁から落ち始める押しの番号）。
        ladder（はしごの方の、地図の向き）がある時は、屋上の入力の先ではしごを登り、top（登った後の押し）を決める（teach_climb）。
        glide（飛ぶ地図の向き）がある時は、屋上の経由点を歩いて飛び出す所までの入力を決め、隣の建物の land（着くはずの範囲）へ渡る（cross_over）。
        成功なら記録（dict）、だめなら理由の文字列。pushes が無い時の屋上の道は、ひずみが出ている朝に☆へ寄って決める（refine）。"""
        why, started = [], self.console.now()
        for number, (origin, line) in enumerate(list(lines) * (LIFT_WALKS if closing or pushes else 1), 1):
            if self.console.now() - started > POINT_SECONDS:
                break
            self.log("  {}通り目 {}: {}（エレベーターの足元まで）".format(number, origin, [(round(x), round(y)) for x, y in line]))
            self.hits, self.track = [], []
            try:
                camera = self.camera_of(origin)
                position = self.arrive(origin)
                moves, end, camera, touches = self.walk_path(position, line, camera)
                self.trails.learn(self.track)
                if closing:
                    self.check_bumps()
                    end, heading = self.close_in(moves, end, closing, camera), closing[-1][0]
                else:
                    panel = self.find_panel()
                    if panel is None:
                        raise Unreadable("エレベーターの「調べる」が出ない")
                    place, heading = panel
                    if distance(end, place) > FINAL_PX:      # 足元から台までの分を、位置を読みながら足す
                        more, end, camera, hits = self.walk_path(self.replay(origin, moves), [place], camera)
                        moves, touches = moves + more, touches + hits
                ground = self.settle(point, number, origin, end, moves, camera, touches, why, facing=heading)
                roof = None if ground is None else self.ride_twice(ground, point.get("id"))
            except (Blocked, Unreadable, Unsafe, RiftRoutes.Missed) as exc:
                why.append(str(exc))
                self.log("    だめ: {}".format(why[-1]))
                continue
            if ground is None:
                continue
            if roof is None:
                why.append("上がった所か視点の向きが、2回で違う（または読めない）")
                self.log("    だめ: {}".format(why[-1]))
                continue
            spot, view = roof
            ahead_to = heading_to(spot, (float(point["dx"]), float(point["dy"])))
            self.safety.on_roof(True)
            nudges = self.nudges_allowed(spot, ahead_to)
            self.safety.on_roof(False)
            result = dict(ground, lift={"final": ground["final"], "camera": view}, roof=[], roof_target=[round(spot[0], 1), round(spot[1], 1)],
                          final=stick_for(ahead_to, view), nudges=nudges, **({"closed": True} if closing else {}))
            if pushes or glide is not None:
                try:
                    if glide is not None:
                        result = self.cross_over(point, result, glide, land, facing, why)
                    else:
                        result = self.settle_roof(point, result, pushes, facing if ladder is None else ladder, why, roof_view, roof_drop)
                    if result is not None and ladder is not None:
                        result = self.teach_climb(point, result, ladder, top, facing, why, top_view)
                except (Blocked, Unreadable, Unsafe) as exc:
                    why.append("屋上: {}".format(exc))
                    result = None
                if result is None:
                    self.log("    だめ: {}".format(why[-1]))
                    continue
            if rift_there and glide is None and (pushes or distance(spot, (float(point["dx"]), float(point["dy"]))) <= ROOF_PROVE_PX):      # 屋上の入力がまだ無く、地点が遠い時は、行っても届かない
                self.prove(point, result)
            return result
        return " / ".join(why) or "試す道が無い"

    def teach(self, point, lines, rift_there=False, replan=None, hits=(), facing=None):
        """1地点の固定移動を決める。lines は試す順の (移動スポット, 折れ線)。成功なら記録（dict）、だめなら理由の文字列。
        当たりながら着いた時・進めなかった時は、これまでに歩いて当たらなかった区間をつないだ道、当たった跡を壁から離した道を次に試す。
        届いた時の移動スポットの道が尽きたら、
        当たった所を避けて引き直す（replan(移動スポット, 当たる所) → 折れ線）。
        何かに当たりながら着いた道は、位置が1px違うだけで当たり方が変わるので、当たらない道が無い時だけ使う。
        終点がばらつく道・ひずみが出ているのに A の表示が出ない道も、ほかに無い時だけ残す（一番ましなもの）。
        hits は、前に見つけた当たる所（あれば、避けた道から試す）。facing は終点から見たひずみの方の向き（分かっている時）。
        A を確かめる時に見つかったら、その地点の検証は続けない。"""
        why, touchy, weak = [], [], []
        self.hits, started = list(hits), self.console.now()

        def keep(result):
            if result is None or result.get("proof") in SPOTTED_ENDS + ("night",):
                return result
            hidden = rift_there and result["prompt_seen"] is False
            if hidden or result["stability"] < 1.0:
                self.log("    {}ので、ほかの道を先に試す".format(
                    "着いたが A の表示が出ない" if hidden else "終点がばらつく（合った割合 {}）".format(result["stability"])))
                weak.append((not hidden, result["stability"], -result["touches"], -len(weak), result))
                return None
            return result

        key = lines[0][0] if lines else None
        queue = collections.deque(list(lines))
        tried, eased, redrawn, stitched = [], {}, {}, {}

        def add(origin, line, table, limit):
            """まだ試していない道なら、次に試す（この朝に使わない道は除く）。"""
            if line is None or table.get(origin, 0) >= limit or (self.avoid is not None and self.avoid(origin, line)):
                return False
            if any(origin == name and same_line(line, other) for name, other in tried + list(queue)):
                return False
            table[origin] = table.get(origin, 0) + 1
            queue.appendleft((origin, line))
            return True

        def stitch(origin, target):
            """これまでに歩いて当たらなかった区間をつないだ道があれば、次に試す。"""
            spot = (float(self.origins[origin]["dx"]), float(self.origins[origin]["dy"]))
            way = self.trails.line(spot, target)
            if way and self.safety.path(spot, way) >= SAFE_PX:
                add(origin, way, stitched, STITCHES)

        def best():
            return max(weak, key=lambda item: item[:4])[-1]

        if self.hits and replan is not None and key is not None:
            add(key, replan(key, list(self.hits)), redrawn, REPLANS)
        if key is not None:
            stitch(key, lines[0][1][-1])
        try:
            result = self.try_ways(point, key, queue, tried, touchy, why, keep, add, stitch, eased, redrawn, replan, facing, rift_there, started, weak)
        except RiftRoutes.TROUBLES as exc:
            if not weak:
                raise
            self.runner._recover()                       # 決まった入力がすでにあるので、それを残して終える
            self.log("    途中で終わった（{}）。決まった入力は残す".format(type(exc).__name__))
            return dict(best(), proof={"NightFell": "night", "Spotted": "spotted"}.get(type(exc).__name__, "event"))
        if result is not None:
            return result
        return best() if weak else (" / ".join(why) or "試す道が無い")

    def try_ways(self, point, key, queue, tried, touchy, why, keep, add, stitch, eased, redrawn, replan, facing, rift_there, started, weak):
        """queue の道を順に試す。決まれば記録（dict）、決まらなければ None（だめな理由は why、ほかに無い時だけ使うものは weak）。"""
        number = 0
        while number < MAX_WAYS and self.console.now() - started < POINT_SECONDS:
            if not any(origin == key for origin, _line in queue) and replan is not None and self.hits and key is not None:
                add(key, replan(key, list(self.hits)), redrawn, REPLANS)     # 届いた時の移動スポットの道が尽きたら、当たった所を避けて引き直す
            if not queue:
                break
            number += 1
            origin, line = pick(queue, tried, key)
            tried.append((origin, line))
            self.log("  {}通り目 {}: {}".format(number, origin, [(round(x), round(y)) for x, y in line]))
            self.track = []
            try:
                camera = self.camera_of(origin)
                position = self.arrive(origin)
                moves, end, camera, touches = self.walk_path(position, line, camera)
            except (Blocked, Unreadable, Unsafe) as exc:
                why.append(str(exc))
                self.log("    だめ: {}".format(why[-1]))
                self.trails.learn(self.track)
                stitch(origin, line[-1])
                continue
            self.trails.learn(self.track)
            if touches:
                self.log("    {}回当たったので、ほかの道を先に試す".format(touches))
                touchy.append((touches, number, origin, end, moves, camera))
                way = eased_line(self.track, line[-1])
                spot = (float(self.origins[origin]["dx"]), float(self.origins[origin]["dy"]))
                if way and self.safety.path(spot, way) >= SAFE_PX:
                    add(origin, way, eased, EASES)
                stitch(origin, line[-1])
                continue
            result = keep(self.settle(point, number, origin, end, moves, camera, 0, why, facing, rift_there))
            if result is not None:
                return result
        for touches, number, origin, end, moves, camera in sorted(touchy, key=lambda item: item[:2])[:TOUCHY_TRIES]:
            if any(item[0] and item[1] >= 0.8 for item in weak):
                break                                    # 当たらない道で、だいたい安定したものがある
            self.log("  {}通り目（{}回当たった道）を確かめる".format(number, touches))
            result = keep(self.settle(point, number, origin, end, moves, camera, touches, why, facing, rift_there))
            if result is not None:
                return result
        return None


# ---------------------------------------------------------------- 記録
def read_moves(path=MOVES):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"_note": "固定移動（teach_fixed.py が実機で決める）。moves は [スティックの向き, ms, 走るか]", "points": {}, "failed": {}, "cameras": {}}


def write_moves(table, path=MOVES):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(table, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    for number in range(40):
        try:
            os.replace(str(temp), str(path))
            return
        except PermissionError:                       # 読まれている瞬間は置き換えられない
            if number == 39:
                raise
            time.sleep(0.3)


def sources(results=None, data=None):
    """{地点番号: 届いた回の記録}（前の調べ → 調査 → 画面を見て動いた再生。新しいものが優先）。"""
    results, data, rows = results or HERE / "results", data or HERE / "data", {}
    for row in make_registry.rows_of(data / "donut_results.jsonl"):
        if row.get("how") == make_registry.REACHED:
            rows[row["id"]] = row
    for path in (results / "results.jsonl", results / "replay" / "results.jsonl"):
        for row in make_registry.rows_of(path):
            if row.get("outcome") == make_registry.REACHED and row.get("trail"):
                rows[row["id"]] = row
    return rows


def known_cameras(table, rows, data=None):
    """移動スポットごとの、ワープした直後のカメラの向き（分かっているものだけ）。"""
    data = data or HERE / "data"
    path, cameras = data / "cameras.json", {}
    if path.exists():
        cameras.update(json.loads(path.read_text(encoding="utf-8")))
    for row in rows.values():
        if row.get("camera") is not None and row.get("origin"):
            cameras.setdefault(row["origin"], row["camera"])
    cameras.update(table.get("cameras") or {})
    return cameras


def wanted_points(points, table, only, again):
    if only is not None:
        return [p for p in points if p["id"] in only]
    done = {int(k) for k in table["points"]}
    tried = set() if again else {int(k) for k in table["failed"]}
    return [p for p in points if p["id"] not in done and p["id"] not in tried]


def battle_near(rifts, origins, origin, line):
    """その道が、ピンク・虹色のひずみのそばを通るか。"""
    start = (float(origins[origin]["dx"]), float(origins[origin]["dy"]))
    bad = [(r["x"], r["y"]) for r in rifts if r["kind"] in (rm.KIND_BATTLE, rm.KIND_UNKNOWN)]
    return any(distance(p, b) < BATTLE_PX for a, c in zip([start] + list(line[:-1]), line) for p in samples(a, c) for b in bad)


def morning(runner, log):
    """朝に戻して、出ているひずみを読む。途中でつまずいても落ちずにやり直す（3回まで）。"""
    for _ in range(3):
        try:
            runner.to_field()
            runner.to_morning()
            return runner.read_rifts()
        except RiftRoutes.TROUBLES as exc:
            log("  朝に戻す途中: {} {}".format(type(exc).__name__, exc))
            runner._recover()
    raise RiftRoutes.StopRun("朝に戻せない")


def run_teaching(teacher, todo, points, rows, table, make_lines, write, log, start_rifts=None, make_replan=None):
    """todo の地点を順に教える。結果は table に入れて、1か所ごとに write する。終わった理由を返す。"""
    runner, console = teacher.runner, teacher.console
    queue, postponed, tries, spotted = list(todo), {}, {}, 0
    rifts = start_rifts
    try:
        while queue:
            runner.check_stop()
            entry = queue.pop(0)
            index = entry["id"]
            name, row = str(index), rows.get(index)
            result, later = None, False
            if row is None or row.get("origin") not in teacher.origins:
                result = "記録か移動スポットが無い"
            while result is None and not later:
                tries[index] = tries.get(index, 0) + 1
                if tries[index] > 4:
                    result = "割り込みが続いた"
                    break
                log("#{} {}".format(index, row["origin"]))
                try:
                    runner.to_field()
                    if rifts is None:
                        rifts = morning(runner, log)
                    lines = make_lines(points[index], row)
                    usable = [(o, line) for o, line in lines if not battle_near(rifts, teacher.origins, o, line)]
                    if lines and not usable:
                        postponed[index] = postponed.get(index, 0) + 1
                        tries[index] -= 1
                        if postponed[index] > POSTPONE:
                            result = "ピンク・虹色のひずみが近くに出続けた"
                            break
                        log("  ピンク・虹色のひずみが近いので後回し")
                        later = True
                        queue.append(entry)
                        if all(postponed.get(e["id"]) for e in queue):
                            rifts = None                     # 残りが全部後回しなら、朝にして並びを変える
                        continue
                    here = {p["id"] for p, _r in RiftRoutes.match(rifts, runner.points)}
                    replan = None
                    if make_replan is not None:
                        def replan(origin, hits, point=points[index], row=row, now=rifts):
                            line = make_replan(point, row, origin, hits)
                            return None if line is None or battle_near(now, teacher.origins, origin, line) else line
                    teacher.avoid = lambda origin, line, now=rifts: battle_near(now, teacher.origins, origin, line)
                    result = teacher.teach(points[index], usable, rift_there=index in here, replan=replan)
                    spotted = spotted + 1 if isinstance(result, dict) and result.pop("proof", None) in SPOTTED_ENDS else 0
                except RiftRoutes.NightFell:
                    log("  夜になったので朝に戻します")
                    rifts = None
                except RiftRoutes.Spotted:
                    spotted += 1
                    log("  見つかった")
                    runner._recover()                        # 来た道を戻って離れる（落ちない）
                    result = "見つかった"                    # その地点の検証は続けない
                except (RiftRoutes.Conversation, RiftRoutes.Stuck) as exc:
                    log("  会話などの画面 {}".format(exc))
                    runner._recover()
            if later:
                continue
            if isinstance(result, dict):
                table["points"][name] = result
                table["failed"].pop(name, None)
                table.setdefault("cameras", {})[result["origin"]] = result["camera"]
                teacher.cameras[result["origin"]] = result["camera"]
                log("  決まり: {}手 {:.0f}秒 ずれ{} 安定さ{} 当たり{} A の表示 {}".format(
                    len(result["moves"]), result["seconds"], result["errors"], result.get("stability"), result["touches"], result["prompt_seen"]))
            else:
                table["failed"][name] = {"why": result, "at": time.strftime("%Y-%m-%d %H:%M")}
                log("  決められない: {}".format(result))
            write(table)
            if spotted >= 3:
                raise RiftRoutes.StopRun("見つかることが3地点続いた")
        return "完了"
    except (RiftRoutes.StopRun, core.StopSurvey) as exc:
        return str(exc)
    finally:
        console.neutral()
        write(table)


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="届いた地点の固定移動を実機で決める")
    parser.add_argument("--hours", type=float, default=3.0)
    parser.add_argument("--limit", type=int, default=None, help="決める地点数の上限（試運転用）")
    parser.add_argument("--only", default="", help="地点の番号（カンマ区切り）")
    parser.add_argument("--again", action="store_true", help="前に決められなかった地点も、もう一度試す")
    parser.add_argument("--pid", default=None)
    parser.add_argument("--profile", default=None)
    args = parser.parse_args(argv)
    if LOCK.exists():
        print("実機ロック中なので開始しません。")
        return 3

    from survey_console import alone

    return alone(RUNNING, lambda: drive(args))


def drive(args):
    """調べる・教える・確かめる（主画面だけ）。"""
    import tempfile
    import pokecon_ctl as ctl
    from survey_console import BridgeConsole

    if STOP.exists():
        STOP.unlink()
    target = ctl.choose_target(argparse.Namespace(pid=args.pid, profile=args.profile))
    console = BridgeConsole(ctl.Client(target, timeout=15.0), LOCK, errors=(ctl.RequestFailed, ctl.Unreachable))
    console.neutral(reset=True)                       # 主画面だけ。副画面には触らない

    def should_stop():
        return "停止の指示" if STOP.exists() else ("実機ロックが有効になった" if LOCK.exists() else None)

    def log(text):
        print("{} {}".format(time.strftime("%H:%M:%S"), text), flush=True)

    runner = RiftRoutes.FixedRunner(console, should_stop=should_stop, hours=args.hours, log=log)
    survey = core.Survey(console, results=tempfile.mkdtemp(prefix="teach_fixed_"), hours=args.hours + 1.0)
    origins = survey.origins                          # 使わない移動スポット（出る場所がゾーンの中）は入っていない
    table, rows, safety = read_moves(), sources(), Safety(survey.road)
    teacher = Teacher(runner, survey, safety, origins, known_cameras(table, rows), log)
    only = [int(t) for t in args.only.split(",") if t.strip()] or None
    todo = wanted_points(runner.points, table, only, args.again)
    if args.limit is not None:
        todo = todo[:args.limit]
    log("対象 {} か所: {}".format(len(todo), [p["id"] for p in todo]))
    for _ in range(2):                                # 画面が暗くなっていたら起こす（L は害が無い）
        console.press("L", 120)
        console.sleep(1.0)

    def make_lines(point, row):
        survey.use_lines(row.get("id"))                   # 手当てのある地点だけ、地図の濃い線（壁・柵）を避ける
        return lines_for(point, row, origins, survey, safety)

    def make_replan(point, row, origin, hits):
        line = roomy_line(survey, point, origins[origin], row if origin == row["origin"] else end_only(row), hits)
        start = (float(origins[origin]["dx"]), float(origins[origin]["dy"]))
        return line if line and safety.path(start, line) >= SAFE_PX else None

    try:
        reason = run_teaching(teacher, todo, survey.points, rows, table, make_lines, write_moves, log, make_replan=make_replan)
    except KeyboardInterrupt:
        console.neutral()
        reason = "Ctrl+C"
    log("終了: {}。決まった {} か所 / 決められない {} か所".format(reason, len(table["points"]), len(table["failed"])))
    make_registry.main([])
    return 0


if __name__ == "__main__":
    sys.exit(main())
