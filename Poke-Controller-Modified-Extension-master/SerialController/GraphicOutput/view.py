"""GraphicModel を Canvas に描く。変わった所だけを、上から少しずつ描き直すので、映像を待たせない。

表示の決まり: 色だけで意味を伝えない（一致・失敗・停止には必ず文字を添える）。長い名前は途中を省き、
マウスを重ねると全文を出す。枠に入りきらない分はホイールで送る。
"""
import re
import tkinter as tk
from tkinter import font as tkfont
from tkinter import ttk

from .model import DETECTION_SECONDS

SURFACE = "#ffffff"
INK = "#191919"
INK_SOFT = "#666666"
RULE = "#e7e7e7"
QUIET = "#c2c2c2"       # 強調しない棒
ACCENT = "#257de0"
TRACK = "#cce3fd"       # ACCENT の棒の下地
GOOD = "#0aac23"
WARNING = "#fbb315"
CRITICAL = "#dc3c3d"

WIDTH = 260             # 枠に頼む幅。これより広ければ広く、狭ければ名前を省いて描く
PAD = 10
BAR = 6
WHEEL = 40              # ホイール1目盛りで送る高さ
REGION = 40000          # Canvas の広さ。中身の高さに合わせて変えると、その度に全体が塗り直されるので固定にする
SILENT_SECONDS = 60     # 実行中にこれより長く出力が無ければ、最後の出力からの時間を出す
# 塗るのが一番重い（文字1つで 0.1〜0.2 ミリ秒。Canvas は、変わった所を全部囲む四角の中を塗り直す）。
SPLIT = 60              # 変わった所がこれより離れていたら、分けて塗る（間の変わらない所を塗り直さない）
BAND = 140              # 続けて変わった所も、この高さごとに分けて塗る
KINDS = ("image", "line", "oval", "text")       # 重なりの順（後の物ほど手前）


def elapsed(seconds, coarse=False):
    """65 -> 1分5秒（coarse なら 1分。毎秒は変わらないので、脇の行に使う）"""
    seconds = int(seconds)
    if seconds < 60:
        return "{}秒".format(seconds)
    if seconds < 3600:
        return "{}分".format(seconds // 60) + ("" if coarse else "{}秒".format(seconds % 60))
    return "{}時間{}分".format(seconds // 3600, seconds % 3600 // 60)


def figure(value):
    """1234.5 -> 1,234.5 / 3.0 -> 3（小数は3桁まで）"""
    if abs(value - round(value)) < 1e-9:
        return "{:,}".format(int(round(value)))
    return "{:,.3f}".format(value).rstrip("0").rstrip(".")


class _Fonts:
    """この画面で使う字と、その幅（同じ文を何度も測らない）。"""

    def __init__(self, root):
        families = set(tkfont.families(root))
        plain = next((name for name in ("Yu Gothic UI", "Meiryo UI") if name in families),
                     tkfont.nametofont("TkDefaultFont", root=root).actual("family"))
        strong = "Yu Gothic UI Semibold" if "Yu Gothic UI Semibold" in families else plain
        weight = "normal" if strong != plain else "bold"
        self.fonts = {
            "small": tkfont.Font(root, family=plain, size=8),
            "normal": tkfont.Font(root, family=plain, size=9),
            "heading": tkfont.Font(root, family=strong, size=9, weight=weight),
            "value": tkfont.Font(root, family=strong, size=12, weight=weight),
            "title": tkfont.Font(root, family=strong, size=13, weight=weight)}
        self.height = {name: item.metrics("linespace") for name, item in self.fonts.items()}
        self._widths = {}

    def width(self, text, font):
        # 数字の幅はどれも同じなので、毎秒変わる時間や数値は測り直さない。
        key = (font, re.sub(r"\d", "0", text))
        if key not in self._widths:
            if len(self._widths) > 3000:
                self._widths.clear()
            self._widths[key] = self.fonts[font].measure(key[1])
        return self._widths[key]

    def fit(self, text, font, width):
        """幅に入るように途中を「…」で省く（名前は頭と終わりの両方で見分けることが多い）。"""
        if self.width(text, font) <= width:
            return text
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if self.width(self._cut(text, middle), font) <= width:
                low = middle
            else:
                high = middle - 1
        return self._cut(text, low)

    def wrap(self, text, font, width, limit):
        """幅で折り返した行（limit 行まで。続きがあれば、最後の行の終わりを「…」にする）。"""
        rows = []
        for line in filter(None, map(str.strip, text.splitlines())):
            start = 0
            for end in range(1, len(line) + 1):
                if end - start > 1 and self.width(line[start:end], font) > width:
                    rows.append(line[start:end - 1])
                    start = end - 1
            rows.append(line[start:])
            if len(rows) > limit:
                return rows[:limit - 1] + [rows[limit - 1] + "…"]
        return rows

    @staticmethod
    def _cut(text, keep):
        tail = keep // 2
        return text[:keep - tail] + "…" + (text[-tail:] if tail else "")


class _Sheet:
    """1回分の図。items は Canvas に置く物（種類・座標・見た目）、tips は重ねた時に出す全文。"""

    def __init__(self, fonts, width):
        self.fonts = fonts
        self.left, self.right = PAD, width - PAD
        self.y = PAD - 2
        self.items = []
        self.tips = []

    # ---------------------------------------------------------------- 部品
    def text(self, x, text, font="normal", fill=INK, anchor="nw", y=None):
        self.items.append(("text", (x, self.y if y is None else y),
                           {"text": text, "font": self.fonts.fonts[font], "fill": fill, "anchor": anchor}))

    def line(self, points, fill, width=1, capstyle="butt", joinstyle="round"):
        self.items.append(("line", tuple(points), {"fill": fill, "width": width, "capstyle": capstyle,
                                                   "joinstyle": joinstyle}))

    def dot(self, x, y, fill, radius=4):
        self.items.append(("oval", (x - radius, y - radius, x + radius, y + radius),
                           {"fill": fill, "outline": SURFACE, "width": 1}))

    def bar(self, share, fill, track=RULE, left=None, right=None):
        """左から伸びる細い棒（share は 0〜1）。"""
        left, right = self.left if left is None else left, self.right if right is None else right
        y, start, end = self.y + BAR // 2, left + BAR / 2, right - BAR / 2
        self.line((start, y, end, y), track, BAR, capstyle="round")
        if share > 0:
            self.line((start, y, round(start + (end - start) * min(1.0, share)), y), fill, BAR, capstyle="round")
        return start, end

    # ---------------------------------------------------------------- 行
    def heading(self, text):
        if len(self.items) > 3:
            self.y += 7
        self.text(self.left, self.fonts.fit(text, "heading", self.right - self.left), "heading", INK_SOFT)
        self.y += self.fonts.height["heading"] + 3

    def row(self, name, figure_text="", font="normal", mark="", mark_fill=INK, note="", tip=""):
        """左に名前・右に数字の1行。入りきらない名前は途中を省き、全文は重ねた時に出す。"""
        right = self.right
        if note:
            self.text(right, note, "small", INK_SOFT, "ne", self.y + 1)
            right -= self.fonts.width(note, "small") + 6
        if figure_text:
            self.text(right, figure_text, font, INK, "ne")
            right -= self.fonts.width(figure_text, font) + 8
        left = self.left
        if mark:
            self.text(left, mark, "heading", mark_fill)
            left += self.fonts.width(mark, "heading") + 5
        shown = self.fonts.fit(name, font, max(20, right - left))
        self.text(left, shown, font)
        height = self.fonts.height[font]
        if tip or shown != name:
            self.tips.append((self.y, self.y + height + BAR + 3, tip or name))
        self.y += height + 1

    def after_bar(self):
        self.y += BAR + 6

    def spark(self, values, left, right, top, bottom, fill=QUIET):
        """値の動き。最後の点だけ色を付ける。"""
        low, high = min(values), max(values)
        span = (high - low) or 1.0
        step = (right - left) / max(1, len(values) - 1)
        points = []
        for index, value in enumerate(values):
            points += [left + step * index, bottom - (bottom - top) * (value - low) / span]
        if len(points) >= 4:
            self.line(points, fill, 2, capstyle="round")
        self.dot(points[-2], points[-1], ACCENT)


class GraphicView(ttk.Frame):
    """1つの枠の図。``refresh_steps()`` を進めるたびに、前と違う所だけを描き直す。"""
    _turn = 0       # 描き直しの番号。新しい描き直しが始まったら、途中の古い方はやめる

    def __init__(self, parent, model, part="", status=None):
        super().__init__(parent)
        self.watch(model, part, status)
        self.canvas = tk.Canvas(self, background=SURFACE, highlightthickness=0, width=WIDTH, height=1,
                                yscrollincrement=WHEEL, scrollregion=(0, 0, 1, REGION))
        self.canvas.pack(expand=True, fill="both")
        self._thumb = tk.Frame(self.canvas, background=QUIET)
        self._tip = tk.Label(self.canvas, background="#333333", foreground="#ffffff", justify="left", padx=6, pady=3)
        self._fonts = None
        self._shown = {kind: [] for kind in KINDS}      # 種類 -> [(座標, 見た目, Canvas の番号)]
        self._tips = []
        self._photos = {}
        self._total = 0
        self._thumb_place = None
        self.canvas.bind("<MouseWheel>", self._wheel)
        self.canvas.bind("<Motion>", self._hover)
        self.canvas.bind("<Leave>", lambda _event: self._tip.place_forget())
        self.canvas.bind("<Configure>", lambda _event: self.after_idle(self.refresh))

    def watch(self, model, part="", status=None):
        """どの画面の何を描くか。status() は (Commands の名前, 動いているか) を返す。"""
        self.model = model
        self.part = part
        self._status = status or (lambda: ("", False))
        self._turn += 1

    # ---------------------------------------------------------------- 描き直し
    def ready(self):
        """枠が見えていて、描ける大きさか。"""
        try:
            return bool(self.winfo_viewable()) and self.canvas.winfo_width() >= 60 and self.canvas.winfo_height() >= 20
        except tk.TclError:
            return False   # the panel was closed

    def refresh(self):
        """今すぐ全部描く（枠の大きさが変わった時）。描いたら True。"""
        ready = self.ready()
        if ready:
            for _ in self.refresh_steps():
                pass
        return ready

    def refresh_steps(self):
        """前と違う所だけを、上から少しずつ描き直す。

        yield のたびに、呼ぶ側はほかの処理を挟んでよい。True の時は画面の処理へ戻ると、そこまでの分だけが塗られる。
        """
        self._turn += 1
        turn = self._turn
        try:
            width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
            if self._fonts is None:
                self._fonts = _Fonts(self.winfo_toplevel())
            sheet = _Sheet(self._fonts, width)
            for steps in (self._compose(sheet), self._apply(sheet, width, height)):
                for paint in steps:
                    yield bool(paint)
                    if turn != self._turn:
                        return
        except tk.TclError:
            if self.ready():
                raise       # 枠が閉じられたのではない: 図の側の誤り

    def _apply(self, sheet, width, height):
        """Canvas を sheet に合わせる。種類ごとに前の物を使い回し、変わった物だけを直す。"""
        used = dict.fromkeys(KINDS, 0)
        top = bottom = None         # 変わったが、まだ塗っていない所
        for kind, points, look in sheet.items:
            pool, index = self._shown[kind], used[kind]
            used[kind] += 1
            old_points, old_look, item = pool[index] if index < len(pool) else (None, None, None)
            if points == old_points and look == old_look:
                continue
            if top is not None and (points[1] - bottom > SPLIT or points[1] - top > BAND):
                yield True
                top = None
            if item is None:
                item = getattr(self.canvas, "create_" + kind)(*points, **look)
                above = next((self._shown[name][0][2] for name in KINDS[KINDS.index(kind) + 1:] if self._shown[name]), None)
                if above is not None:
                    self.canvas.tag_lower(item, above)
                pool.append(None)
            else:
                if points != old_points:
                    self.canvas.coords(item, *points)
                if look != old_look:
                    self.canvas.itemconfigure(item, **{key: value for key, value in look.items() if value != old_look[key]})
            pool[index] = (points, look, item)
            top, bottom = (points[1], points[1]) if top is None else (min(top, points[1]), max(bottom, points[1]))
            yield False
        if any(len(pool) > used[kind] for kind, pool in self._shown.items()):
            yield True
            for kind, pool in self._shown.items():
                self.canvas.delete(*(item for _points, _look, item in pool[used[kind]:]))
                del pool[used[kind]:]
        self._tips = sheet.tips
        self._total = sheet.y + PAD
        self._place_thumb(width, height)

    def _last_top(self, height):
        """いちばん下まで送った時の、上端の位置。"""
        return max(0, -(-(self._total - height) // WHEEL) * WHEEL)

    def _place_thumb(self, width, height):
        """見えている範囲を右端に示す。中身が短くなって行き過ぎた分は戻す。"""
        top, last = self.canvas.canvasy(0), self._last_top(height)
        if top > last:
            self.canvas.yview_moveto(last / REGION)
            top = last
        place = None
        if self._total > height:
            place = {"x": width - 4, "y": int(height * top / max(last + height, 1)), "width": 3,
                     "height": max(12, int(height * height / (last + height)))}
        if place == self._thumb_place:
            return
        self._thumb_place = place
        if place is None:
            self._thumb.place_forget()
        else:
            self._thumb.place(**place)

    def _wheel(self, event):
        height = self.canvas.winfo_height()
        if event.delta > 0 or self.canvas.canvasy(0) < self._last_top(height):
            self.canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
            self._place_thumb(self.canvas.winfo_width(), height)
        return "break"

    def _hover(self, event):
        y = self.canvas.canvasy(event.y)
        text = next((tip for top, bottom, tip in self._tips if top <= y < bottom), "")
        if not text:
            self._tip.place_forget()
            return
        width = self.canvas.winfo_width()
        self._tip.configure(text=text, wraplength=max(80, width - 24))
        below = event.y + 16 + self._tip.winfo_reqheight() <= self.canvas.winfo_height()
        self._tip.place(x=6, y=event.y + 16 if below else max(0, event.y - 8 - self._tip.winfo_reqheight()))

    # ---------------------------------------------------------------- 図の並び
    def _compose(self, sheet):
        now = self.model.now()
        for name in set(self._photos) - set(self.model.graphics):
            del self._photos[name]
        self._draw_header(sheet, now)
        top, everything = sheet.y, not self.part
        if self.part != "一致度":
            for graphic in list(self.model.graphics.values()):
                self._draw_graphic(sheet, graphic)
                yield
            self._draw_state(sheet, now)
            yield
            self._draw_ratios(sheet)
            yield
        if self.part != "状態":
            self._draw_detections(sheet, 6 if everything else 14)
            yield
        if self.part != "一致度":
            self._draw_flow(sheet, now)
            yield
            self._draw_repeats(sheet)
            yield
            self._draw_numbers(sheet)
        if sheet.y == top:          # 出す物が1つも無かった
            sheet.y += 4
            text = ("この{:.0f}秒に調べた画像はありません。".format(DETECTION_SECONDS) if self.part == "一致度"
                    else "まだ出力がありません。")
            sheet.text(sheet.left, text, fill=INK_SOFT)
            sheet.y += self._fonts.height["normal"] + 2
            if not self._status()[1]:
                sheet.text(sheet.left, "Commands を動かすと、ここに図で出ます。", "small", INK_SOFT)
                sheet.y += self._fonts.height["small"]

    def _draw_header(self, sheet, now):
        name, running = self._status()
        name = self.model.command or name
        center = sheet.y + self._fonts.height["heading"] / 2
        sheet.dot(sheet.left + 4, center, GOOD if running else QUIET)
        left, sheet.left = sheet.left, sheet.left + 14
        state = "実行中" if running else "停止"
        if self.model.started is not None:
            state += " " + elapsed(now - self.model.started)
        sheet.row(name or "Commands", note=state, font="heading")
        sheet.left = left
        sheet.y += 2
        sheet.line((sheet.left, sheet.y, sheet.right, sheet.y), RULE)
        sheet.y += 5
        notice = self.model.notice()
        if notice:
            top = sheet.y
            sheet.text(sheet.left, "PokeCon の知らせ", "small", INK_SOFT)
            sheet.y += self._fonts.height["small"]
            for row in self._fonts.wrap(notice, "normal", sheet.right - sheet.left - 12, 4):    # 12: 「…」の分
                sheet.text(sheet.left, row)
                sheet.y += self._fonts.height["normal"]
            sheet.tips.append((top, sheet.y, notice))
            sheet.y += 7

    def _draw_state(self, sheet, now):
        step = self.model.current()
        if step is None:
            return
        sheet.text(sheet.left, "今の状態", "small", INK_SOFT)
        sheet.text(sheet.right, elapsed(step.seconds(now)), "heading", INK, "ne")
        sheet.y += self._fonts.height["heading"] + 1
        width = sheet.right - sheet.left
        font = "title" if self._fonts.width(step.text, "title") <= width else "heading"
        shown = self._fonts.fit(step.text, font, width)
        sheet.text(sheet.left, shown, font)
        sheet.tips.append((sheet.y, sheet.y + self._fonts.height[font], " / ".join(
            part for part in (step.name, step.group, step.text) if part)))
        sheet.y += self._fonts.height[font]
        if step.group:
            sheet.text(sheet.left, self._fonts.fit(step.group, "small", width), "small", INK_SOFT)
            sheet.y += self._fonts.height["small"]
        silent = now - (self.model.last_output or now)
        if self._status()[1] and silent >= SILENT_SECONDS:
            sheet.y += 2
            sheet.text(sheet.left, "▲", "small", WARNING)
            sheet.text(sheet.left + 14, "最後の出力から " + elapsed(silent), "small", INK)
            sheet.y += self._fonts.height["small"]
        sheet.y += 4
        sentence = self.model.sentence()
        if sentence is not None:
            sheet.row(sentence.text, note=elapsed(now - sentence.started, coarse=True), tip=sentence.text)
        for fact in self.model.texts()[1:7]:
            sheet.row(fact.text, note=elapsed(now - fact.changed, coarse=True), tip=fact.name + ": " + fact.text)

    def _draw_flow(self, sheet, now):
        steps = self.model.flow(6)
        if len(steps) < 2:
            return
        sheet.heading("直近の流れ（棒は かかった時間）")
        longest = max(step.seconds(now) for step in steps) or 1.0
        for step in steps:
            seconds = step.seconds(now)
            sheet.row(step.text + (" ×{}".format(step.times) if step.times > 1 and not step.name else ""),
                      note=elapsed(seconds), mark="!" if step.trouble else "", mark_fill=CRITICAL)
            sheet.bar(seconds / longest, ACCENT if step.ended is None else QUIET)
            sheet.after_bar()

    def _draw_ratios(self, sheet):
        rows = self.model.ratios()
        if not rows:
            return
        sheet.heading("進み具合")
        for fact in rows[:16]:
            self._meter(sheet, fact.name, fact.value, fact.maximum)

    @staticmethod
    def _meter(sheet, name, value, maximum):
        done = maximum > 0 and value >= maximum
        sheet.row(name, "{}/{}".format(figure(value), figure(maximum)), note="✓" if done else "")
        sheet.bar(value / maximum if maximum > 0 else 0.0, ACCENT, TRACK)
        sheet.after_bar()

    def _draw_numbers(self, sheet):
        rows = self.model.numbers()[:16]
        if not rows:
            return
        sheet.heading("数値")
        columns = max(1, (sheet.right - sheet.left) // 130)
        width = (sheet.right - sheet.left) / columns
        height = self._fonts.height["small"] + self._fonts.height["value"] + 6
        for index, fact in enumerate(rows):
            left = sheet.left + width * (index % columns)
            top = sheet.y + height * (index // columns)
            self._tile(sheet, left, top, width - 10, fact.name, fact.text, [value for _at, value in fact.history])
        sheet.y += height * ((len(rows) - 1) // columns + 1)

    def _tile(self, sheet, left, top, width, name, text, values):
        shown = self._fonts.fit(name, "small", width)
        sheet.text(left, shown, "small", INK_SOFT, y=top)
        top += self._fonts.height["small"]
        sheet.text(left, text, "value", y=top)
        used = self._fonts.width(text, "value") + 10
        if len(values) >= 3 and width - used >= 36:
            sheet.spark(values[-40:], left + used, left + width - 5, top + 5, top + self._fonts.height["value"] - 5)

    def _draw_repeats(self, sheet):
        rows = self.model.repeats()
        if not rows:
            return
        sheet.heading("同じ出力の回数")
        most = rows[0][1]
        for text, count in rows:
            sheet.row(text, figure(count))
            sheet.bar(count / most, ACCENT)
            sheet.after_bar()

    def _draw_detections(self, sheet, limit):
        rows = self.model.detection_rows(limit)
        if not rows:
            return
        sheet.heading("画像の一致度（縦線は しきい値）")
        for entry in rows:
            threshold = entry["threshold"]
            limit_text = "" if threshold is None else "しきい値 {:.2f}".format(threshold)
            sheet.row(entry["name"], "{:.3f}".format(entry["score"]), mark="一致" if entry["matched"] else "",
                      mark_fill=INK, tip="{}: {:.6f} / {} / {}".format(
                          entry["name"], entry["score"], limit_text or "しきい値なし",
                          "一致" if entry["matched"] else "不一致"))
            start, end = sheet.bar(max(0.0, entry["score"]), GOOD if entry["matched"] else QUIET)
            if threshold is not None:
                x = start + (end - start) * min(1.0, max(0.0, threshold))
                sheet.line((x, sheet.y - 2, x, sheet.y + BAR + 2), INK_SOFT, 2)
            sheet.after_bar()

    # ---------------------------------------------------------------- Commands が選んだ図
    def _draw_graphic(self, sheet, graphic):
        before = len(sheet.items), len(sheet.tips), sheet.y
        try:
            getattr(self, "_draw_" + graphic.kind + "_graphic")(sheet, graphic)
        except Exception as error:      # この図だけにとどめ、ほかの図は出し続ける
            del sheet.items[before[0]:], sheet.tips[before[1]:]
            sheet.y = before[2]
            sheet.heading(graphic.name)
            sheet.row("この図は描けません", tip="{}: {}".format(type(error).__name__, error)[:300])
        sheet.y += 4

    def _draw_number_graphic(self, sheet, graphic):
        self._tile(sheet, sheet.left, sheet.y, sheet.right - sheet.left, graphic.name,
                   figure(graphic.data) + graphic.unit, [])
        sheet.y += self._fonts.height["small"] + self._fonts.height["value"]

    def _draw_text_graphic(self, sheet, graphic):
        sheet.heading(graphic.name)
        for line in graphic.data.splitlines()[:20]:
            sheet.row(line)

    def _draw_progress_graphic(self, sheet, graphic):
        self._meter(sheet, graphic.name, *graphic.data)

    def _draw_bars_graphic(self, sheet, graphic):
        sheet.heading(graphic.name)
        most = max([amount for _name, amount in graphic.data] or [0]) or 1.0
        for name, amount in graphic.data[:12]:
            sheet.row(name, figure(amount) + graphic.unit)
            sheet.bar(max(0.0, amount / most), ACCENT)
            sheet.after_bar()
        if len(graphic.data) > 12:
            sheet.text(sheet.left, "ほか {} 件".format(len(graphic.data) - 12), "small", INK_SOFT)
            sheet.y += self._fonts.height["small"]

    def _draw_line_graphic(self, sheet, graphic):
        values = graphic.data
        sheet.heading(graphic.name)
        if not values:
            sheet.text(sheet.left, "まだ値がありません", "small", INK_SOFT)
            sheet.y += self._fonts.height["small"]
            return
        top, bottom = sheet.y + 4, sheet.y + 64
        low, high = min(values), max(values)
        labels = {top: figure(high) + graphic.unit, bottom: figure(low) + graphic.unit}
        left = sheet.left + max(self._fonts.width(text, "small") for text in labels.values()) + 6
        for y, text in labels.items():
            sheet.line((left, y, sheet.right, y), RULE)
            sheet.text(left - 6, text, "small", INK_SOFT, "e", y)
        latest = figure(values[-1]) + graphic.unit
        right = sheet.right - self._fonts.width(latest, "heading") - 10
        if low == high:
            low, bottom = low - 1.0, bottom + 60     # 動きの無い値は、上の線に重ねる
        sheet.spark(values, left + 4, right, top, bottom, ACCENT)
        last = bottom - (bottom - top) * (values[-1] - low) / ((high - low) or 1.0)
        sheet.text(right + 8, latest, "heading", INK, "w", last)
        sheet.y += 64 + self._fonts.height["small"] / 2 + 2

    def _draw_table_graphic(self, sheet, graphic):
        sheet.heading(graphic.name)
        columns = max([len(row) for row in graphic.data] or [1])
        width = (sheet.right - sheet.left) / columns
        for row in graphic.data[:20]:
            for index, cell in enumerate(row):
                sheet.text(sheet.left + width * index, self._fonts.fit(cell, "normal", width - 6))
            sheet.tips.append((sheet.y, sheet.y + self._fonts.height["normal"], " / ".join(row)))
            sheet.y += self._fonts.height["normal"] + 2
            sheet.line((sheet.left, sheet.y, sheet.right, sheet.y), RULE)
            sheet.y += 2

    def _draw_image_graphic(self, sheet, graphic):
        width = int(sheet.right - sheet.left)
        cached = self._photos.get(graphic.name)
        if cached is None or cached[0] is not graphic or cached[1] != width:
            cached = self._photos[graphic.name] = (graphic, width, panel_photo(graphic.data, width, 240, self))
        sheet.heading(graphic.name)
        sheet.items.append(("image", (sheet.left, sheet.y), {"image": cached[2], "anchor": "nw"}))
        sheet.y += cached[2].height()


def panel_photo(image, width, height, master=None):
    """OpenCV の画像（BGR・BGRA・白黒）か PIL の画像を、枠に入る大きさの PhotoImage にする。"""
    import cv2
    from PIL import Image, ImageTk
    array = not hasattr(image, "getbands")
    if array:
        if image.dtype != "uint8":
            image = (image.astype("float64") * (255.0 if image.max() <= 1.0 else 1.0)).clip(0, 255).astype("uint8")
        if image.ndim == 3 and image.shape[2] == 1:
            image = image[:, :, 0]
    full = image.shape[1::-1] if array else image.size
    scale = min(width / max(1, full[0]), height / max(1, full[1]), 1.0)
    size = max(1, int(full[0] * scale)), max(1, int(full[1] * scale))
    if array:       # 小さくしてから色を並べ替える（PIL だけで行うより数倍速い）
        if size != full:
            image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
        if image.ndim == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2RGB if image.shape[2] == 3 else cv2.COLOR_BGRA2RGBA)
        image = Image.fromarray(image)
    elif size != full:
        image = image.resize(size)
    return ImageTk.PhotoImage(image, master=master)
