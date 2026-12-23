# -*- coding: utf-8 -*-
"""ZA 異次元のひずみの調査プログラム本体（実機との接続は別ファイル）。

流れ: 朝にする → 地図で出ているひずみを読む → 未調査の緑だけ → ピン → 近い移動先へ → 道に沿って歩く
      → 着いたら☆を確認 → A でドーナツ選択が出るか確かめて B で戻る → 結果を保存

守ること:
- 入るのは緑だけ。ドーナツは選ばない。A は「緑の札」と「A 調べる」が両方ある時だけ押す
- 会話は B。_SELECT と黒の会話だけ A（共通部品 RiftMap.skip_comments）
- ☆は何も押す前の画面から見る。次に L、水平 → 上 → もっと上 → 下を全方向で見る
- 上を向いて見つけただけでは「上」にしない。☆の距離と地図の水平距離から高さを求める
- ☆へ歩く途中で見失ったら探し直す。それでも見えなければ「見失った（再挑戦）」で残す
- 地図の道でルートを選ぶ。ただし☆が近く（30m 以内）に映っていれば、建物を挟んでも☆へ歩いて試す
  （ユーザー指定 11/28）。ワイルドゾーン・危険な場所を通る時と遠い時は直線で歩かず、距離を残して中断にする
- 夜になったらベンチで朝にする。見つかったら離れる
"""
import heapq
import json
import math
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
RESULTS = ROOT / "results"
SERIAL = ROOT.parents[1] / "SerialController"
if str(SERIAL) not in sys.path:
    sys.path.insert(0, str(SERIAL))

from Commands.Keys import Direction, Stick                                      # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA import RiftMap as rm           # noqa: E402
from Commands.PythonCommands.Pokemon_Template.ZA.RiftRoutes import GLIDE, GLIDE_ALIGN, GLIDE_SETTLE, GLIDE_WAITS      # noqa: E402

ORIGIN = 660
SC = 2                      # 経路計算は2px単位
MINIMAP_CENTER = (120, 122)
MINIMAP_RADIUS = 78
MINIMAP_SCALE = 1.25        # 実機12画面で誤差の中央値 2px
ARRIVE_PX = 14.0
VIA_PX = 6.0                # 補助の経由点は、この距離まで寄ってから次へ（F061）
LADDER_NUDGES, LADDER_MS, LADDER_PUSHES = 6, 180, 20      # はしごの「のぼる」が出ない時に寄る回数・その長さ、登る時に上を押す回数の上限（F098。12/1 E8 は3回寄ると出た）
DOOR_SCORE = 0.85                                 # A の表示（ドアの印）があるとみる度合い（in_range と同じ）
TARGET_SECONDS = 100.0
MORNING_SECONDS = 330.0
MAX_REPLANS = 5
DETOUR_LIMIT = 60.0         # 壁を記録した後、残りの道のりがこれ以上増えるなら大回りせず中断
CHECK_EVERY = 10            # 押す10回ごとに地図で位置を確かめる
MINIMAP_MIN = 0.45
GAIN = 3.0                  # 残りの道のりがこれだけ縮んだら「進めた」
STUCK_PUSHES = 14           # 進めないまま押してよい回数の上限
ROOF_STEP_PX = 6.0          # 屋上の経由点へ歩く時の、1回の長さの上限（地図の px）。押すたびに地図で位置を読む（F062）
ROOF_MS_PER_PX = 190.0      # 歩きで 1px 動くのにかかる時間（実機 5.15px/秒）
ROOF_NEAR_PX = 2.5          # 経由点に着いたとする距離
NARROW_START_PX = 16.0      # 狭い所の最初の点まで、これより離れていれば歩かない（違う所にいる）
WALL_COST = 40.0            # 地図の濃い線の上の1マス（2m）を、平らな所の何マス分とみなすか（またぐより、80m ほどまでなら回る）
PRESS_WAIT = 2.5            # A を押す前に、緑の札と A の表示がそろうのを待つ秒数
ROOF_PUSHES = 14            # 1つの経由点までに押す回数の上限
ROOF_IDLE = 2               # 続けてこれだけ動けなければ、止められたとみなす
THIN_PX = 5                 # ゾーンの塗り分けで、これより細いものは、屋上では境の線や印の縁の写り込みとみなす（F062・E13 の屋上の線は 2px）
RISE_ABOVE_M = 12.0         # ☆がこれ以上高い所にある時だけ「上」。☆の距離と地図の水平距離から求める（F038）
STAR_SEARCHES = 2           # ☆へ歩く途中で見失った時に探し直す回数（F038）
APPROACH_M = 30             # ☆が映っていてこの距離以内なら、地図の道で届かなくても建物を挟んでも☆へ歩いてみる（F038）
ROOF_APPROACH_M = 60        # エレベーターで屋上へ上がった後は、この距離まで歩いてみる（屋上に道の地図は無い。11/30 #28 は ☆32m で歩かずに終わった）
POSITION_ERROR_PX = 4.0     # 位置の読みのずれ（ミニマップ 1〜4px）。「上」の判定では水平距離をこれだけ長めに見る（F038）
FACE_TRIES = 4              # ☆へ歩く途中で、前へ押さずに向き直してよい回数。超えたら見失ったとして探し直す（F038）
CLOSE_M = 5                 # ☆がこれより近い（または数字が出ないほど近い）時は、短く押して A の表示を待つ（F042）
PROMPT_WAIT = 0.6           # 止まってから A の表示が出るまで待つ秒数（表示は少し遅れて出る: 11/28 #68）
RIFT_MIN_AREA = 800         # ひずみ本体として数える色の塊の大きさ（実画面 1549〜9440px）（F042）
RIFT_MIX = 0.2              # ひずみ本体は紫と赤〜橙がどちらもこれ以上混ざる（実画面 0.37 以上 / 紛らわしい物 0.05 以下）
RIFT_NEAR_PX = 25           # 地点からこの距離以内か、☆が 15m 以内に見えた後だけ、ひずみ本体を目印にする（別のひずみと取り違えない）
LOCAL_NEAR_PX = 10.0        # ☆が消えた所が地点からこの距離以内なら、地点の周りを回り込んで探す（F050）
CIRCLE_PX = 3.0             # 回り込む円の半径（およそ 3m）
CIRCLE_SECONDS = 75.0       # 回り込みにかけてよい時間（回り続けない）
CIRCLE_PITCHES = (0, None, -1)   # 回り込む☆の高さ。下向き（-1）も回り込む: 近づきすぎて足もとに見えただけのことが多い
                                 # （F108・12/3 の巡回で #74・79・109・142・146 の9回は 1〜5m で消えた）。上向き（1・2）は屋上などで、回り込まない
SLIDE_DEG = 40              # 止まった時に横へずれる向き。真横から 40° 後ろ（斜め前は柱に引っかかって横へ動けない: F057）
PASS_MS = 450               # ずれた後、向きを変えずに前へ戻る長さ = 下がった分 + これ（柱の奥行きの分。短い押し3回）
                            # 押し始めが遅い実機でも、抜けた・抜けていないを位置の差で見分けられる長さ（確認役の指摘）
SLIDE_PART_MS = 350         # ☆へ歩く時のずれる押しは、これ以下に分けて、そのたびにゾーンと割り込みを確かめる
PASS_STILL_PX = 1.0         # 前へ戻る最後の短い押しで、これより動けなければ柱がまだ前にある（blocked）
STALL_MS = 600              # ☆へ歩く時、近づけないまま押してよい長さ。超えたら止まったとみなす（短い押し4回・普通の押し3回: F057）
                            # 押し始めが遅く短い押しで 0.5px しか動かなくても、近づけた（1.5px）と数えられる長さ
STEP_UP_MS = 1500           # 段差・屋根のつなぎ目の前で止まった時に、地点の方へ1回押す長さ（F109・ユーザー「段差は長押しじゃないと登れないかも」）。
                            # ☆へ歩く短い押し（0.15〜0.26秒）では段を登れない（12/2 E10 の屋上: 0.26秒では瓦の斜面のふちで止まり、
                            # 経由点へ歩く 1.14秒の押しで登れた。12/1 #125 の屋根のつなぎ目は 1.1秒ずつでは登れる回と登れない回があった）
STEP_UP_SPOT_PX = 3.0       # 長く押した所からこれより近い所では、もう長く押さない（同じ段・壁で押し直さない）
STEP_UP_MOVED_PX = 1.5      # 長く押して地点の方へこれより進めなければ（横へ滑っただけも）、壁・高すぎる段とみて、すぐ今までどおり下がる
CIRCLE_TURN_DEG = 20.0      # 回り込みで長く押す向きは推定したカメラの向きで決める。初めに約3px 歩いた向きを整数のミニマップで読むので
                            # （両端で 0.5px ずつずれると約 18°）、これだけ左右へずれても押した先がゾーンを通らない時だけ長く押す（確認役3回目の指摘）
REPEAT_PX = 6.0             # 前と同じ止まり方とみなす、止まった位置のずれ（F047）
REPEAT_OUTCOMES = ("star_lost", "timeout", "origin_stuck", "zone_unsure", "no_donut_screen", "prompt_lost",
                   "elevator_failed")
#                             ↑ 歩いた末の再挑戦だけ。夜・会話・見つかった・ピンを立てられない は割り込みなので数えない
STILL_DIFF = 2.2            # 前へ押しても画面がほぼ変わらない
TURN_DEG_PER_SEC = 100.0
TURN_PX_PER_MS = 1.78       # 水平の視点。上を向くと小さくなるので、動いた量から合わせる
FINE_PX_PER_MS = 0.52
BENCH_SPOT = "CENTER_PLANTAN"   # 朝にするベンチ。ZA_story のベンチ関数（ZA_bench_*。一覧の下2回）と同じプランタン（F046）
                                # ブルー（下1回）は ZA_story のコメントで「バトルゾーンに影響あり」。夜に座れず止まった（11/28 12:43）
TERRACE_ORIGINS = ("CAFE_", "RESTAURANT_", "RISTORANTE_", "FURADARI_CAFE")
SUSPEND = ("above", "behind_building", "blocked", "no_route", "no_ground", "zone_stop")
DONE = ("donut_select",) + SUSPEND + ("no_star",)
is_spotted = rm.is_spotted          # 見つかった判定。ポケモンセンターの屋根の取り違え（F064・11/28 22:5x、判定値 0.507）と、
                                    # 攻撃されている時の画面の赤い縁（F067・11/29 01:15）の直しは共通部品 RiftMap に入れた

ELEVATOR_PUSH_MS = 150              # 台へ寄る前への短い押し（F062）
ELEVATOR_PUSHES = 16
ELEVATOR_RIDE_WAIT = 15.0           # A の後、屋上へ着いてフィールドに戻るまで、何も押さずに待つ秒数（17回目は 1.5 秒で会話とみなして上がれた回も失敗にした）
ELEVATOR_STILL = 3.0                # A の後、これだけ画面が変わらなければ、上がっていない
ELEVATOR_PRESSES = 2                # A を押す回数の上限
ELEVATOR_NEAR_AREA, ELEVATOR_NEAR_PX = 4000, 300     # 「調べる」が出ていて、光の柱がこれだけ写り、画面の中央からこれ以内なら、操作盤とみて押す
#                                     （11/30 22:39 E17 実機: 調べるが出た3枚の柱は 5793〜19156・中央から 5〜89px。押さずに12回行き過ぎた）
ELEVATOR_TURNS = 8                  # 光の柱が見えない時に、視点を 45° ずつ回して探す回数の上限（1回の乗り降りの合計ではなく、見失うごと）
ELEVATOR_LOSSES = 3                 # 途中で見失って探し直す回数の上限
ELEVATOR_INSIDE_AREA = 30000        # 光の柱の黄色がこれだけ写り、画面の中央に掛かっていれば台の上（E14 実機 41565〜51206）


def elevator_pillar(frame):
    """エレベーターの黄色い光の柱（F062）。{"cx", "x0", "x1", "top", "bottom", "area"} か None。
    黄色の多い列が縦に長く続く所を柱とみる。ミニマップ（中にエレベーターの印が出る）と手持ちの欄は除く。
    E14 の実際の画面（遠く・近く・台の上・屋上）で柱の位置が合い、柱の無い街の画面では出ない（11/29）。"""
    if frame is None:
        return None
    if frame.shape[:2] != (720, 1280):
        frame = cv2.resize(frame, (1280, 720))
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    mask = (hsv[:, :, 0] >= 22) & (hsv[:, :, 0] <= 34) & (hsv[:, :, 1] >= 130) & (hsv[:, :, 2] >= 190)
    mask[:250, :250] = False
    mask[610:, :420] = False
    cols = mask.sum(axis=0)
    tall = np.append(cols >= 70, False)
    runs, start = [], None
    for x, on in enumerate(tall):
        if on and start is None:
            start = x
        elif not on and start is not None:
            if x - start >= 12:
                runs.append((start, x))
            start = None
    if not runs:
        return None
    x0, x1 = max(runs, key=lambda r: int(cols[r[0]:r[1]].sum()))
    ys = np.where(mask[:, x0:x1].any(axis=1))[0]
    return {"cx": (x0 + x1) // 2, "x0": int(x0), "x1": int(x1), "top": int(ys.min()), "bottom": int(ys.max()),
            "area": int(cols[x0:x1].sum())}


def on_elevator(found):
    """光の柱が画面の中央（主人公）に掛かっていて、近い（台の上）。"""
    return found is not None and found["x0"] <= 640 <= found["x1"] and found["area"] >= ELEVATOR_INSIDE_AREA


def at_elevator(found):
    """光の柱が近く、だいたい正面にある（台の上か、すぐそば）。「調べる」が出ていれば操作盤とみてよい。"""
    return found is not None and found["area"] >= ELEVATOR_NEAR_AREA and abs(found["cx"] - 640) <= ELEVATOR_NEAR_PX


class StopSurvey(Exception):
    """調査全体を止める。"""


class Spotted(Exception):
    """見つかった。"""


class Conversation(Exception):
    """会話やイベントに入った。"""


class NightFell(Exception):
    """夜になった。"""


class PromptReady(Exception):
    """緑の札と「A 調べる」が出た。すぐ A を押してよい。"""


def _gray(name):
    image = cv2.imread(str(DATA / "templates" / name), cv2.IMREAD_GRAYSCALE)
    if image is None:
        raise RuntimeError("見本を読めません: {}".format(name))
    return image


T_MORNING = _gray("morning.png")
T_NIGHT = _gray("night.png")
T_MOVE = _gray("move_comment.png")
T_DONUT = _gray("select_donut.png")
T_DOOR = _gray("door_a.png")
T_EXAMINE = (_gray("examine.png"), _gray("examine_pillar.png"))     # 「調べる」の文字（ふつうの背景・黄色い光の柱の前。実機の画面から切り出し）
T_CLIMB = _gray("climb.png")            # はしごの「のぼる」の文字（12/1 実機 E14 の画面から切り出し）
T_ZONE_END = _gray("zone_end.png")      # 11/28 実機のバトルゾーン終了の結果画面から切り出し
T_NEXT_A = _gray("next_a.png")


def score(frame, template, box):
    x0, y0, x1, y1 = box
    area = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    if area.shape[0] < template.shape[0] or area.shape[1] < template.shape[1]:
        return 0.0
    return float(cv2.minMaxLoc(cv2.matchTemplate(area, template, cv2.TM_CCOEFF_NORMED))[1])


def door_score(frame):
    return score(frame, T_DOOR, (520, 340, 960, 716))     # 「A 調べる」は主人公の横から足元まで動く


def examine_score(frame):
    """A の表示が「調べる」である度合い（2枚の見本の平均）。A の表示が無ければ 0。
    実機15画面: 調べる 0.77 以上 / 話しかける・座る・ふれあう 0.51 以下。"""
    return words_score(frame, T_EXAMINE)


def in_area(polygon, place):
    """地図の座標の多角形の中か（縁も中とみる）。"""
    return cv2.pointPolygonTest(np.array(polygon, np.float32), (float(place[0]), float(place[1])), False) >= 0


def climb_prompt(frame):
    """はしごの「A のぼる」が出ている（文字で見分ける）。12/1 実機3か所: のぼる 0.93 以上 / 調べる・話しかける・座る 0.55 以下。"""
    return words_score(frame, (T_CLIMB,)) >= 0.80


def words_score(frame, templates):
    """A の表示の横の文字が、見本と合う度合い（平均）。A の表示が無ければ 0。"""
    x0, y0, x1, y1 = 520, 340, 960, 716
    area = cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2GRAY)
    _low, value, _at, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(area, T_DOOR, cv2.TM_CCOEFF_NORMED))
    if value < 0.85:
        return 0.0
    x, y = x + x0, y + y0
    text = cv2.cvtColor(frame[max(0, y - 10):y + 30, x + 16:x + 92], cv2.COLOR_BGR2GRAY)
    if any(text.shape[0] < t.shape[0] or text.shape[1] < t.shape[1] for t in templates):
        return 0.0
    return float(np.mean([cv2.minMaxLoc(cv2.matchTemplate(text, t, cv2.TM_CCOEFF_NORMED))[1] for t in templates]))


def examine_prompt(frame):
    """A の表示が「調べる」か（人やポケモン・いすの「話しかける」「ふれあう」「座る」では押さない）。"""
    return examine_score(frame) >= 0.64


def in_range(frame):
    """緑の札と「A 調べる」が両方ある。この時だけ A を押してよい。"""
    return door_score(frame) >= 0.85 and examine_prompt(frame) and rm.card_kind(frame) == rm.KIND_WILD


def time_card(frame):
    if score(frame, T_MORNING, (540, 155, 740, 350)) >= 0.85:
        return "morning"
    if score(frame, T_NIGHT, (430, 350, 850, 520)) >= 0.85:
        return "night"
    return None


def donut_select(frame):
    return score(frame, T_DONUT, (90, 37, 430, 85)) >= 0.8


def zone_result(frame):
    """バトルゾーン終了の結果画面（本物 1.00 / ほかの画面 0.48 以下）。"""
    return score(frame, T_ZONE_END, (500, 80, 840, 340)) >= 0.75


def next_a(frame):
    """右下の「A 次へ」（本物 1.00 / ほかの画面 0.59 以下）。"""
    return score(frame, T_NEXT_A, (1090, 630, 1280, 720)) >= 0.85


def move_confirm(frame):
    return score(frame, T_MOVE, (290, 550, 1000, 690)) >= 0.85


def road_mask(image):
    hsv = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)
    mask = (hsv[:, :, 2] >= 225) & (hsv[:, :, 1] <= 48) & (hsv[:, :, 0] >= 16) & (hsv[:, :, 0] <= 38)
    return mask.astype(np.uint8) * 255


def minimap_crop(frame):
    cx, cy = MINIMAP_CENTER
    return frame[cy - MINIMAP_RADIUS:cy + MINIMAP_RADIUS + 1, cx - MINIMAP_RADIUS:cx + MINIMAP_RADIUS + 1]


def is_night(frame):
    """ミニマップ全体が暗い。実画面の中央値は昼 230 以上、夜 145 以下。"""
    crop = minimap_crop(frame)
    size = crop.shape[0]
    circle = np.zeros((size, size), np.uint8)
    cv2.circle(circle, (size // 2, size // 2), size // 2 - 2, 255, -1)
    value = cv2.cvtColor(crop, cv2.COLOR_BGR2HSV)[:, :, 2]
    return float(np.median(value[circle > 0])) < 190


def rift_marker(frame):
    """ひずみ本体（紫と赤〜橙が1つの渦の中で混ざり、周りに緑のかけらが浮く）。(x, y) / 見えなければ None。

    ☆の印はすぐそばまで来ると消えることがあり、目の前のひずみを見逃した（F042・11/28 本番3回目 #44）。
    実画面の測定: ひずみは 紫 0.37〜0.42・赤〜橙 0.50〜0.52 / 紫の旗・赤い垂れ幕・ピンクの光の柱・
    見つかった時の紫の画面は、どちらか一方の色だけ（0.05 以下）。
    """
    if frame is None:
        return None
    hsv = cv2.cvtColor(frame, cv2.COLOR_BGR2HSV)
    h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
    body = (s >= 140) & (v >= 90) & ((h >= 125) | (h <= 22))
    body[:215, :215] = False                         # ミニマップ
    body[620:, :] = False                            # 手持ちの段と下の帯
    mask = cv2.morphologyEx(body.astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
    count, labels, stats, centers = cv2.connectedComponentsWithStats(mask, connectivity=8)
    best = None
    for i in range(1, count):
        x, y, w, hh, area = stats[i]
        if area < RIFT_MIN_AREA:
            continue
        hue = h[y:y + hh, x:x + w][labels[y:y + hh, x:x + w] == i].astype(int)
        purple = float(((hue >= 125) & (hue <= 160)).mean())
        warm = float(((hue <= 22) | (hue >= 165)).mean())
        if purple >= RIFT_MIX and warm >= RIFT_MIX and (best is None or area > best[0]):
            best = (int(area), int(round(centers[i][0])), int(round(centers[i][1])))
    return None if best is None else (best[1], best[2])


def screen_changed(previous, frame):
    small = cv2.cvtColor(cv2.resize(frame, (320, 180)), cv2.COLOR_BGR2GRAY)
    changed = previous is None or float(cv2.absdiff(small, previous).mean()) >= STILL_DIFF
    return changed, small


def toward(start, end, target):
    """start から end へ動いた分のうち、target の方へ進んだ長さ（横へ滑った分は数えない: F109）。"""
    gap = math.hypot(target[0] - start[0], target[1] - start[1])
    if gap <= 0:
        return 0.0
    return ((end[0] - start[0]) * (target[0] - start[0]) + (end[1] - start[1]) * (target[1] - start[1])) / gap


class Minimap:
    """ミニマップを全体図へ照合して現在地を読む。地図を開かない。"""

    PAD = 160

    def __init__(self, base):
        big = cv2.copyMakeBorder(base, self.PAD, self.PAD, self.PAD, self.PAD, cv2.BORDER_CONSTANT, value=(255, 255, 255))
        self.roads = road_mask(big)
        self.size = int(round((MINIMAP_RADIUS * 2 + 1) / MINIMAP_SCALE))
        mask = np.zeros((self.size, self.size), np.uint8)
        cv2.circle(mask, (self.size // 2, self.size // 2), self.size // 2 - 1, 255, -1)
        cv2.circle(mask, (self.size // 2, self.size // 2), max(2, int(14 / MINIMAP_SCALE)), 0, -1)     # 現在地の矢印
        self.mask = mask

    def read(self, frame, prior, window=45):
        """(一致度, x, y)。prior の周りだけを探す。"""
        template = cv2.resize(road_mask(minimap_crop(frame)), (self.size, self.size), interpolation=cv2.INTER_AREA)
        template = (template >= 128).astype(np.uint8) * 255
        x0 = max(0, int(prior[0]) + ORIGIN + self.PAD - self.size // 2 - window)
        y0 = max(0, int(prior[1]) + ORIGIN + self.PAD - self.size // 2 - window)
        area = self.roads[y0:y0 + self.size + 2 * window, x0:x0 + self.size + 2 * window]
        if area.shape[0] < self.size or area.shape[1] < self.size:
            return 0.0, prior[0], prior[1]
        result = np.nan_to_num(cv2.matchTemplate(area, template, cv2.TM_CCORR_NORMED, mask=self.mask),
                               nan=0.0, posinf=0.0, neginf=0.0)
        _low, value, _at, at = cv2.minMaxLoc(result)
        return float(value), at[0] + x0 - self.PAD + self.size // 2 - ORIGIN, at[1] + y0 - self.PAD + self.size // 2 - ORIGIN


class RoadMap:
    """全体図から歩ける地面を作る。ワイルドゾーンと危険な場所は通らない。"""

    STEPS = ((1, 0, 1.0), (-1, 0, 1.0), (0, 1, 1.0), (0, -1, 1.0),
             (1, 1, 1.414), (1, -1, 1.414), (-1, 1, 1.414), (-1, -1, 1.414))

    def __init__(self, base, zone, hazards, fixes=None, walls=None):
        contours, _ = cv2.findContours(zone, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        filled = np.zeros_like(zone)
        cv2.drawContours(filled, contours, -1, 255, -1)
        self.zone = filled > 0
        keep = cv2.dilate(filled, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (15, 15))) > 0
        near = cv2.dilate(filled, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (29, 29))) > 0
        danger = np.zeros(zone.shape, np.uint8)
        for x, y, radius in hazards:
            cv2.circle(danger, (int(x) + ORIGIN, int(y) + ORIGIN), int(radius), 255, -1)
        self.hazard = danger > 0
        self.keep_out = keep | self.hazard
        self.danger = self.zone | self.hazard           # 余白を除いたゾーンと危険な場所。☆へ歩く間の見張り（F038）
        thick = cv2.morphologyEx(filled, cv2.MORPH_OPEN, np.ones((THIN_PX, THIN_PX), np.uint8)) > 0
        self.roof_danger = thick | self.hazard          # 屋上での見張り。地図の境の線や印の縁が写り込んだ細い線を除く（F062）
        self.origin_out = near | self.hazard
        holes = np.zeros(base.shape[:2], np.uint8)
        for x, y, radius in ((500, 855, 38), (1045, 670, 34), (1060, 893, 26), (674, 517, 32)):
            cv2.circle(holes, (x, y), radius, 255, -1)      # 全体図に残った現在地・ピンの跡（CENTER_IBERU の跡は、12/1 に撮り直した地図で埋めた）
        clean = cv2.inpaint(base, holes, 5, cv2.INPAINT_TELEA)
        hsv = cv2.cvtColor(clean, cv2.COLOR_BGR2HSV)
        h, sat, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
        road = (v >= 238) & (sat <= 40) & (h >= 20) & (h <= 35)
        park = (v >= 215) & (sat >= 28) & (sat <= 75) & (h >= 28) & (h <= 48)
        ground = cv2.morphologyEx((road | park).astype(np.uint8), cv2.MORPH_CLOSE, np.ones((5, 5), np.uint8))
        raw = ground.astype(bool)                       # ゾーンの余白を除く前の地面（通り・芝）
        ground = (raw & ~self.keep_out).astype(np.uint8) * 255
        self.fixed = self._apply_fixes(ground, raw, fixes or {})
        self.grid = cv2.resize(ground, (ground.shape[1] // SC, ground.shape[0] // SC), interpolation=cv2.INTER_AREA) >= 190
        self.height, self.width = self.grid.shape
        self.lines, self.narrow = np.zeros(self.grid.shape, bool), set()      # 地図の濃い線（壁・柵）の上のマス・手すりの間の狭い階段のマス
        if walls is not None:
            self.lines = cv2.resize(self._without_lanes(walls, fixes or {}), (self.width, self.height), interpolation=cv2.INTER_AREA) >= 32      # 2x2 に1画素でもあれば線
        for item in (fixes or {}).get("pass", []):         # 手すりの間の狭い階段（stairs）は、線の点のマスだけを通れるようにして、線を外す（広く外すと、手すりをまたぐ道になる）
            for x, y in item["line"] if item.get("stairs") else []:
                px, py = int(math.floor(x)) + ORIGIN, int(math.floor(y)) + ORIGIN
                if not self.keep_out[py, px]:
                    self.grid[py // SC, px // SC], self.lines[py // SC, px // SC] = True, False
                    self.narrow.add((px // SC, py // SC))
        self.avoid_lines(True)

    def avoid_lines(self, on):
        """道の計算で、地図の濃い線（壁・柵）を避けるか。避ける時も、ほかに道が無ければまたぐ。"""
        self.wall = self.lines if on else np.zeros_like(self.lines)

    @staticmethod
    def _without_lanes(walls, fixes):
        """壁の線から、通れる所として書いた線（pass・open。実機で通れたものと、地図から通れるとみたもの）の分を除く。"""
        walls = walls.copy()
        for item in fixes.get("pass", []) + fixes.get("open", []):
            if item.get("stairs"):
                continue
            points = np.array([[int(round(x)) + ORIGIN, int(round(y)) + ORIGIN] for x, y in item["line"]], np.int32)
            cv2.polylines(walls, [points], False, 0, int(item.get("width", 5)) + 2)
        return walls

    def _apply_fixes(self, ground, raw, fixes):
        """全体図に描かれていない柵・段差を「通れない」に、ゾーンの余白でふさがれた通りを「通れる」にする（F061）。
        pass は、地図では建物の色でも実機で通り抜けられた所（アーケードなど）。ゾーンの余白と危険な場所は通れるようにしない。
        「通れる」に戻すのは、線の幅の中の通り・芝（raw）だけで、ゾーンと危険な場所は戻さない（ゾーンには入らない）。
        直した数を返す。"""
        def points(item, key):
            return np.array([[int(round(x)) + ORIGIN, int(round(y)) + ORIGIN] for x, y in item[key]], np.int32)

        count = 0
        for item in fixes.get("block", []):
            if "rect" in item:
                x0, y0, x1, y1 = (int(round(v)) for v in item["rect"])
                cv2.rectangle(ground, (x0 + ORIGIN, y0 + ORIGIN), (x1 + ORIGIN, y1 + ORIGIN), 0, -1)
            elif "polygon" in item:
                cv2.fillPoly(ground, [points(item, "polygon")], 0)
            elif "line" in item:
                cv2.polylines(ground, [points(item, "line")], False, 0, int(item.get("width", 3)))
            else:
                continue
            count += 1
        for item in fixes.get("open", []):
            if "line" not in item:
                continue
            lane = np.zeros(ground.shape, np.uint8)
            cv2.polylines(lane, [points(item, "line")], False, 255, int(item.get("width", 5)))
            ground[(lane > 0) & raw & ~self.zone & ~self.hazard] = 255
            count += 1
        for item in fixes.get("pass", []):
            lane = np.zeros(ground.shape, np.uint8)
            cv2.polylines(lane, [points(item, "line")], False, 255, int(item.get("width", 7)))
            ground[(lane > 0) & ~self.keep_out] = 255
            count += 1
        return count

    @staticmethod
    def cell(x, y):
        return int(round((x + ORIGIN) / SC)), int(round((y + ORIGIN) / SC))

    @staticmethod
    def world(cx, cy):
        return cx * SC - ORIGIN, cy * SC - ORIGIN

    def snap(self, x, y, radius, grid=None):
        grid = self.grid if grid is None else grid
        cx, cy = self.cell(x, y)
        y0, y1, x0, x1 = max(0, cy - radius), min(self.height, cy + radius + 1), max(0, cx - radius), min(self.width, cx + radius + 1)
        ys, xs = np.where(grid[y0:y1, x0:x1])
        if not len(xs):
            return None
        k = int(np.argmin((xs + x0 - cx) ** 2 + (ys + y0 - cy) ** 2))
        return int(xs[k] + x0), int(ys[k] + y0)

    def with_blocks(self, blocks):
        canvas = self.grid.astype(np.uint8)
        for x, y in blocks:
            cv2.circle(canvas, self.cell(x, y), 6, 0, -1)
        return canvas.astype(bool)

    def flood(self, seed, grid):
        """seed までの歩く距離と次のマス。壁際ほど通りにくくして道の中央を通す。地図の濃い線（壁・柵）は、ほかに道が無い時だけまたぐ。"""
        dist = np.full((self.height, self.width), np.inf, np.float32)
        parent = np.full((self.height, self.width, 2), -1, np.int16)
        clearance = cv2.distanceTransform(grid.astype(np.uint8), cv2.DIST_L2, 3)
        weight = (1.0 + 4.0 / (1.0 + clearance) + WALL_COST * self.wall).tolist()
        walkable, walls = grid.tolist(), self.wall.tolist()
        best = {seed: 0.0}
        dist[seed[1], seed[0]] = 0
        heap = [(0.0, seed[0], seed[1])]
        while heap:
            value, x, y = heapq.heappop(heap)
            if value > best[(x, y)]:
                continue
            for dx, dy, cost in self.STEPS:
                nx, ny = x + dx, y + dy
                if 0 <= nx < self.width and 0 <= ny < self.height and walkable[ny][nx]:
                    candidate = value + cost * weight[ny][nx]
                    if dx and dy and walls[y][nx] and walls[ny][x] and not ((x, y) in self.narrow and (nx, ny) in self.narrow):
                        candidate += WALL_COST                            # 斜めに並んだ線のマスの間は、すり抜けられない（狭い階段のマスどうしは別）
                    if candidate < best.get((nx, ny), 1e12):
                        best[(nx, ny)] = candidate
                        dist[ny, nx] = candidate
                        parent[ny, nx] = (x, y)
                        heapq.heappush(heap, (candidate, nx, ny))
        return dist, parent

    def clear(self, a, b, grid=None, skip=0, corners=False):
        """a から b への直線が、grid の上だけを通るか。corners は、斜めに並んだ通れないマスの間も、通れないとみる。"""
        grid = self.grid if grid is None else grid
        steps = int(max(abs(a[0] - b[0]), abs(a[1] - b[1]))) + 1
        last = tuple(a) if skip == 1 else None           # 出る所のすぐ隣へ、斜めにすり抜けない
        for i in range(min(skip, steps), steps + 1):
            x = int(round(a[0] + (b[0] - a[0]) * i / steps))
            y = int(round(a[1] + (b[1] - a[1]) * i / steps))
            if not (0 <= x < self.width and 0 <= y < self.height and grid[y, x]):
                return False
            if corners and last is not None and x != last[0] and y != last[1] and not grid[y, last[0]] and not grid[last[1], x] and not (
                    last in self.narrow and (x, y) in self.narrow):
                return False
            last = (x, y)
        return True

    def cost_at(self, x, y, dist):
        """今の位置からゴールまでの道のり。近くに経路が無ければ inf。"""
        cx, cy = self.cell(x, y)
        y0, y1, x0, x1 = max(0, cy - 12), min(self.height, cy + 13), max(0, cx - 12), min(self.width, cx + 13)
        part = dist[y0:y1, x0:x1]
        ys, xs = np.where(np.isfinite(part))
        if not len(xs):
            return float("inf")
        k = int(np.argmin((xs + x0 - cx) ** 2 + (ys + y0 - cy) ** 2))
        return float(part[ys[k], xs[k]])

    def next_point(self, x, y, dist, parent, grid, reach=30.0):
        """経路に沿って、直線で行ける一番先の点。経路が無ければ None。
        今の位置が道の外（広場など）なら、30マス先まで探して一番近い道へ戻る（11/28 試運転 #83）。"""
        cx, cy = self.cell(x, y)
        for radius in (12, 30):
            y0, y1, x0, x1 = max(0, cy - radius), min(self.height, cy + radius + 1), max(0, cx - radius), min(self.width, cx + radius + 1)
            part = dist[y0:y1, x0:x1]
            ys, xs = np.where(np.isfinite(part))
            if len(xs):
                break
        else:
            return None
        k = int(np.argmin((xs + x0 - cx) ** 2 + (ys + y0 - cy) ** 2))
        cell = (int(xs[k] + x0), int(ys[k] + y0))
        path, node = [], cell
        while node[0] >= 0 and len(path) < 200:
            path.append(node)
            step = parent[node[1], node[0]]
            node = (int(step[0]), int(step[1]))
        # 角をかすめる直線は実際には引っかかるので、まず壁から1マス離れた所だけを通る直線を探す
        safe, free = cv2.erode(grid.astype(np.uint8), np.ones((3, 3), np.uint8)).astype(bool), ~self.wall
        apart = cv2.erode(free.astype(np.uint8), np.ones((3, 3), np.uint8), borderValue=1).astype(bool)      # 壁の線からも1マス離れる
        chosen = None
        for candidate in path[1:]:
            if math.hypot(candidate[0] - cell[0], candidate[1] - cell[1]) * SC > reach:
                break
            if self.clear(cell, candidate, safe, skip=2) and self.clear(cell, candidate, apart, skip=2) and self.clear(cell, candidate, free, skip=1, corners=True):
                chosen = candidate
        if chosen is None:
            chosen = path[0]
            for candidate in path[1:]:
                if math.hypot(candidate[0] - cell[0], candidate[1] - cell[1]) * SC > reach:
                    break
                if self.clear(cell, candidate, grid) and self.clear(cell, candidate, free, skip=1, corners=True):
                    chosen = candidate
        if chosen == cell and len(path) > 1:
            chosen = path[min(3, len(path) - 1)]
        x, y = self.world(*chosen)
        return (x + SC / 2.0, y + SC / 2.0) if chosen in self.narrow else (x, y)      # 狭い階段では、マスの角ではなく真ん中へ向かう


class ConsoleCommand:
    """共通部品 RiftMap へ渡す Command の代わり。"""

    class _Camera:
        def __init__(self, console):
            self.console = console

        def readFrame(self):
            return self.console.frame()

    def __init__(self, console, check=None):
        self.console = console
        self.camera = self._Camera(console)
        self._check = check

    def checkIfAlive(self):
        if self._check is not None:
            self._check()

    def wait(self, seconds):
        self.console.sleep(seconds)

    def press(self, key, duration=0.1, wait=0.1):
        ms = max(10, int(duration * 1000))
        if isinstance(key, Direction):
            side = "L" if key.stick == Stick.LEFT else "R"
            self.console.stick(side, float(key.angle_for_show), ms, mag=key.mag)
        else:
            self.console.press(key.name, ms)
        self.console.sleep(wait)


class Survey:
    def __init__(self, console, results=RESULTS, should_stop=None, hours=3.0, max_idle=25, limit=None,
                 include_repeats=False, retry=()):
        self.console = console
        self.include_repeats = include_repeats          # True なら、同じ止まり方で外した地点もまた試す（F047）
        self.results = Path(results)
        self.results.mkdir(parents=True, exist_ok=True)
        (self.results / "cards").mkdir(exist_ok=True)
        (self.results / "shots").mkdir(exist_ok=True)
        self.should_stop = should_stop
        self.deadline = console.now() + hours * 3600
        self.max_idle = max_idle
        self.limit = limit
        self.command = ConsoleCommand(console, self.check_stop)
        base = cv2.imread(str(DATA / "base_map.png"))
        zone = cv2.imread(str(DATA / "wz_mask.png"), cv2.IMREAD_GRAYSCALE)
        hazards = json.loads((DATA / "hazards.json").read_text(encoding="utf-8"))
        self.fixes = self._load_data("road_fixes.json")            # 道の地図の直し（F061）
        self.road = RoadMap(base, zone, hazards, self.fixes, cv2.imread(str(DATA / "walls.png"), cv2.IMREAD_GRAYSCALE))
        self.road.avoid_lines(False)                               # 手当てのある地点へ行く時だけ避ける（use_lines）
        self.turned = False
        self.minimap = Minimap(base)
        catalog = json.loads((DATA / "catalog.json").read_text(encoding="utf-8"))
        self.points = catalog["points"]
        zones = json.loads((DATA / "wz_points.json").read_text(encoding="utf-8"))
        self.zone_points = set(zones["inside"]) | set(zones.get("judged_inside", []))   # ゾーンの中と、境のうちゾーン内として外した地点（F113）。試さない
        self.origins = {o["key"]: o for o in json.loads((DATA / "origins.json").read_text(encoding="utf-8"))
                        if o.get("dx") is not None}
        for key in self.fixes.get("disabled_origins", []):          # 出る場所がゾーンの中など、使わない移動先
            self.origins.pop(key, None)
        self.assists = {int(k): v for k, v in self._load_data("assists.json").get("points", {}).items()}  # 地点ごとの補助（F061）
        path = DATA / "cameras.json"
        self.cameras = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        self.surveyed = self._previously_tried()
        self.rows = self._load_rows()
        self.retries = {}                   # 中断の回数は1回の実行ごと。前の実行の中断と夜は数えない（F039）
        self.repeats = {}                   # 同じ止まり方が2回以上になって一旦外した地点（F047）
        for number, row in enumerate(self.rows):
            if row["outcome"] in DONE:
                self.surveyed.add(row["id"])
            self._note_repeat(row, self.rows[:number])
        self.retry = set(retry)             # 試し済みでも、動きを直したのでもう一度試す地点（起動時に番号を指定: F057）
        self.surveyed -= self.retry
        for index in self.retry:
            self.repeats.pop(index, None)
        self.count = 0
        self.here, self.here_camera = None, 0.0   # 今いる所とカメラの向き（見つかった時に離れる向きに使う: F067）
        self.pin_reason = None
        self.last_trail = []
        self.approach = {}                  # ☆へ歩いた結果（止まった位置・歩かなかった理由）。record で行へ移す（F038）
        self.position_fresh = True          # 最後に読んだ位置が、その時の画面で読めた値か（読めない時は前の位置のまま: F057）
        self.last_position, self.last_star_pitch = None, 0
        self.looked_down = False             # 直前の☆へ歩く間に、☆を一度でも下向きで見たか（try_star が回り込みに渡す: F109）
        self.on_roof = False                # エレベーターで屋上へ上がった後か（F062）
        self.headings = None                # 視点を回して、視点の向き（地図の角度）を読む関数（回す前, 回した後）。無ければ屋上の経由点は歩けない
        self.rift_ok = False                # ☆が見えない時にひずみ本体を目印にしてよいか（地点の近くだけ。F042）
        self.origin_ok, self.origin_bad = {}, {}
        past = DATA / "donut_results.jsonl"
        history = [json.loads(line) for line in past.read_text(encoding="utf-8").splitlines() if line.strip()] if past.exists() else []
        trials = []
        for path in sorted(self.results.glob("trial_*.jsonl")):  # 試運転の結果も移動先の評価に入れる
            trials += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        for row in history + trials + self.rows:
            key = row.get("origin")
            if key:
                good = (row.get("how") or row.get("outcome")) == "donut_select"
                table = self.origin_ok if good else self.origin_bad
                table[key] = table.get(key, 0) + 1

    # ------------------------------------------------------------ 対象
    @staticmethod
    def _load_data(name):
        path = DATA / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}

    @staticmethod
    def _previously_tried():
        path = DATA / "donut_results.jsonl"
        if not path.exists():
            return set()
        return {json.loads(line)["id"] for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}

    def _load_rows(self):
        path = self.results / "results.jsonl"
        if not path.exists():
            return []
        rows = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rows += [json.loads(line)] if line.strip() else []
            except ValueError:                           # 書いている途中で切れた行
                print("results.jsonl の読めない行を飛ばす", flush=True)
        return rows

    def untested(self):
        return [i for i in range(len(self.points)) if i not in self.zone_points and i not in self.surveyed
                and (self.include_repeats or i not in self.repeats)
                and not self.road.hazard[int(self.points[i]["dy"]) + ORIGIN, int(self.points[i]["dx"]) + ORIGIN]]

    @staticmethod
    def same_stop(a, b):
        """同じ止まり方か: 歩いた末の同じ再挑戦の結果・同じ移動先・止まった位置が REPEAT_PX 以内（F047）。"""
        if a.get("outcome") != b.get("outcome") or a.get("outcome") not in REPEAT_OUTCOMES:
            return False
        if (a.get("origin") or "") != (b.get("origin") or ""):
            return False
        ea, eb = a.get("end"), b.get("end")
        return bool(ea and eb) and math.hypot(ea[0] - eb[0], ea[1] - eb[1]) <= REPEAT_PX

    def _note_repeat(self, row, earlier_rows):
        """前の結果と同じ止まり方なら、その地点を一旦外す地点として記録する（F047）。"""
        same = [r for r in earlier_rows if r["id"] == row["id"] and self.same_stop(r, row)]
        if same:
            self.repeats[row["id"]] = {"count": len(same) + 1, "row": row}

    def remaining(self):
        """まだ試す地点。2回中断した地点は、ベンチを回し続けないよう今回の対象から外す。"""
        return [i for i in self.untested() if self.retries.get(i, 0) < 2]

    def match_point(self, x, y):
        best = min(range(len(self.points)), key=lambda i: math.hypot(self.points[i]["dx"] - x, self.points[i]["dy"] - y))
        return best if math.hypot(self.points[best]["dx"] - x, self.points[best]["dy"] - y) <= 16 else None

    def queue(self, rifts):
        wanted = set(self.untested())
        found = []
        for rift in rifts:
            if rift["kind"] != rm.KIND_WILD:
                continue
            index = self.match_point(rift["x"], rift["y"])
            if index in wanted and self.retries.get(index, 0) < 2:
                found.append(index)
        return sorted(set(found), key=lambda i: (self.retries.get(i, 0), i))

    # ------------------------------------------------------------ 共通
    def log(self, text):
        line = "{} {}".format(time.strftime("%H:%M:%S"), text)
        print(line, flush=True)
        with (self.results / "run.log").open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def check_stop(self):
        if self.should_stop is not None:
            reason = self.should_stop()
            if reason:
                raise StopSurvey(reason)
        if self.console.now() > self.deadline:
            raise StopSurvey("時間の上限")

    def guard(self, frame):
        self.check_stop()
        if rm.is_spotted(frame):
            raise Spotted()
        if not rm.is_field(frame):
            raise Conversation()
        if is_night(frame) and self.still_night():
            raise NightFell()

    def still_night(self):
        """夜の判定は一瞬の暗い画面では出さない。移動の直後などミニマップが描き終わる前の画面で、昼なのに
        夜と判定して朝へ戻り続けた（F043・11/28 本番2回目 #41・#123・#36）。0.6 秒後の2枚も夜の時だけ夜。"""
        for _ in range(2):
            self.console.sleep(0.3)
            frame = self.console.frame()
            if not rm.is_field(frame) or not is_night(frame):
                return False
        return True

    def prompt_after_move(self):
        """止まってから A の表示が出るまで少しかかる（11/28 #68）。すぐそばでは押すたびに待って確かめ、
        表示が出る前に通り過ぎないようにする（F042・11/28 本番2回目 #120: ☆1m まで来て見失った）。"""
        limit = self.console.now() + PROMPT_WAIT
        while True:
            if in_range(self.console.frame()):
                return True
            if self.console.now() >= limit:
                return False
            self.console.sleep(0.1)

    def clear_comments(self):
        """会話は B（共通部品）。バトルゾーン終了の結果画面だけは A で進める（B では進まない）。
        地図が開いていたら先に B で閉じる。地図の画面は選択肢の見本に合ってしまい（0.75〜0.87）、
        共通部品の会話送りが A を押し続けて止まった（F051・11/28 08:30 と 16:05）。"""
        for _ in range(8):
            if not rm.is_map(self.console.frame()):
                break
            self.console.press("B", 150)
            self.console.sleep(0.6)
        seen_zone = False
        for _ in range(10):
            frame = self.console.frame()
            if zone_result(frame) or (seen_zone and next_a(frame) and not rm.is_field(frame)):
                seen_zone = True
                self.console.press("A", 150)
                self.console.sleep(1.5)
                continue
            break
        if not rm.skip_comments(self.command, timeout=120.0):
            raise StopSurvey("会話が終わらない")

    def back_with_b(self, limit=16):
        """ドーナツ選択などから B だけで戻る（ここでは A を絶対に押さない）。"""
        for _ in range(limit):
            self.check_stop()
            if rm.is_field(self.console.frame()):
                self.console.sleep(0.4)
                if rm.is_field(self.console.frame()):
                    return True
            self.console.press("B", 130)
            self.console.sleep(0.4)
        return False

    # ------------------------------------------------------------ 地図・移動・ベンチ
    def read_rifts(self):
        if not rm.open_view(self.command):
            raise Conversation()
        rifts = rm.scan(self.command)
        rm.close_view(self.command)
        return rifts

    def set_pin(self, index):
        point = self.points[index]
        if not rm.open_view(self.command):
            raise Conversation()
        placed, self.pin_reason = False, "focus_failed"
        for _ in range(2):                       # カーソル合わせは1回だけやり直す（11/28 試運転 #48）
            if rm.focus(self.command, point["dx"], point["dy"]):
                frame = self.console.frame()
                cv2.imwrite(str(self.results / "cards" / "{}.png".format(index)), rm.card_image(frame))
                placed = rm.set_pin(self.command)
                self.pin_reason = "ok" if placed else "pin_not_set"
                break
        rm.close_view(self.command)
        return placed

    def map_position(self):
        if not rm.open_view(self.command):
            raise Conversation()
        value, x, y = rm.read_cursor(self.console.frame())
        rm.close_view(self.command)
        return (float(x), float(y)) if value >= rm.MIN_CURSOR_SCORE else None

    def warp(self, filter_no, row):
        """移動スポットの一覧から移動する。見つかっていて移動できない時は Spotted。"""
        frame = self.console.frame()
        if rm.is_spotted(frame):
            raise Spotted()
        if not rm.is_field(frame):
            raise Conversation()
        console = self.console
        for _ in range(2):
            console.press("PLUS", 220)
            for _wait in range(20):
                console.sleep(0.15)
                if rm.is_map(console.frame()):
                    break
            if rm.is_map(console.frame()):
                break
        else:
            raise Conversation()
        console.sleep(0.25)
        console.press("Y", 150)
        console.sleep(1.0)
        console.press("MINUS", 150)
        console.sleep(0.8)
        for _ in range(filter_no):
            console.press("DOWN", 120)
            console.sleep(0.34)
        console.press("A", 150)
        console.sleep(1.25)
        for _ in range(row):
            console.press("DOWN", 120)
            console.sleep(0.32)
        console.sleep(0.6)
        console.press("A", 150)
        limit, resend = console.now() + 6.0, console.now() + 1.6
        left = False
        while console.now() < limit:
            frame = console.frame()
            if not rm.is_map(frame):
                left = True
                break
            if move_confirm(frame):
                console.sleep(0.35)
                console.press("A", 150)
                console.sleep(0.7)
                resend = console.now() + 1.6
                continue
            if console.now() >= resend:
                console.press("A", 150)
                resend = console.now() + 1.6
            console.sleep(0.12)
        if not left:
            self.back_with_b()
            raise Spotted()
        for _ in range(120):
            self.check_stop()
            console.sleep(0.3)
            if rm.is_field(console.frame()):
                console.sleep(0.8)
                if rm.is_field(console.frame()):
                    return
        raise Conversation()

    def bench_once(self, first):
        console = self.console
        if first:
            console.stick("L", 180, 700)
            console.sleep(0.15)
            console.stick("L", 90, 500)
        else:
            console.stick("L", -90, 500)
        console.sleep(0.2)
        got, field_count = None, 0
        limit = console.now() + 20
        while console.now() < limit and not got:
            frame = console.frame()
            if rm.card_kind(frame) is not None:      # ひずみの横で A を押さない
                return None
            console.press("A", 150)
            until = console.now() + 0.5
            while not got and console.now() < until:
                console.sleep(0.05)
                frame = console.frame()
                got = time_card(frame)
            if got:
                break
            field_count = field_count + 1 if rm.is_field(frame) else 0
            if field_count >= 6:
                return None
        if not got:
            return None
        limit = console.now() + 45
        while console.now() < limit:
            console.press("B", 150)                  # 戻った直後に近くの人へ話しかけないよう、送りは B
            console.sleep(0.5)
            if rm.is_field(console.frame()):
                console.sleep(0.4)
                if rm.is_field(console.frame()):
                    return got
        return None

    def bench_center(self):
        spot = self.origins[BENCH_SPOT]
        return float(spot["dx"]), float(spot["dy"])

    def go_bench_spot(self):
        """ベンチのあるプランタンのポケモンセンターへ移動し、着いた位置を地図で確かめる。"""
        spot = self.origins[BENCH_SPOT]
        center = self.bench_center()
        for _ in range(3):
            self.warp(spot["filter"], spot["row"])
            position = self.map_position()
            if position and math.hypot(position[0] - center[0], position[1] - center[1]) <= 30:
                self.on_roof = False                     # 屋上の地点の後でも、ここは地上
                return
        raise StopSurvey("プランタンのポケモンセンターへ移動できない")

    def to_morning(self):
        """ZA_story のベンチ関数と同じプランタンのポケモンセンターへ飛び、同じ動きでベンチに座って朝にする（F046）。
        結果は "morning"（朝の画面を見た）/ "day"（時間の画面を捕まえられないが夜ではない）。

        休むたびに時間帯が1つ進む（夕方→夜「バトルゾーン 出現」→朝「バトルゾーン 終了」。11/28 15:2x 実機）。
        時間の画面を捕まえられない時は、ZA_story のベンチ関数（ZA_bench_check_time）と同じく、夜でなければ朝として抜ける。
        夜なら移動からやり直して休み直す（3回まで）。休み直すとひずみの場所が変わるので、昼には休み直さない。
        """
        for _ in range(3):
            self.go_bench_spot()
            first, misses = True, 0
            for _ in range(6):
                got = self.bench_once(first)
                first = False
                if got == "morning":
                    return "morning"
                if got is None:
                    misses += 1
                    if misses >= 2:
                        break
            frame = self.console.frame()
            if not rm.is_field(frame):
                self.clear_comments()
                frame = self.console.frame()
            if rm.is_field(frame) and not is_night(frame):
                self.log("ベンチで時間の画面を捕まえられなかったが、夜ではないので朝として続けます")
                return "day"
            self.log("夜にベンチで休めなかったので、プランタンへ移動し直して休み直します")
        raise StopSurvey("ベンチに座れない（夜に3回移動し直しても休めない）")

    # ------------------------------------------------------------ 歩く
    def origin_penalty(self, key):
        """届いた実績のない移動先ほど遠い扱いにする。
        カフェなどはテラスの柵とテーブルの中に出るので、実績が無ければさらに遠い扱い（11/28 試運転 #45）。"""
        ok, bad = self.origin_ok.get(key, 0), self.origin_bad.get(key, 0)
        penalty = 40.0 * min(3, max(0, bad - 2 * ok))   # 1回届いても、失敗がずっと多ければ避ける（11/28 #70）
        if key.startswith(TERRACE_ORIGINS) and not ok:
            penalty += 80.0
        return penalty

    def choose_origin(self, dist):
        ranked = []
        for key, origin in self.origins.items():
            if self.road.origin_out[int(origin["dy"]) + ORIGIN, int(origin["dx"]) + ORIGIN]:
                continue
            cell = self.road.snap(origin["dx"], origin["dy"], 8)
            if cell is not None and np.isfinite(dist[cell[1], cell[0]]):
                ranked.append((float(dist[cell[1], cell[0]]) + self.origin_penalty(key), key))
        ranked.sort()
        return ranked[0][1] if ranked else None

    def nearest_reachable(self, tx, ty, limit=90.0):
        usable = [o for o in self.origins.values()
                  if not self.road.origin_out[int(o["dy"]) + ORIGIN, int(o["dx"]) + ORIGIN]]
        usable.sort(key=lambda o: math.hypot(o["dx"] - tx, o["dy"] - ty))
        gx, gy = self.road.cell(tx, ty)
        best = None
        for origin in usable[:4]:
            cell = self.road.snap(origin["dx"], origin["dy"], 8)
            if cell is None:
                continue
            reach, _parent = self.road.flood(cell, self.road.grid)
            ys, xs = np.where(np.isfinite(reach))
            if not len(xs):
                continue
            gaps = np.hypot(xs - gx, ys - gy) * SC
            k = int(np.argmin(gaps))
            if best is None or gaps[k] < best[0]:
                best = (float(gaps[k]), int(xs[k]), int(ys[k]))
        return None if best is None or best[0] > limit else (best[1], best[2])

    def read_position(self, frame, prior, misses):
        """(位置, 続けて読めなかった回数, ミニマップの一致度, 地図で確かめたか)"""
        value, x, y = self.minimap.read(frame, prior)
        if value >= MINIMAP_MIN and math.hypot(x - prior[0], y - prior[1]) <= 40:
            return (float(x), float(y)), 0, value, False
        misses += 1
        if misses >= 3:                              # 読めない時が続いたら地図で確かめる
            position = self.map_position()
            return (position or prior), 0, value, position is not None
        return prior, misses, value, False

    def sidestep(self, forward, side, ms, check=False, note="sidesteps", watch=None):
        """止まった時に斜め後ろへずれ、向きを変えずに前へ戻って、柱や柵の横を抜ける（F057）。
        斜め前へずれると柱に引っかかって横へ動けない（ユーザー指摘 11/28・本番9回目 #137 の足場）。
        forward は前にあたるスティックの向き、side は 1 で左後ろ・-1 で右後ろ。
        前へ戻るのは、下がった分を1回で押してから、柱の奥行きの分（PASS_MS）を短く押す。
        ずれた後は、見つかった・会話・夜・停止の指示を確かめる（guard）。
        check の時（☆へ歩く時）は次も行う:
        - ずれる押しを短く分け、押すたびに guard と watch（ゾーンへ向かう位置になったかを返す関数）で確かめる。
        - 前へ戻る押しのたびに A の表示を待ち（通り過ぎない: F042）、guard と watch で確かめる。
        結果:
        - "arrived": A の表示が出た。
        - "unsafe": ゾーンへ向かう位置になったので、来た道をずれ始めた位置まで戻った。
        - "blocked": 最後の短い押しで動けていない。柱がまだ前にある。
        - "passed": 最後の短い押しで動けた。柱の横を抜けた。
        - None: 分からない（位置が無い、ミニマップが読めなかった）。
        ずれた回数は結果の行（approach の note）に残す（実機で確かめる時の証拠）。"""
        console = self.console
        self.approach[note] = self.approach.get(note, 0) + 1
        slide = (forward + side * (90 + SLIDE_DEG)) % 360
        back = int(ms * math.sin(math.radians(SLIDE_DEG)))       # 下がった分（押す時間）
        if not check:
            console.stick("L", slide, ms)
            console.sleep(0.2)
            self.guard(console.frame())
            console.stick("L", forward % 360, back + PASS_MS)
            return None
        slid, pushed = 0, 0

        def retreat():
            """来た道を、ずれ始めた位置まで戻る（来た所なので引っかからない）。"""
            if pushed:
                console.stick("L", (forward + 180) % 360, pushed)
            if slid:
                console.stick("L", (slide + 180) % 360, slid)
            return "unsafe"

        while slid < ms:                                         # ずれる押しは短く分け、そのたびに確かめる
            part = min(SLIDE_PART_MS, ms - slid)
            console.stick("L", slide, part)
            slid += part
            console.sleep(0.1)
            self.guard(console.frame())
            if watch is not None and watch() is not None:
                return retreat()
        steps = [back] + [150] * (PASS_MS // 150)
        trail = []
        for step in steps:
            console.stick("L", forward % 360, step)
            pushed += step
            if self.prompt_after_move():
                return "arrived"
            self.guard(console.frame())
            if watch is not None:
                if watch() is not None:
                    return retreat()
                trail.append((self.last_position, self.position_fresh))
        if len(trail) != len(steps):
            return None
        (first, fresh_first), (last, fresh_last) = trail[0], trail[-1]
        if first is None or last is None or not (fresh_first and fresh_last):
            return None                                          # 読めなかった回の位置（前のまま）では決めない
        moved = math.hypot(last[0] - first[0], last[1] - first[1])
        return "blocked" if moved < PASS_STILL_PX else "passed"

    def walk(self, goal, start, camera, arrive=ARRIVE_PX):
        """道に沿って goal の近くまで歩く。(状態, 位置, カメラ, 入力の記録)
        arrive は「着いた」とする距離。経由点では短くして、手前で次へ曲がらない（F061）。

        進めたかは「ゴールまでの道のりの最短記録が縮んだか」で決める。
        画面が動いていても、同じ所で押し続けない。位置を読めなかった回は止まったと数えない。
        止まったら 1. 下がって待つ（人かもしれない） 2. 左後ろ・右後ろへずれ、向きを変えずに前へ戻って回り込む
        （斜め前は柱に引っかかって横へ動けない: F057） 3. それでも進めなければ壁として記録し経路を変える。ただし大回りになるなら引き直さずに中断する。
        開始地点の近くには壁を記録しない。
        """
        console, road = self.console, self.road
        self.last_blocks = []
        self.last_trail = trail = []
        self.track_checks = checks = []
        seed = road.snap(goal[0], goal[1], 12)
        if seed is None:
            return "no_ground", start, camera, []
        blocks = self.last_blocks
        grid = road.grid
        dist, parent = road.flood(seed, grid)
        position, misses = start, 0
        limit = console.now() + TARGET_SECONDS
        replans, idle, slides, backed, pushes = 0, 0, 0, False, 0
        best = road.cost_at(position[0], position[1], dist)
        floor = None                                     # 最初に壁を記録した時の残り。遠回りの上限の基準
        last_gain = 0                                    # 最後に進めた時の押した回数
        heading, heading_stick = 0.0, 0.0
        inputs = []
        frame = console.frame()
        while True:
            self.here, self.here_camera = position, camera       # 見つかった時に離れる向きに使う（F067）
            self.guard(frame)
            if in_range(frame):
                return "arrived", position, camera, inputs
            remaining = math.hypot(position[0] - goal[0], position[1] - goal[1])
            if remaining <= arrive:
                return "near", position, camera, inputs
            if console.now() > limit:
                return "timeout", position, camera, inputs
            if pushes - last_gain >= STUCK_PUSHES:      # どんな理由でも、進めないまま押し続けない（11/28 #70）
                return "blocked", position, camera, inputs
            near_block = any(math.hypot(position[0] - bx, position[1] - by) <= 16 for bx, by in blocks)
            if idle >= 2 and not backed and not near_block:  # 人かもしれないので、下がって待ってからやり直す
                backed = True
                console.stick("L", (heading_stick + 180) % 360, 300)
                console.sleep(0.9)
                frame = console.frame()
                continue
            if idle >= 4 or (idle >= 2 and near_block):  # 一度止まった近くでは、すぐ壁として記録する
                near_start = math.hypot(position[0] - start[0], position[1] - start[1]) <= 12
                if not near_block and slides < (4 if near_start else 2):  # 柵やベンチは左右へずれると抜けられることがある
                    # 左後ろ・右後ろの順にずれ、向きを変えずに前へ戻る。2回目からは反対側へ移るので倍の長さ（F057）
                    self.sidestep(heading_stick, 1 if slides % 2 == 0 else -1, 600 if slides == 0 else 1200,
                                  note="route_sidesteps")
                    slides += 1
                    idle = 2
                    console.sleep(0.1)
                    frame = console.frame()
                    position, misses, _value, _by_map = self.read_position(frame, position, misses)
                    continue
                if near_start:
                    return "blocked", position, camera, inputs
                if floor is None:
                    floor = best
                blocks.append((position[0] + 9 * math.cos(math.radians(heading)),
                               position[1] - 9 * math.sin(math.radians(heading))))
                replans += 1
                if replans > MAX_REPLANS:
                    return "blocked", position, camera, inputs
                grid = road.with_blocks(blocks)
                seed = road.snap(goal[0], goal[1], 12, grid)
                if seed is None:
                    return "blocked", position, camera, inputs
                dist, parent = road.flood(seed, grid)
                detour = road.cost_at(position[0], position[1], dist)
                if not math.isfinite(detour) or detour > floor + DETOUR_LIMIT:
                    return "blocked", position, camera, inputs   # 大回りはしない（11/28 試運転 #36・#84）
                best, idle, backed, slides = detour, 0, False, 0
                last_gain = pushes
                continue
            target = road.next_point(position[0], position[1], dist, parent, grid)
            if target is None:
                return "no_route", position, camera, inputs
            heading = math.degrees(math.atan2(position[1] - target[1], target[0] - position[0])) % 360
            heading_stick = (heading - camera + 90) % 360
            dash = remaining > 45
            before = position
            ms = 900 if dash else 800
            if dash:
                console.dash(heading_stick, ms)
            else:
                console.stick("L", heading_stick, ms)
            inputs.append([round(heading, 1), ms, dash])
            console.sleep(0.05)
            frame = console.frame()
            self.guard(frame)
            position, misses, value, by_map = self.read_position(frame, position, misses)
            pushes += 1
            if not by_map and pushes % CHECK_EVERY == 0:  # ミニマップの位置を地図で確かめ、ずれを記録する
                checked = self.map_position()
                if checked is not None:
                    checks.append([round(math.hypot(checked[0] - position[0], checked[1] - position[1]), 1),
                                   round(value, 3)])
                    position, by_map = checked, True
                frame = console.frame()
            cost = road.cost_at(position[0], position[1], dist)
            if by_map and cost > best + 10.0:            # 地図で大きく直した時だけ基準を引き直す
                best = cost
                last_gain = pushes
            elif cost < best - GAIN:                     # 地図とミニマップの数pxの差は進んだと数えない
                best, idle, backed, slides = cost, 0, False, 0
                last_gain = pushes
            elif by_map:
                pass
            elif misses == 0:
                idle += 1                                # 位置を読めなかった回は止まったと数えない
            trail.append([int(round(position[0])), int(round(position[1])), int(round(heading)),
                          round(cost, 1) if math.isfinite(cost) else None, idle, len(blocks),
                          round(value, 2), 1 if by_map else 0])
            moved = math.hypot(position[0] - before[0], position[1] - before[1])
            if moved >= 6 and not by_map:            # 実際に動いた向きからカメラの向きを合わせる
                seen = math.degrees(math.atan2(before[1] - position[1], position[0] - before[0])) % 360
                delta = (seen - heading + 180) % 360 - 180
                if abs(delta) <= 45:
                    camera = (camera + delta * 0.3) % 360

    # ------------------------------------------------------------ ☆
    def read_star(self):
        fallback = None
        for _ in range(3):
            frame = self.console.frame()
            if in_range(frame):                  # ☆を探す・向く間に A の表示が出たら、すぐ押す（11/28 #68）
                raise PromptReady()
            reading = self.sight(frame)
            if reading is not None:
                if reading[2] is not None:
                    return reading
                fallback = fallback or reading
            self.console.sleep(0.07)
        return fallback

    def sight(self, frame):
        """☆の印。見えなければ、地点の近くではひずみ本体を目印にする（F042・本番3回目 #44: ☆が消えて目の前の
        ひずみを見逃した）。(x, y, 距離 or None) / ひずみ本体は (x, y, None, "rift") / 見えなければ None。"""
        reading = rm.pin_reading(frame)
        if reading is not None:
            if reading[2] is not None and reading[2] <= 15:
                self.rift_ok = True                  # ☆がすぐそばに見えた後は、☆が消えてもひずみ本体で近づける
            return reading
        if self.rift_ok:
            mark = rift_marker(frame)
            if mark is not None:
                return mark[0], mark[1], None, "rift"
        return None

    def look_for_star(self):
        """1. 何も押す前の画面 2. L で水平 3. 水平 → 上 → もっと上 → 下を全方向。見えたらそこで止まる。"""
        console = self.console
        star = self.read_star()
        if star is not None:
            return star, 0
        console.press("L", 120)
        console.sleep(0.55)
        for pitch, stick, ms in ((0, 0, 0), (1, 90, 500), (2, 90, 900), (-1, -90, 380)):
            if pitch == -1:
                console.press("L", 120)
                console.sleep(0.55)
            if ms:
                console.stick("R", stick, ms)
                console.sleep(0.3)
            for _ in range(8):
                frame = console.frame()
                self.check_stop()
                if rm.is_spotted(frame):
                    raise Spotted()
                if in_range(frame):
                    raise PromptReady()
                reading = self.sight(frame)              # ☆、地点の近くではひずみ本体も（F042）
                if reading is not None:
                    return reading, pitch
                console.stick("R", 0, 450)
                console.sleep(0.25)
        console.press("L", 120)
        console.sleep(0.4)
        return None, None

    def face_star(self, limit=10):
        """☆が中央に来るまでカメラだけを回す。動いた量から回す量を合わせ、画面から出たら半分戻す。"""
        console = self.console
        scale = 1.0
        last_x, expected, direction, last_ms, last_mag = None, 0.0, None, 0, 1.0
        for _ in range(limit):
            star = self.read_star()
            if star is None:
                if direction is None:
                    return None
                direction = 180 if direction == 0 else 0
                last_ms = max(40, last_ms // 2)
                console.stick("R", direction, last_ms, mag=last_mag)
                last_x = None
                console.sleep(0.3)
                continue
            offset = star[0] - 640
            if abs(offset) <= 24:
                return star
            if last_x is not None and expected >= 20:
                scale = max(0.25, min(1.2, scale * abs(star[0] - last_x) / expected))
            last_mag, rate = (1.0, TURN_PX_PER_MS) if abs(offset) > 120 else (0.4, FINE_PX_PER_MS)
            rate *= scale
            last_ms = max(30, min(700, int(abs(offset) / rate)))
            direction = 0 if offset > 0 else 180
            console.stick("R", direction, last_ms, mag=last_mag)
            last_x, expected = star[0], last_ms * rate
            console.sleep(0.3)
        return self.read_star()

    def face_pillar(self, limit=8):
        """エレベーターの光の柱が中央に来るまでカメラだけを回す（F062）。☆の向き直りと同じ量で回す。"""
        console = self.console
        for _ in range(limit):
            found = elevator_pillar(console.frame())
            if found is None:
                return None
            offset = found["cx"] - 640
            if abs(offset) <= 40:
                return found
            mag, rate = (1.0, TURN_PX_PER_MS) if abs(offset) > 120 else (0.4, FINE_PX_PER_MS)
            console.stick("R", 0 if offset > 0 else 180, max(30, min(700, int(abs(offset) / rate))), mag=mag)
            console.sleep(0.3)
        return elevator_pillar(console.frame())

    def find_pillar(self, info):
        """光の柱が見えなければ、カメラを 45° ずつ回して探す（F062）。見つからなければ None。"""
        found = elevator_pillar(self.console.frame())
        for _ in range(ELEVATOR_TURNS):
            if found is not None:
                return found
            self.console.stick("R", 0, 450)
            self.console.sleep(0.3)
            info["turns"] += 1
            found = elevator_pillar(self.console.frame())
        return found

    def ride_elevator(self):
        """エレベーターの台に乗り、操作盤を向いて A で屋上へ上がる（F062）。(結果, 情報)
        結果: pressed（A の後、画面が動いてフィールドに戻った）/ no_pillar（光の柱が見えない）/ no_prompt（台に乗っても「調べる」が出ない）
        / no_ride（「調べる」で A を押しても画面が変わらない）/ dialog（A の後に会話になった。B だけで閉じた）。
        A は、光の柱が近くのほぼ正面にあって、A の表示が「調べる」の時だけ押す（柱が主人公に大きく掛かっている時だけにしていて、E17 では押さずに行き過ぎた: 11/30）。
        台の横の人に向いていると「A 話しかける」になり、押すと勝負になるおそれがある（11/29 E14 実機）。
        押した時と、A の表示があったのに押さなかった時の値は info["seen"] に残す。"""
        console = self.console
        info = {"turns": 0, "pushes": 0, "presses": 0, "seen": []}
        for _ in range(ELEVATOR_PRESSES):
            state = self.approach_panel(info)
            if state != "ready":
                return ("no_ride" if info["presses"] else state), info
            console.press("A", 150)
            info["presses"] += 1
            state = self.wait_ride()
            if state == "ride":
                info["pressed"] = True
                return "pressed", info
            if state == "dialog":
                self.back_with_b()                          # 会話や選択肢は B だけで閉じる（A で勝負を受けない）
                return "dialog", info
        return "no_ride", info

    def approach_panel(self, info):
        """光の柱へ寄り、操作盤の「A 調べる」が出る所まで行く（A は押さない）。ready / no_pillar / no_prompt。
        info は turns・pushes・seen（A の表示があった時の [柱の面積, 柱の x, 「調べる」の度合い]）。押す回数は、続けて呼んでも合わせて ELEVATOR_PUSHES まで。"""
        console, losses = self.console, 0
        while True:
            frame = console.frame()
            self.guard(frame)
            found = elevator_pillar(frame)
            if door_score(frame) >= 0.85:
                info["seen"].append([found["area"], found["cx"]] if found else [0, None])
                info["seen"][-1].append(round(examine_score(frame), 2))
            if at_elevator(found) and examine_prompt(frame) and rm.card_kind(frame) is None:      # ひずみの札が出ている時の A は、ひずみのもの
                return "ready"
            if info["pushes"] >= ELEVATOR_PUSHES:           # 最後の押しの後は、A の表示を見るだけ
                return "no_prompt"
            if found is not None and not on_elevator(found) and abs(found["cx"] - 640) > 60:
                found = self.face_pillar()
            if found is None:                               # 通り過ぎた・人に隠れた。視点を回して探し直す
                losses += 1
                found = self.find_pillar(info) if losses <= ELEVATOR_LOSSES else None
                if found is None:
                    return "no_pillar"
                continue
            push = 450 if found["area"] < 8000 else (250 if found["area"] < 20000 else ELEVATOR_PUSH_MS)  # 遠いほど長く
            console.stick("L", 90, push)                    # 光の柱（奥の操作盤）へ向かって前へ
            info["pushes"] += 1
            console.sleep(0.5)

    def wait_ride(self):
        """エレベーターの A の後、屋上へ着いてフィールドに戻るまで、何も押さずに待つ（F062）。
        ride（画面が動いてフィールドに戻った）/ dialog（会話などの画面のまま）/ none（画面が変わらない）。"""
        console, left = self.console, False
        started = console.now()
        while console.now() - started < ELEVATOR_RIDE_WAIT:
            console.sleep(0.4)
            self.check_stop()
            if not rm.is_field(console.frame()):
                left = True
            elif left:
                console.sleep(0.6)
                if rm.is_field(console.frame()):
                    return "ride"
            elif console.now() - started >= ELEVATOR_STILL:
                return "none"
        return "dialog"

    def star_above(self, star, pitch, position, point):
        """☆が上（屋上など）か。上を向いて見つけただけでは決めず、☆の距離と地図の水平距離から高さを求め、
        RISE_ABOVE_M 以上の時だけ上にする（F038・11/28 本番 #106 は ☆42m / 水平42 で地面の高さだった）。
        水平距離は位置の読みのずれの分だけ長めに見て、遠い☆が数px のずれで「上」に変わらないようにする。
        正面の高さで見つけた☆も同じように高さで決める（画面の上の方にあるだけでは決めない。ひずみは 2〜3m の高さに浮く）:
        12/1 #6 は屋上で ☆24m / 水平27 なのに歩かなかった。#123 は建物の角の一段高い芝生の上で、地上の道で届いた。
        #122・#129・#131 は計算すると高さ 0 なのに「上」としてやめていた。"""
        distance = star[2] if len(star) > 2 else None
        rise = None
        if distance is not None and position is not None:
            across = math.hypot(position[0] - point["dx"], position[1] - point["dy"]) + POSITION_ERROR_PX
            rise = math.sqrt(max(0.0, distance * distance - across * across))
        if pitch in (1, 2):
            return rise is None or rise >= RISE_ABOVE_M
        return star[1] < 200 and rise is not None and distance <= 25 and rise >= RISE_ABOVE_M      # 画面の上の方に近く見え、計算でも高い

    def straight_safe(self, a, b, mask=None):
        """a から b へまっすぐ歩いて、mask（既定はワイルドゾーン・危険な場所の余白込み）を通らないか。"""
        mask = self.road.keep_out if mask is None else mask
        steps = int(max(1, math.hypot(b[0] - a[0], b[1] - a[1])))
        for i in range(steps + 1):
            cx = int(round(a[0] + (b[0] - a[0]) * i / steps)) + ORIGIN
            cy = int(round(a[1] + (b[1] - a[1]) * i / steps)) + ORIGIN
            if not (0 <= cy < mask.shape[0] and 0 <= cx < mask.shape[1]) or mask[cy, cx]:
                return False
        return True

    def watched(self):
        """☆へ歩く時に通らない所（ワイルドゾーンと危険な場所。余白なし）。エレベーターで屋上へ上がった後は、塗り分けに写り込んだ細い線を除く。"""
        return self.road.roof_danger if self.on_roof else self.road.danger

    def step_up_ok(self, here, target, pitch, deadline=None, spread=0.0):
        """段差の前で止まった時に、地点の方へ1回長く押してよいか（F109）。位置がその時の画面で読めた値かは、呼び出し側が確かめる。
        - 位置と地点が分かっている。
        - ☆を下向き（pitch -1）で見ていない（下の段の☆へ長く押すと、手すりを越えて屋上や段から落ちる）。
        - 同じ所（STEP_UP_SPOT_PX 以内）で、今の地点への挑戦の中で、まだ長く押していない。
        - 押し終わって A の表示を待つまでが、時間の上限（deadline。回り込みの上限など）と調査全体の上限に収まる。
        - 押した先まで、ワイルドゾーン・危険な場所を、位置の読みのずれ（POSITION_ERROR_PX）の余白を取って通らない（step_up_mask）。
          段を越えた後も押し続けるので、地点より先まで見る（walk_precise の vault と同じ: 押す長さで歩ける距離と、地点までの、遠い方）。
          読みのずれは余白としてどの向きにも取り、線の長さには足さない（同じずれを二重に数えない）。
        - spread（度）を渡すと、押す向きがそれだけ左右へずれても、押した先がゾーンを通らない時だけ押す（回り込みは推定したカメラの
          向きで押す: CIRCLE_TURN_DEG・確認役3回目の指摘）。☆へ歩く時は☆へ向いた前へ押すので 0。"""
        if here is None or target is None or pitch == -1:
            return False
        if any(math.hypot(here[0] - spot[0], here[1] - spot[1]) < STEP_UP_SPOT_PX for spot in self.approach.get("step_ups", [])):
            return False
        finish = self.console.now() + STEP_UP_MS / 1000.0 + PROMPT_WAIT
        if finish > self.deadline or (deadline is not None and finish > deadline):
            return False
        gap = math.hypot(target[0] - here[0], target[1] - here[1])
        if gap < 0.5:
            return False
        reach = max(gap, STEP_UP_MS / ROOF_MS_PER_PX)
        base, mask = math.atan2(target[1] - here[1], target[0] - here[0]), self.step_up_mask()
        for turn in ((0.0,) if not spread else (0.0, float(spread), -float(spread))):
            angle = base + math.radians(turn)
            if not self.straight_safe(here, (here[0] + reach * math.cos(angle), here[1] + reach * math.sin(angle)), mask):
                return False
        return True

    def step_up_mask(self):
        """長く押す先の見張り（F109）。watched()（ワイルドゾーンと危険な場所。屋上では細い線を除いたもの）を、位置の読みのずれ
        （POSITION_ERROR_PX）だけ太らせたもの。経路づくりの余白（keep_out の 7px）は使わない: #19 はゾーンが押す線の 15px 先にあり、
        長く押して進める 7.9px からさらに 7px 離れているのに、押せない判定になった。"""
        name = "roof_danger" if self.on_roof else "danger"
        masks = self.__dict__.setdefault("_step_up_masks", {})
        base = self.watched()
        if name not in masks or masks[name][0] is not base:
            size = int(2 * POSITION_ERROR_PX) + 1
            grown = cv2.dilate(base.astype(np.uint8), cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))) > 0
            masks[name] = (base, grown)
        return masks[name][1]

    def step_up(self, here, stick):
        """段差の前で、地点の方（スティックの向き stick）へ1回長く押す（F109）。(A の表示が出たか, 押した後の位置か None)。
        押した所は、押し終わってすぐ結果の行（approach の step_ups）に [x, y, null, null] として残す（登れたかを実機で確かめる時の証拠。
        guard で抜けた時も残る）。押し終わってすぐ guard で確かめる（長く押す間に見つかった・話しかけられた・夜になった時は、
        A を待たずに抜ける: 確認役の指摘）。抜ける時も、押した後の位置をその画面のミニマップから1回だけ読み（待たない・地図は開かない）、
        読めたら step_ups と止まった位置（self.last_position）に入れる（逃げる向きと巡回の来た道を、押す前の位置で決めない: 確認役3回目の指摘）。
        押した後の位置は、A の表示を待った後にミニマップで読み（読めなければ3回まで読み直す。地図は開かない）、読めたら同じ行の後ろの2つに入れる。
        A の表示が出たのに押した後の位置を読めなかった時は、approach の end_unread を立てる（止まった位置 end は押す前の段の下の
        ままなので、固定移動の終点に使わない: teach_fixed.target_of）。A がその後に出た時は、walk_to_star が同じ印を立てる。"""
        self.console.stick("L", stick, STEP_UP_MS)
        spot = [round(here[0], 1), round(here[1], 1), None, None]
        self.approach.setdefault("step_ups", []).append(spot)
        frame = self.console.frame()
        try:
            self.guard(frame)
        except (Spotted, Conversation, NightFell):
            place, misses, _value, _by_map = self.read_position(frame, here, 0)
            if misses == 0:
                spot[2:] = [round(place[0], 1), round(place[1], 1)]
                self.last_position = place
            raise
        arrived = self.prompt_after_move()
        landed = None
        for attempt in range(3):
            if attempt:
                self.console.sleep(0.1)
            place, misses, _value, _by_map = self.read_position(self.console.frame(), here, 0)
            if misses == 0:
                landed = place
                break
        if landed is not None:
            spot[2:] = [round(landed[0], 1), round(landed[1], 1)]
        if arrived and landed is None:
            self.approach["end_unread"] = True
        return arrived, landed

    def why_not_try(self, star, position, point):
        """地図の道で届かない☆へ歩いてみない理由。歩いてよければ None。
        far: APPROACH_M（エレベーターで上がった後は ROOF_APPROACH_M）より遠い / zone: まっすぐ行くとワイルドゾーン・危険な場所そのものを通る。
        建物を挟んでも試す（F038・ユーザー指定 11/28「近ければ試す」）。距離の数字が無い☆は、すぐそば
        （数字が出ない距離）として試す。ゾーンの縁に近いひずみも、ゾーンそのものを通らなければ試す。"""
        distance = star[2] if len(star) > 2 else None
        reasons = []
        if distance is not None and distance > (ROOF_APPROACH_M if self.on_roof else APPROACH_M):
            reasons.append("far")
        if position is None or not self.straight_safe(position, (point["dx"], point["dy"]), self.watched()):
            reasons.append("zone")
        return "+".join(reasons) or None

    def line_clear(self, position, point):
        """地図で position から地点まで、建物を挟まずにまっすぐ行けるか。"""
        here = self.road.snap(position[0], position[1], 6)
        there = self.road.snap(point["dx"], point["dy"], 12)
        return bool(here and there and self.road.clear(here, there))

    @staticmethod
    def approach_limit(distance):
        """☆へ歩く時に前へ押す回数の上限。遠いほど多く（1回でおよそ 1m）。"""
        return 26 if distance is None else max(26, int(distance * 1.2) + 10)

    def walk_to_star(self, limit=26, position=None, point=None, pitch=0, deadline=None):
        """☆へ向いたまま前へ。結果は arrived / blocked / star_lost / timeout / zone / unsure（F038）。

        - 近づく途中で☆が画面から外れたら、すぐ諦めずに探し直す（2回まで。11/28 本番 #20・#118）。
          上を向いて見つけ直しても、そのまま近づく（「上」かどうかは歩いた後に star_above で決める）。
        - 前へ押さずに向き直すのは FACE_TRIES 回まで。超えたら見失ったとして探し直す。
        - position と point を渡すとミニマップで位置を追う。止まったかは「地点までの距離の最短記録が縮んだか」で
          決める（上を向いて空ばかり映る時や、人が動く所でも見分けるため）。近づけたら、下がる・ずれるの回数を戻す。
          位置が無い時は、前へ押しても画面がほぼ変わらないことで決める。
        - ゾーン・危険な場所へ入りそうなら、地図で位置を確かめてから下がって止まる（zone）。
          地図で確かめられなければ止まって unsure（再挑戦）。ミニマップ1回の読み違いでは止めない。
        - 進めなくなったら、下がる前に、地点の方（☆へ向いた前）へ1回長く押す（STEP_UP_MS。段差・屋根のつなぎ目は短い押しでは
          登れない: F109）。押すのは位置がその時の画面で読めていて step_up_ok の時だけ（この歩きで☆を下向きで見ていない・
          同じ所でまだ押していない・deadline と調査の時間の上限までに押し終わる・押した先までゾーンを通らない）。
          長く押しても地点の方へ進めなければ（横へ滑っただけも）、すぐ次のとおり下がる。一度長く押したら、地点までの距離がその時より
          3px 縮むまでは押さない（柱の横を少しずつ抜けて近づいた時も、次の段の前でまた押せる）。
          長く押したのは、下がる・ずれると同じく、押した回数に数えない（押す回数の上限の近くでも、壁なら blocked のまま）。
        - 長く押せない・長く押しても進めない時は、一度下がって待つ。それでも進めなければ、斜め後ろへずれて向きを変えずに前へ戻り、回り込む
          （斜め前は柱に引っかかって横へ動けない: F057）。
          - 1回目は右後ろから。前へ戻っても柱がまだ前にある・ゾーン側なら、☆へ向き直さずにそのまま左後ろも試す。
          - 抜けた後に別の所で止まったら、2回目として今の向きを基準に、前に抜けた側から試す（分からなければ左後ろ）。
          - 抜けたかは前へ戻る最後の短い押しで動けたかで見る。ミニマップが読めなかった回の位置では決めない。
          - ずれる間もゾーンへ向かう位置になったら、来た道を戻る（zone で止めない）。
          - 下がった・ずれた後は、その位置から近づけたかを数え直す。
          - 止まったかは押した長さで数える（すぐそばの短い押しで早く止めない）。
          それでも進めなければ blocked。
        - 前へ押す回数の上限まで歩いても着かなければ timeout（再挑戦）。
        止まった位置は self.last_position、最後に☆を見つけた時の高さは self.last_star_pitch に残す。
        この歩きで☆を一度でも下向きで見たかは self.looked_down に残す（try_star が回り込みに渡す: F109）。
        長く押して A が出た時の止まった位置は、押した後に読んだ位置。長く押した後の位置を読めないまま着いた時は（押した直後でも、
        その後の短い押し・ずれた後でも）、止まった位置は押す前のままなので、approach の end_unread を立てる（F109）。
        """
        console = self.console
        self.last_position, self.last_star_pitch = position, pitch
        target = None if point is None else (point["dx"], point["dy"])
        best = None if position is None or target is None else math.hypot(position[0] - target[0], position[1] - target[1])
        mark = best                                  # 止まったかを数える基準。下がった・ずれた後はその位置から数え直す（F057）
        previous, backed, sequences, searches, pushes, faces, misses, idle = None, False, 0, 0, 0, 0, 0, 0
        passed_side = None                           # 前にずれて抜けた側。次に止まったらその側から試す（確認役の指摘: 柱2本）
        step_tried, step_gap = False, None           # 長く押したか・押した時の地点までの距離。距離が 3px 縮むまでもう押さない（F109）
        unread_step = False                          # 長く押した後の位置をまだ読めていない（このまま着いたら end_unread: F109）
        self.looked_down = pitch == -1               # この歩きで☆を下向きで見た。地点は下の段なので長く押さない（F109）

        def unsafe(where):
            return target is not None and not self.straight_safe(where, target, self.watched())

        def track():
            """動いた後の位置を読む。ゾーンへ入りそうなら地図で確かめて zone、確かめられなければ unsure、大丈夫なら None。
            その時の画面で位置を読めたら、長く押した後の位置を読めていない印（unread_step）を消す（F109）。"""
            nonlocal misses, unread_step
            if self.last_position is None:
                return None
            self.last_position, misses, _value, by_map = self.read_position(console.frame(), self.last_position, misses)
            self.position_fresh = misses == 0 or by_map      # 読めなかった時は前の位置のまま返る
            if self.position_fresh:
                unread_step = False
            if not unsafe(self.last_position):
                return None
            if not by_map:
                checked = self.map_position()
                if checked is None:
                    return "unsure"
                self.last_position, self.position_fresh = checked, True
                unread_step = False
            return "zone" if unsafe(self.last_position) else None

        def reached():
            """着いた。長く押した後の位置をまだ読めていなければ、止まった位置（self.last_position）は押す前（段の下）のままなので、
            approach の end_unread を立てる（固定移動の終点に使わない: F109・確認役の指摘）。"""
            if unread_step:
                self.approach["end_unread"] = True
            return "arrived"

        for _ in range(limit * 3):                   # 向き直し・探し直し・回り込みの分も含めた上限
            if pushes >= limit:
                break
            frame = console.frame()
            self.guard(frame)
            if in_range(frame):
                return reached()
            if rm.card_kind(frame) in (rm.KIND_BATTLE, rm.KIND_UNKNOWN):
                return "blocked"
            star = self.read_star()
            if star is not None and abs(star[0] - 640) > 40:
                faces += 1
                star = self.face_star() if faces <= FACE_TRIES else None
                previous = None
                if star is not None:
                    continue
            if star is None:
                searches += 1
                if searches > STAR_SEARCHES:
                    return "star_lost"
                found, found_pitch = self.look_for_star()
                if found is None or self.face_star() is None:
                    return "star_lost"
                self.last_star_pitch = found_pitch
                self.looked_down = self.looked_down or found_pitch == -1   # 後で水平に見つけ直しても、地点が下の段なのは変わらない（F109）
                previous, faces = None, 0
                continue
            changed, small = screen_changed(previous, frame)
            stuck = idle >= STALL_MS if best is not None else not changed
            pushed, stepped, landed = 0, None, None
            if stuck:
                previous, idle = None, 0
                if (best is not None and not step_tried and self.position_fresh
                        and self.step_up_ok(self.last_position, target, -1 if self.looked_down else self.last_star_pitch, deadline)):
                    # 段差・屋根のつなぎ目は短い押しでは登れない。下がる前に、地点の方（☆へ向いた前）へ1回長く押す（F109）。
                    # 押した回数には数えない（下がる・ずれると同じ。押す回数の上限の近くでも、壁なら blocked のまま）
                    stepped, step_tried = self.last_position, True
                    step_gap = math.hypot(stepped[0] - target[0], stepped[1] - target[1])
                    arrived, landed = self.step_up(stepped, 90)
                    unread_step = landed is None
                    if landed is not None:
                        self.last_position, self.position_fresh = landed, True   # 着いた時の止まった位置は、押した後の位置
                    if arrived:
                        return reached()
                elif not backed:                     # 人かもしれないので下がって待つ
                    backed = True
                    console.stick("L", -90, 300)
                    console.sleep(0.9)
                elif sequences < 2:                  # 斜め後ろへずれ、向きを変えずに前へ戻って回り込む（F057）
                    # 1回目は右後ろから。抜けた後に別の所で止まった2回目は、今の向きを基準に、前に抜けた側から
                    # （反対側へ戻ると、抜けてきた柱の方へ寄る: 確認役の指摘・柱2本）。分からなければ左後ろから。
                    # 前へ戻っても柱がまだ前にある（blocked）・ゾーン側（unsafe）なら、☆へ向き直さずにそのまま
                    # 反対側を試す（向き直したカメラでずらすと、後ろ・同じ側・斜め前へずれる: 確認役の指摘）
                    side = -1 if sequences == 0 else (passed_side or 1)
                    sequences += 1
                    watch = track if target is not None else None
                    result = self.sidestep(90, side, 700, check=True, watch=watch)
                    if result in ("blocked", "unsafe"):
                        # blocked は1回目にずれた分も戻るので倍の長さ。unsafe はずれ始めた位置へ戻っているので同じ長さ
                        side = -side
                        result = self.sidestep(90, side, 1400 if result == "blocked" else 700, check=True, watch=watch)
                        if result in ("blocked", "unsafe"):
                            sequences = 2            # 両側とも抜けられない。次に止まったら blocked
                    if result == "arrived":
                        return reached()
                    passed_side = side if result == "passed" else None
                else:
                    return "blocked"
            else:
                previous = small
                close = len(star) < 3 or star[2] is None or star[2] <= CLOSE_M
                pushed = 150 if close else 260
                console.stick("L", 90, pushed)       # すぐそばでは短く押す（F042）
                pushes += 1
                faces = 0
                if close:
                    if self.prompt_after_move():         # A の表示を待ってから次へ。通り過ぎない
                        return reached()
                else:
                    console.sleep(0.14)
            state = track()
            if state is not None:
                console.stick("L", -90, 400)         # ゾーンの手前へ下がって止まる
                return state
            if best is not None and self.last_position is not None:
                gap = math.hypot(self.last_position[0] - target[0], self.last_position[1] - target[1])
                if gap < best - 3.0:
                    backed, sequences = False, 0     # 止まった所より先へ進めたら、下がる・ずれるの回数を戻す
                if step_tried and gap < step_gap - STEP_UP_SPOT_PX:
                    # 長く押した所より地点の方へ 3px 近づけたら、次の段の前でまた長く押せる。best は少し近づくたびに縮むので、
                    # best からの 3px では、柱の横を少しずつ抜けて近づいた後に戻らない（確認役の指摘・F109）
                    step_tried = False
                if stuck or gap < mark - 1.5:        # 下がった・ずれた後はその位置から、ほかは近づけたら数え直す（F057）
                    best, mark, idle = min(best, gap), gap, 0   # ミニマップの数px の揺れは近づけたと数えない
                else:
                    idle += pushed                   # 押した長さで数える（すぐそばの短い押しで早く止めない: F057）
                if stepped is not None:
                    moved = self.last_position if self.position_fresh else landed
                    if moved is not None and toward(stepped, moved, target) < STEP_UP_MOVED_PX:
                        # 長く押しても地点の方へ進めなかった（壁・高すぎる段。横へ滑っただけも）。短い押しを繰り返さず、次はすぐ下がる（F109）
                        idle = STALL_MS
        return reached() if in_range(console.frame()) else "timeout"

    def circle_point(self, position, point, pitch):
        """☆が地点のすぐそばで消えた時に、地点の周りを回り込みながら A の表示とひずみ本体を探す（F050）。
        結果は arrived / zone / None（見つからない・回り込まない）。

        近づくと☆の印は消えるので、その場で視点を回すだけでは見つからない（#44 は売店の陰）。地図で分かっている
        地点の座標の周り（半径 CIRCLE_PX）を時計回りに8か所回り、各所で地点の方を向いて A の表示を待つ。
        ☆を上を向いて見つけた地点（屋上など。段が違う）と、地点から遠い時は回り込まない。下を向いて見つけた☆は回り込む
        （近づきすぎて足もとに見えただけのことが多い: F108）。時間は CIRCLE_SECONDS まで。
        始めに前へ少し歩いてカメラの向きを知る。前が壁で動けない時は後ろへ下がって知る（F057・本番9回目 #137 の足場）。
        経由点へ3回押しても経由点の方へほとんど進めない（段差・屋根のつなぎ目の前）時は、地点の方へ1回長く押して段を登る（F109。
        回り込みの中で1回だけ。step_up_ok の条件で、時間の上限までに押し終わる時だけ。12/3 #146 は一段高い屋根の前で止まり、
        段の下からは A が出なかった）。進めたかは経由点の方へ進んだ長さで見る（ミニマップの読みは整数で、止まっていても 1px 揺れる）。
        回り込みの中で☆へ歩いた後は長く押さない（☆へ向き直すと視点が回り、ここで使うカメラの向き camera が古くなる）。
        長く押す向きは推定したカメラの向きなので、CIRCLE_TURN_DEG だけ左右へずれても押した先がゾーンを通らない時だけ押す。
        回り込みの中で☆へ歩く時も、☆の高さと回り込みの時間の上限を渡す（下向きの☆へ長く押さない・上限を超えて長く押さない）。
        try_star は、その前の歩きで☆を一度でも下向きで見ていたら、pitch を -1 にして渡す（後で水平に見つけ直していても）。
        """
        if pitch not in CIRCLE_PITCHES or position is None:
            return None
        target = (point["dx"], point["dy"])
        if math.hypot(position[0] - target[0], position[1] - target[1]) > LOCAL_NEAR_PX:
            return None
        console = self.console
        limit = console.now() + CIRCLE_SECONDS
        console.press("L", 120)                          # 視点を後ろへ戻してから
        console.sleep(0.4)
        start = self.map_position() or position
        camera = None
        # 前へ少し歩き、動いた向きからカメラの向きを知る。前が壁で動けなければ後ろへ下がって知る（F057）。
        # 前は 600ms で自由なら約3px なので、柱に沿って少し滑っただけ（2px 未満）は動けたと数えない。
        # 後ろは振り向く分だけ動きが短いので、長めに押して 1.4px 以上で数える（確認役の指摘）。
        for stick, turn, ms, enough in ((90, 0.0, 600, 2.0), (270, 180.0, 800, 1.4)):   # 1.4: 斜めに1px（整数の読み）も数える
            console.stick("L", stick, ms)
            if self.prompt_after_move():
                return "arrived"
            moved = self.map_position()
            if moved is None:
                return None
            if math.hypot(moved[0] - start[0], moved[1] - start[1]) >= enough:
                camera = (math.degrees(math.atan2(start[1] - moved[1], moved[0] - start[0])) - turn) % 360
                if turn:
                    self.approach["circle_back"] = True  # 後ろへ下がって始めた（実機で確かめる時の証拠）
                break
            start = moved
        if camera is None:
            return None                                  # 前にも後ろにも動けない（壁際など）。従来の理由で残す
        pos, misses = moved, 0
        here = math.degrees(math.atan2(target[1] - pos[1], pos[0] - target[0]))   # 地点から見た今の向き
        climbed = walked = False                         # 回り込みの中で長く押したか（1回だけ）・☆へ歩いたか（F109）
        for k in range(1, 9):
            angle = math.radians(here - 45 * k)          # 時計回りに 45° ずつ
            waypoint = (target[0] + CIRCLE_PX * math.cos(angle), target[1] - CIRCLE_PX * math.sin(angle))
            begin = pos
            for _ in range(3):
                if console.now() > limit:
                    return None
                gap = math.hypot(waypoint[0] - pos[0], waypoint[1] - pos[1])
                if gap <= 1.2:
                    break
                heading = math.degrees(math.atan2(pos[1] - waypoint[1], waypoint[0] - pos[0])) % 360
                console.stick("L", (heading - camera + 90) % 360, int(min(600, max(150, gap * 250))))
                if self.prompt_after_move():
                    return "arrived"
                frame = console.frame()
                self.guard(frame)
                new, misses, _value, _by_map = self.read_position(frame, pos, misses)
                if math.hypot(new[0] - pos[0], new[1] - pos[1]) >= 1.0:   # 動いた向きでカメラの向きを少し直す
                    seen = math.degrees(math.atan2(pos[1] - new[1], new[0] - pos[0])) % 360
                    delta = (seen - heading + 180) % 360 - 180
                    if abs(delta) <= 45:
                        camera = (camera + delta * 0.3) % 360
                pos = new
                if not self.straight_safe(pos, target, self.watched()):
                    console.stick("L", (heading - camera + 270) % 360, 400)   # ゾーンの手前へ戻る
                    return "zone"
            else:
                # 3回押しても経由点に着かず、経由点の方へほとんど進めなかった（段差・屋根のつなぎ目の前）。地点の方へ1回長く押して登る（F109）。
                # 進めたかは経由点の方へ進んだ長さで見る（ミニマップの読みは整数なので、止まっていても横へ 1px 揺れる: 確認役の指摘）。
                # 回り込みの中で☆へ歩いた後は押さない（☆へ向き直すと視点が回り、camera が古い: 確認役の指摘）
                stuck = (math.hypot(waypoint[0] - pos[0], waypoint[1] - pos[1]) > 1.2
                         and toward(begin, pos, waypoint) < STEP_UP_MOVED_PX and misses == 0)
                if stuck and not climbed and not walked and self.step_up_ok(pos, target, pitch, limit, CIRCLE_TURN_DEG):
                    climbed = True
                    heading = math.degrees(math.atan2(pos[1] - target[1], target[0] - pos[0])) % 360
                    arrived, landed = self.step_up(pos, (heading - camera + 90) % 360)
                    if arrived:
                        return "arrived"
                    frame = console.frame()
                    self.guard(frame)
                    pos, misses, _value, _by_map = self.read_position(frame, landed if landed is not None else pos, misses)
                    if not self.straight_safe(pos, target, self.watched()):
                        console.stick("L", (heading - camera + 270) % 360, 400)   # ゾーンの手前へ戻る
                        return "zone"
            if console.now() > limit:
                return None
            heading = math.degrees(math.atan2(pos[1] - target[1], target[0] - pos[0])) % 360
            console.stick("L", (heading - camera + 90) % 360, 90)     # 地点の方を向く
            if self.prompt_after_move():
                return "arrived"
            seen = self.read_star()                       # ☆かひずみ本体が見えたら、そちらへ短く歩く
            if seen is not None:
                # ☆の高さと回り込みの上限を渡す（下向きの☆へ長く押さない・上限を超えて長く押さない: F109）。
                # 歩いた後は、この回り込みでは長く押さない（☆へ向き直して視点が回り、camera が古い: 確認役の指摘）
                walked = True
                if self.walk_to_star(12, pos, point, pitch, deadline=limit) == "arrived":
                    return "arrived"
                if self.last_position is not None:
                    pos = self.last_position
        return None

    def try_star(self, star, pitch, position, point):
        """見えている☆へ歩いてみる。結果は arrived / above / behind_building / blocked / zone_stop / zone_unsure /
        star_lost / timeout。止まった位置（地図で確かめた値）と最後に読んだ☆の距離を self.approach に残す（F038）。"""
        distance = star[2] if len(star) > 2 else None
        self.last_position, self.last_star_pitch, self.looked_down = position, pitch, pitch == -1
        step = self.walk_to_star(self.approach_limit(distance), position, point, pitch)
        end = self.last_position if self.last_position is not None else position
        if step not in ("arrived", "zone", "unsure") and end is not None:
            checked = self.map_position()            # 止まった位置はミニマップ1回の読みで決めず、地図で確かめる
            if checked is not None:
                end = checked
        if step in ("star_lost", "blocked") and self.last_star_pitch in CIRCLE_PITCHES:
            # ☆が消えたら地点の周りを回り込む（F050）。この歩きで☆を一度でも下向きで見ていたら、後で水平に見つけ直していても
            # 下向き（-1）として渡す（回り込みの中でも、下の段の地点へ長く押さない: F109・確認役の指摘）
            circled = self.circle_point(end, point, -1 if self.looked_down else self.last_star_pitch)
            if circled is not None:
                self.approach["circle"] = circled
            if circled == "arrived":
                step = "arrived"
            elif circled == "zone":
                step = "zone"
        self.approach.update(step=step, end=None if end is None else [round(end[0], 1), round(end[1], 1)])
        if step == "arrived":
            return "arrived"
        latest = self.read_star()
        fresh = latest is not None and latest[2] is not None
        if fresh:
            self.approach["star_distance"] = latest[2]
        if step == "zone":
            return "zone_stop"                       # まっすぐ行くとゾーンへ入る（地図で確かめた位置で判断）
        if step == "unsure":
            return "zone_unsure"                     # ゾーンの近くで位置を確かめられない。再挑戦
        if step == "blocked":
            if fresh and self.last_star_pitch in (1, 2) and self.star_above(latest, self.last_star_pitch, end, point):
                return "above"                       # 上を向いて見つけた☆が、止まった位置から見ても高い所にある
            return "blocked" if end is not None and self.line_clear(end, point) else "behind_building"
        return step                                  # star_lost / timeout は再挑戦

    def finish(self, index, position):
        """着いた後。(結果, ☆の距離, ☆の高さ)。途中で A の表示が出たら、その場で A を押す。"""
        try:
            return self._finish(index, position)
        except PromptReady:
            return self.press_a(), None, None

    def _finish(self, index, position):
        point = self.points[index]
        self.rift_ok = True                      # 地点の近くまで歩けた。☆が消えてもひずみ本体を目印にしてよい（F042）
        self.console.sleep(0.4)                  # 走り終えてから A の表示が出るまで少しかかる（11/28 #68）
        if in_range(self.console.frame()):
            return self.press_a(), None, None
        star, pitch = self.look_for_star()
        if star is None:
            circled = self.circle_point(position, point, 0)   # 近すぎて☆が初めから消えている時も回り込む（F050）
            if circled == "arrived":
                return self.press_a(), None, None
            return ("zone_stop" if circled == "zone" else "no_star"), None, None
        faced = self.face_star()
        if faced is None:
            return "star_lost", star[2], pitch       # 見えたのに向き直れなかった。「見つからない」とは分ける（11/28 #70）
        star = self.read_star() or faced
        distance = star[2] if len(star) > 2 else None
        if self.star_above(star, pitch, position, point):
            self.console.press("L", 120)         # ☆が上で行き方が分からないので中断
            self.console.sleep(0.4)
            return "above", distance, pitch
        near = math.hypot(position[0] - point["dx"], position[1] - point["dy"]) <= 16
        if not near and not self.line_clear(position, point):
            why = self.why_not_try(star, position, point)
            if why is not None:
                self.approach["try"] = why
                return "behind_building", distance, pitch   # 遠い・危険な所を通る時は、建物を突っ切って歩かない
        result = self.try_star(star, pitch, position, point)  # 建物を挟んでも近ければ試す（F038・ユーザー指定 11/28）
        if result == "arrived":
            return self.press_a(), distance, pitch
        return result, self.approach.get("star_distance", distance), pitch

    def press_a(self):
        """緑の札と A の表示を確かめて A を1回。ドーナツ選択が出たら何も選ばず B で戻る。
        着いた直後は札が出かけで透けていることがあるので、PRESS_WAIT 秒まで、両方そろうのを待つ（12/1 13:24 #6）。
        初めからそろっている時も、見つかった・会話・夜でないことを確かめてから押す。"""
        console = self.console
        limit = console.now() + PRESS_WAIT
        while True:
            frame = console.frame()
            self.guard(frame)                            # 見つかった・会話の時は、押さない・待たない
            if in_range(frame):
                break
            if console.now() >= limit:
                return "prompt_lost"
            console.sleep(0.1)
        console.press("A", 150)
        outcome = "no_donut_screen"
        limit = console.now() + 3.5
        while console.now() < limit:
            if donut_select(console.frame()):
                outcome = "donut_select"
                break
            console.sleep(0.12)
        if not self.back_with_b():
            raise StopSurvey("ドーナツ選択から戻れない")
        return outcome

    def _backtrack_point(self, position, distance=20.0):
        """来た道（直前の道の歩きの跡）を distance だけ戻った所。無ければ None（F067）。"""
        for point in reversed(self.last_trail or []):
            if math.hypot(point[0] - position[0], point[1] - position[1]) >= distance:
                return float(point[0]), float(point[1])
        return None

    def flee(self, position, camera):
        """見つかったら走って離れる（F067）。向きは 1. 来た道を少し戻る 2. 近いゾーンの反対 3. 後ろ。
        3回走っても見つかったままなら 90° ずつ向きを変える（壁に向かって走り続けない）。
        攻撃されて目の前がまっくらになった時は会話の画面になるので、B で送って戻る（ポケモンセンターから続ける）。
        16回走っても離れられなければ Spotted を返す（見張り側で数え、3回続けば止める）。
        屋上では、視点の向きも足跡も地上のもので合わないので、走らずにその場で待つ（縁から落ちない・ゾーンの方へ走らない）。
        前は近いゾーンの反対へ12回走るだけで、ゾーンの無いひずみの周りで離れられず止まり、倒された（11/29 01:15）。"""
        away = None
        back = self._backtrack_point(position) if position is not None else None
        if back is not None:
            away = math.degrees(math.atan2(position[1] - back[1], back[0] - position[0]))
        elif position is not None:
            cx, cy = int(position[0]) + ORIGIN, int(position[1]) + ORIGIN
            area = self.road.zone[max(0, cy - 90):cy + 91, max(0, cx - 90):cx + 91]
            ys, xs = np.where(area)
            if len(xs):
                vx, vy = cx - float((xs + max(0, cx - 90)).mean()), float((ys + max(0, cy - 90)).mean()) - cy
                away = math.degrees(math.atan2(vy, vx))
        if away is None:
            away = camera + 180
        angles = [away + 90 * k for k in range(4)]          # 3回ごとに次の向き。ゾーンや危険な場所へ向かうものは後へ回す
        if position is not None:
            angles.sort(key=lambda a: not self.straight_safe(
                position, (position[0] + 30 * math.cos(math.radians(a)), position[1] - 30 * math.sin(math.radians(a))),
                self.road.danger))
        clear, dashes = 0, 0
        while dashes < 16:
            self.check_stop()
            frame = self.console.frame()
            if rm.is_spotted(frame):
                clear = 0
                if self.on_roof:
                    self.console.sleep(1.3)
                else:
                    self.console.dash((angles[min(3, dashes // 3)] - camera + 90) % 360, 1300)
                dashes += 1
            elif rm.is_field(frame):
                clear += 1
                if clear >= 3:
                    return
                self.console.sleep(0.5)
            else:
                self.clear_comments()
                return
        raise Spotted()

    # ------------------------------------------------------------ 1地点
    def walk_assisted(self, index, assist, goal, position, camera, row):
        """補助の経由点を順に歩いてから、地点へ歩く（F061）。(状態, 位置, カメラ, 入力の記録, 歩いた跡)
        経由点で止まった・時間切れになった時は、地点へは歩かずにその状態を返す（同じ所で押し続けない）。"""
        via = assist.get("via") or []
        inputs, trail = [], []
        if via:
            row["assist"] = {"via": len(via), "reached": 0}
        number = 0
        while number < len(via):
            point, done = via[number], 0
            self.last_trail = []
            state, position, camera, step = self.walk((float(point[0]), float(point[1])), position, camera, arrive=VIA_PX)
            inputs += step
            trail += self.last_trail
            if state == "near" and len(point) > 2:      # 狭い階段・路地の角（着いたとする距離が書いてある点の続き）は、地図で位置を読みながら歩く
                narrow = [point]
                while number + len(narrow) < len(via) and len(via[number + len(narrow)]) > 2:
                    narrow.append(via[number + len(narrow)])
                self.last_trail = list(trail)                # 入口で見つかっても、ここまでの道を戻れるように（1つ前の経由点がすぐ手前だと、跡が短い）
                state, place, camera, step, path, done = self.walk_precise(narrow, camera)
                position = position if place is None else place
                inputs += step
                trail += path
            elif state == "near":
                done = 1
            row["assist"]["reached"] = number + done
            if state == "arrived":                      # 経由点の途中で、ひずみの A の表示が出た
                return state, position, camera, inputs, trail
            if state != "near":
                row["assist"]["stopped"] = state
                return "blocked" if state == "unknown" else state, position, camera, inputs, trail
            number += done
        elevator = assist.get("elevator")
        if elevator:                                    # 屋上の地点: エレベーターで上がってから☆を探す（F062）
            target = (float(elevator[0]), float(elevator[1]))
            arrive = VIA_PX
            cell = self.road.snap(target[0], target[1], 12)
            if cell is not None:                        # 印は建物の壁の上にあることがある。一番近い歩ける所まで来れば着いた扱い
                wx, wy = self.road.world(*cell)
                arrive = min(ARRIVE_PX, max(VIA_PX, math.hypot(wx - target[0], wy - target[1]) + 4.0))
            self.last_trail = []
            state, position, camera, step = self.walk(target, position, camera, arrive=arrive)
            inputs += step
            trail += self.last_trail
            if state == "arrived":
                return state, position, camera, inputs, trail
            if state not in ("near",):
                row["elevator"] = {"walk": state}
                return state, position, camera, inputs, trail
            result, info = self.ride_elevator()
            info["result"] = result
            row["elevator"] = info
            if result != "pressed":
                return "elevator_failed", position, camera, inputs, trail
            self.on_roof = True
            if assist.get("roof"):                           # コの字の建物などで、☆へまっすぐ歩くと中庭へ落ちる所
                state, place = self.walk_roof(assist["roof"])
                info["roof"] = state
                target = place if place is not None else target
                if state == "arrived":
                    return state, target, camera, inputs, trail
                if state != "near":                          # 経由点まで行けない。☆へは歩かない（落ちる）
                    return "elevator_failed", target, camera, inputs, trail
            if assist.get("glide") is not None:              # 屋上の縁から、グライドで隣の建物へ渡る（F098）
                info["glide"], place = self.glide_over(float(assist["glide"]), assist["land"])
                target = place if place is not None else target
                if info["glide"] != "landed":                # 通りへ落ちた・違う所。☆へは歩かない
                    return "elevator_failed", target, camera, inputs, trail
                if assist.get("over"):
                    state, place = self.walk_roof(assist["over"])
                    info["over"] = state
                    target = place if place is not None else target
                    if state == "arrived":
                        return state, target, camera, inputs, trail
                    if state != "near":
                        return "elevator_failed", target, camera, inputs, trail
            if assist.get("ladder") is not None:             # 屋上のはしご（F098）
                info["ladder"] = self.climb_ladder(float(assist["ladder"]))
                if info["ladder"] != "climbed":
                    return "elevator_failed", target, camera, inputs, trail
                place = self.map_twice()
                target = place if place is not None else target
                if assist.get("top"):
                    state, place = self.walk_roof(assist["top"])
                    info["top"] = state
                    target = place if place is not None else target
                    if state == "arrived":
                        return state, target, camera, inputs, trail
                    if state != "near":
                        return "elevator_failed", target, camera, inputs, trail
            return "near", target, camera, inputs, trail     # 上がった所から☆を探す（地上の道は歩かない）
        self.last_trail = []
        state, position, camera, step = self.walk(goal, position, camera)
        return state, position, camera, inputs + step, trail + self.last_trail

    def climb_ladder(self, heading):
        """屋上のはしご: はしごの方（地図の向き heading。掛かっている壁に正面から向かう向き。ずれると、押した時に壁に沿って滑り、縁から落ちる: 12/1 E8）を向いて
        「A のぼる」が出たら、A を1回押して登る（12/1 ユーザー許可・F098）。
        climbed（登り切った）/ no_ladder（「のぼる」が出ない）/ ladder_stuck（登り始めない・登り切らない）。登っている間は手持ちの欄が消える。"""
        console, camera = self.console, self.here_camera
        for number in range(LADDER_NUDGES + 1):
            console.sleep(0.5)
            frame = console.frame()
            self.guard(frame)
            if climb_prompt(frame):
                break
            if number == LADDER_NUDGES:
                return "no_ladder"
            console.stick("L", (heading - camera + 90) % 360, LADDER_MS)
            console.sleep(0.4)
            self.guard(console.frame())
            console.press("L", 120)                          # 視点を、押した向き（はしごの方）に合わせる
            console.sleep(0.8)
            camera = heading
        console.press("A", 150)
        console.sleep(2.0)
        for wait in (0.3, 0.0):                              # 2枚とも見る（1枚の読み違いで、屋根の上で上を押さない）
            if rm.is_field(console.frame()):                 # つかまっていない。上を押すと、屋根を歩いてしまう
                return "ladder_stuck"
            console.sleep(wait)
        for _ in range(LADDER_PUSHES):
            self.check_stop()
            console.stick("L", 90, 300)
            console.sleep(0.2)
            if rm.is_field(console.frame()):
                console.sleep(0.8)
                if rm.is_field(console.frame()):
                    self.turned = True                       # 視点は、はしごの正面の向きになる
                    return "climbed"
        return "ladder_stuck"

    def glide_over(self, heading, land):
        """屋上の縁の手前（約5m）から、隣の建物へグライドで渡る（12/1 ユーザー許可・F098）。飛ぶ向き（地図の向き heading）へ少し歩いて L で視点を合わせ、ZA_ROTOM_GLIDE を dir=90 で呼ぶ
        （グライド解放時と同じ使い方。A の間隔は短くする。理由は RiftRoutes.GLIDE の説明）。着地した後、軒からよじ登ることがあるので、決まった長さを待ってから位置を読む（GLIDE_SETTLE）。
        (状態, 位置)。landed（範囲 land（地図の座標の多角形）の中に着いた）/ not_over（違う所に着いた・読めない）/ no_glide（関数を読み出せない・視点の向きを読めない・A の表示が出ている）。"""
        console, seen = self.console, None
        for _ in range(2):                                   # 向きは、1回読めなくてもやり直す（読むたびに視点が回る）
            if seen is None and self.headings is not None:
                seen = self.headings()[1]
        if seen is None or not getattr(console, "can_glide", bool)():
            return "no_glide", None
        self.guard(console.frame())
        console.stick("L", (heading - float(seen) + 90) % 360, GLIDE_ALIGN)
        console.sleep(0.4)
        self.guard(console.frame())
        console.press("L", 120)                              # 視点を、飛ぶ向きに合わせる
        console.sleep(0.8)
        frame = console.frame()
        self.guard(frame)
        self.here_camera, self.turned = heading % 360, True
        if door_score(frame) >= DOOR_SCORE:                  # 人・いすなどの A の表示が出ている。A を連打しない
            return "no_glide", None
        if not console.rotom_glide(90.0, **GLIDE):
            return "no_glide", None
        console.sleep(GLIDE_SETTLE)                          # 着地して、軒からよじ登り終わるまで（その間も手持ちの欄は出ているので、画面では分からない）
        for _ in range(GLIDE_WAITS):
            if rm.is_field(console.frame()):
                break
            console.sleep(0.5)
        else:
            self.back_with_b()                               # 連打で会話・ひずみの画面になった。B だけで閉じる
        self.guard(console.frame())
        place = self.map_twice()
        landed = place is not None and in_area(land, place)
        return ("landed" if landed else "not_over"), place

    def walk_roof(self, points):
        """エレベーターで上がった所から、屋上の経由点（地図の座標。3つ目があれば、着いたとする距離、4つ目があれば、1回で押す長さ）へ順に歩く（F062）。(状態, 位置)。状態は walk_precise と同じ。"""
        state, position, _camera, _inputs, _trail, _done = self.walk_precise([(point[0], point[1], point[2] if len(point) > 2 else ROOF_NEAR_PX) + tuple(point[3:]) for point in points])
        return state, position

    def walk_precise(self, points, camera=None):
        """屋上・手すりの間の階段・路地の角の点（[x, y, 着いたとする距離]。地図の座標。4つ目があれば、短く歩く代わりに1回で押す長さ）へ順に、地図で位置を読みながら、まっすぐ短く歩く。
        (状態, 位置, カメラ, 入力の記録, 歩いた跡, 着いた点の数)。道の計算もミニマップの位置も使わない（幅 3m の所では、どちらも 1〜4m ずれる。
        12/1 16:30 #127 は、手すりの外を滑って、階段の点に全部着いた扱いになった）。
        arrived（途中で A の表示が出た）/ near（最後の点に着いた）/ blocked（近づけない）/ unknown（位置か視点の向きを読めない）。
        視点の向きは、初めに視点を回して読み、動いた向きから直していく。"""
        console, position, inputs, trail, back = self.console, self.map_twice(), [], [], list(self.last_trail or [])
        seen = None
        for _ in range(2):                                   # 向きは、1回読めなくてもやり直す（読むたびに視点が回る）
            if seen is None and position is not None and self.headings is not None:
                seen = self.headings()[1]
        if position is None or seen is None:
            return "unknown", position, camera, inputs, trail, 0
        camera, self.turned = float(seen), True
        self.here, self.here_camera = position, camera       # 見つかった時に離れる向きに使う（F067）
        self.guard(console.frame())                          # 地図を閉じて視点を回す間（2〜4秒）に、見つかった・会話・夜になっていないか
        if not self.on_roof and math.hypot(points[0][0] - position[0], points[0][1] - position[1]) > NARROW_START_PX:
            return "blocked", position, camera, inputs, trail, 0
        for done, point in enumerate(points):
            target, near, idle = (float(point[0]), float(point[1])), float(point[2]), 0
            vault = int(point[3]) if len(point) > 3 else None    # 手すりを乗り越える点（下の段へおりる所）。1回で押す長さ（短い押しでは乗り越えない: 12/1 #118・#142）
            for _ in range(ROOF_PUSHES):
                gap = math.hypot(target[0] - position[0], target[1] - position[1])
                if gap <= near:
                    break
                heading = math.degrees(math.atan2(position[1] - target[1], target[0] - position[0])) % 360
                ms, end = int(min(gap, ROOF_STEP_PX) * ROOF_MS_PER_PX), target
                if vault is not None:                            # 点の先まで行くことがあるので、押した先まで見る
                    ms, reach = vault, max(gap, vault / ROOF_MS_PER_PX)
                    end = (position[0] + reach * math.cos(math.radians(heading)), position[1] - reach * math.sin(math.radians(heading)))
                if idle >= ROOF_IDLE or not (self.on_roof or self.straight_safe(position, end, self.watched())):      # ゾーン・危険な場所へは向かわない
                    return "blocked", position, camera, inputs, trail, done
                console.stick("L", (heading - camera + 90) % 360, ms)
                inputs.append([round(heading, 1), ms, False])
                if self.prompt_after_move():
                    return "arrived", position, camera, inputs, trail, done
                self.guard(console.frame())
                new = self.map_twice()
                if new is None:
                    return "unknown", position, camera, inputs, trail, done
                trail.append([int(round(new[0])), int(round(new[1])), int(round(heading)), None, idle, 0, 1.0, 1])
                back.append(trail[-1])
                self.here, self.last_trail = new, back       # 見つかったら、来た道（狭い所へ来るまでの跡と、狭い所の跡）を戻る
                moved = math.hypot(new[0] - position[0], new[1] - position[1])
                if moved >= 4.0:                             # 動いた向きで、視点の向きを直す（地図の読みは 1px 単位なので、短い時は使わない）
                    seen = math.degrees(math.atan2(position[1] - new[1], new[0] - position[0])) % 360
                    delta = (seen - heading + 180) % 360 - 180
                    if abs(delta) <= 45:
                        camera = (camera + delta * 0.5) % 360
                self.here_camera = camera
                idle = idle + 1 if math.hypot(target[0] - new[0], target[1] - new[1]) > gap - 0.5 else 0
                position = new
            else:
                if math.hypot(target[0] - position[0], target[1] - position[1]) > near:
                    return "blocked", position, camera, inputs, trail, done
        return "near", position, camera, inputs, trail, len(points)

    def map_twice(self):
        """地図で位置を読む（読めなければ、少し待ってもう1回）。見つかっていて地図が開かない時は Spotted。"""
        for wait in (0.5, None):
            try:
                position = self.map_position()
            except Conversation:
                if rm.is_spotted(self.console.frame()):
                    raise Spotted()
                raise
            if position is not None or wait is None:
                return position
            self.console.sleep(wait)

    def use_lines(self, index=None):
        """地図の濃い線（壁・柵）を避けるのは、手当てのある地点だけ（ほかの地点の移動先・道は変えない。F061 条件4）。"""
        self.road.avoid_lines(index in self.assists)

    def survey_target(self, index):
        self.use_lines(index)
        try:
            return self._survey_target(index)
        finally:
            self.use_lines()

    def _survey_target(self, index):
        self.turned = False                              # 視点を回した（出発点の視点の向きではなくなった）
        point = self.points[index]
        row = {"id": index, "x": point["dx"], "y": point["dy"], "at": time.strftime("%H:%M:%S"),
               "outcome": "error", "origin": None, "star_distance": None, "star_pitch": None, "inputs": []}
        position, camera = None, 0.0
        self.approach, self.last_position, self.rift_ok = {}, None, False      # 屋上にいる扱い（on_roof）は、ワープが済むまで続ける
        self.here, self.here_camera, self.last_trail = None, 0.0, []     # 前の地点の跡で離れる向きを決めない（F067）
        try:
            if not self.set_pin(index):
                row["outcome"] = "pin_failed"
                row["pin"] = self.pin_reason
                return self.record(row)
            goal = (point["dx"], point["dy"])
            seed = self.road.snap(goal[0], goal[1], 12)
            if seed is None:
                row["outcome"] = "no_ground"
                return self.record(row)
            dist, _parent = self.road.flood(seed, self.road.grid)
            assist = self.assists.get(index) or {}
            forced = assist.get("origin") if assist.get("origin") in self.origins else None
            if forced is None and assist.get("elevator"):  # 屋上の地点は、エレベーターに近い移動先を選ぶ（F062）
                lift = self.road.snap(float(assist["elevator"][0]), float(assist["elevator"][1]), 12)
                if lift is not None:
                    forced = self.choose_origin(self.road.flood(lift, self.road.grid)[0])
            key = forced or self.choose_origin(dist)     # 補助で移動先が決まっている地点はそれを使う（F061）
            partial = False
            if key is None:                      # 道がつながらない時は、行ける一番近い所まで行って距離を確認する
                cell = self.nearest_reachable(goal[0], goal[1])
                if cell is None:
                    row["outcome"] = "no_route"
                    return self.record(row)
                goal = self.road.world(*cell)
                dist, _parent = self.road.flood(cell, self.road.grid)
                key = self.choose_origin(dist)
                partial = True
                if key is None:
                    row["outcome"] = "no_route"
                    return self.record(row)
            origin = self.origins[key]
            row["origin"] = key
            camera = float(self.cameras.get(key, origin.get("camera") or 0.0))
            position = (float(origin["dx"]), float(origin["dy"]))
            self.warp(origin["filter"], origin["row"])
            self.on_roof = False
            state, position, camera, inputs, trail = self.walk_assisted(index, assist, goal, position, camera, row)
            row["walk"] = state
            row["inputs"] = inputs
            row["trail"] = trail
            if state == "elevator_failed":               # エレベーターに乗れなかった。止まった位置を残して再挑戦（F062）
                row["outcome"] = "elevator_failed"
                row["end"] = [round(position[0], 1), round(position[1], 1)]
                return self.record(row)
            row["track_checks"] = getattr(self, "track_checks", [])
            row["end"] = [round(position[0], 1), round(position[1], 1)]
            if not self.turned:                          # 視点を回した後の向きは、出発点の視点の向きではない（教え込みが使う）
                row["camera"] = round(camera, 1)
            if state in ("arrived", "near") and not partial:
                outcome, distance, pitch = self.finish(index, position)
                row.update(outcome=outcome, star_distance=distance, star_pitch=pitch)
                if outcome == "donut_select" and not self.turned:
                    self.cameras[key] = round(camera, 1)
            else:
                result, above = None, False
                self.rift_ok = math.hypot(position[0] - point["dx"], position[1] - point["dy"]) <= RIFT_NEAR_PX
                try:
                    star, pitch = self.look_for_star()    # 届かない時も、☆の距離だけは確認して残す
                    row["star_distance"] = star[2] if star is not None and len(star) > 2 else None
                    row["star_pitch"] = pitch
                    above = star is not None and self.star_above(star, pitch, position, point)
                    if star is not None and not above:
                        why = self.why_not_try(star, position, point)
                        if why is not None:
                            self.approach["try"] = why    # ☆は見えていたが歩かなかった理由を残す（F038）
                        elif self.face_star() is None:
                            result = "star_lost"          # 見えたのに向き直れない。着いた後と同じく再挑戦（11/28 #70）
                        else:
                            # ☆が近くに映っているのに次へ進まない。地図の道で届かなくても、移動先から出られなくても、
                            # 建物を挟んでも、ワイルドゾーンを通らないなら☆へ歩いてみる（11/28 試運転 #92、F038 #136）
                            result = self.try_star(star, pitch, position, point)
                            if result == "arrived":
                                row["outcome"] = self.press_a()
                                return self.record(row)
                except PromptReady:
                    row["outcome"] = self.press_a()
                    row["prompt_found"] = True
                    return self.record(row)
                end = self.approach.get("end") or position
                if above:
                    row["outcome"] = "above"
                elif result is not None:
                    row["outcome"] = result
                else:
                    row["outcome"] = state if state in ("blocked", "timeout") else "no_route"
                if (row["outcome"] in ("blocked", "behind_building", "timeout", "no_route") and state not in ("arrived", "near")
                        and math.hypot(end[0] - origin["dx"], end[1] - origin["dy"]) < 10):
                    row["outcome"] = "origin_stuck"       # ☆へ歩いた後も移動先の前のまま。別の移動先で再挑戦（11/28 #70）
                self.console.press("L", 120)
        except Spotted:
            row["outcome"] = "spotted"
            try:
                here = self.last_position or self.here     # ☆へ歩いた後なら止まった位置、道の途中なら今いる所（移動先の座標ではない）
                self.flee(here or position or (point["dx"], point["dy"]),
                          camera if self.last_position is not None or self.here is None else self.here_camera)
            except Spotted:
                row["flee"] = "failed"                  # 離れられなかった。結果を残してから見張り側へ（F067）
                self.record(row)
                raise
        except Conversation:
            row["outcome"] = "event"
            self.clear_comments()
        except NightFell:
            row["outcome"] = "night"
            self.record(row)
            raise
        return self.record(row)

    def record(self, row):
        approach, self.approach = self.approach, {}
        if approach:                                    # ☆へ歩いた結果を行へ（F038）
            row["approach"] = dict(approach)
            for key, name in (("end", "end"), ("step", "walk_to_star"), ("try", "star_try"), ("star_distance", "star_distance")):
                if approach.get(key) is not None:
                    row[name] = approach[key]           # end は☆へ歩いた後に止まった位置
        frame = self.console.frame()
        if row["outcome"] != "donut_select" and frame is not None:
            cv2.imwrite(str(self.results / "shots" / "{}.jpg".format(row["id"])), cv2.resize(frame, (640, 360)))
        if row["outcome"] in DONE:
            self.surveyed.add(row["id"])
        elif row["outcome"] != "night":
            self.retries[row["id"]] = self.retries.get(row["id"], 0) + 1
        self._note_repeat(row, self.rows)               # 同じ実行の中で同じ止まり方になっても、その場で外す（F047）
        self.rows.append(row)
        path, text = self.results / "results.jsonl", json.dumps(row, ensure_ascii=False) + "\n"
        if path.exists() and not path.read_bytes().endswith(b"\n") and path.stat().st_size:      # 前の行が途中で切れている。続けて書くと、2行とも読めなくなる
            text = "\n" + text
        with path.open("a", encoding="utf-8") as handle:
            handle.write(text)
        self.count += 1
        self.log("#{} {} (距離 {} / 歩き {}) 残り {}".format(
            row["id"], row["outcome"], row.get("star_distance"), row.get("walk"), len(self.untested())))
        self.write_report()
        return row

    def write_report(self):
        labels = {"donut_select": "ドーナツ選択まで確認", "above": "☆が上（屋上など）", "behind_building": "建物の向こう",
                  "blocked": "壁や段差で進めない", "no_route": "道がつながらない", "no_ground": "近くに地面がない",
                  "no_star": "☆が見つからない", "timeout": "時間切れ（再挑戦）", "star_lost": "☆を見失った（再挑戦）", "origin_stuck": "移動先から出られない（別の移動先で再挑戦）", "event": "会話で中断（再挑戦）", "spotted": "見つかって中断（再挑戦）",
                  "pin_failed": "ピンを立てられない（再挑戦）", "prompt_lost": "A の表示が消えた（再挑戦）",
                  "no_donut_screen": "A でドーナツ選択が出ない（再挑戦）", "night": "夜になった（再挑戦）", "error": "エラー",
                  "zone_stop": "ゾーンの手前で止めた（☆へまっすぐ行くとゾーン）",
                  "zone_unsure": "ゾーンの近くで位置を確かめられない（再挑戦）",
                  "elevator_failed": "エレベーターに乗れない・屋上の先へ行けない（再挑戦）"}
        latest = {}
        for row in self.rows:
            latest[row["id"]] = row
        counts = {}
        for row in latest.values():
            counts[row["outcome"]] = counts.get(row["outcome"], 0) + 1
        lines = ["# 異次元ひずみ 調査結果", "", "- 調査した地点: {}".format(len(latest)),
                 "- 未調査の残り: {}".format(len(self.untested())), ""]
        danger = [i for i in range(len(self.points)) if i not in self.zone_points and i not in self.surveyed
                  and self.road.hazard[int(self.points[i]["dy"]) + ORIGIN, int(self.points[i]["dx"]) + ORIGIN]]
        gave_up = [i for i in self.untested() if self.retries.get(i, 0) >= 2]
        lines[-1:] = ["- 危険な範囲のため対象外: {}".format(danger or "なし"),
                      "- 2回中断して今回は打ち切り: {}".format(gave_up or "なし"), ""]
        lines += ["| 結果 | 地点数 |", "|---|---:|"]
        for key, value in sorted(counts.items(), key=lambda item: -item[1]):
            lines.append("| {} | {} |".format(labels.get(key, key), value))
        lines += ["", "| 地点 | 位置 | 結果 | ☆の距離 | 移動先 | 札 |", "|---:|---|---|---:|---|---|"]
        reasons = {"far": "遠い", "no_distance": "距離が読めない", "zone": "ゾーン越し"}
        for index in sorted(latest):
            row = latest[index]
            distance = "" if row.get("star_distance") is None else row["star_distance"]
            label = labels.get(row["outcome"], row["outcome"])
            if row.get("star_try"):                     # ☆は見えていたが歩かなかった理由（F038）
                label += "（☆は見えていた・{}）".format("・".join(reasons.get(r, r) for r in row["star_try"].split("+")))
            if index in self.repeats and not self.include_repeats:
                label += "・同じ止まり方で一旦外した"
            lines.append("| {} | ({:.0f}, {:.0f}) | {} | {} | {} | cards/{}.png |".format(
                index, row["x"], row["y"], label, distance, row.get("origin") or "", index))
        if self.repeats:                                # 同じ止まり方で一旦外した地点（F047）
            lines += ["", "## 同じ止まり方で一旦外した地点（固定移動の候補）", "",
                      "| 地点 | 地点の座標 | 止まった位置 | 止まった位置から地点まで | 移動先 | 結果 | ☆の距離 | 同じ回数 | 失敗画面 |",
                      "|---:|---|---|---:|---|---|---:|---:|---|"]
            for index in sorted(self.repeats):
                info = self.repeats[index]
                row = info["row"]
                end = row.get("end") or [row["x"], row["y"]]
                gap = math.hypot(end[0] - row["x"], end[1] - row["y"])
                distance = "" if row.get("star_distance") is None else row["star_distance"]
                lines.append("| {} | ({:.0f}, {:.0f}) | ({:.0f}, {:.0f}) | {:.0f}px | {} | {} | {} | {} | shots/{}.jpg |".format(
                    index, row["x"], row["y"], end[0], end[1], gap, row.get("origin") or "",
                    labels.get(row["outcome"], row["outcome"]), distance, info["count"], index))
            lines += ["", "座標はプリズムタワーを原点にした全体図の値（1px はおよそ 1m）。"
                      "もう一度試すには run_survey.py に --include-repeats を付ける。"]
        temp = self.results / "report.md.tmp"
        temp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(str(temp), str(self.results / "report.md"))

    # ------------------------------------------------------------ 地図だけ確かめる
    def check_rifts(self):
        """ベンチに座らず、地図を開いて出ているひずみを数えるだけ。歩かない・A を押さない。"""
        frame = self.console.frame()
        cv2.imwrite(str(self.results / "check_before.png"), frame)
        cleared = False
        if not rm.is_field(frame) and zone_result(frame):        # 朝になってバトルゾーンが終わった画面
            self.clear_comments()
            frame = self.console.frame()
            cleared = True
        result = {"night": bool(is_night(frame)), "field": bool(rm.is_field(frame)), "opened": False,
                  "rift_switch": None, "icons_now": {}, "scan": {}, "cursor_score": None,
                  "zone_result_cleared": cleared}
        if not result["field"] or rm.is_spotted(frame):
            result["error"] = "フィールドではない、または見つかっている"
            return result
        opened = rm.open_view(self.command)
        frame = self.console.frame()
        cv2.imwrite(str(self.results / "check_map.png"), frame)
        result["opened"] = bool(opened)
        result["rift_switch"] = rm.rift_mode(frame)
        result["cursor_score"] = round(float(rm.read_cursor(frame)[0]), 3)
        for icon in rm.detect(frame):                          # 今の表示だけで数える（位置読みに頼らない）
            result["icons_now"][icon["kind"]] = result["icons_now"].get(icon["kind"], 0) + 1
        if opened:
            for rift in rm.scan(self.command):
                result["scan"][rift["kind"]] = result["scan"].get(rift["kind"], 0) + 1
        if rm.is_map(self.console.frame()):
            rm.close_view(self.command)
        result["back_to_field"] = bool(rm.is_field(self.console.frame()))
        (self.results / "check_rifts.json").write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
        self.console.neutral()
        return result

    # ------------------------------------------------------------ 全体
    def run(self):
        idle, reason = 0, "完了"
        errors = 0
        self.log("開始: 未調査 {} か所".format(len(self.untested())))
        try:
            while self.remaining():
                try:
                    self.check_stop()
                    self.here, self.here_camera = None, 0.0      # 前の地点の位置を、ベンチやワープ中の位置に使わない（F067）
                    if not rm.is_field(self.console.frame()):
                        self.clear_comments()
                    self.to_morning()
                    started = self.console.now()
                    rifts = self.read_rifts()
                    todo = self.queue(rifts)
                    self.log("朝: ひずみ {} / 今回の対象 {}".format(len(rifts), todo))
                    if not todo:
                        idle += 1
                        if idle >= self.max_idle:
                            reason = "新しい地点が {} 回続けて出なかった".format(idle)
                            break
                        continue
                    idle = 0
                    for index in todo:
                        if self.limit is not None and self.count >= self.limit:
                            raise StopSurvey("指定の地点数まで完了")
                        if self.console.now() - started > MORNING_SECONDS:
                            break
                        if not rm.is_field(self.console.frame()):
                            self.clear_comments()
                        self.survey_target(index)
                    errors = 0
                except NightFell:
                    self.log("夜になったので朝に戻します")
                except (Conversation, Spotted) as exc:
                    errors += 1
                    self.log("想定外の画面: {}".format(type(exc).__name__))
                    if errors >= 3:
                        raise StopSurvey("想定外の画面が3回続いた")
                    frame = self.console.frame()
                    if rm.is_spotted(frame):
                        try:
                            self.flee(self.here or self.bench_center(), self.here_camera)
                        except Spotted:
                            pass                        # まだ見つかったまま。次の回で数える（3回続けば止める: F067）
                    elif not rm.is_field(frame):
                        self.clear_comments()
        except StopSurvey as exc:
            reason = str(exc)
        finally:
            self.console.neutral()
            self.write_report()
            self.log("終了: {}".format(reason))
        return reason
