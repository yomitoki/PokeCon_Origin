"""縮小画像の一覧。解析した標本から、一致・不一致・ぎりぎりの場面を並べて見る（赤枠つき・押すとその場面を開く）。"""
import copy
import io
import threading
import tkinter as tk
from pathlib import Path
from tkinter import ttk

from PIL import Image, ImageTk

from . import detection, media, samples

KINDS = {'不一致': 'nonmatch', '一致': 'match', 'ぎりぎり（しきい値の前後0.05）': 'near', 'すべて': 'all'}
ORDERS = ('時刻順', 'しきい値に近い順')
PAGE = 40
COLORS = {samples.YES: '#dcefe0', samples.NO: '#f7e3d3'}


def clock(seconds):
    minutes, rest = divmod(float(seconds), 60)
    hours, minutes = divmod(int(minutes), 60)
    return ('{}:{:02d}:{:04.1f}'.format(hours, minutes, rest) if hours else '{}:{:04.1f}'.format(minutes, rest))


class Gallery:
    def __init__(self, app, parent):
        self.app, self.parent = app, parent
        self.track, self.items, self.page = None, [], 0
        self.sources, self.photos, self.tiles = {}, [], []
        self.frames = []  # 作った枠。ページを替えても使い回す（作り直すと、PC が混んでいる時に数秒かかる）
        self.ticket, self.cancel = 0, threading.Event()
        self.review_path, self.shown = None, None
        self.video = tk.StringVar()
        self.kind = tk.StringVar(value=list(KINDS)[0])
        self.order = tk.StringVar(value=ORDERS[0])
        self.message, self.summary, self.page_label = tk.StringVar(), tk.StringVar(), tk.StringVar()
        row = ttk.Frame(parent); row.pack(fill='x', padx=6, pady=(5, 0))
        ttk.Label(row, text='動画').pack(side='left', padx=4)
        self.video_combo = ttk.Combobox(row, textvariable=self.video, state='readonly', width=70)
        self.video_combo.pack(side='left', padx=3)
        self.video_combo.bind('<<ComboboxSelected>>', lambda e: self.show(self.sources.get(self.video.get())))
        ttk.Button(row, text='この動画を解析して一覧を作る', command=self.scan).pack(side='left', padx=6)
        row = ttk.Frame(parent); row.pack(fill='x', padx=6)
        for label in KINDS:
            ttk.Radiobutton(row, text=label, value=label, variable=self.kind, command=self.rearrange).pack(side='left', padx=5, pady=4)
        ttk.Label(row, text='並び').pack(side='left', padx=(16, 3))
        order = ttk.Combobox(row, textvariable=self.order, values=ORDERS, state='readonly', width=18)
        order.pack(side='left'); order.bind('<<ComboboxSelected>>', lambda e: self.rearrange())
        ttk.Button(row, text='次のページ', command=lambda: self.turn(1)).pack(side='right', padx=3)
        ttk.Button(row, text='前のページ', command=lambda: self.turn(-1)).pack(side='right', padx=3)
        ttk.Label(row, textvariable=self.page_label).pack(side='right', padx=8)
        for text in (self.summary, self.message):
            label = ttk.Label(parent, textvariable=text); label.pack(fill='x', padx=10, pady=(0, 2))
            label.bind('<Configure>', lambda e: e.widget.configure(wraplength=max(200, e.width)))  # 窓の幅で折り返す
        body = ttk.Frame(parent); body.pack(fill='both', expand=True, padx=6, pady=(0, 4))
        self.canvas = tk.Canvas(body, highlightthickness=0)
        scroll = ttk.Scrollbar(body, orient='vertical', command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y'); self.canvas.pack(side='left', fill='both', expand=True)
        self.grid = ttk.Frame(self.canvas)
        self.canvas.create_window(0, 0, window=self.grid, anchor='nw')
        self.grid.bind('<Configure>', lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', lambda e: self.lay_out())
        for widget in (self.canvas, self.grid):
            widget.bind('<MouseWheel>', self.wheel)

    def wheel(self, event):
        self.canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')

    # ---- 動画と条件
    def state(self, source):
        """今の表示が古くないかを見分ける印。"""
        rule = self.app.view_rule()
        return source and source['path'], source and source['signature'], rule['id'], rule['condition'], rule['interval']

    def activate(self):
        """タブを開いた時。再生画面の動画か条件が変わっていれば表示を合わせ、同じなら今のページのままにする。

        同じでも、動画や見本のファイルが後から変わっていないかは裏で確かめる（変わっていれば、並べずに理由を出す）。
        """
        current = self.app.current_source()
        path = current and current['path']
        if path != self.review_path:
            self.review_path = path
            self.refresh(current)
        elif self.track is None or self.shown != self.state(self.sources.get(self.video.get())):
            self.refresh()
        else:
            source, known = self.track.source, self.track.id
            self.look_up(source, lambda value: (isinstance(value, str) or value.id != known) and self.show(source))

    def reset(self):
        """別のプロジェクトを開いた時。"""
        self.review_path = None
        self.video.set('')
        self.refresh()

    def refresh(self, source=None):
        """動画・条件・解析結果が変わった時に、表示を合わせる。source を渡すとその動画へ切り替える。"""
        names = {}
        for value in sorted(self.app.project['sources'].values(), key=lambda v: v['path'].casefold()):
            names[self.label(value)] = value
        if source is not None:
            names[self.label(source)] = source
        elif self.video.get() not in names:
            current = self.app.current_source()
            source = current or next(iter(names.values()), None)
            if source is not None:
                names[self.label(source)] = source
        else:
            source = names[self.video.get()]
        self.sources = names
        self.video_combo['values'] = list(names)
        self.show(source)

    @staticmethod
    def label(source):
        path = Path(source['path'])
        return '{}　（{}）'.format(path.name, path.parent)

    def show(self, source):
        """source の解析結果を読み込んで並べる。結果が無い・古い時は、並べずに理由を出す。"""
        self.cancel.set()
        self.cancel = threading.Event()
        self.ticket += 1
        self.shown = copy.deepcopy(self.state(source))
        self.track, self.items, self.page = None, [], 0
        self.clear()
        self.summary.set('条件: {}'.format(self.app.view_rule()['name']))
        if source is None:
            self.video.set('')
            self.message.set('先に「解析・連続再生」で動画を開くか、フォルダを解析してください。')
            return
        self.video.set(self.label(source))
        self.message.set('解析結果を読み込んでいます…')
        self.look_up(source, self.loaded)

    def look_up(self, source, done):
        """使える解析結果（無ければ、その理由の文）を裏で読み、done へ渡す。その間に別の動画や条件へ変わっていたら何もしない。"""
        load, ticket = self.app.track_loader(source, self.app.view_rule()), self.ticket

        def work():
            try:
                value = load()
            except Exception as error:
                value = str(error)
            self.app.messages.put(('call', lambda: ticket == self.ticket and done(value)))
        threading.Thread(target=work, daemon=True, name='GalleryLoad').start()

    def loaded(self, value):
        if isinstance(value, str):
            self.message.set(value)
            return
        self.track = value
        runs, step = value.runs(), value.step / value.source['fps']
        parts = []
        for state, name in ((samples.YES, '一致'), (samples.NO, '不一致')):
            lengths = [last - first + 1 for kind, first, last in runs if kind == state]
            parts.append('{} {}区間・合計{:.1f}秒'.format(name, len(lengths), sum(lengths) * step))
        note = ' '.join(filter(None, (value.note, self.app.rule_note)))
        self.summary.set('条件: {}　／　{}　／　{:.2f}秒ごとに{}コマを確認（その間の短い表示は見ていません）'.format(
            self.app.view_rule()['name'], '、'.join(parts), step, value.count) + ('\n※' + note if note else ''))
        self.rearrange()

    def scan(self):
        source = self.sources.get(self.video.get())
        if source is None:
            self.message.set('先に「解析・連続再生」で動画を開いてください。')
            return
        self.app.select_rule(self.app.view_rule()['id'])  # 一覧に出している条件で解析する
        self.app.scan([source['path']])

    # ---- 並べる
    def rearrange(self):
        if self.track is None:
            return
        self.items = self.track.tiles(KINDS[self.kind.get()])
        if self.order.get() == ORDERS[1]:
            self.items.sort(key=lambda item: abs(self.track.margins[item[0]]))
        self.page = 0
        self.fill()

    def turn(self, offset):
        page = max(0, min(self.page + offset, (len(self.items) - 1) // PAGE))
        if page != self.page:
            self.page = page
            self.fill()

    def clear(self):
        for tile in self.tiles:
            tile.grid_remove()
            tile.picture.configure(image='')
        self.tiles, self.photos = [], []
        self.page_label.set('')

    def fill(self):
        self.cancel.set()
        cancel = self.cancel = threading.Event()
        self.clear()
        shown = self.items[self.page * PAGE:(self.page + 1) * PAGE]
        self.message.set('' if shown else 'この動画に「{}」の場面はありません。'.format(self.kind.get()))
        if not shown:
            return
        self.page_label.set('{}〜{}枚目 / {}枚'.format(self.page * PAGE + 1, self.page * PAGE + len(shown), len(self.items)))
        missing = []
        for index, item in enumerate(shown):
            tile = self.frames[index] if index < len(self.frames) else self.add_frame()
            tile.sample = item[0]
            self.tiles.append(tile)
            picture = self.track.thumbnails.get(item[0])
            self.put(tile, item, picture)
            if picture is None:
                missing.append((tile, item))
        self.lay_out()
        self.canvas.yview_moveto(0)
        if missing:
            self.read_missing(missing, cancel)

    def add_frame(self):
        tile = tk.Frame(self.grid, bd=1, relief='solid', cursor='hand2')
        tile.picture = tk.Label(tile, bg='#20242c', fg='white')
        tile.picture.pack()
        tile.caption = tk.Label(tile, justify='left', anchor='w', wraplength=samples.THUMBNAIL_WIDTH)
        tile.caption.pack(fill='x')
        for widget in (tile, tile.picture, tile.caption):
            widget.bind('<Button-1>', lambda e: self.open(tile.sample))
            widget.bind('<MouseWheel>', self.wheel)
        self.frames.append(tile)
        return tile

    def put(self, tile, item, picture):
        """1 枚の画像と説明。picture が None なら説明だけ（画像は後から入れる）。"""
        sample, first, last = item
        track, state = self.track, int(self.track.states[item[0]])
        margin = float(track.margins[sample])
        edge = '' if abs(margin) < detection.MARGIN_LIMIT else '以上' if margin > 0 else '以下'
        text = '{}　{}　余裕 {:+.3f}{}\n{}〜{}の{:.1f}秒間'.format(
            clock(track.seconds(sample)), '一致' if state == samples.YES else '不一致', margin, edge,
            clock(track.seconds(first)), clock(track.seconds(last)), (last - first + 1) * track.step / track.source['fps'])
        if picture:
            photo = ImageTk.PhotoImage(Image.open(io.BytesIO(picture[0])))
            self.photos.append(photo)
            tile.picture.configure(image=photo, text='', width=0, height=0)
            text += '\n' + picture[1]
        else:
            tile.picture.configure(image='', text='読み込み中…', width=40, height=11)
        tile.caption.configure(text=text, bg=COLORS[state])

    def read_missing(self, missing, cancel):
        """残していない縮小画像を、動画から読む（時刻順に読み、できた物から出す）。"""
        track, ticket, condition = self.track, self.ticket, self.app.view_rule()['condition']

        def show(tile, item, picture):
            if ticket == self.ticket and not cancel.is_set():
                self.put(tile, item, picture)

        def work():
            try:
                with samples.Reader(track, detection.build_matcher(condition), lambda: media.check_cancel(cancel)) as reader:
                    for tile, item in sorted(missing, key=lambda value: value[1][0]):
                        picture = reader.picture(item[0])
                        self.app.messages.put(('call', lambda t=tile, i=item, p=picture: show(t, i, p)))
            except media.Cancelled:
                pass
            except Exception as error:
                text = '縮小画像を読めません: ' + str(error)
                self.app.messages.put(('call', lambda: ticket == self.ticket and self.message.set(text)))
        threading.Thread(target=work, daemon=True, name='GalleryRead').start()

    def lay_out(self):
        columns = max(1, self.canvas.winfo_width() // (samples.THUMBNAIL_WIDTH + 12))
        for index, tile in enumerate(self.tiles):
            tile.grid(row=index // columns, column=index % columns, padx=4, pady=4, sticky='n')

    def open(self, sample):
        track = self.track
        if track is not None:
            self.review_path = track.source['path']  # 戻ってきた時に、今のページのままにする
            self.app.show_video(track.source, track.seconds(sample), self.app.view_rule()['id'])
            self.app.tabs.select(self.app.review_tab)

    def close(self):
        self.cancel.set()
        self.ticket += 1
