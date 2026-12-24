"""A second, lightweight capture/Commands pane in the existing Tk process."""
import copy
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

from Camera import Camera
from CaptureGeometry import capture_frame_size, fit_preview_size
from Commands.PythonCommandBase import ImageProcPythonCommand
from Commands.Sender import Sender
from Commands.Keys import KeyPress, SendFormat, controller_3ds_mode, normalize_serial_data_format_name
from GraphicOutput import COMPANION as GRAPHIC_COMPANION, CommandFeed, GraphicView
from GuiAssets import CaptureArea, ControllerGUI
from InputSetRuntimeRegistry import canonical_device_key
from ManualInputTarget import (COMPANION as MANUAL_INPUT_COMPANION, MAIN as MANUAL_INPUT_MAIN,
                               LABELS as MANUAL_INPUT_LABELS, NEUTRAL_MESSAGE, TOGGLE_TEXT,
                               BOTH_COMPLETE_TEXT, BOTH_TOGGLE_TEXT,
                               operation_badge, operation_state)
from OperationCaptureSession import OperationCaptureSession, finalize_operation_session_isolated
from PaneCommandLoader import PaneCommandLoader
import PaneLogRouting
from Recording import CaptureRecorder
from WindowsAudioIdentity import usb_connection_token

PANE_LOG = PaneLogRouting.COMPANION_PANE
LOG_KEEP_LINES = 3000
GRAPHIC_HEIGHT = 170   # px: ログの所に図を出す時の高さ
FIRST_SIZE = 480, 270   # px: 開いた直後の映像の大きさ。すぐ後に、画面に1回合わせる
OPERATION_FPS = 30
# 2026-12-19 F159: Command の実行中に再接続するとき、ポートを差し替える前に Command の送信（1パケット）の
# 終わりを待つ上限（秒）。抜けたポートへの書き込みで止まっていても、この後は差し替える。
RECONNECT_SEND_LOCK_TIMEOUT = 2.0
# 差し替えの直前に、Sender を通さずポートへ直接書き始めた1パケット（ZA_story の sendCommand）を待つ秒数。
RECONNECT_DIRECT_WRITE_GRACE = 0.2
# 抜けた機器のポートを閉じるのが戻らない時に、待つ上限（秒）。この後は閉じ終わりを待たずに開き直す。
RECONNECT_CLOSE_TIMEOUT = 2.0
# ボタン・ハット・両スティック・タッチを中立にした形（再接続の後に送る中立の元。写してから送るので変えない）。
NEUTRAL_SEND_FORMAT = SendFormat()
# 開いた直後のポートへの送り直し・中立の書き込みを待つ上限（秒）。書き込みが戻らなくても（pyserial の
# write_timeout は既定で無し）、再接続・接続は終わって busy が戻る（順番の鍵と送信の鍵の待ち 各2秒より長く）。
RECONNECT_SEND_TIMEOUT = 5.0


def drop_serial_write(data):
    """差し替えた古いポートへの書き込みを、送らずに捨てる（2026-12-19 F159）。"""
    try:
        return len(data)
    except TypeError:
        return 0


class PortBeingReopened(object):
    """再接続の間（と開けなかった後）に Sender.ser に置くポート（2026-12-19 F159）。

    Command の実行中に再接続するので、閉じたポートや None を Command に見せない。
    書いても何も送らず、例外にもしない（開き直すまでのボタンは Switch に届かない。USB が
    抜けている間と同じ）。Sender.isOpened() は False になるので、副画面の Start は断られる。
    送らなかったことは、最初の1回だけ（Command の）ログに出す。
    """
    is_open = False

    def __init__(self, port=""):
        self.port = port
        self._noted = False

    def isOpen(self):
        return False

    def write(self, data):
        if not self._noted:
            self._noted = True
            print("[副画面] シリアルを開き直している（または開けなかった）ため、ボタンを送っていません: {}"
                  .format(self.port))
        try:
            return len(data)
        except TypeError:
            return 0

    def read(self, size=1):
        return b""

    def flush(self):
        pass

    def reset_input_buffer(self):
        pass

    def reset_output_buffer(self):
        pass

    def close(self):
        pass


class PortKeptDuringReconnect(object):
    """Command の実行中の再接続で、映像を開き直す間だけ Sender.ser に置く（2026-12-19 F159）。

    書き込みは今のポートへそのまま送る（この数秒の間も、Command のボタンは Switch に届く）。
    isOpen() は False を返すので、Sender.isOpened() も False になり、この間のブリッジの入力
    （press/hold --pause-command）・副画面の Start は「シリアル未接続」で断られる（再接続の途中で
    通ったブリッジの入力が、開き直しで途中から切られて、ブリッジの記録と Switch の状態がずれない）。
    今のポートが抜けた機器の古いハンドル（isOpen は True のまま、書くと SerialException）でも、
    書き込みの例外は Command に返さない（ZA_story の sendCommand は例外を受け止めないので、Command が
    止まる）。届かないことは、抜けている間と同じ。最初の1回だけログに出す。
    映像を開けずに失敗した後も、次の「再接続」まで置いたままにする（未接続の間はブリッジを断る）。
    """
    is_open = False

    def __init__(self, port_object):
        self.port_object = port_object
        self.port = getattr(port_object, "port", "")
        self._noted = False

    def isOpen(self):
        return False

    def write(self, data):
        try:
            return self.port_object.write(data)
        except OSError as error:   # serial.SerialException は OSError（IOError）の仲間
            if not self._noted:
                self._noted = True
                print("[副画面] 再接続の途中: 今のポートへ書けませんでした（抜けた機器）。"
                      "開き直すまでボタンは届きません: {} ({})".format(self.port, error))
            return 0

    def __getattr__(self, name):
        # read・flush など、ほかは今のポートへ（port_object が無い時は探さない）。
        if name == "port_object":
            raise AttributeError(name)
        return getattr(self.port_object, name)


def resolve_companion_camera(saved, devices):
    """Never use a stale numeric ID when a saved physical identity is absent."""
    identity = str(saved.get("device_path") or saved.get("device_value") or "").casefold()
    if identity:
        matches = [int(key) for key, value in devices.items()
                   if identity == str(value).casefold() or identity in str(value).casefold()]
        if not matches:
            token = saved.get("usb_connection_token") or usb_connection_token(identity)
            vid, pid = str(saved.get("vid", "")).casefold(), str(saved.get("pid", "")).casefold()
            if token and vid and pid:
                matches = [int(key) for key, value in devices.items()
                           if usb_connection_token(value) == token
                           and "vid_" + vid in str(value).casefold()
                           and "pid_" + pid in str(value).casefold()]
        if len(matches) != 1:
            raise ValueError("副画面の保存済みカメラを一意に確認できません。InputSetを更新してください。")
        return matches[0]
    raise ValueError("副画面には機器識別情報を保存したInputSetが必要です。")


def list_capture_devices():
    """今つながっているキャプチャ機器を読み直す（2026-11-22。主画面の一覧と選択は変えない）。

    USB を挿し直すと DirectShow の番号がずれるので、再接続では起動時の一覧を使わない。
    読めないときは例外にして、古い番号で別の機器を開かないようにする。
    """
    import clr
    clr.AddReference(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                  "DirectShowLib", "DirectShowLib-2005"))
    from DirectShowLib import DsDevice, FilterCategory  # type: ignore
    return {camera_id: device.Name + " (" + device.DevicePath + ")" for camera_id, device
            in enumerate(DsDevice.GetDevicesOfCat(FilterCategory.VideoInputDevice))}


def bind_companion_command(command, camera, preview, output, text_output, feed=None):
    # Instance attributes isolate the old class defaults. Main Commands can
    # pause/stop or change their output widgets without affecting this pane.
    command.camera = camera
    command.gui = preview
    command.canvas = preview
    command.output = output if feed is None else feed.output
    command.text_output = text_output if feed is None else feed.text_output
    # この画面の図の材料（主画面の図には混ぜない）。
    command.image_detection_event = (lambda *args, **kwargs: None) if feed is None else feed.detection
    command.graphic_model = None if feed is None else feed.model
    command.isPause = False
    command.isGuide = False
    command.isSimilarity = False
    command.isImage = False
    command.cur_command_name = command.NAME
    command.template_path_name = "./Template/"
    for key in ("isWinNotStart", "isWinNotEnd", "isLineNotStart", "isLineNotEnd",
                "isDiscordNotStart", "isDiscordNotEnd"):
        setattr(command, key, False)
    return command


def apply_start_run_config(command, config):
    """Apply a start Step / debug items chosen through the bridge (``start --pane 2 --step``).

    The same ``apply_command_run_options`` the main window's Step 実行設定 uses;
    only the items in ``config["debug"]`` are set, the rest keep the Command's own values.
    """
    from CommandRunOptions import apply_command_run_options
    assignments = apply_command_run_options(command, config)
    if "command_options" in config:
        # 主画面の CommandQuickRun.apply と同じ（SSR3 v2 の「使うデータ」など）。
        options = dict(config.get("command_options") or {})
        command.command_start_options = options
        hook = getattr(command, "apply_command_start_options", None)
        if callable(hook):
            hook(dict(options))
    if "run_mode" in config:
        # 2026-11-23: 副画面の「実行内容」。主画面のタブで開始した時と同じ入口へ渡す（ブリッジの開始には無いキー）。
        mode_hook = getattr(command, "apply_command_run_mode", None)
        if callable(mode_hook):
            # 2026-12-07 F136: 設定の欄のある実行内容は、その欄で選んだ値を主画面のタブと同じく渡す（無ければ {}）
            mode_hook(config["run_mode"], dict(config.get("run_mode_settings") or {}))
    start = config.get("start") or {}
    command._command_start_override_context = {
        "variable": start.get("variable", ""), "state": str(start.get("value", "")),
        "assignments": assignments, "start": start, "end": config.get("end") or {}, "end_seen": False}
    return assignments


def describe_start_run_config(config):
    start = (config or {}).get("start") or {}
    debug = (config or {}).get("debug") or {}
    text = "開始: {} / デバッグ: {}".format(
        start.get("value") or start.get("label") or "Commands既定",
        " ".join("{}={}".format(name, int(bool(value))) for name, value in debug.items()) or "指定なし")
    options = (config or {}).get("command_options") or {}
    if options:
        text += " / " + " ".join("{}={}".format(name, value) for name, value in options.items())
    if (config or {}).get("run_mode"):
        text += " / 実行内容={}".format(config["run_mode"])
        settings = (config or {}).get("run_mode_settings") or {}
        if settings:
            text += "（{}）".format(" ".join("{}={}".format(name, value) for name, value in settings.items()))
    return text


def companion_run_modes(cls):
    """副画面でも選べる実行内容（COMMAND_RUN_MODES のうち "companion": True のもの）。"""
    return [{"key": str(mode["key"]), "label": str(mode.get("label", mode["key"]))}
            for mode in tuple(getattr(cls, "COMMAND_RUN_MODES", ()) or ())
            if isinstance(mode, dict) and mode.get("companion") and mode.get("key")]


def companion_run_mode_panels(cls):
    """副画面の開始の画面に設定の欄を出す実行内容 {key: {"builder", "keep_options"}}（"companion" と "companion_panel" が True で
    builder を持つもの）。その実行内容を選ぶと、主画面のタブ（ストーリーの欄を隠す）と同じく、開始位置・デバッグと COMMAND_START_OPTIONS の
    行を隠す。"companion_options"（keep_options）に書いた key の行だけは残す（SSR3_Story_v3 のトレードは「録画」だけ使う）。

    2026-12-07 F136 ユーザー「設定内容違うのにそれだけでいいんですか？ なぜ同じ画面にしていないのですか？」「直して」: SSR3_Story_v3 の
    トレードは、主画面のタブと同じ設定の欄（使うデータ・版・Switch のユーザー・トレード回数）を副画面の開始の画面にも出す。欄の作り方は
    主画面と同じ builder(parent, host)、開始のときは欄の prepare_start() → (設定, 確かめる文)（CommandQuickRun.capture_mode_before_start と同じ）。
    "companion_panel" の無いもの（ZA_story のレベリング補助機など）は今までどおり名前だけを選ぶ。
    """
    return {str(mode["key"]): {"builder": mode["builder"],
                               "keep_options": tuple(str(key) for key in (mode.get("companion_options") or ()))}
            for mode in tuple(getattr(cls, "COMMAND_RUN_MODES", ()) or ())
            if isinstance(mode, dict) and mode.get("companion") and mode.get("companion_panel")
            and mode.get("key") and callable(mode.get("builder"))}


def companion_start_options(cls):
    """The selected Command's start choices for the companion pane's Start dialog (the class is not constructed).

    2026-11-14 ユーザー「コマンドStart時にデータ選択などの箇所が見当たりませんでした」→「出すようにする」。主画面の
    「開始位置・その他の操作」と同じく、開始位置（ソースから読む locations）・COMMAND_START_OPTIONS（SSR3 v2 の使うデータ・やり直しの上限など）・
    デバッグ項目を返す。どれも無ければ None（画面を出さずに従来どおり開始する）。
    """
    import inspect
    from CommandRunOptions import discover_command_run_options
    options = {}
    try:
        path = inspect.getsourcefile(cls)
        if path and os.path.isfile(path):
            with open(path, "r", encoding="utf-8-sig") as stream:
                options = discover_command_run_options(stream.read(), class_name=cls.__name__) or {}
    except (OSError, SyntaxError, TypeError, ValueError):
        options = {}
    specs = []
    for spec in tuple(getattr(cls, "COMMAND_START_OPTIONS", ()) or ()):
        choices = [(str(value), str(text)) for value, text in spec.get("choices", ())]
        if spec.get("key") and choices:
            # remember: False の項目は前回選んだ値を次の既定にしない（2026-11-28 F058: SSR3 v3 の始める所・終わる所。既定は最後まで）
            specs.append({"key": spec["key"], "label": spec.get("label", spec["key"]), "choices": choices,
                          "default": str(spec.get("default", choices[0][0])), "remember": spec.get("remember", True) is not False})
    result = {"locations": list(options.get("locations") or []),
              "debug_options": [item for item in (options.get("debug_options") or []) if item.get("attribute")],
              "command_options": specs,
              "run_modes": companion_run_modes(cls)}
    panels = companion_run_mode_panels(cls)
    if panels:
        result["run_mode_panels"] = panels      # 2026-12-07 F136: 実行内容ごとの設定の欄（無ければこのキーも無い）
    return result if (result["locations"] or result["debug_options"] or result["command_options"]
                      or result["run_modes"]) else None


START_DEFAULT = "Commands既定"
RUN_MODE_DEFAULT = "通常（開始位置から）"


def companion_start_config(choices, location=None, debug=None, command_options=None, run_mode=None, run_mode_settings=None):
    """The ``command_start_overrides``-style config the pane's Start applies (same keys as the bridge's).

    run_mode_settings: 実行内容の設定の欄で選んだ値（2026-12-07 F136。主画面のタブの prepare_start の値と同じ。欄の無い実行内容は None）。
    """
    config = {"start": copy.deepcopy(location or {}), "end": {},
              "debug": dict(debug or {}), "confirm": False,
              "retry_on_failure": False, "max_retries": 1, "save_delete_user_number": 0,
              "command_options": dict(command_options or {})}
    if (choices or {}).get("run_modes"):
        config["run_mode"] = run_mode      # None は通常の開始
        if run_mode and run_mode_settings is not None:
            config["run_mode_settings"] = copy.deepcopy(run_mode_settings)
    return config


class CompanionStartDialog:
    """副画面の Start で出す開始の画面（開始位置・使うデータなど・デバッグ）。開始なら config、やめたら None。"""

    def __init__(self, parent, name, choices, remembered=None):
        self.result = None
        remembered = remembered or {}
        self.choices = choices
        self.window = tk.Toplevel(parent)
        self.window.title("副画面の開始: " + name)
        self.window.transient(parent)
        self.window.resizable(False, False)
        body = ttk.Frame(self.window, padding=10)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=name, font=("", 10, "bold")).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        row = 1
        # 2026-11-23 ユーザー指定: 副画面でも開始の画面で ZA_story のレベリング補助機を選んで開始する
        self.run_mode = None
        self.run_mode_map = {RUN_MODE_DEFAULT: None}
        for mode in choices.get("run_modes", []):
            self.run_mode_map[mode["label"]] = mode["key"]
        if choices.get("run_modes"):
            saved_mode = remembered.get("run_mode_text")
            self.run_mode = tk.StringVar(self.window, saved_mode if saved_mode in self.run_mode_map else RUN_MODE_DEFAULT)
            ttk.Label(body, text="実行内容").grid(row=row, column=0, sticky="w")
            mode_box = ttk.Combobox(body, textvariable=self.run_mode, state="readonly", width=48,
                                    values=list(self.run_mode_map))
            mode_box.grid(row=row, column=1, sticky="we", pady=2)
            mode_box.bind("<<ComboboxSelected>>", lambda _event: self._sync_run_mode())
            row += 1
        # 2026-12-07 F136 ユーザー「なぜ同じ画面にしていないのですか？」「直して」: 設定の欄を持つ実行内容（SSR3_Story_v3 のトレード）は、
        # 主画面のタブと同じ欄を「実行内容」の下に出す（選んだ実行内容の欄だけ）。
        self.mode_panels = {}
        self.panel_errors = {}
        self.panel_keep = {}           # 実行内容 → 欄と一緒に残すストーリーの行（COMMAND_START_OPTIONS の key）
        self.story_rows = []           # (行の key, [widget]): 欄のある実行内容では隠す（主画面のタブがストーリーの欄を隠すのと同じ）
        if choices.get("run_modes") and choices.get("run_mode_panels"):
            holder = ttk.Frame(body)
            holder.grid(row=row, column=0, columnspan=2, sticky="we", pady=(2, 4))
            for key, panel_spec in choices["run_mode_panels"].items():
                self.panel_keep[key] = tuple(panel_spec.get("keep_options", ()))
                try:
                    self.mode_panels[key] = panel_spec["builder"](holder, self)
                except Exception as error:     # 欄を作れない実行内容は、設定が分からないまま始めない（accept で止める）
                    self.panel_errors[key] = "{}: {}".format(type(error).__name__, error)
            row += 1
        self.mapping = {START_DEFAULT: None}
        for item in choices.get("locations", []):
            self.mapping["{} [{}]".format(item.get("label", item.get("value", "")), item.get("id", ""))] = item
        start_label = ttk.Label(body, text="開始位置")
        start_label.grid(row=row, column=0, sticky="w")
        self.start = tk.StringVar(self.window, remembered.get("start_text") if remembered.get("start_text") in self.mapping else START_DEFAULT)
        self.start_box = ttk.Combobox(body, textvariable=self.start, state="readonly", width=48,
                                      values=list(self.mapping))
        self.start_box.grid(row=row, column=1, sticky="we", pady=2)
        self.story_rows.append(("__start__", [start_label, self.start_box]))
        row += 1
        self.option_vars = {}
        saved = remembered.get("command_options", {})
        for spec in choices.get("command_options", []):
            current = str(saved.get(spec["key"], spec["default"]) if spec.get("remember", True) else spec["default"])
            text = next((label for value, label in spec["choices"] if value == current), spec["choices"][0][1])
            var = tk.StringVar(self.window, text)
            option_label = ttk.Label(body, text=spec["label"])
            option_label.grid(row=row, column=0, sticky="w")
            option_box = ttk.Combobox(body, textvariable=var, state="readonly", width=48,
                                      values=[label for _, label in spec["choices"]])
            option_box.grid(row=row, column=1, sticky="we", pady=2)
            self.story_rows.append((spec["key"], [option_label, option_box]))
            self.option_vars[spec["key"]] = (var, spec["choices"])
            row += 1
        self.debug_vars = {}
        self.debug_checks = []
        saved_debug = remembered.get("debug", {})
        if choices.get("debug_options"):
            frame = ttk.LabelFrame(body, text="デバッグ")
            frame.grid(row=row, column=0, columnspan=2, sticky="we", pady=4)
            self.story_rows.append(("__debug__", [frame]))
            for item in choices["debug_options"]:
                key = item["attribute"]
                var = tk.BooleanVar(self.window, bool(saved_debug.get(key, item.get("default", False))))
                check = ttk.Checkbutton(frame, text=item.get("label", key), variable=var)
                check.pack(anchor="w")
                self.debug_checks.append(check)
                self.debug_vars[key] = var
            row += 1
        ttk.Label(body, text="副画面の Start で出る画面です（Claude Code のブリッジからの開始では出ません）。",
                  wraplength=420).grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 2))
        row += 1
        buttons = ttk.Frame(body)
        buttons.grid(row=row, column=0, columnspan=2, sticky="e", pady=(6, 0))
        ttk.Button(buttons, text="開始", command=self.accept).pack(side="left", padx=3)
        ttk.Button(buttons, text="やめる", command=self.cancel).pack(side="left")
        self.window.protocol("WM_DELETE_WINDOW", self.cancel)
        self.window.bind("<Escape>", lambda _event: self.cancel())
        self._sync_run_mode()

    def run_mode_key(self):
        return self.run_mode_map.get(self.run_mode.get()) if self.run_mode is not None else None

    def _sync_run_mode(self):
        """開始位置とデバッグは通常の開始だけで使う。別の実行内容では押せないようにする。"""
        key = self.run_mode_key()
        special = bool(key)
        self.start_box.configure(state="disabled" if special else "readonly")
        for check in self.debug_checks:
            check.state(["disabled"] if special else ["!disabled"])
        for mode_key, panel in self.mode_panels.items():
            if mode_key == key:
                panel.grid(row=0, column=0, sticky="we")
            else:
                panel.grid_remove()
        # 欄のある実行内容では、使わないストーリーの行（開始位置・使うデータ・始める所など・デバッグ）を隠す。残す行と通常の開始では元に戻す
        # （grid_remove した行は grid() で同じ位置に戻る）。値は隠しても変わらない（その実行内容では使わない）。
        keep = set(self.panel_keep.get(key, ())) if key in self.mode_panels or key in self.panel_errors else None
        for row_key, widgets in self.story_rows:
            for widget in widgets:
                if keep is None or row_key in keep:
                    widget.grid()
                else:
                    widget.grid_remove()

    def values(self):
        options = {key: next((value for value, label in choices if label == var.get()), choices[0][0])
                   for key, (var, choices) in self.option_vars.items()}
        debug = {key: bool(var.get()) for key, var in self.debug_vars.items()}
        return self.mapping.get(self.start.get()), debug, options

    def accept(self):
        location, debug, options = self.values()
        run_mode = self.run_mode_key()
        settings = None
        if run_mode in self.panel_errors:
            self.show_error("「{}」の設定の欄を作れないので開始しません: {}".format(self.run_mode.get(), self.panel_errors[run_mode]))
            return
        panel = self.mode_panels.get(run_mode)
        if panel is not None:
            # 主画面のタブの Start（CommandQuickRun.capture_mode_before_start）と同じ: 欄が設定を確かめて残し、確かめる文を出す。
            # 書けない・やめたときは開始の画面に戻る（開始しない）。
            try:
                settings, message = panel.prepare_start()
            except Exception as error:
                self.show_error(str(error))
                return
            if message and not self.ask_confirm(message):
                return
        self.result = companion_start_config(self.choices, None if run_mode else location,
                                             {} if run_mode else debug, options, run_mode=run_mode,
                                             run_mode_settings=settings)
        self.remembered = {"start_text": self.start.get(), "debug": debug, "command_options": options}
        if self.run_mode is not None:
            self.remembered["run_mode_text"] = self.run_mode.get()
        self.window.destroy()

    def ask_confirm(self, message):
        """設定の欄の確かめる文（トレードはセーブの上書きなど・主画面のタブの開始と同じ文）。はいなら True。"""
        from tkinter import messagebox
        return bool(messagebox.askokcancel("副画面の開始の確認", message, parent=self.window))

    def show_error(self, message):
        from tkinter import messagebox
        messagebox.showerror("副画面の開始", message, parent=self.window)

    def cancel(self):
        self.result = None
        self.window.destroy()

    def show(self):
        self.window.grab_set()
        self.window.focus_set()
        self.window.wait_window()
        return self.result


class CompanionPane:
    def __init__(self, app):
        self.app = app
        self.root = app.root
        self.camera = Camera(60)
        self.sender = Sender(False, if_print=False)
        self.recorder = CaptureRecorder()
        self.recorder.durable_finalization = True
        self.command = None
        self.controllers = []
        self.connected = False
        self.busy = False
        self.closing = False
        # 2026-12-19 F159: 再接続に失敗した後（未接続でも、もう一度「再接続」できる）。
        self._reconnect_retry = False
        # つながった InputSet（「再接続」はこれを開き直す）と、再接続で入力を送り直した Command・
        # その送り直しと Command の終わりの中立の順番を守る鍵。
        self._input_set_name = None
        self._connecting_input_set = None
        self._resent_for = None
        self._resend_lock = threading.Lock()
        self._start_confirm_pending = False
        # This pane runs private copies of its Commands (see PaneCommandLoader):
        # its Reload never re-executes the main window's modules, and the main
        # window's in-place Reload never changes the code running here.
        self.loader = PaneCommandLoader("2")
        self._loading = None
        self._start_after_load = False
        self._load_for_start = False
        self._dialog_after_load = False   # F049: show the start dialog once the copy is loaded
        # A start Step / debug items for the next Start only, set by the Claude Code
        # bridge (start --pane 2 --step ... --confirm); this pane has no start dialog.
        self.start_run_config = None
        self.events = queue.Queue()
        self.device_keys = {}
        self.settings = {}
        self.audio_name = ""
        self.disk_check_at = 0.0
        # 2026-11-18: PCゲームパッド・キーボードの送り先を副画面にしたときのキーボード用。
        self.manual_key_press = KeyPress(self.sender, priority=True)
        # 2026-11-18: 副画面の操作記録（主画面の「操作記録→Commands」と同じ形式の
        # セッション: 入力ログ inputs.jsonl ＋区間録画 → 結合）。録画は通常の副画面録画と別。
        self.operation_recorder = CaptureRecorder()
        self.operation_session = None
        self.operation_accepting = False
        self.operation_pause_image = ""
        self.operation_finalizing = set()
        self._complete_after_pause = False
        # 2026-11-18: この画面の Command の print / ログは主画面の Output に混ぜずここへ。
        self._stdout_lock = threading.Lock()
        self._stdout_pending = []
        self.log_views = []
        self.log_window = None
        # 2026-12-23 F183: この画面の Command の出力を図でも出す（主画面の枠「Graphic: 副画面」と、下のログの所）。
        self.feed = CommandFeed(app.graphic_models[GRAPHIC_COMPANION], self.output, self.text_output)
        self.feed.model.begin()
        self.fit_area = None        # 最後に合わせた範囲 (幅, 高さ)
        PaneLogRouting.register_sink(PANE_LOG, self._queue_stdout)
        self.frame = ttk.LabelFrame(app.camera_lf, text="副画面（最大2画面）")
        self.frame.grid(row=2, column=4, columnspan=3, sticky="n", padx=4)
        self.frame.is_use_left_stick_mouse = tk.BooleanVar(master=self.root, value=False)
        self.frame.is_use_right_stick_mouse = tk.BooleanVar(master=self.root, value=False)
        self.show = tk.BooleanVar(master=self.root, value=True)
        self.name = tk.StringVar(master=self.root)
        self.status = tk.StringVar(master=self.root, value="InputSetを選択して接続")
        self.command_name = tk.StringVar(master=self.root)
        row = ttk.Frame(self.frame)
        row.pack(fill="x")
        self.inputs = ttk.Combobox(row, state="readonly", textvariable=self.name,
                                  values=tuple(app._read_input_sets().get("input_sets", {})), width=22,
                                  postcommand=self.refresh_input_sets)
        self.inputs.pack(side="left", fill="x", expand=True)
        self.connect_button = ttk.Button(row, text="接続", command=self.connect)
        self.connect_button.pack(side="left")
        # 2026-11-22 ユーザー: 副画面にも更新・再接続の操作がほしい。
        self.reconnect_button = ttk.Button(row, text="再接続", command=self.reconnect, state="disabled")
        self.reconnect_button.pack(side="left")
        ttk.Button(row, text="閉じる", command=self.close).pack(side="left")
        self.preview = CaptureArea(self.camera, 60, "Default", self.show,
                                   KeyPress(self.sender, priority=True), self.frame, *FIRST_SIZE)
        self.preview.pack()
        self.preview.set_render_priority_provider(lambda: (False, False, False))
        self.preview.set_resource_multiplier_provider(lambda: 1.0)
        self.preview.set_capture_work_provider(
            lambda: self.recorder.active or self.operation_recorder.active)
        self.preview.set_presentation_listener(self.presented)
        self.commands = ttk.Combobox(self.frame, textvariable=self.command_name,
                                     state="readonly", width=50)
        self.commands.pack(fill="x", pady=3)
        buttons = ttk.Frame(self.frame)
        buttons.pack(fill="x")
        self.start_button = ttk.Button(buttons, text="Start", command=self.start_from_button)
        self.start_button.pack(side="left")
        ttk.Button(buttons, text="Stop", command=self.stop_command).pack(side="left")
        ttk.Button(buttons, text="Pause/再開", command=self.pause_command).pack(side="left")
        ttk.Button(buttons, text="Controller", command=self.controller).pack(side="left")
        self.reload_button = ttk.Button(buttons, text="この画面のCommandsを再読込",
                                        command=self.reload_commands)
        self.reload_button.pack(side="left")
        buttons2 = ttk.Frame(self.frame)
        buttons2.pack(fill="x")
        self.record_button = ttk.Button(buttons2, text="副画面録画", command=self.toggle_recording)
        self.record_button.pack(side="left")
        ttk.Button(buttons2, text="両方スクショ", command=self.capture_both).pack(side="left")
        ttk.Button(buttons2, text="両方録画開始", command=self.record_both).pack(side="left")
        ttk.Button(buttons2, text="両方録画停止", command=self.stop_both).pack(side="left")
        # 2026-11-18: PC操作（ゲームパッド・キーボード）の送り先と、この画面の操作記録。
        target_row = ttk.Frame(self.frame)
        target_row.pack(fill="x", pady=(3, 0))
        self.pc_target_label = tk.Label(target_row, text="", anchor="w", padx=4)
        self.pc_target_label.pack(side="left", fill="x", expand=True)
        self.pc_target_button = ttk.Button(target_row, text="PC操作をこの画面へ",
                                           command=self.toggle_pc_target)
        self.pc_target_button.pack(side="left")
        operation_row = ttk.Frame(self.frame)
        operation_row.pack(fill="x", pady=(2, 0))
        self.operation_badge = tk.Label(operation_row, text="", anchor="w", padx=4)
        self.operation_badge.pack(side="left", fill="x", expand=True)
        self.operation_button = ttk.Button(operation_row, text=TOGGLE_TEXT["none"],
                                           command=self.toggle_operation_capture)
        self.operation_button.pack(side="left")
        self.operation_complete_button = ttk.Button(
            operation_row, text="■ 完了・結合", command=self.complete_operation_capture, state="disabled")
        self.operation_complete_button.pack(side="left")
        # 2026-11-21 ユーザー: 両方撮るときは副画面が開いている前提なので、［両方開始］は
        # この画面の［● 記録開始］の横に置く（主画面・副画面の記録をまとめて操作。保存先は別々）。
        self.both_operation_button = ttk.Button(
            operation_row, text=BOTH_TOGGLE_TEXT["none"], command=self.toggle_both_operation,
            state="disabled")
        self.both_operation_button.pack(side="left")
        self.both_complete_button = ttk.Button(
            operation_row, text=BOTH_COMPLETE_TEXT, command=self.complete_both_operation,
            state="disabled")
        self.both_complete_button.pack(side="left")
        self._indicator_shown = {}
        # Only these two rows are new below the preview; ``fit`` reserves their height.
        self._added_rows = (target_row, operation_row)
        ttk.Label(self.frame, text="主画面を優先。副画面は表示15fps／録画30fps。").pack(anchor="w")
        self.fps_status = tk.StringVar(master=self.root)
        # 2026-11-18: the log buttons share the fps row (no extra height).  The log
        # below shows only this pane's Command output (not in the main Output).
        fps_row = ttk.Frame(self.frame)
        fps_row.pack(fill="x")
        ttk.Label(fps_row, textvariable=self.fps_status).pack(side="left")
        ttk.Button(fps_row, text="ログファイル", command=self.open_log_file).pack(side="right")
        ttk.Button(fps_row, text="ログ別窓", command=self.open_log_window).pack(side="right")
        ttk.Button(fps_row, text="ログ消去", command=self.clear_log).pack(side="right")
        self.show_graphic = tk.BooleanVar(master=self.root, value=False)
        ttk.Checkbutton(fps_row, text="図で表示", variable=self.show_graphic,
                        command=self.toggle_graphic).pack(side="right", padx=3)
        ttk.Label(self.frame, text="副画面の操作は上のCommands／Controller、またはPC操作の送り先を副画面に。",
                  wraplength=470).pack(anchor="w")
        ttk.Label(self.frame, textvariable=self.status, wraplength=470).pack(anchor="w")
        log_body = ttk.Frame(self.frame)
        log_body.pack(fill="x")
        self.log = tk.Text(log_body, height=3, width=55, state="disabled")
        log_scroll = ttk.Scrollbar(log_body, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        log_scroll.pack(side="right", fill="y")
        self.log.pack(side="left", fill="x", expand=True)
        self.log_views.append(self.log)
        self.log_body = log_body
        self.graphic_view = GraphicView(self.frame, self.feed.model, status=lambda: (
            getattr(self.command, "NAME", ""), self.command_running()))
        self.graphic_view.canvas.configure(height=GRAPHIC_HEIGHT)
        app.preview.grid_configure(columnspan=3, sticky="n")
        self.refresh_commands()
        self.preview.startCapture()
        self.poll_id = self.root.after(250, self.poll)

    def toggle_graphic(self):
        """下のログの所に図を出す／ログに戻す（ログは図の間も溜まり続ける）。"""
        shown, hidden = ((self.graphic_view, self.log_body) if self.show_graphic.get()
                         else (self.log_body, self.graphic_view))
        hidden.pack_forget()
        shown.pack(fill="x")
        if self.fit_area is not None:
            self.fit(self.fit_area)

    def first_size(self):
        """映像を、開いた直後の大きさにする（この後の合わせが、開いた時と同じ結果になる）。"""
        self.preview.setShowsize(FIRST_SIZE[1], FIRST_SIZE[0])

    def fit(self, primary_size):
        self.fit_area = primary_size
        # 2026-11-18: keep the long-standing 180px and add only the new PC操作 /
        # 操作記録 rows, so the companion preview keeps its former size otherwise.
        added = 0
        for row in getattr(self, "_added_rows", ()):
            try:
                added += int(row.winfo_reqheight()) + 3
            except (tk.TclError, TypeError, ValueError):
                pass
        if self.show_graphic.get():
            added += max(0, GRAPHIC_HEIGHT - self.log.winfo_reqheight())
        reserve = 180 + added
        size = fit_preview_size(capture_frame_size(self.camera),
                                (primary_size[0], max(90, primary_size[1] - reserve)))
        if size != tuple(self.preview.show_size):
            self.preview.setShowsize(size[1], size[0])

    def refresh_commands(self):
        classes = list(self.app.py_classes) + list(self.app.sample_py_classes)
        self.classes = {cls.NAME: cls for cls in classes}
        self.commands.configure(values=tuple(self.classes))

    def refresh_input_sets(self):
        """InputSet の一覧を開く直前に読み直す（副画面を開いた後に保存したものも選べるように）。"""
        try:
            self.inputs.configure(values=tuple(self.app._read_input_sets().get("input_sets", {})))
        except Exception as error:
            self.status.set("InputSetの一覧を読めません: " + str(error))

    def _connection_plan(self, devices=None, input_set=None):
        """InputSet と今の機器を照合して、開く内容を返す（機器にも画面の状態にも触らない）。

        ``devices`` は再接続で読み直したカメラ一覧。省略時は主画面の一覧を使う。
        ``input_set`` は再接続で開き直す InputSet の名前（2026-12-19 F159）。省略時はコンボの名前。
        """
        name = input_set or self.name.get()
        saved = copy.deepcopy(self.app._read_input_sets()["input_sets"][name])
        camera = saved.get("camera", {})
        if camera.get("source_type", "Capture device") != "Capture device":
            raise ValueError("副画面はキャプチャ機器のInputSetを選択してください。")
        if devices is None:
            camera_id = resolve_companion_camera(camera, self.app.camera_dic or {})
            camera_key = self.app._camera_usage_key(camera_id=camera_id, source_type="Capture device")
        else:
            camera_id = resolve_companion_camera(camera, devices)
            camera_key = canonical_device_key("camera", devices[camera_id])
        serial = saved.get("serial", {})
        port = str(serial.get("port", "")) if serial.get("enabled", False) else ""
        serial_key = canonical_device_key("serial", port) if port else ""
        for kind, key in (("camera", camera_key), ("serial", serial_key)):
            own = self.app._camera_usage_key() if kind == "camera" else self.app._serial_usage_key()
            if key and (key == own or self.app._device_conflicts(kind, key)):
                raise ValueError("副画面の{}は他の画面で使用中です。".format(kind))
        if port:
            from serial.tools import list_ports
            matches = [p for p in list_ports.comports() if p.device.casefold() == port.casefold()]
            if len(matches) != 1:
                raise ValueError("副画面のシリアル接続が見つかりません: " + port)
            for key in ("vid", "pid", "serial_number"):
                if serial.get(key) not in (None, "") and serial[key] != getattr(matches[0], key):
                    raise ValueError("副画面のシリアル機器識別情報が一致しません。")
        audio = saved.get("audio", {})
        audio_name = (self.app._resolve_audio_name(
            audio.get("device_name", ""), audio.get("normalized_name", ""), audio,
            camera.get("device_path", "")) or "") if audio.get("enabled", True) else ""
        if audio.get("enabled", True) and audio.get("device_name") and not audio_name:
            raise ValueError("副画面の保存済み音声入力を確認できません。InputSetを更新してください。")
        audio_key = self.app._audio_usage_key(audio_name) if audio_name else ""
        if audio_key and (audio_key == self.app._audio_usage_key()
                          or self.app._device_conflicts("audio", audio_key)):
            raise ValueError("副画面の音声入力は他の画面で使用中です。")
        return {"settings": saved, "camera_id": camera_id, "port": port,
                "baud_rate": int(serial.get("baud_rate", 9600)), "audio_name": audio_name,
                "data_format": normalize_serial_data_format_name(serial.get("data_format", "Default")),
                "device_keys": {"camera": camera_key, "serial": serial_key, "audio": audio_key},
                "input_set": name}

    def _apply_connection_plan(self, plan):
        self.settings = plan["settings"]
        self.audio_name = plan["audio_name"]
        self.sender.serial_data_format_name = plan["data_format"]
        self.device_keys = plan["device_keys"]
        self._connecting_input_set = plan.get("input_set") or self.name.get()
        for kind, key in self.device_keys.items():
            self.app._publish_device_usage(kind + "_secondary", key, self._connecting_input_set)

    def _close_serial(self):
        """閉じられないポート（USB が抜けた等）でも、接続の後始末を止めない。

        2026-12-19 F159: Command の実行中も閉じる。
        - 送信の鍵の中で Sender.ser を PortBeingReopened に差し替える（Sender を通す書き込みの途中
          では差し替えない）。差し替えた後の書き込みは、古いポートへ行かない。
        - 差し替えの時に、古いポートの write も「送らずに捨てる」に替える。差し替えの前にポートを
          読んだ直接書き込み（ZA_story の sendCommand）が、閉じた後に書いても例外にならない。
        - 鍵の外で RECONNECT_DIRECT_WRITE_GRACE 待ってから古いポートを閉じる（差し替えの時に古いポートの
          write の中にいた1パケットを、閉じて途中で切らない）。
        - 閉じるのが戻らなくても（抜けた機器のドライバー）、待ちは RECONNECT_CLOSE_TIMEOUT まで。
          鍵を持たずに閉じるので、その間も Command のボタンは止まらない。
        - 閉じ済み（シリアルの失敗の後の PortBeingReopened）でも、手動の割り込みは外す（残ると、後で
          始めた Command の Sender を通す送信が待ち続ける）。
        """
        if self.sender.ser is None or isinstance(self.sender.ser, PortBeingReopened):
            try:
                self.sender.end_manual_override()
            except Exception:
                pass
            return
        port = self._with_send_lock(self._detach_port)
        if port is None:
            return
        time.sleep(RECONNECT_DIRECT_WRITE_GRACE)
        try:
            self.sender.end_manual_override()
        except Exception:
            pass
        closer = threading.Thread(target=self._close_port_quietly, args=(port,),
                                  daemon=True, name="CompanionSerialClose")
        closer.start()
        closer.join(RECONNECT_CLOSE_TIMEOUT)

    def _detach_port(self):
        """Sender.ser を PortBeingReopened に差し替えて、元のポートを返す（送信の鍵の中で呼ぶ）。

        元のポートへの書き込みは、ここから先は送らずに捨てる（drop_serial_write）。差し替えの前に
        ポートを読んだ直接書き込みが、猶予の時間を過ぎて閉じたポートへ書いても例外にならない。
        """
        port = self.sender.ser
        if port is None or isinstance(port, PortBeingReopened):
            return None
        if isinstance(port, PortKeptDuringReconnect):
            port = port.port_object   # 映像を開き直す間の素通し。素通しへの書き込みも下で捨てる形になる
        self.sender.ser = PortBeingReopened(getattr(port, "port", ""))
        try:
            port.write = drop_serial_write
        except Exception:
            pass
        return port

    def _keep_port_during_reconnect(self):
        """Command の実行中の再接続で、今のポートを素通しに替える。替えたら True。

        素通しへの差し替えは、書き込みの途中でも構わない（途中の書き込みは元のポートへ、その後の
        書き込みも素通しから同じポートへ届く）ので、送信の鍵が無くてもよい（Tk の上でも呼べる）。
        """
        port = self.sender.ser
        if port is None or isinstance(port, (PortBeingReopened, PortKeptDuringReconnect)):
            return False
        self.sender.ser = PortKeptDuringReconnect(port)
        return True

    def _restore_kept_port(self):
        """機器の照合で再接続を断った時（今の接続はそのまま）・InputSet にシリアルが無い時に、素通しを元のポートに戻す。"""
        port = self.sender.ser
        if isinstance(port, PortKeptDuringReconnect):
            self.sender.ser = port.port_object

    @staticmethod
    def _close_port_quietly(port):
        try:
            port.close()
        except Exception:
            pass

    def _with_send_lock(self, action):
        """``action`` を Sender の送信の鍵を持って行う（2026-12-19 F159）。

        Command は同じ Sender で書くので、書き込みの途中でポートを差し替えない。抜けたポートへの
        書き込みで止まっていれば、待ちは RECONNECT_SEND_LOCK_TIMEOUT まで。
        """
        lock = getattr(self.sender, "write_lock", None)
        acquired = bool(lock is not None and lock.acquire(timeout=RECONNECT_SEND_LOCK_TIMEOUT))
        try:
            return action()
        finally:
            if acquired:
                lock.release()

    def _resend_guard(self):
        """送り直しと、Command の終わりの中立の順番を守る鍵（2026-12-19 F159）。"""
        lock = self.__dict__.get("_resend_lock")
        if lock is None:
            lock = self.__dict__.setdefault("_resend_lock", threading.Lock())
        return lock

    def _send_state(self, fmt, format_name=None):
        """``fmt``（SendFormat）の写しを、両スティックの値も入れて送る（2026-12-19 F159）。送れたら True。

        Default 形式の convert2str は、スティックの変化の旗が立っている時しかスティックの値を入れず、
        送ると旗を下ろす。Command の keys.format をそのまま送ると、スティックが届かず（Switch は前回の
        傾きのまま）、Command がまだ送っていない変化の旗も下ろしてしまう。写しに両方の旗を立てて送り、
        ``fmt`` は変えない。

        - 写しは送信の鍵の中で取る。Command がその間に送った新しい入力より後に、古い写しを送らない
          （鍵を待つ間に Command が「離す」を送っても、写しはその後の状態になる）。
        - 送信の鍵を待つのは RECONNECT_SEND_LOCK_TIMEOUT まで。Sender の writeRow / writeList は鍵を
          上限なしで待つので、Command の書き込みが抜けたポートで止まって鍵を持ったままだと、再接続ごと
          止まる。待ちきれなければ送らずに False を返す（鍵は RLock なので、取れた時の writeRow は入り直せる）。
        """
        lock = getattr(self.sender, "write_lock", None)
        if lock is not None and not lock.acquire(timeout=RECONNECT_SEND_LOCK_TIMEOUT):
            print("[副画面] 送信の鍵が{}秒空かないため、入力を送りませんでした"
                  "（Command の書き込みが止まっています）".format(RECONNECT_SEND_LOCK_TIMEOUT))
            return False
        try:
            snapshot = copy.copy(fmt)
            snapshot.format = copy.copy(fmt.format)
            snapshot.L_stick_changed = snapshot.R_stick_changed = True
            name = format_name or getattr(self.sender, "serial_data_format_name", None) or "Default"
            mode = controller_3ds_mode(name)
            if mode is not None:
                self.sender.writeList(snapshot.convert2list2(mode=mode), priority=True)
            elif name == "Qingpi":
                self.sender.writeList(snapshot.convert2list(), priority=True)
            else:
                self.sender.writeRow(snapshot.convert2str(), priority=True)
            return True
        finally:
            if lock is not None:
                lock.release()

    def _send_after_reopen(self):
        """開き直したポートへ、動いている Command の今の入力か、中立を送る（2026-12-19 F159）。

        - Command が動いていれば、その今の入力（keys.format。両スティックの値も入れる）を送り直す。
          閉じる直前に古いポートへ「押す」が届き、「離す」が開き直しの間に捨てられても、ハブが抜けて
          「離す」が届かなかった時も、Switch を Command の今の状態に合わせる。
        - Command が動いていない（再接続の途中に終わった・止めた、失敗の後に止めた、初めから止まって
          いる）時は、ボタン・ハット・両スティックを中立に戻す。Command の最後の「離す」（keys.end）は、
          開き直しの間に捨てられていることがある。
        送り直した Command は _resent_for に覚え、その Command が終わった時にも中立を送る
        （_neutral_after_resent_command）。送信の鍵が空かずに送り直せなかった時も覚える（Command の
        最後の「離す」が届いたか分からないので、終わった時の中立は送る）。
        「接続」で開いた時も呼ぶ（Command は動いていないので中立。再接続に失敗した後に「接続」から
        戻した時も、捨てられた「離す」の押したままを残さない）。
        開いた直後のポートへの書き込みが戻らなくても（pyserial の write_timeout は既定で無し）、待つのは
        RECONNECT_SEND_TIMEOUT まで（別スレッドで書く）。再接続・接続は終わって busy が戻る。
        """
        result = []
        writer = threading.Thread(target=lambda: result.append(self._send_after_reopen_now()),
                                  daemon=True, name="CompanionSendAfterReopen")
        writer.start()
        writer.join(RECONNECT_SEND_TIMEOUT)
        if writer.is_alive():
            print("[副画面] 開き直したポートへの書き込みが{}秒戻らないため、待たずに進みます"
                  .format(RECONNECT_SEND_TIMEOUT))
            return ""
        return result[0] if result else ""

    def _send_after_reopen_now(self):
        """_send_after_reopen の中身（送る側のスレッドで呼ぶ）。"""
        guard = self._resend_guard()
        if not guard.acquire(timeout=RECONNECT_SEND_LOCK_TIMEOUT):
            print("[副画面] 前の送り直しが終わらないため、再接続の後の入力を送りませんでした")
            return ""
        try:
            command = self.command
            keys = getattr(command, "keys", None)
            fmt = getattr(keys, "format", None)
            if fmt is not None and self.command_running():
                self._resent_for = command
                sent = self._send_state(fmt, getattr(keys, "serial_data_format_name", None))
                return "resend" if sent else ""
            self._resent_for = None
            return "neutral" if self._send_state(NEUTRAL_SEND_FORMAT) else ""
        except Exception as error:
            print("[副画面] 再接続の後の入力を送れませんでした: {}".format(error))
            return ""
        finally:
            guard.release()

    def _neutral_after_resent_command(self, command):
        """再接続で入力を送り直した Command が終わった時に、中立を送る（2026-12-19 F159）。

        送り直しと Command の最後の「離す」（keys.end）が重なると、送り直しが後に届いて Switch に
        押したままが残り得る。送り直しと同じ鍵で順番を守り、送り直した Command の時だけ送る
        （再接続が無かった Command の終わりは、これまでどおり何も足さない）。
        送り直した Command の command_done より先に次の Command が始まっていれば、その途中へは送らない。
        """
        def send():
            guard = self._resend_guard()
            if not guard.acquire(timeout=RECONNECT_SEND_LOCK_TIMEOUT):
                return
            try:
                if command is None or getattr(self, "_resent_for", None) is not command:
                    return
                self._resent_for = None
                if self.command is not command and self.command_running():
                    return
                try:
                    if self.sender.isOpened():
                        self._send_state(NEUTRAL_SEND_FORMAT)
                except Exception as error:
                    print("[副画面] Command の終わりの中立を送れませんでした: {}".format(error))
            finally:
                guard.release()
        threading.Thread(target=send, daemon=True, name="CompanionNeutralAfterCommand").start()

    def _open_devices(self, plan, release_keys=None):
        """別スレッドで機器を開く。``release_keys`` があれば再接続（_reopen_devices）。"""
        if release_keys is not None:
            threading.Thread(target=self._reopen_devices, args=(plan, release_keys),
                             daemon=True, name="CompanionReconnect").start()
            return

        def open_devices():
            try:
                if not self.camera.openCamera(plan["camera_id"]):
                    raise RuntimeError("副画面の映像を開けませんでした。")
                if plan["port"]:
                    if not self.sender.openSerial(0, plan["port"], plan["baud_rate"]):
                        raise RuntimeError("副画面のシリアルを開けませんでした。")
                    # 2026-12-19 F159: 開いたら中立を送る（再接続に失敗した後に「接続」から戻した時、
                    # Command の最後の「離す」は捨てられているので、押したままを残さない）。
                    self._send_after_reopen()
                self.events.put(("connected", False))
            except Exception as error:
                self.camera.destroy()
                self._close_serial()
                self.events.put(("connect_error", str(error)))
        threading.Thread(target=open_devices, daemon=True, name="CompanionConnect").start()

    def _reopen_devices(self, plan, release_keys):
        """再接続（別スレッド）。

        2026-12-19 F159: 副画面の Command の実行中も行う。
        - Command が止まっている時は、これまでどおりニュートラル→シリアルを閉じる→映像→シリアルを
          開く。開き直す間のブリッジの入力は「シリアル未接続」で断られる（押したままを残さない）。
        - Command の実行中は、映像を先に開き直す（その数秒の間も、Command のボタンは今のポートへ届く）。
          閉じる前のニュートラルは送らず（Command が押したままのボタンを切らない）、シリアルは
          差し替え→閉じる→開くを短く続ける。映像を開き直す間は、今のポートを素通し
          （PortKeptDuringReconnect）に替える。Command のボタンは届いたまま、Sender は「開いていない」と
          答えるので、この間のブリッジの入力（--pause-command）は「シリアル未接続」で断られる。
        - 開いた後は、動いている Command の今の入力（両スティックの値も入れる）か、中立を送る
          （_send_after_reopen）。
        - Command の実行中に失敗した時は、開けた方・触っていない方を残す（映像だけ・シリアルだけの
          不具合で、もう片方を Command から奪わない）。「再接続」はもう一度押せる。
        - 素通しへの差し替えは、機器の照合の前（_continue_reconnect）に済ませてある。ここでも確かめる。
        """
        running = self.command_running()
        stage = "camera"
        try:
            if not running:
                if self.sender.isOpened():
                    # 固まったポートへの書き込みで再接続ごと止まらないよう、待ちは1秒まで。
                    # 閉じると書き込みも取り消される。
                    neutral = threading.Thread(target=release_keys.input, args=([], False),
                                               daemon=True, name="CompanionReconnectNeutral")
                    neutral.start()
                    neutral.join(1.0)
                self._close_serial()
            else:
                self._with_send_lock(self._keep_port_during_reconnect)
            if not self.camera.openCamera(plan["camera_id"]):
                raise RuntimeError("副画面の映像を開けませんでした。")
            stage = "serial"
            if plan["port"]:
                self._close_serial()   # Command の実行中はここで差し替えて閉じる（止まっている時は閉じ済み）
                if not self.sender.openSerial(0, plan["port"], plan["baud_rate"]):
                    raise RuntimeError("副画面のシリアルを開けませんでした。")
                self._send_after_reopen()
            else:
                self._with_send_lock(self._restore_kept_port)
            self.events.put(("connected", True))
        except Exception as error:
            keep = self.command_running()
            if not keep:
                # Command が動いていなければ、これまでどおり両方閉じて「接続」からもやり直せる形にする。
                self.camera.destroy()
                self._close_serial()
            # Command の実行中: 映像を開けなかった時はシリアルに触っていない。今のポートは素通しのまま
            # （ボタンは届いたまま。抜けた機器の古いハンドルでも、直接書き込みの例外で Command を止めない。
            # 未接続の間、ブリッジは断る）。次の「再接続」で閉じて開き直す。シリアルを開けなかった時は、
            # 開き直せた映像を残す（destroy すると Camera の自動の開き直しも取り消される）。シリアルは
            # PortBeingReopened（書いても何も送らない）。
            # 2026-12-19 F159 5回目: 状態欄は、機器の一覧を読み直す「再接続」を勧める（「接続」は PokeCon の
            # 起動時の主画面の一覧で開くので、ハブの抜き差しで番号が変わっていると別の機器を開き得る）。
            self.events.put(("reconnect_failed", (
                "副画面の再接続に失敗しました（{}）。機器を確認して、もう一度「再接続」を押してください: {}".format(
                    "映像" if stage == "camera" else "シリアル", error), keep)))

    def connect(self):
        if self.busy or self.connected or self.closing:
            return
        if self.command_running():
            # 2026-12-19 F159: 再接続に失敗した後（Command は動いたまま）に、別の InputSet（別の
            # Switch）へつながないようにする。同じ機器へは「再接続」で戻す（機器の番号も読み直す）。
            # ブリッジの pane-open --input-set は名前を先に変えてから呼ぶので、名前も戻す。
            self._restore_connected_input_set()
            self.status.set("副画面のCommandsの実行中は「接続」できません。「再接続」を押してください。")
            return
        try:
            plan = self._connection_plan()
            self._apply_connection_plan(plan)
            self.busy = True
            self.connect_button.configure(state="disabled")
            self.inputs.configure(state="disabled")
            self.status.set("副画面を接続しています")
            self._open_devices(plan)
        except Exception as error:
            self.status.set(str(error))

    def _reconnect_blocker(self):
        if self.closing:
            return "副画面を閉じています。"
        # 2026-12-19 F159: 再接続に失敗した後も、もう一度「再接続」できる（_reconnect_retry）。
        if not self.connected and not getattr(self, "_reconnect_retry", False):
            return "副画面はまだ接続していません。InputSetを選んで「接続」を押してください。"
        # 2026-12-19 F159 ユーザー「そもそも副画面の再接続ボタンで復旧できないのが問題です」:
        # Command の実行中も再接続する（主画面の Reload Camera・シリアルの接続と同じ）。USB が抜けて
        # 戻った後に、Command を止めずに映像とシリアルだけ開き直す。Commands の読み込み中・開始の
        # 確認中だけは、開始の前提（接続済み）が変わるので、終わってから。
        if self._start_confirm_pending or self._loading is not None:
            return "副画面のCommandsの読み込み・開始の確認が終わってから再接続してください。"
        if self.recorder.active:
            return "副画面録画を停止してから再接続してください。"
        if self.operation_session is not None or self.operation_recorder.active:
            return "副画面の操作記録を完了・結合してから再接続してください。"
        holds_input = getattr(getattr(self.app, "external_bridge", None), "companion_holds_input", None)
        if callable(holds_input) and holds_input(self):
            return "ブリッジが押したままの入力を離してから再接続してください。"
        if self.command_running() and getattr(self.sender, "_manual_override", False):
            # 2026-12-19 F159: Command の実行中に、ブリッジの press（--pause-command）などの途中。
            # 押し終わるまで companion_holds_input には出ないので、Sender の手動の割り込みで見る。
            # Command が止まっている時は、これまでどおり断らない（閉じる時に割り込みを外す。離し忘れで
            # 残った割り込みで、再接続できなくならないように）。
            return "ブリッジなどの入力の途中です。終わってから再接続してください。"
        return ""

    def _refusal_note(self):
        """再接続を断った時の、今の接続の様子（2026-12-19 F159）。未接続なのに「そのまま」と言わない。"""
        if self.connected:
            return "今の接続はそのままです"
        return "副画面は未接続のままです。機器を確認して、もう一度「再接続」を押してください"

    def _restore_connected_input_set(self):
        """コンボの名前を、つながっていた InputSet に戻して、その名前を返す（2026-12-19 F159）。"""
        pinned = getattr(self, "_input_set_name", None)
        if pinned and self.name.get() != pinned:
            setter = getattr(self.name, "set", None)
            if callable(setter):
                setter(pinned)
        return pinned

    def reconnect(self):
        """今の InputSet で映像とシリアルを開き直す（PokeCon の再起動も副画面の開き直しも不要）。

        機器を確認できるまで今の接続には触らないので、まだ挿し直していないときに
        押しても何も壊れない。カメラ一覧の読み直しは主画面の表示を止めないよう別スレッドで行う。
        2026-12-19 F159: 副画面の Command の実行中も押せる（Command は止めない）。
        """
        if self.busy:
            self.status.set("接続／保存の完了を待ってから再接続してください。")
            return False
        blocker = self._reconnect_blocker()
        if blocker:
            self.status.set(blocker)
            return False
        self.busy = True
        self.status.set("副画面の機器を確認しています")
        note = self._refusal_note()

        def scan():
            try:
                self.events.put(("reconnect_scanned", list_capture_devices()))
            except Exception as error:
                self.events.put(("reconnect_refused",
                                 "カメラの一覧を読めないため再接続しません（{}）: {}".format(note, error)))
        threading.Thread(target=scan, daemon=True, name="CompanionReconnectScan").start()
        return True

    def _continue_reconnect(self, devices):
        """Tk thread (``poll``): the fresh camera list arrived; validate, then reopen."""
        blocker = self._reconnect_blocker()
        if blocker:
            self.busy = False
            self.status.set(blocker)
            return False
        # 2026-12-19 F159 5回目: Command の実行中は、機器の照合（comports・InputSet の読み込み）の前に、
        # 今のポートを素通しに替える。照合の間に来たブリッジの入力（--pause-command）も「シリアル未接続」で
        # 断る（Command のボタンは届いたまま）。照合で断った時は元に戻す（今の接続はそのまま）。
        kept = self._keep_port_during_reconnect() if self.command_running() else False
        # 2026-12-19 F159: 「再接続」は、つながっていた InputSet を開き直す（コンボやブリッジの
        # pane-open で名前が変わっていても、Command が動いたまま別の Switch へつながない）。表示も戻す。
        pinned = self._restore_connected_input_set()
        previous_keys, self.device_keys = self.device_keys, {}   # 自分の機器を「使用中」と数えない
        try:
            plan = self._connection_plan(devices, input_set=pinned)
        except Exception as error:
            self.device_keys = previous_keys
            if kept:
                self._restore_kept_port()
            self.busy = False
            self.status.set("再接続しません（{}）: {}".format(self._refusal_note(), error))
            return False
        self.device_keys = previous_keys
        # 今のポートの形式でニュートラルを送るので、形式を差し替える前に作る。
        release_keys = KeyPress(self.sender, priority=True)
        manual_input = getattr(self.app, "manual_input", None)
        if manual_input is not None:
            manual_input.release(MANUAL_INPUT_COMPANION)
        # connected=False の間、PC操作は「未接続」で止まり、復帰時にニュートラル確認をやり直す。
        self.connected = False
        self._apply_connection_plan(plan)
        self.status.set("副画面を再接続しています")
        self._open_devices(plan, release_keys=release_keys)
        return True

    def start_from_button(self):
        """The pane's Start button: show the start dialog first (2026-11-14), then start with the chosen config.

        The bridge (``start --pane 2``) calls ``start_command`` directly and never sees this dialog.
        """
        if self.busy or self.closing or self.command_running() or self._start_confirm_pending:
            return
        self.refresh_commands()
        name = self.command_name.get()
        cls = self.classes.get(name)
        if cls is None:
            self.start_command()       # its own message (no Command selected)
            return
        # 2026-11-28 F049 ユーザー「副画面の Start は、主画面の Commands の一覧にある古いクラスで判定しています。
        # これは共通化されていないのです？」「直して」: 開始の画面も、この画面が動かす写し（「この画面のCommandsを再読込」
        # の後の新しいコード）のクラスで判定する。主画面の一覧のクラスは主画面の Reload まで古いままのため。
        if self._loading is not None:
            self.status.set("副画面のCommandsを読み込み中です: " + self._loading)
            return
        if cls.__module__ not in self.loader.modules:
            # 写しがまだ無い（この版で最初の Start）: 読み込んでから、もう一度ここへ戻って画面を出す。
            self._dialog_after_load = True
            self._load_async(cls, name, then_start=False)
            # A load for a Start: a Stop meanwhile ends as 「Startは中止」, not as a 再読込 the user never pressed.
            self._load_for_start = True
            self.status.set("副画面のCommandsを読み込んでいます（読み込んだら開始の画面を出します）: " + name)
            return
        try:
            cls = self.loader.resolve(cls)
        except Exception as error:
            self.status.set("副画面Commandsの読み込みに失敗しました（開始しません）: {}: {}".format(name, error))
            return
        try:
            choices = companion_start_options(cls)
        except Exception as error:
            self.status.set("副画面Commands: 開始の画面を作れません（そのまま開始します）: " + str(error))
            choices = None
        if choices is None:
            self.start_command()
            return
        remembered = getattr(self, "_start_choices", {})
        dialog = CompanionStartDialog(self.root, name, choices, remembered.get(name))
        self._start_confirm_pending = True
        try:
            config = dialog.show()
        finally:
            self._start_confirm_pending = False
        if config is None:
            self.status.set("副画面Commands: 開始をやめました: " + name)
            return
        self._start_choices = dict(remembered, **{name: getattr(dialog, "remembered", {})})
        self.start_run_config = config
        self.start_command()

    def start_command(self):
        # Used by this Start only: a refused Start never leaves it for a later one.
        run_config, self.start_run_config = getattr(self, "start_run_config", None), None
        if self.busy or self.closing or self.command_running() or self._start_confirm_pending:
            return
        if not self.connected or not self.sender.isOpened():
            self.status.set("副画面の映像とSerialを接続してください。")
            return
        if getattr(self, "operation_session", None) is not None:
            # The authoring session holds the Sender's manual override: a Command's
            # packets would wait behind it (2026-11-18).
            self.status.set("副画面の操作記録を完了・結合してからCommandsをStartしてください。")
            return
        if self._loading is not None:
            self.status.set("副画面のCommandsを読み込み中です: " + self._loading)
            self.start_run_config = run_config   # still for the Start that waits for the load
            return
        self.refresh_commands()
        name = self.command_name.get()
        cls = self.classes.get(name)
        if cls is None:
            self.status.set("副画面のCommandsを選択してください。")
            return
        if cls.__module__ not in self.loader.modules:
            # First Start of this generation: import the private copy off the
            # Tk thread, then come back here (the main preview keeps drawing).
            self.start_run_config = run_config   # kept for the Start after the copy loads
            self._load_async(cls, name, then_start=True)
            self.status.set("副画面のCommandsを読み込んでいます: " + name)
            return
        try:
            cls = self.loader.resolve(cls)
            if issubclass(cls, ImageProcPythonCommand):
                import inspect
                signature = inspect.signature(cls)
                try:
                    signature.bind(self.camera, self.preview)
                except TypeError:
                    command = cls(self.camera)
                else:
                    command = cls(self.camera, self.preview)
            else:
                command = cls()
            bind_companion_command(command, self.camera, self.preview,
                                   self.output, self.text_output, getattr(self, "feed", None))
            if run_config is not None:
                # Before the start confirmation, like the main window (its Step is applied first).
                apply_start_run_config(command, run_config)
                self.events.put(("log", "{}: {}".format(command.NAME, describe_start_run_config(run_config))))
            confirm = getattr(command, "prompt_start_preview", None)
            if callable(confirm):
                # The same opt-in start confirmation the main window shows (SSR3 v2's
                # 「確認して実行」).  It may open a Tk dialog, so guard re-entry and
                # re-check the pane afterwards.  Answerable through the bridge's
                # /dialogs + /dialog/answer like any other popup.
                self._start_confirm_pending = True
                self.status.set("副画面Commands: 開始画面の確認中: " + command.NAME)
                try:
                    confirmed = confirm(self.root)
                except Exception as error:
                    self.status.set("副画面Commands開始失敗: 開始画面を確認できません: " + str(error))
                    return
                finally:
                    self._start_confirm_pending = False
                if confirmed is not True:
                    self.status.set("副画面Commands: 開始確認で中止: " + command.NAME)
                    return
                if (self.busy or self.closing or self.command_running()
                        or not self.connected or not self.sender.isOpened()):
                    self.status.set("副画面の状態が変わったため開始しません。")
                    return
            # 2026-11-18: the Command thread's print / logging goes to this pane's log
            # (PaneLogRouting), not to the main window's Output and log file.
            run = getattr(command, "do_safe", None)
            if callable(run) and getattr(run, "pokecon_pane", "") != PANE_LOG:
                command.do_safe = PaneLogRouting.wrap_thread_target(PANE_LOG, run)
            # Free what the PC gamepad holds on this Switch before the Command drives it.
            manual_input = getattr(getattr(self, "app", None), "manual_input", None)
            if manual_input is not None:
                manual_input.release(MANUAL_INPUT_COMPANION)
            self.command = command
            command.start(self.sender, lambda: self.events.put(("command_done", command)))
            self.status.set("副画面Commands実行中: " + command.NAME + (
                "（{}）".format(describe_start_run_config(run_config)) if run_config is not None else ""))
        except Exception as error:
            self.status.set("副画面Commands開始失敗: " + str(error))

    def command_running(self):
        worker = getattr(self.command, "thread", None)
        return worker is not None and worker.is_alive()

    def loading_commands(self):
        return self._loading is not None

    def reload_commands(self):
        """Reload only this pane's Commands (a new private copy on the next Start).

        Refused while this pane runs, confirms or loads a Command.  The main
        window may keep running its Command: nothing of its modules is touched.
        """
        if self.closing:
            return False
        if self.command_running() or self._start_confirm_pending:
            self.status.set("副画面のCommandsを停止してから再読込してください。")
            return False
        if self._loading is not None:
            self.status.set("副画面のCommandsを読み込み中です: " + self._loading)
            return False
        generation = self.loader.reload()
        self.refresh_commands()
        name = self.command_name.get()
        cls = self.classes.get(name)
        if cls is None:
            self.status.set("副画面のCommandsを再読込しました（第{}版）。次のStartで読み込みます。".format(generation))
            return True
        self._load_async(cls, name, then_start=False)
        self.status.set("副画面のCommandsを再読込しています（第{}版）: {}".format(generation, name))
        return True

    def _load_async(self, cls, name, then_start):
        self._loading = name
        # Stop while loading cancels the Start that is waiting for the copy.
        self._start_after_load = self._load_for_start = then_start

        def work():
            try:
                self.loader.resolve(cls)
                error = ""
            except Exception as exc:
                error = "{}: {}".format(type(exc).__name__, exc)
            self.events.put(("loaded", (name, self.loader.generation, error)))

        threading.Thread(target=work, daemon=True, name="CompanionCommandLoad").start()

    def _finish_load(self, value):
        """Tk thread: the private copy finished loading (``poll`` event ``loaded``)."""
        name, generation, error = value
        then_start, self._start_after_load = self._start_after_load, False
        for_start, self._load_for_start = self._load_for_start, False
        # F049: the Start button loaded the copy to judge its start dialog (Stop clears it).
        dialog_after = getattr(self, "_dialog_after_load", False)
        self._dialog_after_load = False
        self._loading = None
        if not (then_start and not error and not self.closing and name == self.command_name.get()):
            self.start_run_config = None     # the Start it was kept for does not happen
        if error:
            self.status.set("副画面Commandsの読み込みに失敗しました: {}: {}".format(name, error))
            self.events.put(("log", "読み込み失敗（第{}版）: {}: {}".format(generation, name, error)))
        elif then_start and not self.closing and name == self.command_name.get():
            self.start_command()
        elif dialog_after and not self.closing and name == self.command_name.get():
            # Open the dialog from the Tk loop, not inside poll(): poll keeps running under the
            # dialog's wait, and an error in the dialog cannot stop this pane's poll.
            root = getattr(self, "root", None)
            if root is not None:
                root.after(0, self.start_from_button)
            else:
                self.start_from_button()
        elif dialog_after:
            self.status.set("副画面のCommandsを読み込みました（Startは中止）: " + name)
        elif for_start:
            self.status.set("副画面のCommandsを読み込みました（Startは中止）: " + name)
        else:
            self.status.set("副画面のCommandsを再読込しました（第{}版）: {}。次のStartから新しいコードで動きます。"
                            .format(generation, name))
            self.events.put(("log", "再読込（第{}版）: {}".format(generation, name)))

    def command_isolated(self):
        return self.command is not None and self.loader.is_private(type(self.command))

    def main_reload_blocker(self):
        """Why the main window's Reload must wait for this pane, or "" when it is safe."""
        if not self.command_running():
            return ""
        if not self.command_isolated():
            return "副画面のCommandsを停止してからReloadしてください。"
        shared = self.loader.shared_command_modules()
        if shared:
            return ("副画面のCommandsが主画面と共有するモジュール（{}）を使っています。"
                    "副画面を停止してからReloadしてください。").format("、".join(shared))
        return ""

    def stop_command(self):
        if self._start_after_load or getattr(self, "_dialog_after_load", False):
            self._start_after_load = False
            self._dialog_after_load = False
            self.start_run_config = None
            self.status.set("副画面Commands: 読み込み後のStartを取り消しました。")
        if self.command_running():
            self.command.isPause = False
            self.command.pause_requested = False
            with PaneLogRouting.bound(PANE_LOG):   # "-- sent a stop request. --" in this pane's log
                self.command.end(self.sender)

    def pause_command(self):
        if self.command_running():
            self.command.isPause = not self.command.isPause

    def controller(self):
        if self.connected and self.sender.isOpened() and not self.closing:
            self.controllers.append(ControllerGUI(self.root, self.sender))

    def output(self, panel, text=None, image=None, html_path=None):
        if text is not None:
            self.events.put(("log", str(text)))

    def text_output(self, panel, mode, text):
        self.events.put(("log", text))

    def presented(self, frame, sequence, presented_at):
        if self.recorder.active:
            self.recorder.add_frame(frame, presented_at=presented_at,
                                    presentation_mode="preview_presented")
        if self.operation_recorder.active:
            self.operation_recorder.add_frame(frame, presented_at=presented_at,
                                              presentation_mode="preview_presented")

    def toggle_recording(self):
        if self.busy or self.closing:
            return
        if not self.recorder.active and self.operation_session is not None:
            self.status.set("副画面の操作記録中です（操作記録の区間録画を使っています）。"
                            "副画面録画は操作記録を完了・結合してから使ってください。")
            return
        if self.recorder.active:
            self.busy = True
            self.status.set("副画面録画を保存しています")
            def stop_recording():
                try:
                    self.recorder.stop()
                    self.events.put(("record_stopped", None))
                except Exception as error:
                    self.events.put(("record_error", str(error)))
            threading.Thread(target=stop_recording, daemon=True, name="CompanionRecordStop").start()
            return
        frame = self.camera.readFrame()
        if frame is None:
            self.status.set("副画面の新しい映像がありません。")
            return
        # Use the same timestamped recorder and pitch-preserving AV correction
        # as Origin. A second pane never competes for speaker ownership.
        audio = self.settings.get("audio", {})
        self.recorder.output_dir = os.path.join(
            self.app.record_output_dir.get().strip() or "Recordings", "secondary")
        import shutil
        parent = os.path.abspath(self.recorder.output_dir)
        while not os.path.isdir(parent):
            parent = os.path.dirname(parent)
        usage = shutil.disk_usage(parent)
        if (usage.free < max(1.0, float(self.app.record_min_free_gb.get())) * 1024 ** 3
                or usage.used / usage.total * 100 >= float(self.app.record_max_disk_usage_percent.get())):
            self.status.set("副画面録画の保存先の空き容量が不足しています。")
            return
        try:
            self.recorder.start(frame, 30, self.audio_name, audio.get("gain", 100),
                                audio_level_options={
                                    "auto_level": audio.get("auto_level", False),
                                    "target_dbfs": audio.get("target_dbfs", -6),
                                    "max_auto_gain_percent": audio.get("max_auto_gain_percent", 200),
                                    "limiter_ceiling_dbfs": audio.get("limiter_ceiling_dbfs", -1)},
                                async_audio_start=True)
            self.record_button.configure(text="副画面録画停止")
            self.status.set("副画面録画中: " + self.recorder.session_dir)
        except Exception as error:
            self.status.set("副画面録画開始失敗: " + str(error))

    def record_both(self):
        if self.app.record_mode.get() != "Manual":
            self.status.set("主画面のRecordingをManualにしてから両方録画を開始してください。")
            return
        if not self.recorder.active:
            self.toggle_recording()
        if self.recorder.active and not self.app.recorder.active:
            self.app.toggle_recording()

    def capture_both(self):
        frames = (self.app.camera.readFrame(), self.camera.readFrame())
        if any(frame is None for frame in frames):
            self.status.set("両方の新しい映像が必要です。")
            return
        import datetime
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        self.app.camera.saveCapture(filename=stamp + "_main", img=frames[0])
        self.camera.capture_dir = self.app.camera.capture_dir
        self.camera.saveCapture(filename=stamp + "_secondary", img=frames[1])
        self.status.set("両方の取得解像度でスクリーンショットを保存しました。")

    def stop_both(self):
        if self.recorder.active and not self.busy:
            self.toggle_recording()
        if self.app.recorder.active:
            self.app.toggle_recording()

    # ------------------------------------------------ PC操作の送り先（2026-11-18）
    def toggle_pc_target(self):
        """「PC操作をこの画面へ」/「PC操作を主画面へ戻す」."""
        manual_input = getattr(self.app, "manual_input", None)
        if manual_input is None:
            return False
        if manual_input.target == MANUAL_INPUT_COMPANION:
            return manual_input.set_target(MANUAL_INPUT_MAIN)
        if not self.connected:
            self.status.set("副画面を接続してから、PC操作の送り先にしてください。")
            return False
        return manual_input.set_target(MANUAL_INPUT_COMPANION)

    def note_pc_target(self, target):
        self.events.put(("log", "[PC操作] 送り先: {}".format(MANUAL_INPUT_LABELS.get(target, target))))

    # ------------------------------------------------ 副画面の操作記録（2026-11-18）
    def operation_output_root(self):
        """主画面の操作記録の保存先の下の ``secondary``（主画面の一覧・再開には出さない）。"""
        root = getattr(self.app, "_operation_output_root", None)
        base = root() if callable(root) else os.path.abspath("OperationSessions")
        return os.path.join(base, "secondary")

    def _operation_name(self):
        try:
            base = self.app.operation_capture_name.get().strip()
        except Exception:
            base = ""
        return "副画面_" + (base or self.name.get().strip() or "記録")

    def _audio_level_options(self):
        audio = self.settings.get("audio", {})
        return {"auto_level": audio.get("auto_level", False),
                "target_dbfs": audio.get("target_dbfs", -6),
                "max_auto_gain_percent": audio.get("max_auto_gain_percent", 200),
                "limiter_ceiling_dbfs": audio.get("limiter_ceiling_dbfs", -1)}

    def _disk_space_ok(self, path):
        import shutil
        parent = os.path.abspath(path)
        while not os.path.isdir(parent):
            following = os.path.dirname(parent)
            if following == parent:
                break
            parent = following
        try:
            usage = shutil.disk_usage(parent)
            minimum = max(1.0, float(self.app.record_min_free_gb.get())) * 1024 ** 3
            maximum = float(self.app.record_max_disk_usage_percent.get())
        except (OSError, AttributeError, ValueError, tk.TclError) as error:
            return False, "保存先を確認できません: " + str(error)
        if usage.free < minimum or usage.used / usage.total * 100 >= maximum:
            return False, "副画面の操作記録の保存先の空き容量が不足しています。"
        return True, ""

    def _operation_blocker(self):
        if self.closing:
            return "副画面を閉じています。"
        if self.busy:
            return "副画面の接続／保存の完了を待ってください。"
        if not self.connected or not self.sender.isOpened():
            return "副画面の映像とSerialを接続してください。"
        if self.command_running() or self._start_confirm_pending or self._loading is not None:
            return "副画面のCommandsをStopしてから操作記録を開始してください。"
        if self.recorder.active:
            return "副画面録画を停止してから操作記録を開始してください。"
        return ""

    def toggle_operation_capture(self):
        """● 記録開始 / Ⅱ 一時停止 / ▶ 画像確認して再開."""
        state = operation_state(self.operation_session)
        if state == "none":
            return self.start_operation_capture()
        if state == "recording":
            return self.pause_operation_capture()
        if state == "paused":
            return self.resume_operation_capture()
        return False

    def start_operation_capture(self):
        if self.operation_session is not None:
            return self.resume_operation_capture()
        blocker = self._operation_blocker()
        if blocker:
            self.status.set(blocker)
            return False
        try:
            session = OperationCaptureSession(
                self.operation_output_root(), input_set=self.name.get().strip(),
                name=self._operation_name(), fps=float(OPERATION_FPS), frame_size=(1280, 720))
        except Exception as error:
            self.status.set("副画面の操作記録を作れません: " + str(error))
            return False
        self.operation_session = session
        try:
            selected = getattr(self.app, "_selected_operation_gamepad_profile", None)
            profile_name, mapping = selected() if callable(selected) else ("", {})
            try:
                gamepad = self.app.pc_gamepad.get()
            except Exception:
                gamepad = ""
            # Freeze the profile and its mapping like the main pane's session does.
            session.set_input_configuration(
                gamepad=gamepad, gamepad_profile=profile_name, gamepad_mapping=mapping)
            # Commands packets wait while manual PC-gamepad packets (priority) stay immediate.
            self.sender.begin_manual_override()
            self._start_operation_segment()
        except Exception as error:
            self.operation_accepting = False
            self.sender.end_manual_override()
            if self.operation_recorder.active:
                try:
                    self.operation_recorder.stop(discard=True)
                except Exception:
                    pass
            try:
                session.mark_finalize_error(error)
                session.close()
            except Exception:
                pass
            self.operation_session = None
            self.status.set("副画面の操作記録を開始できません: " + str(error))
            return False
        self.status.set("● 副画面の操作記録中（PC操作の入力と映像を保存しています）: " + session.session_dir)
        self.events.put(("log", "操作記録を開始しました: " + session.session_dir))
        return True

    def _start_operation_segment(self):
        session = self.operation_session
        frame = self.camera.readFrame()
        if frame is None:
            raise RuntimeError("副画面の新しい映像がありません。")
        ok, message = self._disk_space_ok(session.session_dir)
        if not ok:
            raise RuntimeError(message)
        # Only input sent to this pane is recorded here, so it becomes the target.
        manual_input = getattr(self.app, "manual_input", None)
        if manual_input is not None:
            manual_input.set_target(MANUAL_INPUT_COMPANION)
        ensure = getattr(self.app, "_ensure_operation_gamepad", None)
        if callable(ensure) and not ensure(quiet=False):
            raise RuntimeError("操作入力を開始できません。PCゲームパッドを接続してください。")
        try:
            include_audio = bool(self.app.operation_capture_include_audio.get())
        except Exception:
            include_audio = True
        audio = self.settings.get("audio", {})
        self.operation_recorder.output_dir = os.path.join(session.session_dir, "segments")
        self.operation_recorder.start(
            frame, OPERATION_FPS, self.audio_name if include_audio else "", audio.get("gain", 100),
            audio_level_options=self._audio_level_options(), async_audio_start=True)
        session.begin_segment(
            self.operation_recorder.session_dir,
            started=getattr(self.operation_recorder, "started_at", None))
        # 2026-11-21: 区間の開始時の送り先も記録に残す（2本の記録を並べて読むため）
        note = getattr(manual_input, "note_segment_started", None) if manual_input is not None else None
        if callable(note):
            note(session)
        self.operation_accepting = True

    def record_operation_input(self, message, occurred):
        """ProController thread: a PC-gamepad packet that was sent to this pane."""
        session = self.operation_session
        if not self.operation_accepting or session is None or not session.active:
            return False
        writer = getattr(self.app, "_operation_input_queue", None)
        if writer is None:
            return False
        # The main window's writer thread does the file I/O, never the 240 Hz loop.
        writer.put((session, str(message), float(occurred), "pc_gamepad"))
        return True

    def pause_operation_capture(self):
        session = self.operation_session
        if session is None or not session.active:
            return False
        if self.busy:
            self.status.set("副画面の保存の完了を待ってください。")
            return False
        frame = self.camera.readFrame()
        media_hint = str(getattr(self.operation_recorder, "mp4_path", "") or "")
        cutoff = time.monotonic()
        self.operation_accepting = False
        # End the captured section with an explicit neutral row (as the main pane does).
        writer = getattr(self.app, "_operation_input_queue", None)
        if writer is not None:
            writer.put((session, NEUTRAL_MESSAGE, cutoff, "pc_gamepad"))
            writer.join()
        else:
            session.record_input(NEUTRAL_MESSAGE, occurred=cutoff)
        stopped = time.monotonic()
        self.busy = True
        self.status.set("副画面の操作記録を一時停止しています（区間を保存中）")
        recorder = self.operation_recorder

        def work():
            try:
                recorder.stop()
                image = session.pause(frame=frame, media_hint=media_hint, stopped=stopped)
                self.events.put(("operation_paused", image))
            except Exception as error:
                self.events.put(("operation_error", str(error)))
        threading.Thread(target=work, daemon=True, name="CompanionOperationPause").start()
        return True

    def resume_operation_capture(self):
        session = self.operation_session
        if session is None or session.status != "paused":
            return False
        blocker = self._operation_blocker()
        if blocker:
            self.status.set(blocker)
            return False
        image = self.operation_pause_image
        shower = getattr(self.app, "_show_operation_pause_dialog", None)
        if image and os.path.isfile(image) and callable(shower):
            # The same 停止時画像の確認／再開 as the main pane.
            if not shower(resume=True, path=image):
                return False
            blocker = self._operation_blocker()
            if blocker or self.operation_session is not session:
                self.status.set(blocker or "副画面の状態が変わったため再開しません。")
                return False
        try:
            self.sender.begin_manual_override()
            self._start_operation_segment()
        except Exception as error:
            self.operation_accepting = False
            self.sender.end_manual_override()
            if self.operation_recorder.active:
                try:
                    self.operation_recorder.stop(discard=True)
                except Exception:
                    pass
            self.status.set("副画面の操作記録を再開できません: " + str(error))
            return False
        self.status.set("● 副画面の操作記録を再開しました（前区間の続き）。")
        self.events.put(("log", "操作記録を再開しました"))
        return True

    def complete_operation_capture(self, ask=True):
        session = self.operation_session
        if session is None:
            return False
        if self.busy:
            self.status.set("副画面の保存の完了を待ってください。")
            return False
        if ask:
            from tkinter import messagebox
            if not messagebox.askyesno(
                    "副画面の操作記録を完了",
                    "副画面の入力記録と全録画区間を順番に結合します。\n"
                    "完了後はDevStudioで編集できます。続行しますか？", parent=self.root):
                return False
        if session.active:
            self._complete_after_pause = True
            if not self.pause_operation_capture():
                self._complete_after_pause = False
                return False
            return True
        return self._finish_operation_complete()

    def _finish_operation_complete(self):
        session = self.operation_session
        if session is None:
            return False
        try:
            session.complete()
        except Exception as error:
            self.status.set("副画面の操作記録を完了できません: " + str(error))
            return False
        session_dir = session.session_dir
        self.operation_session = None
        self.operation_accepting = False
        self.operation_pause_image = ""
        self.sender.end_manual_override()
        self.operation_finalizing.add(session_dir)
        self.status.set("◐ 副画面の操作記録を結合しています（その間も操作・次の記録ができます）: " + session_dir)
        self.events.put(("log", "操作記録の結合を開始しました: " + session_dir))
        recorder = self.operation_recorder
        report = self._report_operation_finalized

        def finalize():
            try:
                # The last segment's AVI/WAV are closed by the recorder's background
                # finalizer; merge only after it has released them.
                while recorder.is_finalizing:
                    time.sleep(0.1)
                report(session_dir, finalize_operation_session_isolated(session_dir), None)
            except Exception as error:
                report(session_dir, None, str(error) or type(error).__name__)
        starter = getattr(self.app, "_start_operation_finalize_job", None)
        if callable(starter):
            # Registered with the main window's merges, so PokeCon's exit waits for it.
            starter(session_dir, finalize, "CompanionOperationFinalize")
        else:
            threading.Thread(target=finalize, daemon=True, name="CompanionOperationFinalize").start()
        return True

    def _handle_operation_event(self, kind, value):
        """Tk thread (``poll``): results of the operation-capture workers."""
        if kind == "operation_paused":
            self.busy = False
            self.operation_pause_image = value or ""
            self.status.set("Ⅱ 副画面の操作記録を一時停止しました。［▶ 画像確認して再開］で続きを記録できます。")
            self._append_log("操作記録を一時停止しました" + (": " + value if value else "") + "\n")
            if self._complete_after_pause:
                self._complete_after_pause = False
                self._finish_operation_complete()
        elif kind == "operation_error":
            self.busy = False
            self._complete_after_pause = False
            self.status.set("副画面の操作記録の一時停止に失敗しました: " + str(value))
            self._append_log("操作記録の一時停止に失敗: {}\n".format(value))
        elif kind == "call":
            try:
                value()
            except Exception as error:
                self._append_log("副画面の処理に失敗: {}\n".format(error))

    def _report_operation_finalized(self, session_dir, outputs, error):
        """Worker thread → Tk thread (still delivered after this pane has closed)."""
        action = lambda: self._operation_finalized(session_dir, outputs, error)  # noqa: E731
        gui_queue = getattr(self.app, "_gui_action_queue", None)
        if gui_queue is not None:
            gui_queue.put(action)
        else:
            self.events.put(("call", action))

    def _operation_finalized(self, session_dir, outputs, error):
        jobs = getattr(self.app, "_operation_finalize_jobs", None)
        if jobs is not None:
            jobs.pop(os.path.abspath(session_dir), None)
        self.operation_finalizing.discard(session_dir)
        if error:
            try:
                manifest = OperationCaptureSession(self.operation_output_root(), session_dir=session_dir)
                manifest.mark_finalize_error(error)
                manifest.close()
            except Exception:
                pass
            text = "副画面の操作記録の結合エラー: {}\n{}".format(session_dir, error)
        else:
            text = "✓ 副画面の操作記録を結合しました（入力・映像・操作情報付き映像）: " + session_dir
        if getattr(self.app, "companion_pane", None) is self and not self.closing:
            self.status.set(text.splitlines()[0])
            self.events.put(("log", text))
            return
        # This pane is closed: tell the main window instead (marked as the companion pane's).
        show = getattr(self.app, "show_output", None)
        if callable(show):
            try:
                show("Analysis", text="[副画面] " + text)
            except Exception:
                pass

    # ------------------------------------------------ 副画面のログ（2026-11-18）
    def _queue_stdout(self, text):
        """Any thread: raw stdout text of this pane's Command (PaneLogRouting sink)."""
        feed = getattr(self, "feed", None)
        if feed is not None:
            feed.model.feed(text)
        with self._stdout_lock:
            self._stdout_pending.append(str(text))
            if len(self._stdout_pending) > 20000:
                del self._stdout_pending[:10000]

    def _drain_stdout(self):
        with self._stdout_lock:
            text = "".join(self._stdout_pending)
            self._stdout_pending = []
        if text:
            self._append_log(text)

    def _append_log(self, text):
        for view in list(self.log_views):
            try:
                view.configure(state="normal")
                view.insert("end", text)
                lines = int(view.index("end-1c").split(".")[0])
                if lines > LOG_KEEP_LINES:
                    view.delete("1.0", "{}.0".format(lines - LOG_KEEP_LINES + 1))
                view.see("end")
                view.configure(state="disabled")
            except tk.TclError:
                self.log_views.remove(view)

    def clear_log(self):
        for view in list(self.log_views):
            try:
                view.configure(state="normal")
                view.delete("1.0", "end")
                view.configure(state="disabled")
            except tk.TclError:
                self.log_views.remove(view)

    def open_log_window(self):
        window = self.log_window
        if window is not None:
            try:
                if window.winfo_exists():
                    window.deiconify()
                    window.lift()
                    return window
            except tk.TclError:
                pass
        window = tk.Toplevel(self.root)
        window.title("副画面のログ")
        window.geometry("760x420")
        body = ttk.Frame(window)
        body.pack(fill="both", expand=True)
        view = tk.Text(body, wrap="none", state="normal")
        scroll = ttk.Scrollbar(body, orient="vertical", command=view.yview)
        view.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        view.pack(side="left", fill="both", expand=True)
        view.insert("end", self.log.get("1.0", "end-1c"))
        if view.get("end-2c", "end-1c") not in ("", "\n"):
            view.insert("end", "\n")
        view.see("end")
        view.configure(state="disabled")
        self.log_views.append(view)

        def close():
            if view in self.log_views:
                self.log_views.remove(view)
            self.log_window = None
            window.destroy()
        window.protocol("WM_DELETE_WINDOW", close)
        self.log_window = window
        return window

    def open_log_file(self):
        paths = PaneLogRouting.pane_log_files()
        existing = [path for path in paths if os.path.isfile(path)]
        if not existing:
            self.status.set("副画面のログファイルはまだありません（副画面のCommandsがログを書くと作られます）: "
                            + (paths[0] if paths else "log フォルダー"))
            return False
        try:
            os.startfile(existing[0])
        except (AttributeError, OSError) as error:
            self.status.set("ログファイルを開けません: {}: {}".format(existing[0], error))
            return False
        return True

    def _show(self, widget, key, **options):
        if self._indicator_shown.get(key) != options:
            self._indicator_shown[key] = options
            try:
                widget.configure(**options)
            except tk.TclError:
                pass

    def refresh_indicators(self):
        manual_input = getattr(self.app, "manual_input", None)
        target = manual_input.target if manual_input is not None else MANUAL_INPUT_MAIN
        if target == MANUAL_INPUT_COMPANION:
            reason = manual_input.blocked_reason(MANUAL_INPUT_COMPANION)
            text = "PC操作: この画面へ送信中" + ("（送信停止中: {}）".format(reason) if reason else "")
            colors = ("#b26a00", "white") if reason else ("#2e7d32", "white")
            button = "PC操作を主画面へ戻す"
        else:
            text = "PC操作: 主画面へ送信中"
            colors = ("#e0e0e0", "black")
            button = "PC操作をこの画面へ"
        self._show(self.pc_target_label, "target", text=text, bg=colors[0], fg=colors[1])
        self._show(self.pc_target_button, "target_button", text=button,
                   state="normal" if manual_input is not None and (self.connected or target == MANUAL_INPUT_COMPANION)
                   else "disabled")
        session = self.operation_session
        state = operation_state(session)
        summary = session.summary() if session is not None else None
        badge, background, foreground = operation_badge(state, summary, bool(self.operation_finalizing))
        if state == "recording" and target != MANUAL_INPUT_COMPANION:
            badge += "（入力は主画面へ送信中）"
        self._show(self.operation_badge, "badge", text=badge, bg=background, fg=foreground)
        idle = not self.busy and not self.closing
        self._show(self.reconnect_button, "reconnect_button",
                   state="normal" if idle and (self.connected or getattr(self, "_reconnect_retry", False))
                   else "disabled")
        self._show(self.operation_button, "operation_button",
                   text=TOGGLE_TEXT.get(state, TOGGLE_TEXT["none"]),
                   state="normal" if idle and self.connected and state in TOGGLE_TEXT else "disabled")
        self._show(self.operation_complete_button, "operation_complete",
                   state="normal" if idle and state in ("recording", "paused") else "disabled")
        both_state = getattr(manual_input, "both_operation", None)
        both_state = both_state() if callable(both_state) else "unavailable"
        can_complete = getattr(manual_input, "both_can_complete", None)
        can_complete = bool(can_complete()) if callable(can_complete) else False
        self._show(self.both_operation_button, "both_button",
                   text=BOTH_TOGGLE_TEXT.get(both_state, BOTH_TOGGLE_TEXT["none"]),
                   state="normal" if idle and both_state in BOTH_TOGGLE_TEXT else "disabled")
        self._show(self.both_complete_button, "both_complete",
                   state="normal" if idle and can_complete else "disabled")

    # ------------------------------------------------ ［両方］（2026-11-21）
    def toggle_both_operation(self):
        """● 両方開始 / Ⅱ 両方一時停止 / ▶ 両方再開（主画面・副画面の記録をまとめて）."""
        toggle = getattr(getattr(self.app, "manual_input", None), "toggle_both", None)
        return toggle() if callable(toggle) else False

    def complete_both_operation(self):
        complete = getattr(getattr(self.app, "manual_input", None), "complete_both", None)
        return complete() if callable(complete) else False

    def poll(self):
        self._drain_stdout()
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == "connected":
                self.connected = True
                self.busy = False
                self._reconnect_retry = False
                # 2026-12-19 F159: つながった InputSet を覚える（「再接続」はこれを開き直す）。失敗の後に
                # 開いたコンボと「接続」も、「接続」の時と同じく選べない形に戻す。
                self._input_set_name = getattr(self, "_connecting_input_set", None) or self.name.get()
                self.inputs.configure(state="disabled")
                self.connect_button.configure(state="disabled")
                self.status.set(("副画面を再接続しました: " if value else "副画面接続済み: ") + self._input_set_name)
            elif kind == "reconnect_scanned":
                self._continue_reconnect(value)
            elif kind == "reconnect_refused":
                self.busy = False
                self.status.set(value)
            elif kind == "reconnect_failed":
                # 2026-12-19 F159: もう一度「再接続」できる。Command が動いていた時は、InputSet の
                # 選択・「接続」・機器の使用中の登録をそのまま（別の Switch へつながない・他の画面に
                # 取られない）。動いていなければ、これまでどおり「接続」からもやり直せる形にする。
                message, keep = value
                self.busy = False
                self._reconnect_retry = True
                if not keep:
                    for key in self.device_keys:
                        self.app._publish_device_usage(key + "_secondary", "", "")
                    self.device_keys = {}
                    self.inputs.configure(state="readonly")
                    self.connect_button.configure(state="normal")
                self.status.set(message)
            elif kind == "connect_error":
                self.busy = False
                for key in self.device_keys:
                    self.app._publish_device_usage(key + "_secondary", "", "")
                self.device_keys = {}
                self.inputs.configure(state="readonly")
                self.connect_button.configure(state="normal")
                self.status.set(value)
            elif kind == "log":
                self._drain_stdout()
                self._append_log(str(value) + "\n")
            elif kind in ("operation_paused", "operation_error", "call"):
                self._handle_operation_event(kind, value)
            elif kind == "loaded":
                self._finish_load(value)
            elif kind == "command_done":
                if value is self.command:
                    if not self.connected and not self.busy and getattr(self, "_reconnect_retry", False):
                        # 2026-12-19 F159: Command の実行中に再接続に失敗した後。「再接続」の案内を消さない。
                        self.status.set("副画面Commands終了（副画面は未接続です。機器を確認して「再接続」を押してください）")
                    else:
                        self.status.set("副画面Commands終了")
                # 2026-12-19 F159: 再接続で入力を送り直した Command なら、終わった時に中立を送る。
                self._neutral_after_resent_command(value)
            elif kind in ("record_stopped", "record_error"):
                self.busy = False
                self.record_button.configure(text="副画面録画")
                self.status.set(value or "副画面AVI保存済み・MP4作成中")
                if kind == "record_error":
                    self.closing = False
        # A small preview target bounds rendering cost while the Camera reader
        # remains at 60 for fresh Commands image checks.
        recording = self.recorder.active or self.operation_recorder.active
        desired = 30 if recording else 15
        if self.preview._requested_fps != desired:
            self.preview.setFps(desired)
        self.preview.set_render_priority_provider(lambda: (True, False, False))
        self.fps_status.set("入力 {:.1f}fps / 表示 {:.1f}fps / 取得 {}×{}".format(
            self.camera.measuredFps(), self.preview.measuredPreviewFps(), *capture_frame_size(self.camera)))
        now = time.monotonic()
        if self.recorder.active and not self.busy and now >= self.disk_check_at:
            self.disk_check_at = now + 5
            import shutil
            try:
                usage = shutil.disk_usage(self.recorder.output_dir)
                if (usage.free < max(1.0, float(self.app.record_min_free_gb.get())) * 1024 ** 3
                        or usage.used / usage.total * 100 >= float(self.app.record_max_disk_usage_percent.get())):
                    self.toggle_recording()
                    self.status.set("保存先の容量上限に達したため副画面録画を終了しています。")
            except OSError as error:
                self.toggle_recording()
                self.status.set("保存先を確認できないため副画面録画を終了しています: " + str(error))
        if self.recorder.active and self.recorder.audio_start_error:
            self.status.set("副画面録画中・音声入力エラー: " + self.recorder.audio_start_error)
        session = self.operation_session
        if (self.operation_recorder.active and session is not None and session.active
                and not self.busy and now >= self.disk_check_at):
            self.disk_check_at = now + 5
            ok, message = self._disk_space_ok(session.session_dir)
            if not ok:
                self.pause_operation_capture()
                self.status.set(message + " 副画面の操作記録を一時停止しています。")
        if self.operation_recorder.active and getattr(self.operation_recorder, "audio_start_error", ""):
            self.status.set("副画面の操作記録中・音声入力エラー: " + self.operation_recorder.audio_start_error)
        self.refresh_indicators()
        if (self.closing and not self.busy and not self.command_running() and not self.recorder.active
                and not self.operation_recorder.active and self.operation_session is None
                and self._loading is None):
            if not self.recorder.is_finalizing and not self.operation_recorder.is_finalizing:
                self.finish_close()
                return
        self.poll_id = self.root.after(250, self.poll)

    def close(self):
        if self.closing:
            return
        if self.busy:
            self.status.set("接続／保存の完了を待ってから閉じてください。")
            return
        # 2026-11-18: release what the PC gamepad holds here and send it back to 主画面.
        manual_input = getattr(self.app, "manual_input", None)
        if manual_input is not None and manual_input.target == MANUAL_INPUT_COMPANION:
            manual_input.set_target(MANUAL_INPUT_MAIN)
        self.stop_command()
        if self.recorder.active:
            self.toggle_recording()
        session = self.operation_session
        if session is not None:
            # A closed pane cannot resume its session, so complete and merge it now
            # rather than leaving a paused record nobody can continue.
            self._append_log("副画面を閉じるため、操作記録を完了・結合します。\n")
            if session.active:
                self._complete_after_pause = True
                if not self.pause_operation_capture():
                    self._complete_after_pause = False
            elif not self._finish_operation_complete():
                session.close()
                self.operation_session = None
                self.sender.end_manual_override()
        self.closing = True
        self.status.set("副画面のCommands停止・録画保存を待っています")

    def finish_close(self):
        for controller in self.controllers:
            try:
                controller.window.destroy()
            except tk.TclError:
                pass
        self.preview.destroy()
        self.camera.destroy()
        if self.sender.ser is not None:
            self.sender.closeSerial()
        self.recorder.retire_finalize_worker()
        retire = getattr(self.operation_recorder, "retire_finalize_worker", None)
        if callable(retire):
            retire()
        self.loader.discard()
        for kind in self.device_keys:
            self.app._publish_device_usage(kind + "_secondary", "", "")
        PaneLogRouting.unregister_sink(PANE_LOG, self._queue_stdout)
        if self.log_window is not None:
            try:
                self.log_window.destroy()
            except tk.TclError:
                pass
            self.log_window = None
        self.frame.destroy()
        self.app.companion_pane = None
        manual_input = getattr(self.app, "manual_input", None)
        if manual_input is not None:
            manual_input.pane_closed(self)
        self.app.preview.grid_configure(columnspan=7, sticky=tk.NSEW)
        self.app.companion_graphics_changed()
        self.app.preview_sizing.fit_once()


def open_companion(app):
    if getattr(app, "companion_pane", None) is None:
        app.companion_pane = CompanionPane(app)
        app.companion_graphics_changed()
        # 2026-11-03 ユーザー指示: 自動フィットのチェックは勝手に入れない。開いたときに 1 回だけ合わせる。
        app.preview_sizing.fit_once()
