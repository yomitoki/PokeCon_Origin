#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations
from typing import TYPE_CHECKING

from Commands import CommandBase

if TYPE_CHECKING:
    from Window import PokeControllerApp
    from Commands.Sender import Sender


# MCU command
class McuCommand(CommandBase.Command):
    def __init__(self, sync_name: str):
        super(McuCommand, self).__init__()
        self.sync_name = sync_name
        self.postProcess = None

    def start(self, ser: Sender, postProcess: PokeControllerApp.stopPlayPost):
        if getattr(ser, "_manual_override", False):
            # 送信は手動操作が終わるまで待つ。ここは画面の処理の中なので、離す操作も届かず固まったままになる（2026-12-24 F211）。
            self.show_output("Analysis", text="手動操作（ボタンを押したまま・操作記録）の間は、"
                                              "マイコンの Commands を開始できません。終えてから Start を押してください。")
            postProcess()
            return
        self._begin_graphics()
        ser.writeRow(self.sync_name)
        self.isRunning = True
        self.postProcess = postProcess

    def end(self, ser: Sender):
        ser.writeRow("end")
        self.isRunning = False
        if self.postProcess:
            self.postProcess()
