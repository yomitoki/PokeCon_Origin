# -*- coding: utf-8 -*-
"""手で行く地点（F105）の、場所の分かる画像を作る。1地点1枚（Template/ZA_Template/rift_map/watch/<番号>.png）。

    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\make_watch_images.py [--only 9,21] [--map2x 2倍の地図.png] [--shots 画面のフォルダー …]

1枚の中身:
- 上: 番号・座標・届かない理由・近くの移動スポット（そこから見た方角と距離）
- 左: 広い範囲の地図（420m 四方）。地点は赤い輪、移動スポットは青い点と名前、ゾーンは緑、危険な場所の円は赤い点線。
  左下に街の全体（地点は赤い点、左の地図の範囲は赤い枠）
- 右上: 地点のまわりの拡大（2倍の地図があればそれを使う）。これまでの調査で一番近づけた所に青い×（文字は地点の印に重ならない所へ）
- 右下: 近くの実機の画面（調査で止まった所の画面。無ければ「画面なし」）
一覧（watch_rifts.json）の image に、作った画像の場所を書く（一覧のほかの項目は変えない）。
"""
import argparse
import io
import json
import math
import os
import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (REPO / "SerialController", REPO, HERE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from Commands.PythonCommands.Pokemon_Template.ZA import RiftWatch      # noqa: E402

DATA = HERE / "data"
ORIGIN = 660                              # 全体図の座標 → 地図の画素（1px = 1m）
SIZE = (1600, 900)
WIDE_M, WIDE_PX = 420, 790                # 左: 420m 四方を 790px に（上の文字の下から、画像の下の端までに収まる大きさ）
INSET_PX = 190                            # 左下: 街の全体をこの大きさに縮める
ZOOM_M = (120, 66)                        # 右上: 120m x 66m
ZOOM_PX = (760, 418)
SHOT_PX = (740, 416)
FONTS = ("C:/Windows/Fonts/meiryo.ttc", "C:/Windows/Fonts/BIZ-UDGothicR.ttc", "C:/Windows/Fonts/YuGothR.ttc", "C:/Windows/Fonts/msgothic.ttc")
DIRECTIONS = ("東", "北東", "北", "北西", "西", "南西", "南", "南東")


def font(size):
    for name in FONTS:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def direction(dx, dy):
    """全体図の座標の向き（y は下が正）を、八方位の言葉にする。"""
    angle = math.degrees(math.atan2(-dy, dx)) % 360
    return DIRECTIONS[int((angle + 22.5) // 45) % 8]


def nearest_spots(point, origins, count=2):
    """近い移動スポット [(距離, 移動スポット)]。"""
    spots = [(math.hypot(o["dx"] - point["x"], o["dy"] - point["y"]), o) for o in origins]
    return sorted(spots, key=lambda pair: pair[0])[:count]


def near_text(point, origins):
    """「ハンサムハウスから南西へ 89m」の形。"""
    out = []
    for distance, spot in nearest_spots(point, origins):
        out.append("{}から{}へ {:.0f}m".format(spot.get("label") or spot["key"], direction(point["x"] - spot["dx"], point["y"] - spot["dy"]), distance))
    return " / ".join(out)


def best_end(point, rows):
    """これまでの調査で一番近づけた所 ((x, y), 距離)。無ければ None。"""
    best = None
    for row in rows:
        end = row.get("end")
        if row.get("id") != point["id"] or not end:
            continue
        gap = math.hypot(end[0] - point["x"], end[1] - point["y"])
        if best is None or gap < best[1]:
            best = ((float(end[0]), float(end[1])), gap)
    return best


def crop(image, origin, scale, center, size_m, out_px):
    """地図の画像から、全体図の center を中心に size_m（m）の範囲を切り出して out_px にする。(画像, 全体図→画素の関数)。"""
    w_m, h_m = size_m
    x0, y0 = center[0] - w_m / 2.0, center[1] - h_m / 2.0
    px0, py0 = int(round(x0 * scale + origin)), int(round(y0 * scale + origin))
    pw, ph = int(round(w_m * scale)), int(round(h_m * scale))
    canvas = np.full((ph, pw, 3), 235, np.uint8)
    sx0, sy0 = max(px0, 0), max(py0, 0)
    sx1, sy1 = min(px0 + pw, image.shape[1]), min(py0 + ph, image.shape[0])
    if sx1 > sx0 and sy1 > sy0:
        canvas[sy0 - py0:sy1 - py0, sx0 - px0:sx1 - px0] = image[sy0:sy1, sx0:sx1]
    out = cv2.resize(canvas, out_px, interpolation=cv2.INTER_CUBIC)
    kx, ky = out_px[0] / float(w_m), out_px[1] / float(h_m)
    return out, (lambda x, y: (int(round((x - x0) * kx)), int(round((y - y0) * ky))))


def zone_tint(image, zone):
    """ゾーンの所を緑がかった色にする（地図と同じ大きさの白黒の画像）。"""
    out = image.copy()
    mask = zone > 0
    out[mask] = (out[mask] * 0.55 + np.array([90, 200, 90]) * 0.45).astype(np.uint8)
    return out


def outlined(draw, xy, text, size, fill=(255, 255, 255), stroke=(30, 30, 30)):
    draw.text(xy, text, font=font(size), fill=fill, stroke_width=3, stroke_fill=stroke)


def overview(base, zone, center):
    """街の全体を縮めた図（PIL の画像）。地点は赤い点、左の地図の範囲は赤い枠。"""
    small = cv2.resize(zone_tint(base, zone), (INSET_PX, INSET_PX), interpolation=cv2.INTER_AREA)
    pil = Image.fromarray(cv2.cvtColor(small, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil)
    k = INSET_PX / float(base.shape[1])
    cx, cy = (center[0] + ORIGIN) * k, (center[1] + ORIGIN) * k
    half = WIDE_M / 2.0 * k
    draw.rectangle((cx - half, cy - half, cx + half, cy + half), outline=(230, 20, 20), width=2)
    draw.ellipse((cx - 5, cy - 5, cx + 5, cy + 5), fill=(230, 20, 20), outline=(255, 255, 255))
    draw.rectangle((0, 0, INSET_PX - 1, INSET_PX - 1), outline=(60, 60, 60), width=2)
    outlined(draw, (6, 2), "街の全体", 16)
    return pil


def overlaps(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def label_place(draw, text, size, mark, avoid, box, top=40):
    """文字の置き場所（左上の座標）。mark（×の位置）のまわりの4か所のうち、avoid の四角に重ならない最初の所。どこも重なる時は、×の下。"""
    left, upper, right, lower = draw.textbbox((0, 0), text, font=font(size), stroke_width=3)
    w, h = right - left, lower - upper
    ex, ey = mark

    def inside(x, y):
        return min(max(4, x), box[0] - w - 4), min(max(top, y), box[1] - h - 4)
    for x, y in ((ex - 60, ey + 16), (ex - 60, ey - 16 - h), (ex + 18, ey - h // 2), (ex - 18 - w, ey - h // 2)):
        x, y = inside(x, y)
        if not any(overlaps((x + left, y + upper, x + right, y + lower), area) for area in avoid):
            return x, y
    return inside(ex - 60, ey + 16)


def render(point, base, zone, origins, hazards, rows, shot, big=None):
    """1地点の画像（PIL の画像）。"""
    sheet = Image.new("RGB", SIZE, (245, 245, 245))
    draw = ImageDraw.Draw(sheet)
    title = "#{}　({:.0f}, {:.0f})　{}".format(point["id"], point["x"], point["y"], point.get("group") or "手で行く地点")
    draw.text((16, 6), title, font=font(30), fill=(20, 20, 20))
    draw.text((16, 46), "届かない理由: {}".format(point.get("why") or ""), font=font(20), fill=(140, 30, 30))
    draw.text((16, 72), "近くの移動スポット: {}".format(near_text(point, origins)), font=font(20), fill=(20, 60, 140))
    center = (point["x"], point["y"])
    # 左: 広い範囲
    wide, at = crop(zone_tint(base, zone), ORIGIN, 1.0, center, (WIDE_M, WIDE_M), (WIDE_PX, WIDE_PX))
    wide_pil = Image.fromarray(cv2.cvtColor(wide, cv2.COLOR_BGR2RGB))
    wd = ImageDraw.Draw(wide_pil)
    for hx, hy, hr in hazards:                                            # 危険な場所の円
        cx, cy = at(hx, hy)
        r = int(hr * WIDE_PX / WIDE_M)
        for k in range(0, 360, 12):
            wd.arc((cx - r, cy - r, cx + r, cy + r), k, k + 6, fill=(220, 40, 40), width=3)
    for spot in origins:                                                  # 移動スポット
        sx, sy = at(spot["dx"], spot["dy"])
        if 0 <= sx < WIDE_PX and 0 <= sy < WIDE_PX:
            wd.polygon([(sx, sy - 9), (sx + 9, sy), (sx, sy + 9), (sx - 9, sy)], fill=(40, 90, 220), outline=(255, 255, 255))
            outlined(wd, (sx + 11, sy - 12), spot.get("label") or spot["key"], 18, fill=(255, 255, 255), stroke=(20, 50, 140))
    px, py = at(*center)
    for r, w in ((26, 6), (16, 3)):
        wd.ellipse((px - r, py - r, px + r, py + r), outline=(230, 20, 20), width=w)
    outlined(wd, (px + 28, py - 34), "#{}".format(point["id"]), 30, fill=(255, 235, 235), stroke=(170, 0, 0))
    wd.line((WIDE_PX - 130, WIDE_PX - 24, WIDE_PX - 130 + int(100 * WIDE_PX / WIDE_M), WIDE_PX - 24), fill=(20, 20, 20), width=4)
    outlined(wd, (WIDE_PX - 130, WIDE_PX - 52), "100m", 18)
    outlined(wd, (WIDE_PX - 44, 10), "北↑", 22)
    wide_pil.paste(overview(base, zone, center), (8, WIDE_PX - INSET_PX - 8))
    sheet.paste(wide_pil, (10, 104))
    # 右上: 拡大
    if big is not None:
        zoom, zat = crop(big, ORIGIN * 2, 2.0, center, ZOOM_M, ZOOM_PX)
    else:
        zoom, zat = crop(zone_tint(base, zone), ORIGIN, 1.0, center, ZOOM_M, ZOOM_PX)
    zoom_pil = Image.fromarray(cv2.cvtColor(zoom, cv2.COLOR_BGR2RGB))
    zd = ImageDraw.Draw(zoom_pil)
    zx, zy = zat(*center)
    for r, w in ((22, 5), (12, 3)):
        zd.ellipse((zx - r, zy - r, zx + r, zy + r), outline=(230, 20, 20), width=w)
    number = "#{}".format(point["id"])
    outlined(zd, (zx + 22, zy - 46), number, 26, fill=(255, 235, 235), stroke=(170, 0, 0))
    best = best_end(point, rows)
    if best is not None:
        (bx, by), gap = best
        ex, ey = zat(bx, by)
        if 0 <= ex < ZOOM_PX[0] and 0 <= ey < ZOOM_PX[1]:
            zd.line((ex - 12, ey - 12, ex + 12, ey + 12), fill=(30, 80, 230), width=5)
            zd.line((ex - 12, ey + 12, ex + 12, ey - 12), fill=(30, 80, 230), width=5)
            text = "ここまで行けた（地点まで約 {:.0f}m）".format(gap)
            avoid = [(zx - 26, zy - 26, zx + 26, zy + 26), zd.textbbox((zx + 22, zy - 46), number, font=font(26), stroke_width=3),
                     (ex - 14, ey - 14, ex + 14, ey + 14)]
            outlined(zd, label_place(zd, text, 18, (ex, ey), avoid, ZOOM_PX), text, 18, fill=(230, 240, 255), stroke=(20, 50, 160))
    outlined(zd, (10, 8), "まわりの拡大（{}m x {}m）".format(*ZOOM_M), 20)
    sheet.paste(zoom_pil, (840, 104))
    # 右下: 実機の画面
    if shot is not None:
        shot_pil = Image.fromarray(cv2.cvtColor(cv2.resize(shot, SHOT_PX, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB))
        sheet.paste(shot_pil, (840, 530))
        outlined(ImageDraw.Draw(sheet), (850, 536), "近くの実機の画面（調査で止まった所）", 20)
    else:
        draw.rectangle((840, 530, 840 + SHOT_PX[0], 530 + SHOT_PX[1]), outline=(160, 160, 160), width=2)
        draw.text((860, 700), "実機の画面なし（まだ試していない・画面が残っていない）", font=font(22), fill=(110, 110, 110))
    return sheet


def find_shot(point, folders):
    for folder in folders:
        for name in ("{}.jpg".format(point["id"]), "{}.png".format(point["id"])):
            path = Path(folder) / name
            if path.exists():
                image = cv2.imread(str(path))
                if image is not None:
                    return image
    return None


def main(argv=None):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="手で行く地点の、場所の分かる画像を作る（F105）")
    parser.add_argument("--only", default="", help="作る地点の番号（カンマ区切り。無ければ一覧の全部）")
    parser.add_argument("--map2x", default="", help="2倍の地図（1px = 0.5m）。あれば右上の拡大に使う")
    parser.add_argument("--shots", nargs="*", default=[], help="実機の画面を探すフォルダー（results/shots のほか）")
    parser.add_argument("--watch", default="", help="一覧のファイル（無ければ既定の場所）")
    args = parser.parse_args(argv)
    path = args.watch or RiftWatch.watch_path()
    data, why = RiftWatch.read(path)
    if data is None:
        print(why)
        return 2
    only = {int(v) for v in args.only.split(",") if v.strip()}
    base = cv2.imread(str(DATA / "base_map.png"))
    zone = cv2.imread(str(DATA / "wz_mask.png"), cv2.IMREAD_GRAYSCALE)
    big = cv2.imread(args.map2x) if args.map2x else None
    origins = [o for o in json.loads((DATA / "origins.json").read_text(encoding="utf-8")) if o.get("dx") is not None]
    disabled = set(json.loads((DATA / "road_fixes.json").read_text(encoding="utf-8")).get("disabled_origins", []))
    origins = [o for o in origins if o["key"] not in disabled]
    hazards = json.loads((DATA / "hazards.json").read_text(encoding="utf-8"))
    rows = []
    results = HERE / "results" / "results.jsonl"
    if results.exists():
        with io.open(results, encoding="utf-8") as handle:
            rows = [json.loads(line) for line in handle if line.strip()]
    folder = Path(path).parent / "watch"
    folder.mkdir(exist_ok=True)
    shots = [HERE / "results" / "shots"] + [Path(p) for p in args.shots]
    made = 0
    for point in data["points"]:
        if only and point["id"] not in only:
            continue
        image = render(point, base, zone, origins, hazards, rows, find_shot(point, shots), big)
        image.save(str(folder / "{}.png".format(point["id"])), optimize=True)
        point["image"] = "watch/{}.png".format(point["id"])
        point["near"] = near_text(point, origins).split(" / ")[0]
        made += 1
    RiftWatch.save(data, path)
    print("作った画像 {} 枚 → {}".format(made, folder))
    return 0


if __name__ == "__main__":
    sys.exit(main())
