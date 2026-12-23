"""AI 共同開発スタジオ（GUI）。場面の一覧・動画・小区間の帯・詳細（方針・メモ・質問・試行）。

  pythonw studio.py [作業フォルダー]

PokeCon 本体・Camera・Serial は読み込まない。workbook.json は AI（aicollab.py）と共有し、
外で書き換えられたら 2 秒ごとの確認で読み直す。
"""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from aicollab import default_workspace, show_text, steps_label  # noqa: E402
from plugin_api import GamePlugin, load_plugin  # noqa: E402
from workbook import COLOR_NAMES, COLORS, STATUS_LEVELS, Workspace  # noqa: E402

ROW_BG = {"green": "#e3f2e1", "yellow": "#fff4cc", "red": "#fbd9d6"}
BAND_FG = {"green": "#7cc47c", "yellow": "#f2bd5c", "red": "#e0645e"}
KIND_NAMES = {"blank": "暗転", "menu": "メニュー", "battle": "バトル", "dialogue": "会話", "move": "移動", "idle": "待ち"}
ALL = "すべて"
NOT_DONE = "未完了"


class VideoPanel(ttk.Frame):
    """別スレッドでデコードし、メインスレッドで表示する小さな動画パネル。"""
    W, H = 640, 360

    def __init__(self, master, on_time=None, width=640, height=360):
        ttk.Frame.__init__(self, master)
        self.W, self.H = int(width), int(height)
        self.on_time = on_time
        holder = tk.Frame(self, width=self.W, height=self.H, bg="black")
        holder.pack_propagate(False)
        holder.pack(fill="x")
        self.image_label = tk.Label(holder, bg="black", fg="white", text="動画を読み込み中…")
        self.image_label.pack(fill="both", expand=True)
        self.scale = ttk.Scale(self, from_=0.0, to=1.0, orient="horizontal", command=self._on_scale)
        self.scale.pack(fill="x", pady=(2, 0))
        bar = ttk.Frame(self)
        bar.pack(fill="x")
        for text, cmd in (("◀1秒", lambda: self.jump(-1.0)), ("◀コマ", lambda: self.step(-1))):
            ttk.Button(bar, text=text, width=6, command=cmd).pack(side="left")
        self.play_button = ttk.Button(bar, text="▶ 再生", width=8, command=self.toggle)
        self.play_button.pack(side="left")
        for text, cmd in (("コマ▶", lambda: self.step(1)), ("1秒▶", lambda: self.jump(1.0))):
            ttk.Button(bar, text=text, width=6, command=cmd).pack(side="left")
        ttk.Label(bar, text=" 速さ").pack(side="left")
        self.speed_var = tk.StringVar(value="1")
        speed = ttk.Combobox(bar, textvariable=self.speed_var, values=("0.25", "0.5", "1", "2", "4"), width=5, state="readonly")
        speed.pack(side="left")
        self.speed = 1.0  # 別スレッドは Tk の変数を読まず、この値だけを読む
        speed.bind("<<ComboboxSelected>>", lambda e: self._set_speed())
        self.time_var = tk.StringVar(value="-")
        ttk.Label(bar, textvariable=self.time_var).pack(side="right")
        self.cmds = queue.Queue()
        self.out = queue.Queue(maxsize=3)
        self.range = (0.0, 0.0)
        self.current = 0.0
        self.playing = False
        self._photo = None
        self._setting_scale = False
        self._thread = threading.Thread(target=self._worker, daemon=True)
        self._thread.start()
        self.after(30, self._poll)

    # ---- 操作（メインスレッド）
    def open(self, path):
        self.cmds.put(("open", path))

    def set_range(self, t0, t1):
        self.range = (float(t0), float(t1))
        self._setting_scale = True
        self.scale.configure(from_=self.range[0], to=max(self.range[0] + 0.1, self.range[1]))
        self._setting_scale = False

    def seek(self, t):
        self.cmds.put(("seek", float(t)))

    def toggle(self):
        self.cmds.put(("pause" if self.playing else "play", None))

    def play(self):
        self.cmds.put(("play", None))

    def step(self, frames):
        self.cmds.put(("step", int(frames)))

    def jump(self, seconds):
        self.seek(self.current + seconds)

    def close(self):
        self.cmds.put(("quit", None))

    def _set_speed(self):
        try:
            self.speed = float(self.speed_var.get())
        except ValueError:
            self.speed = 1.0
        if self.playing:  # 速さを変えたら今の位置から測り直す
            self.cmds.put(("play", None))

    def _on_scale(self, value):
        if self._setting_scale:
            return
        value = float(value)
        if abs(value - self.current) > 0.05:
            self.seek(value)

    def _poll(self):
        item = None
        try:
            while True:
                item = self.out.get_nowait()
                if item[0] != "frame":
                    self._handle(item)
                    item = None
        except queue.Empty:
            pass
        if item is not None:
            self._handle(item)
        self.after(30, self._poll)

    def _handle(self, item):
        kind = item[0]
        if kind == "frame":
            from PIL import ImageTk
            t, img = item[1], item[2]
            self._photo = ImageTk.PhotoImage(img)
            self.image_label.configure(image=self._photo, text="")
            self.current = t
            self.time_var.set("%.2f 秒（場面 %.2f / %.1f）" % (t, t - self.range[0], self.range[1] - self.range[0]))
            self._setting_scale = True
            self.scale.set(t)
            self._setting_scale = False
            if self.on_time:
                self.on_time(t)
        elif kind == "state":
            self.playing = item[1]
            self.play_button.configure(text="■ 停止" if self.playing else "▶ 再生")
        elif kind == "error":
            self.image_label.configure(image="", text=item[1])

    # ---- デコード（別スレッド）
    def _emit(self, item):
        if item[0] == "frame" and self.out.full():
            try:
                self.out.get_nowait()
            except queue.Empty:
                pass
        self.out.put(item)

    def _emit_read(self, reader):
        import cv2
        from PIL import Image
        t, frame = reader.read()
        if frame is None:
            return False
        frame = cv2.resize(frame, (self.W, self.H), interpolation=cv2.INTER_AREA)
        self._emit(("frame", t, Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))))
        return True

    def _worker(self):
        from frames import VideoReader
        reader = None
        playing = False
        play_t0 = play_w0 = 0.0
        while True:
            try:
                cmd, arg = self.cmds.get(timeout=0.005 if playing else 0.2)
            except queue.Empty:
                cmd, arg = None, None
            try:
                if cmd == "quit":
                    break
                if cmd == "open":
                    if reader:
                        reader.close()
                    reader = VideoReader(arg)
                    continue
                if reader is None:
                    if cmd:
                        self._emit(("error", "動画がありません"))
                    continue
                if cmd == "seek":
                    if playing:
                        playing = False
                        self._emit(("state", False))
                    reader.seek(min(max(arg, 0.0), reader.duration))
                    self._emit_read(reader)
                elif cmd == "step":
                    if playing:
                        playing = False
                        self._emit(("state", False))
                    if arg < 0:
                        reader.seek(max(0, reader.next_index - 2) / reader.fps)
                    self._emit_read(reader)
                elif cmd == "play":
                    playing = True
                    play_t0, play_w0 = reader.next_index / reader.fps, time.time()
                    self._emit(("state", True))
                elif cmd == "pause":
                    playing = False
                    self._emit(("state", False))
                if playing and cmd is None:
                    target = play_t0 + (time.time() - play_w0) * self.speed
                    if target >= self.range[1]:
                        playing = False
                        self._emit(("state", False))
                        continue
                    if reader.next_index / reader.fps > target:
                        time.sleep(min(0.03, reader.next_index / reader.fps - target))
                        continue
                    while (reader.next_index + 1) / reader.fps < target:
                        if not reader.grab():
                            break
                    if not self._emit_read(reader):
                        playing = False
                        self._emit(("state", False))
                    time.sleep(1.0 / 30)
            except Exception as exc:  # 動画が壊れていても GUI は止めない
                playing = False
                self._emit(("error", "動画の読み込みに失敗: %s" % exc))
        if reader:
            reader.close()


class Band(tk.Canvas):
    """場面の小区間を色で並べる帯。クリックでその時刻へ。"""

    def __init__(self, master, on_seek, on_hover):
        tk.Canvas.__init__(self, master, height=44, bg="white", highlightthickness=0)
        self.on_seek, self.on_hover = on_seek, on_hover
        self.scene = None
        self.items = []
        self.cursor = None
        self.bind("<Configure>", lambda e: self.draw(self.scene))
        self.bind("<Button-1>", self._click)
        self.bind("<Motion>", self._motion)

    def _x(self, t):
        t0, t1 = self.scene["start"], self.scene["end"]
        return (t - t0) / max(0.1, t1 - t0) * max(1, self.winfo_width())

    def draw(self, scene):
        self.delete("all")
        self.scene = scene
        self.items = []
        self.cursor = None
        if not scene:
            return
        for g in scene.get("segments", []):
            x0, x1 = self._x(g["start"]), self._x(g["end"])
            self.create_rectangle(x0, 4, x1, 40, fill=BAND_FG.get(g["prediction"], "#ccc"), outline="white")
            if x1 - x0 > 34:
                self.create_text((x0 + x1) / 2, 22, text=KIND_NAMES.get(g["kind"], g["kind"]), font=("", 9))
            self.items.append((x0, x1, g))
        self.cursor = self.create_line(0, 0, 0, 44, fill="black", width=2)

    def set_cursor(self, t):
        if self.scene and self.cursor:
            x = self._x(t)
            self.coords(self.cursor, x, 0, x, 44)

    def _segment_at(self, x):
        for x0, x1, g in self.items:
            if x0 <= x <= x1:
                return g
        return None

    def _click(self, event):
        if self.scene:
            t0, t1 = self.scene["start"], self.scene["end"]
            self.on_seek(t0 + event.x / max(1.0, float(self.winfo_width())) * (t1 - t0))

    def _motion(self, event):
        g = self._segment_at(event.x)
        if g:
            self.on_hover("%.1f-%.1f %s %s %s" % (g["start"], g["end"], KIND_NAMES.get(g["kind"], g["kind"]),
                                                  COLOR_NAMES.get(g["prediction"]), g["reason"]))


class App(tk.Tk):
    def __init__(self, ws_path):
        tk.Tk.__init__(self)
        self.ws = Workspace(ws_path)
        try:
            self.plugin = load_plugin(self.ws.dir, self.ws.config)
        except Exception as exc:
            self.plugin = GamePlugin(self.ws.dir, self.ws.config)
            self.after(100, lambda: self.message("差し込みを読めません（%s）。動画と一覧だけ使えます" % exc))
        self.title("AI 共同開発スタジオ — %s" % self.ws.config.get("title", self.ws.dir))
        self.geometry("1600x900")
        self.current = None
        self.policy_dirty = False
        self.results = queue.Queue()
        self.coverage_mtime = self._coverage_mtime()
        self._build()
        self.refresh_list()
        path = self.ws.video_path()
        if path and os.path.exists(path):
            self.video.open(path)
        else:
            self.video.image_label.configure(text="動画がありません: %s" % path)
        first = self.ws.neighbor(None, 1, **self.filters())
        if first:
            self.select(first["id"])
        orphans = self.ws.orphans()
        self.message("場面 %d・行き先なしの記録 %d" % (len(self.ws.scenes), len(orphans)))
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(2000, self._watch)
        self.after(100, self._poll_results)

    # ---- 画面の組み立て
    def _build(self):
        bar = ttk.Frame(self, padding=4)
        bar.pack(fill="x")
        self.color_vars = {}
        for c in COLORS:
            var = tk.BooleanVar(value=True)
            self.color_vars[c] = var
            ttk.Checkbutton(bar, text=COLOR_NAMES[c], variable=var, command=self.refresh_list).pack(side="left")
        ttk.Label(bar, text="  状態").pack(side="left")
        self.status_filter = ttk.Combobox(bar, values=[ALL, NOT_DONE] + STATUS_LEVELS, state="readonly", width=12)
        self.status_filter.set(ALL)
        self.status_filter.pack(side="left")
        self.status_filter.bind("<<ComboboxSelected>>", lambda e: self.refresh_list())
        ttk.Label(bar, text="  章").pack(side="left")
        self.group_filter = ttk.Combobox(bar, values=[ALL] + self.ws.groups(), state="readonly", width=10)
        self.group_filter.set(ALL)
        self.group_filter.pack(side="left")
        self.group_filter.bind("<<ComboboxSelected>>", lambda e: self.refresh_list())
        ttk.Label(bar, text="  検索").pack(side="left")
        self.search_var = tk.StringVar()
        search = ttk.Entry(bar, textvariable=self.search_var, width=18)
        search.pack(side="left")
        search.bind("<Return>", lambda e: self.refresh_list())
        ttk.Button(bar, text="◀ 前の対象 (K)", command=lambda: self.jump(-1)).pack(side="left", padx=(12, 0))
        ttk.Button(bar, text="次の対象 ▶ (J)", command=lambda: self.jump(1)).pack(side="left")
        self.count_var = tk.StringVar()
        ttk.Label(bar, textvariable=self.count_var).pack(side="right")

        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True)

        left = ttk.Frame(panes)
        cols = ("step", "start", "sec", "pred", "status", "fix", "try", "q")
        heads = ("Step", "開始", "秒", "予測", "状態", "直し", "試行", "質問")
        widths = (90, 60, 44, 40, 90, 40, 40, 40)
        self.tree = ttk.Treeview(left, columns=cols, selectmode="browse")
        self.tree.heading("#0", text="場面")
        self.tree.column("#0", width=60, stretch=False)
        for col, head, w in zip(cols, heads, widths):
            self.tree.heading(col, text=head)
            self.tree.column(col, width=w, stretch=False, anchor="center")
        for c in COLORS:
            self.tree.tag_configure(c, background=ROW_BG[c])
        scroll = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        panes.add(left, weight=2)

        middle = ttk.Frame(panes, padding=4)
        self.video = VideoPanel(middle, on_time=self._on_video_time)
        self.video.pack(fill="x")
        self.band = Band(middle, on_seek=self.video.seek, on_hover=self.message)
        self.band.pack(fill="x", pady=(6, 0))
        ttk.Label(middle, text="帯: 小区間（緑＝済みそう・黄＝要確認・赤＝不明）。クリックでその時刻へ。J / K で次・前の対象、Space で再生",
                  foreground="#555").pack(anchor="w", pady=(4, 0))
        panes.add(middle, weight=3)

        right = ttk.Notebook(panes)
        self.summary = self._text_tab(right, "概要")
        rows_bar = ttk.Frame(self.summary.master.master)
        rows_bar.pack(fill="x", before=self.summary.master)
        ttk.Button(rows_bar, text="実行データの行を表示", command=self.load_rows).pack(side="left")

        policy_tab = ttk.Frame(right, padding=4)
        right.add(policy_tab, text="方針・メモ")
        row = ttk.Frame(policy_tab)
        row.pack(fill="x")
        ttk.Label(row, text="状態").pack(side="left")
        self.status_box = ttk.Combobox(row, values=STATUS_LEVELS, state="readonly", width=14)
        self.status_box.pack(side="left")
        ttk.Button(row, text="保存", command=self.save_policy).pack(side="right")
        ttk.Label(policy_tab, text="方針").pack(anchor="w", pady=(6, 0))
        self.policy_text = tk.Text(policy_tab, height=7, wrap="word")
        self.policy_text.pack(fill="x")
        self.policy_text.bind("<<Modified>>", self._on_policy_modified)
        ttk.Label(policy_tab, text="メモ").pack(anchor="w", pady=(6, 0))
        self.notes_text = tk.Text(policy_tab, height=12, wrap="word", state="disabled")
        self.notes_text.pack(fill="both", expand=True)
        add = ttk.Frame(policy_tab)
        add.pack(fill="x", pady=(4, 0))
        self.note_var = tk.StringVar()
        ttk.Entry(add, textvariable=self.note_var).pack(side="left", fill="x", expand=True)
        ttk.Button(add, text="メモを追加", command=self.add_note).pack(side="left")

        q_tab = ttk.Frame(right, padding=4)
        right.add(q_tab, text="質問")
        self.q_tree = ttk.Treeview(q_tab, columns=("state", "text"), show="headings", height=6)
        self.q_tree.heading("state", text="状態")
        self.q_tree.heading("text", text="質問")
        self.q_tree.column("state", width=70, stretch=False)
        self.q_tree.pack(fill="x")
        self.q_tree.bind("<<TreeviewSelect>>", self._on_question_select)
        self.q_detail = tk.Text(q_tab, height=6, wrap="word", state="disabled")
        self.q_detail.pack(fill="x", pady=(4, 0))
        qbar = ttk.Frame(q_tab)
        qbar.pack(fill="x")
        ttk.Button(qbar, text="そのコマへ", command=self.seek_question_frame).pack(side="left")
        ttk.Label(q_tab, text="回答").pack(anchor="w", pady=(6, 0))
        self.answer_text = tk.Text(q_tab, height=6, wrap="word")
        self.answer_text.pack(fill="both", expand=True)
        ttk.Button(q_tab, text="回答を保存", command=self.save_answer).pack(anchor="e", pady=(4, 0))

        self.attempts = self._text_tab(right, "試行")
        self._build_patch_tab(right)
        panes.add(right, weight=3)

        self.status_var = tk.StringVar()
        ttk.Label(self, textvariable=self.status_var, anchor="w", padding=(6, 2)).pack(fill="x")
        self.bind_all("<KeyPress-j>", lambda e: self._key_jump(e, 1))
        self.bind_all("<KeyPress-k>", lambda e: self._key_jump(e, -1))
        self.bind_all("<KeyPress-space>", self._key_space)

    def _build_patch_tab(self, notebook):
        tab = ttk.Frame(notebook, padding=4)
        notebook.add(tab, text="差し替え")
        top = ttk.Frame(tab)
        top.pack(fill="x")
        ttk.Button(top, text="操作記録を取り込む…", command=self.import_patch).pack(side="left")
        ttk.Label(top, text="  元の区間:").pack(side="left")
        ttk.Button(top, text="始め＝いま", command=lambda: self.set_patch_edge("base", 0)).pack(side="left")
        ttk.Button(top, text="終わり＝いま", command=lambda: self.set_patch_edge("base", 1)).pack(side="left")
        self.patch_tree = ttk.Treeview(tab, columns=("status", "base", "patch", "runs"), height=4, selectmode="browse")
        for col, head, w in (("#0", "差し替え", 60), ("status", "状態", 70), ("base", "元の区間", 110),
                             ("patch", "差し替えの区間", 110), ("runs", "再生確認", 70)):
            self.patch_tree.heading(col, text=head)
            self.patch_tree.column(col, width=w, stretch=False)
        self.patch_tree.pack(fill="x", pady=(4, 0))
        self.patch_tree.bind("<<TreeviewSelect>>", self._on_patch_select)
        self.patch_video = VideoPanel(tab, width=480, height=270)
        self.patch_video.pack(fill="x", pady=(4, 0))
        self.patch_video.image_label.configure(text="差し替えを選ぶと、その録画をここに出します")
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=(2, 0))
        ttk.Label(row, text="差し替えの区間:").pack(side="left")
        ttk.Button(row, text="始め＝いま", command=lambda: self.set_patch_edge("patch", 0)).pack(side="left")
        ttk.Button(row, text="終わり＝いま", command=lambda: self.set_patch_edge("patch", 1)).pack(side="left")
        ttk.Button(row, text="並べて再生", command=self.play_side_by_side).pack(side="right")
        run = ttk.Frame(tab)
        run.pack(fill="x", pady=(4, 0))
        ttk.Label(run, text="実機の再生確認: 画面").pack(side="left")
        self.replay_pane = ttk.Combobox(run, values=("main", "2"), width=5, state="readonly")
        self.replay_pane.set("main")
        self.replay_pane.pack(side="left")
        ttk.Label(run, text=" 回数").pack(side="left")
        self.replay_times = ttk.Spinbox(run, from_=1, to=10, width=4)
        self.replay_times.set(3)
        self.replay_times.pack(side="left")
        self.replay_button = ttk.Button(run, text="再生確認を始める", command=self.start_replay)
        self.replay_button.pack(side="left", padx=(6, 0))
        self.patch_log = tk.Text(tab, height=6, wrap="word", state="disabled", font=("Consolas", 9))
        self.patch_log.pack(fill="both", expand=True, pady=(4, 0))
        self.replay_proc = None

    def fill_patches(self, sc):
        from patches import patches_for
        selected = self.patch_tree.selection()
        self.patch_tree.delete(*self.patch_tree.get_children())
        for p in patches_for(self.ws, sc):
            oks = sum(1 for r in p["replays"] if r["ok"])
            self.patch_tree.insert("", "end", iid=p["id"], text=p["id"], values=(
                p["status"], "%.1f〜%.1f" % tuple(p["base_range"]), "%.1f〜%.1f" % tuple(p["patch"]["range"]),
                "%d/%d" % (oks, len(p["replays"]))))
        if selected and self.patch_tree.exists(selected[0]):
            self.patch_tree.selection_set(selected[0])

    def _selected_patch(self):
        from patches import get_patch
        sel = self.patch_tree.selection()
        return get_patch(self.ws, sel[0]) if sel else None

    def _on_patch_select(self, _event=None):
        p = self._selected_patch()
        if not p:
            return
        video = p["patch"].get("video")
        if video and os.path.exists(video):
            if getattr(self, "_patch_video_path", None) != video:
                self.patch_video.open(video)
                self._patch_video_path = video
            self.patch_video.set_range(*p["patch"]["range"])
            self.patch_video.seek(p["patch"]["range"][0])
        else:
            self.patch_video.image_label.configure(image="", text="差し替え録画の動画がありません: %s" % video)

    def import_patch(self):
        from tkinter import filedialog
        from patches import add_patch
        if not self.current:
            return
        start = os.path.join(os.path.dirname(HERE), "SerialController", "OperationSessions")
        folder = filedialog.askdirectory(title="操作記録のフォルダー（完了・結合の後）",
                                         initialdir=start if os.path.isdir(start) else HERE)
        if not folder:
            return
        try:
            pid = add_patch(self.ws, self.current, folder, by="user")
        except Exception as exc:
            messagebox.showerror("取り込めません", str(exc))
            return
        self.fill_patches(self.ws.resolve(self.current))
        self.patch_tree.selection_set(pid)
        self.message("%s に差し替え %s を取り込みました。元の区間と差し替えの区間を合わせてください" % (self.current, pid))

    def set_patch_edge(self, which, index):
        from patches import set_ranges
        p = self._selected_patch()
        if not p:
            self.message("差し替えを選んでください")
            return
        rng = list(p["base_range"] if which == "base" else p["patch"]["range"])
        rng[index] = round((self.video if which == "base" else self.patch_video).current, 2)
        if rng[1] <= rng[0]:
            self.message("始めは終わりより前にしてください（%.2f〜%.2f）" % tuple(rng))
            return
        set_ranges(self.ws, p["id"], **({"base_range": rng} if which == "base" else {"patch_range": rng}))
        self.fill_patches(self.ws.resolve(self.current))
        self.message("%s の%sの区間を %.2f〜%.2f にしました（再生確認はやり直し）" % (
            p["id"], "元" if which == "base" else "差し替え", rng[0], rng[1]))

    def play_side_by_side(self):
        p = self._selected_patch()
        if not p:
            return
        self.video.seek(p["base_range"][0])
        self.patch_video.seek(p["patch"]["range"][0])
        self.video.play()
        self.patch_video.play()

    def _log_patch(self, line):
        self.patch_log.configure(state="normal")
        self.patch_log.insert("end", line.rstrip("\n") + "\n")
        self.patch_log.see("end")
        self.patch_log.configure(state="disabled")

    def start_replay(self):
        import subprocess
        p = self._selected_patch()
        if not p or self.replay_proc is not None:
            return
        pane, times = self.replay_pane.get(), int(self.replay_times.get())
        if not messagebox.askyesno("実機の再生確認", "%s 画面で、起点（手動セーブ）を読み込み、差し替え %s の入力を %d 回再生します。"
                                   "Switch を操作します。よいですか？" % (pane, p["id"], times)):
            return
        exe = os.path.join(os.path.dirname(sys.executable), "python.exe")
        cmd = [exe if os.path.exists(exe) else sys.executable, "-B", os.path.join(HERE, "aicollab.py"), "--ws", self.ws.dir,
               "replay", p["id"], "--times", str(times), "--pane", pane]
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        self.replay_proc = subprocess.Popen(cmd, cwd=HERE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                            text=True, encoding="utf-8", errors="replace", env=env,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.replay_button.configure(state="disabled")
        self._log_patch("— %s の再生確認を始めます（%s 画面・%d 回）" % (p["id"], pane, times))

        def pump(proc=self.replay_proc):
            for line in proc.stdout:
                self.results.put((self._log_patch, (line,)))
            proc.wait()
            self.results.put((self._replay_done, (proc.returncode,)))
        threading.Thread(target=pump, daemon=True).start()

    def _replay_done(self, code):
        self.replay_proc = None
        self.replay_button.configure(state="normal")
        self._log_patch("— 終わりました（%s）" % ("すべて通過" if code == 0 else "通らなかった回あり・終了コード %d" % code))
        if self.current:
            self.ws.reload_book()
            self.fill_detail(self.ws.resolve(self.current))
            self.refresh_list()

    def _text_tab(self, notebook, title):
        frame = ttk.Frame(notebook, padding=4)
        notebook.add(frame, text=title)
        body = ttk.Frame(frame)
        body.pack(fill="both", expand=True)
        text = tk.Text(body, wrap="none", state="disabled", font=("Consolas", 9))
        ys = ttk.Scrollbar(body, orient="vertical", command=text.yview)
        xs = ttk.Scrollbar(body, orient="horizontal", command=text.xview)
        text.configure(yscrollcommand=ys.set, xscrollcommand=xs.set)
        ys.pack(side="right", fill="y")
        xs.pack(side="bottom", fill="x")
        text.pack(side="left", fill="both", expand=True)
        return text

    @staticmethod
    def _set_text(widget, value):
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.insert("1.0", value)
        widget.configure(state="disabled")

    def message(self, text):
        self.status_var.set(text)

    # ---- 一覧
    def filters(self):
        status = self.status_filter.get()
        group = self.group_filter.get()
        return {"colors": [c for c in COLORS if self.color_vars[c].get()],
                "statuses": None if status == ALL else [status],
                "group": None if group == ALL else group,
                "text": self.search_var.get().strip() or None}

    def _row_values(self, sc):
        e = self.ws.entry(sc)
        open_q = sum(1 for q in e["questions"] if not q.get("answer"))
        return (steps_label(sc), "%.0f" % sc["start"], "%.0f" % (sc["end"] - sc["start"]),
                COLOR_NAMES.get(sc.get("prediction"), "?"), e["status"], sc.get("fix_count", 0),
                len(e["attempts"]), "●%d" % open_q if open_q else "")

    def refresh_list(self):
        self.tree.delete(*self.tree.get_children())
        rows = self.ws.filtered(**self.filters())
        for sc in rows:
            self.tree.insert("", "end", iid=sc["id"], text=sc["id"], values=self._row_values(sc),
                             tags=(sc.get("prediction", "green"),))
        self.count_var.set("表示 %d / %d 場面" % (len(rows), len(self.ws.scenes)))
        if self.current and self.tree.exists(self.current):
            self.tree.selection_set(self.current)
            self.tree.see(self.current)

    def _on_tree_select(self, _event=None):
        sel = self.tree.selection()
        if sel and sel[0] != self.current:
            self.show_scene(sel[0])

    def select(self, scene_id):
        if self.tree.exists(scene_id):
            self.tree.selection_set(scene_id)
            self.tree.see(scene_id)
        self.show_scene(scene_id)

    def jump(self, direction):
        sc = self.ws.neighbor(self.current, direction, **self.filters())
        if sc is None:
            self.message("条件に合う%s場面はありません" % ("次の" if direction > 0 else "前の"))
            return
        self.select(sc["id"])

    def _typing(self, event):
        return isinstance(event.widget, (tk.Text, tk.Entry, ttk.Entry, ttk.Combobox))

    def _key_jump(self, event, direction):
        if not self._typing(event):
            self.jump(direction)

    def _key_space(self, event):
        if not self._typing(event) and not isinstance(event.widget, (ttk.Button, tk.Button)):
            self.video.toggle()

    # ---- 詳細
    def show_scene(self, scene_id):
        if self.policy_dirty and self.current and self.current != scene_id:
            if not messagebox.askyesno("方針が保存されていません", "%s の方針の変更を捨てて移りますか？" % self.current):
                self.tree.selection_set(self.current)
                return
        sc = self.ws.resolve(scene_id)
        self.current = sc["id"]
        hard = [g for g in sc.get("segments", []) if g["prediction"] != "green"]
        self.video.set_range(sc["start"], sc["end"])
        self.video.seek(hard[0]["start"] if hard else sc["start"])
        self.band.draw(sc)
        self.fill_detail(sc)

    def fill_detail(self, sc):
        e = self.ws.entry(sc)
        cp = self.plugin.checkpoint()
        self._set_text(self.summary, show_text(self.ws, sc) + "\n\n起点の作り方: %s" % (cp.get("note") or cp.get("kind")))
        self.status_box.set(e["status"])
        self.policy_text.delete("1.0", "end")
        self.policy_text.insert("1.0", e["policy"])
        self.policy_text.edit_modified(False)
        self.policy_dirty = False
        self._set_text(self.notes_text, "\n".join("[%s %s] %s" % (n.get("by"), (n.get("at") or "")[:16], n.get("text"))
                                                  for n in e["notes"]))
        self.q_tree.delete(*self.q_tree.get_children())
        for q in e["questions"]:
            self.q_tree.insert("", "end", iid=q["id"], values=("回答あり" if q.get("answer") else "未回答", q["text"]))
        self._set_text(self.q_detail, "")
        self.answer_text.delete("1.0", "end")
        self._set_text(self.attempts, "\n".join("[%s %s] %s %s %s" % (
            a.get("by"), (a.get("at") or "")[:16], a["result"], a.get("note") or "", a.get("packet") or "")
            for a in e["attempts"]) or "（試行の記録はありません）")
        self.fill_patches(sc)

    def _on_policy_modified(self, _event=None):
        if self.policy_text.edit_modified():
            self.policy_dirty = True

    def save_policy(self):
        if not self.current:
            return
        self.ws.set_fields(self.current, by="user", status=self.status_box.get(),
                           policy=self.policy_text.get("1.0", "end").rstrip("\n"))
        self.policy_dirty = False
        self.refresh_list()
        self.fill_detail(self.ws.resolve(self.current))
        self.message("%s の状態・方針を保存しました" % self.current)

    def add_note(self):
        text = self.note_var.get().strip()
        if self.current and text:
            self.ws.add_note(self.current, text, by="user")
            self.note_var.set("")
            self.fill_detail(self.ws.resolve(self.current))

    def _selected_question(self):
        sel = self.q_tree.selection()
        if not sel or not self.current:
            return None
        for q in self.ws.entry(self.ws.resolve(self.current))["questions"]:
            if q["id"] == sel[0]:
                return q
        return None

    def _on_question_select(self, _event=None):
        q = self._selected_question()
        if not q:
            return
        self._set_text(self.q_detail, "%s（%s %s）\n%s\nコマ: %s" % (
            q["id"], q.get("by"), (q.get("at") or "")[:16], q["text"],
            "・".join("%.2f" % t for t in q.get("frames", [])) or "-"))
        self.answer_text.delete("1.0", "end")
        self.answer_text.insert("1.0", q.get("answer") or "")

    def seek_question_frame(self):
        q = self._selected_question()
        if q and q.get("frames"):
            self.video.seek(q["frames"][0])

    def save_answer(self):
        q = self._selected_question()
        text = self.answer_text.get("1.0", "end").strip()
        if q and text:
            self.ws.answer(self.current, q["id"], text, by="user")
            self.refresh_list()
            self.fill_detail(self.ws.resolve(self.current))
            self.message("%s %s の回答を保存しました" % (self.current, q["id"]))

    def load_rows(self):
        if not self.current:
            return
        sc = self.ws.resolve(self.current)
        self.message("実行データの行を読み込み中…（最初だけ数秒）")

        def work():
            try:
                rows = self.plugin.related_rows(sc)
                text = "\n".join("%s %8.2f %s %-24s %s" % ("  " if r["enabled"] else "無", r["start"], r["id"],
                                                           (r.get("kind") or "")[:24], r.get("label", ""))
                                 for r in rows) or "（行はありません）"
            except Exception as exc:
                text = "行を読めません: %s" % exc
            self.results.put((self._show_rows, (sc["id"], text)))  # Tk はメインスレッドからだけ触る
        threading.Thread(target=work, daemon=True).start()

    def _poll_results(self):
        try:
            while True:
                func, args = self.results.get_nowait()
                func(*args)
        except queue.Empty:
            pass
        self.after(100, self._poll_results)

    def _show_rows(self, scene_id, text):
        if scene_id == self.current:
            self._set_text(self.summary, show_text(self.ws, self.ws.resolve(scene_id)) + "\n\n実行データの行:\n" + text)
            self.message("")

    def _on_video_time(self, t):
        self.band.set_cursor(t)

    # ---- 外での書き換え（AI の CLI など）を拾う
    def _coverage_mtime(self):
        p = self.ws.coverage_path
        return os.path.getmtime(p) if os.path.exists(p) else 0.0

    def _watch(self):
        try:
            if self._coverage_mtime() != self.coverage_mtime:
                self.coverage_mtime = self._coverage_mtime()
                self.ws.reload()
                self.refresh_list()
                self.message("coverage.json が作り直されたので読み直しました")
            elif self.ws.book_changed_on_disk():
                self.ws.reload_book()
                self.refresh_list()
                if self.current and not self.policy_dirty:
                    self.fill_detail(self.ws.resolve(self.current))
                self.message("workbook.json が外で更新されたので読み直しました")
        except Exception as exc:
            self.message("読み直しに失敗: %s" % exc)
        self.after(2000, self._watch)

    def on_close(self):
        if self.policy_dirty and not messagebox.askyesno("方針が保存されていません", "保存せずに閉じますか？"):
            return
        if self.replay_proc is not None and not messagebox.askyesno(
                "再生確認の途中です", "再生確認を続けたまま（裏で）閉じますか？"):
            return
        self.video.close()
        self.patch_video.close()
        self.destroy()


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    App(argv[0] if argv else default_workspace()).mainloop()


if __name__ == "__main__":
    main()
