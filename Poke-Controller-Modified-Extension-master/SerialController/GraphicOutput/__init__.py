"""両側の枠に、Commands の出力を図で出す（2026-12-23・台帳 F183）。使い方は README.md。

ユーザー「両側でグラフィカルな画面を用意し、コマンドなどの出力に応じて再度画面にグラフィカルな表示などを
行えること」。model.py が出力を読み（Tk に触らない）、view.py が Canvas に描く。
"""
from .feed import CommandFeed
from .model import GraphicModel
from .view import GraphicView, panel_photo

MAIN, COMPANION = "main", "2"
PANES = {MAIN: "主画面", COMPANION: "副画面"}
PARTS = ("", "状態", "一致度")


def panel_content(pane, part=""):
    """枠の割り当て（Side panels… と設定・InputSet に残る値）。"""
    return "Graphic: " + PANES[pane] + (" " + part if part else "")


PANEL_CONTENTS = {panel_content(pane, part): (pane, part) for pane in PANES for part in PARTS}


def both_sides_layout(companion_open):
    """「両側に図」の並び: 副画面があれば左に主画面・右に副画面、無ければ左に状態・右に一致度。"""
    if companion_open:
        return {"left_top": panel_content(MAIN), "right_top": panel_content(COMPANION)}
    return {"left_top": panel_content(MAIN, "状態"), "right_top": panel_content(MAIN, "一致度")}
