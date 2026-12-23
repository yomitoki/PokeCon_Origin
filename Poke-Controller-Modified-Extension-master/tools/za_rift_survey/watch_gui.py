# -*- coding: utf-8 -*-
"""手で行く地点の一覧の画面（F105）。

    .venv314\\Scripts\\python.exe tools\\za_rift_survey\\watch_gui.py

一覧（Template/ZA_Template/rift_map/watch_rifts.json）の地点ごとに、場所の分かる画像・届かない理由・近くの移動スポットを見て、
「出たら止める」のチェック・動画の紐づけ・メモを変える。変えるたびに一覧へ書く（書きかけを読まれないよう、別の名前に書いてから置き換える）。
手で行けたら「動画を紐づける」で動画（ファイルか URL）を選ぶ。紐づけるとチェックが外れ、案内のコマンドはその地点では止まらない。
地図でカーソルを合わせて止まるのは、案内のコマンド（ZA_異次元ひずみ_手で行く地点の案内）だけ。固定移動のコマンドと巡回（fixed_tour）は、
この一覧を使わず、止まらない。登録データに入った地点（調査で届いた地点）では止まらない。
"""
import base64
import os
import subprocess
import sys
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

import cv2

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (REPO / "SerialController", REPO):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from Commands.PythonCommands.Pokemon_Template.ZA import RiftWatch     # noqa: E402

IMAGE_BOX = (960, 540)                   # 画像を出す大きさ（これより大きい画像は縮める）
COLUMNS = (("id", "番号", 50), ("stop", "出たら止める", 90), ("group", "区分", 90), ("near", "近くの移動スポット", 260), ("video", "動画", 120))


def picture(path, box=IMAGE_BOX):
    """画像を画面に出せる形（PNG のデータ）にする。読めなければ None。"""
    image = cv2.imread(str(path)) if path and os.path.exists(str(path)) else None
    if image is None:
        return None
    scale = min(box[0] / image.shape[1], box[1] / image.shape[0], 1.0)
    if scale < 1.0:
        image = cv2.resize(image, (int(image.shape[1] * scale), int(image.shape[0] * scale)), interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".png", image)
    return base64.b64encode(data.tobytes()) if ok else None


def open_outside(target):
    """動画・画像を、いつも使うアプリで開く（URL はブラウザー）。"""
    if not target:
        return False
    if target.startswith(("http://", "https://")):
        return webbrowser.open(target)
    if not os.path.exists(target):
        return False
    if hasattr(os, "startfile"):
        os.startfile(target)                                        # noqa: S606（Windows）
    else:
        subprocess.Popen(["xdg-open", target])
    return True


class WatchApp:
    """一覧の画面。path は一覧のファイル（無ければ既定の場所）。"""

    def __init__(self, root, path=None):
        self.root, self.path = root, str(path or RiftWatch.watch_path())
        self.folder = os.path.dirname(self.path)
        self.data, self.photo, self.current = {"points": []}, None, None
        root.title("手で行く地点（異次元ひずみ）")
        top = ttk.Frame(root, padding=6)
        top.pack(fill="both", expand=True)
        left = ttk.Frame(top)
        left.pack(side="left", fill="y")
        self.summary = ttk.Label(left, text="")
        self.summary.pack(anchor="w")
        self.tree = ttk.Treeview(left, columns=[c[0] for c in COLUMNS], show="headings", height=28, selectmode="browse")
        for key, title, width in COLUMNS:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w" if key in ("near", "group", "video") else "center")
        self.tree.pack(fill="y", expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda event: self.select())
        ttk.Button(left, text="読み直す", command=self.reload).pack(anchor="w", pady=4)
        right = ttk.Frame(top, padding=(8, 0))
        right.pack(side="left", fill="both", expand=True)
        self.title = ttk.Label(right, text="", font=("Meiryo UI", 14, "bold"))
        self.title.pack(anchor="w")
        self.image = ttk.Label(right)
        self.image.pack(anchor="w")
        self.detail = ttk.Label(right, text="", justify="left", wraplength=IMAGE_BOX[0])
        self.detail.pack(anchor="w", pady=4)
        row = ttk.Frame(right)
        row.pack(anchor="w", pady=2)
        self.stop = tk.BooleanVar(value=False)
        self.stop_box = ttk.Checkbutton(row, text="出たら止める（地図でカーソルを合わせる）", variable=self.stop, command=self.toggle)
        self.stop_box.pack(side="left")
        row = ttk.Frame(right)
        row.pack(anchor="w", pady=2)
        ttk.Button(row, text="動画ファイルを紐づける…", command=self.pick_video).pack(side="left")
        ttk.Button(row, text="URL を紐づける…", command=self.ask_url).pack(side="left", padx=4)
        ttk.Button(row, text="動画を開く", command=lambda: self.open_current("video")).pack(side="left", padx=4)
        ttk.Button(row, text="紐づけを外す", command=self.unlink).pack(side="left", padx=4)
        ttk.Button(row, text="画像を開く", command=lambda: self.open_current("image")).pack(side="left", padx=4)
        row = ttk.Frame(right)
        row.pack(anchor="w", fill="x", pady=2)
        ttk.Label(row, text="メモ").pack(side="left")
        self.note = tk.StringVar(value="")
        entry = ttk.Entry(row, textvariable=self.note, width=90)
        entry.pack(side="left", padx=4)
        entry.bind("<FocusOut>", lambda event: self.keep_note())
        entry.bind("<Return>", lambda event: self.keep_note())
        self.reload()

    # ------------------------------------------------------------ 一覧
    def reload(self):
        data, why = RiftWatch.read(self.path)
        if data is None:
            self.data = {"points": []}
            self.summary.config(text=why)
        else:
            self.data = data
        self.fill()

    def fill(self):
        keep = self.current
        self.tree.delete(*self.tree.get_children())
        twice = []
        for point in self.data["points"]:
            if self.tree.exists(str(point["id"])):                  # 同じ番号が2つある時は、先の方だけ出す（画面が開かなくならないよう）
                twice.append(point["id"])
                continue
            self.tree.insert("", "end", iid=str(point["id"]), values=self.values(point))
        stop = sum(1 for p in self.data["points"] if p.get("stop") is True)
        done = sum(1 for p in self.data["points"] if p.get("video"))
        if self.data["points"]:
            self.summary.config(text="{} か所（出たら止める {}・動画あり {}）{}".format(
                len(self.data["points"]), stop, done, "　番号が重なっている: {}（後の方は出さない）".format(sorted(set(twice))) if twice else ""))
        if keep is not None and self.tree.exists(str(keep)):
            self.tree.selection_set(str(keep))
        elif self.data["points"]:
            self.tree.selection_set(str(self.data["points"][0]["id"]))

    @staticmethod
    def values(point):
        return ("#{}".format(point["id"]), "✓" if point.get("stop") is True else "", point.get("group") or "",
                point.get("near") or "", "あり" if point.get("video") else "")

    def point(self):
        return next((p for p in self.data["points"] if p["id"] == self.current), None)

    def select(self):
        chosen = self.tree.selection()
        if not chosen:
            return
        self.current = int(chosen[0])
        point = self.point()
        if point is None:
            return
        self.title.config(text="#{}  ({:.0f}, {:.0f})  {}".format(point["id"], point["x"], point["y"], point.get("group") or ""))
        lines = ["届かない理由: {}".format(point.get("why") or "（無し）"), "近くの移動スポット: {}".format(point.get("near") or "（無し）")]
        if point.get("video"):
            lines.append("動画: {}（{}）".format(point["video"], point.get("done") or ""))
        self.detail.config(text="\n".join(lines))
        data = picture(os.path.join(self.folder, point.get("image") or ""))
        self.photo = tk.PhotoImage(data=data) if data else None
        self.image.config(image=self.photo if self.photo else "", text="" if self.photo else "（画像が無い）")
        self.stop.set(point.get("stop") is True)
        self.note.set(point.get("note") or "")

    def write(self):
        """一覧へ書く。書けない時（使われている など）は知らせて、画面は前の状態に戻す。"""
        try:
            RiftWatch.save(self.data, self.path)
        except OSError as exc:
            messagebox.showerror("書けない", "一覧に書けませんでした: {}".format(exc))
            self.reload()
            self.select()
            return False
        if self.current is not None and self.tree.exists(str(self.current)):
            self.tree.item(str(self.current), values=self.values(self.point()))
        self.fill()
        return True

    # ------------------------------------------------------------ 変える
    def toggle(self):
        point = self.point()
        if point is not None:
            RiftWatch.set_stop(point, self.stop.get())
            self.write()

    def link(self, video):
        """動画を紐づける（チェックが外れる）。"""
        point = self.point()
        if point is not None and RiftWatch.link_video(point, video):
            self.write()
            self.select()
            return True
        return False

    def pick_video(self):
        path = filedialog.askopenfilename(title="動画を選ぶ", filetypes=(("動画", "*.mp4 *.mkv *.mov *.avi *.webm"), ("すべて", "*.*")))
        if path:
            self.link(os.path.normpath(path))

    def ask_url(self):
        url = simpledialog.askstring("URL を紐づける", "動画の URL（YouTube など）", parent=self.root)
        if url:
            self.link(url)

    def unlink(self):
        point = self.point()
        if point is not None and point.get("video"):
            RiftWatch.unlink_video(point)
            self.write()
            self.select()

    def keep_note(self):
        point = self.point()
        if point is not None and (point.get("note") or "") != self.note.get():
            point["note"] = self.note.get()
            self.write()

    def open_current(self, key):
        point = self.point()
        if point is None:
            return
        target = point.get(key) or ""
        if key == "image" and target:
            target = os.path.join(self.folder, target)
        if not open_outside(target):
            messagebox.showinfo("開けない", "開けませんでした: {}".format(target or "（紐づいていない）"))


def main():
    root = tk.Tk()
    WatchApp(root, sys.argv[1] if len(sys.argv) > 1 else None)
    root.mainloop()


if __name__ == "__main__":
    main()
