"""Debounced, display-only fitting for the Origin preview.

2026-11-03 ユーザー指示「プレビューの自動フィットはデフォルトで外す。一度合わせたら微調整しないこと」:
- チェック「表示をウィンドウに合わせる」は既定で外す。保存値は新しいキー preview_auto_follow（既定 False）で、
  以前の preview_auto_fit = True は引き継がない。
- 合わせるのは、起動直後・チェックを入れたとき・副画面の開閉のときの 1 回だけ（fit_once）。
- チェックが入っていても、ウィンドウの大きさが FOLLOW_MIN_DELTA px 以上変わったときだけ合わせ直す。
  1〜2 px の揺れ（表示を変えると枠が変わって <Configure> がまた来る）では合わせ直さない
  （2026-11-03 の出力に「Show size set to 769 x 432 / 770 x 433 / 771 x 433」が繰り返し出ていた）。
"""
import tkinter as tk
from tkinter import ttk

from CaptureGeometry import capture_frame_size, fit_preview_size

FOLLOW_MIN_DELTA = 32   # px: これ未満のウィンドウの大きさの変化では合わせ直さない
SIZE_MIN_DELTA = 8      # px: 合わせ直すとき、計算した表示サイズとの差がこれ未満なら変えない


class PreviewSizing:
    def __init__(self, app):
        self.app = app
        self.pending = None
        self.pending_force = False
        self.fitted_window = None   # 最後に合わせたときのウィンドウの (幅, 高さ)
        self.enabled = tk.BooleanVar(
            master=app.root, value=bool(getattr(app.settings, "preview_auto_follow", False)))
        self.label = tk.StringVar(master=app.root)
        controls = ttk.Frame(app.camera_f)
        controls.grid(row=10, column=0, sticky="ew", padx=5, pady=4)
        ttk.Checkbutton(controls, text="表示をウィンドウに合わせる（取得解像度は固定）",
                        variable=self.enabled, command=self.on_toggle).pack(side="left")
        ttk.Label(controls, textvariable=self.label).pack(side="left", padx=12)
        app.root.bind("<Configure>", self.on_configure, add="+")
        app.camera_lf.bind("<Configure>", self.on_configure, add="+")
        self.fit_once()

    def on_toggle(self):
        if self.enabled.get():
            self.fit_once()

    def on_configure(self, event):
        if event.widget not in (self.app.root, self.app.camera_lf) or not self.enabled.get():
            return
        size = (self.app.root.winfo_width(), self.app.root.winfo_height())
        if self.fitted_window is not None and all(
                abs(now - before) < FOLLOW_MIN_DELTA for now, before in zip(size, self.fitted_window)):
            return
        self.schedule()

    def schedule(self, force=False):
        """force=True は 1 回だけ必ず合わせる（起動直後・チェックを入れたとき・副画面の開閉）。"""
        self.pending_force = self.pending_force or force
        if self.pending is not None:
            self.app.root.after_cancel(self.pending)
        self.pending = self.app.root.after(120, self.fit)

    def fit_once(self):
        self.schedule(force=True)

    def fit(self):
        self.pending = None
        force, self.pending_force = self.pending_force, False
        app = self.app
        source = capture_frame_size(app.camera)
        if (force or self.enabled.get()) and app.root.winfo_width() > 100:
            # Leave room for the existing scrollable operation tabs. The
            # preview is the only image being resized, never Camera or AVI.
            controls_height = min(330, max(240, app.controller_nb.winfo_reqheight()))
            header_height = app.main_panel_header_f.winfo_reqheight()
            available = (max(160, app.camera_lf.winfo_width() - 16),
                         max(90, app.root.winfo_height() - controls_height - header_height - 60))
            companion = getattr(app, "companion_pane", None)
            if companion is not None:
                available = (max(160, (available[0] - 16) // 2), available[1])
            target = fit_preview_size(source, available)
            current = tuple(app.preview.show_size)
            if target != current and (force or any(
                    abs(a - b) >= SIZE_MIN_DELTA for a, b in zip(target, current))):
                app.preview.setShowsize(target[1], target[0])
                app.changeAreaSize()
            if companion is not None:
                companion.fit((app.preview.show_size[0], available[1]))
            self.fitted_window = (app.root.winfo_width(), app.root.winfo_height())
        elif force:
            # 起動直後でウィンドウがまだ小さい: 次の機会に 1 回だけ合わせる
            self.pending_force = True
            self.pending = app.root.after(250, self.fit)
        self.label.set("取得 {}×{} / 表示 {}×{}".format(
            *source, *app.preview.show_size))

    def manual_size(self, width, height):
        self.enabled.set(False)
        self.app.preview.setShowsize(height, width)
        self.app.changeAreaSize()
        self.fit()
