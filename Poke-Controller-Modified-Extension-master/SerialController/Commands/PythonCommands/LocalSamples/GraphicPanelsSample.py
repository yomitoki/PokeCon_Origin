#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""両側の枠に図を出す例。映像の上の「両側に図」を入れてから Start を押します。

図の種類と書き方の一覧は SerialController/GraphicOutput/README.md にあります。
"""

import math

from Commands.PythonCommandBase import ImageProcPythonCommand


class GraphicPanelsSample(ImageProcPythonCommand):
    NAME = "Local: 両側の図 サンプル"

    def __init__(self, cam, gui=None):
        super().__init__(cam, gui)

    def do(self):
        caught = {"通常": 0, "色違い": 0}
        for count in range(1, 61):
            # print などの出力は、何も足さなくても図になります。
            print("状態: {}".format(("探索中", "戦闘中", "捕獲")[count // 4 % 3]))
            print("timechangemiss_count::{}/60".format(count))
            print("{}回目の挑戦".format(count))

            # 自分で図を選ぶ時は show_graphic(名前, 値)。値の形で図の種類が決まります。
            caught["色違い" if count % 8 == 0 else "通常"] += 1
            self.show_graphic("捕獲数", count, unit="匹")                            # 数値
            self.show_graphic("ゾーン8", (count % 7, 6))                             # 進み具合
            self.show_graphic("内訳", caught, unit="匹")                             # 棒
            self.show_graphic("HP", 0.5 + 0.5 * math.sin(count / 5), kind="line")   # 折れ線（1点ずつ足す）
            self.show_graphic("手持ち", [["名前", "Lv"], ["ピカチュウ", count]])      # 表
            if count % 10 == 1:
                self.show_graphic("今の画面", self.camera.readFrame())               # 画像
            self.wait(0.5)
