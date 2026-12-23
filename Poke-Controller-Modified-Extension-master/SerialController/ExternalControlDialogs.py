"""List and answer this PokeCon's popup dialogs for the external control bridge.

PokeCon shows two kinds of popups:

* **tkinter Toplevel dialogs** (``simpledialog``, PokeCon's own ``tk.Toplevel``
  windows).  They are inspected and answered on the Tk thread: the labels give
  the text, ``tk.Button`` / ``ttk.Button`` widgets are pressed with
  ``widget.invoke()``.
* **Native Win32 dialogs** (``tkinter.messagebox`` and ``tkinter.filedialog``
  are native on Windows; window class ``#32770``).  They are enumerated with
  ``EnumWindows`` for *this process only* and answered by posting
  ``WM_COMMAND`` (``BN_CLICKED``) to the dialog, exactly what the dialog
  receives when its button is clicked.  Nothing moves the mouse, types, or
  changes the foreground window, so the user's own work is never interrupted.

Everything here is independent of the ``pane`` selection: popups belong to
the process, not to a Switch.
"""
from __future__ import annotations

import ctypes
import os
import re
import sys
import time

IS_WINDOWS = os.name == "nt"
DIALOG_CLASS = "#32770"
WM_GETTEXT = 0x000D
WM_GETTEXTLENGTH = 0x000E
WM_COMMAND = 0x0111
BN_CLICKED = 0
BM_CLICK = 0x00F5
GW_OWNER = 4
SMTO_ABORTIFHUNG = 0x0002
SMTO_BLOCK = 0x0001
TEXT_TIMEOUT_MS = 300
CLOSE_WAIT_SECONDS = 1.0
_CTRL_ID_NAMES = {1: "ok", 2: "cancel", 3: "abort", 4: "retry", 5: "ignore", 6: "yes", 7: "no",
                  8: "close", 10: "tryagain", 11: "continue", 9: "help"}
# Button captions (Japanese / English Windows and PokeCon's own dialogs) -> canonical name.
_CAPTION_NAMES = {"ok": "ok", "はい": "yes", "yes": "yes", "いいえ": "no", "no": "no",
                  "キャンセル": "cancel", "cancel": "cancel", "取り消し": "cancel",
                  "再試行": "retry", "retry": "retry", "中止": "abort", "abort": "abort",
                  "無視": "ignore", "ignore": "ignore", "閉じる": "close", "close": "close",
                  "続行": "continue", "continue": "continue", "もう一度": "tryagain", "try again": "tryagain",
                  "ヘルプ": "help", "help": "help"}
_ACCELERATOR = re.compile(r"\s*\((&?[A-Za-z0-9])\)\s*$")
EMBEDDED_PREVIEW_TITLE = "開始画面の確認"          # CommandQuickRun.show_start_preview's LabelFrame
PREVIEW_CANCEL_CAPTIONS = ("キャンセル",)
PREVIEW_CONFIRM_CAPTIONS = ("確認して実行", "画像なしで実行")
# Step 実行設定 dialog (Window._prompt_command_run_settings), the quick-run panel's
# dialog placement (CommandStartPanelHost) and its embedded confirmation.
RUN_DIALOG_CANCEL_CAPTIONS = ("キャンセル", "開始をやめる")
RUN_DIALOG_CONFIRM_CAPTIONS = ("この設定で開始", "この内容で開始", "Commands既定で開始", "内容を確認して実行")
# The quick-run dialog contains the panel, whose (unpacked) embedded confirmation also has
# キャンセル / 内容を確認して実行: pick the window's own buttons by the listing's source
# (2026-11-10: --cancel pressed the hidden confirmation's キャンセル and left the dialog open).
RUN_DIALOG_SOURCE_CAPTIONS = {
    "quick_run_dialog": {"cancel": ("開始をやめる",), "confirm": ("この内容で開始",)},
    "quick_run_confirmation": {"cancel": ("キャンセル",), "confirm": ("内容を確認して実行",)},
}


class DialogError(Exception):
    """Reported to the bridge client as ``status`` / ``code`` / ``message``."""

    def __init__(self, status, code, message=""):
        super().__init__(message or code)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message or code)


def clean_caption(text):
    """``"はい(&Y)"`` → ``"はい"``, ``"&OK"`` → ``"OK"``."""
    text = str(text or "").replace("&&", "\x00").replace("&", "").replace("\x00", "&")
    text = _ACCELERATOR.sub("", text)
    return text.strip()


def canonical_button_name(text, ctrl_id=None):
    """The locale-independent name of a button (``yes`` / ``no`` / ``ok`` ...), or ``""``."""
    if ctrl_id in _CTRL_ID_NAMES:
        return _CTRL_ID_NAMES[ctrl_id]
    return _CAPTION_NAMES.get(clean_caption(text).lower(), "")


def button_matches(button, wanted):
    """Does ``button`` (a dict from the listings) answer to ``wanted``?"""
    want = clean_caption(wanted).lower()
    if not want:
        return False
    if want.isdigit() and button.get("ctrl_id") is not None and int(want) == int(button["ctrl_id"]):
        return True
    candidates = {str(button.get("name", "")).lower(), clean_caption(button.get("text", "")).lower(),
                  str(button.get("text", "")).strip().lower(), str(button.get("id", "")).lower()}
    return want in candidates


# --------------------------------------------------------------------- Win32
if IS_WINDOWS:
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    _user32.EnumWindows.argtypes = (_WNDENUMPROC, wintypes.LPARAM)
    _user32.EnumChildWindows.argtypes = (wintypes.HWND, _WNDENUMPROC, wintypes.LPARAM)
    _user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    _user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    _user32.IsWindowVisible.argtypes = (wintypes.HWND,)
    _user32.IsWindowEnabled.argtypes = (wintypes.HWND,)
    _user32.IsWindow.argtypes = (wintypes.HWND,)
    _user32.GetDlgCtrlID.argtypes = (wintypes.HWND,)
    _user32.GetWindow.argtypes = (wintypes.HWND, wintypes.UINT)
    _user32.GetWindow.restype = wintypes.HWND
    _user32.PostMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    _user32.SendMessageTimeoutW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM,
                                            wintypes.UINT, wintypes.UINT, ctypes.POINTER(ctypes.c_size_t))
    _user32.SendMessageTimeoutW.restype = ctypes.c_size_t


def _hwnd_value(hwnd):
    return int(hwnd or 0)


def _window_pid(hwnd):
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _class_name(hwnd):
    buffer = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buffer, 256)
    return buffer.value


def _window_text(hwnd, timeout_ms=TEXT_TIMEOUT_MS):
    """WM_GETTEXT with a timeout: a window of a thread that stopped pumping never hangs us."""
    result = ctypes.c_size_t(0)
    ok = _user32.SendMessageTimeoutW(hwnd, WM_GETTEXTLENGTH, 0, 0, SMTO_ABORTIFHUNG | SMTO_BLOCK,
                                     timeout_ms, ctypes.byref(result))
    if not ok:
        return ""
    length = int(result.value)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    ok = _user32.SendMessageTimeoutW(hwnd, WM_GETTEXT, length + 1, ctypes.addressof(buffer),
                                     SMTO_ABORTIFHUNG | SMTO_BLOCK, timeout_ms, ctypes.byref(result))
    return buffer.value if ok else ""


def _children(hwnd):
    found = []

    def collect(child, _lparam):
        found.append(_hwnd_value(child))
        return True

    _user32.EnumChildWindows(hwnd, _WNDENUMPROC(collect), 0)
    return found


def _top_level_windows():
    found = []

    def collect(hwnd, _lparam):
        found.append(_hwnd_value(hwnd))
        return True

    _user32.EnumWindows(_WNDENUMPROC(collect), 0)
    return found


def native_dialog_id(hwnd):
    return "win:0x{:X}".format(_hwnd_value(hwnd))


def _parse_native_id(dialog_id):
    text = str(dialog_id or "").strip()
    if text.lower().startswith("win:"):
        text = text[4:]
    try:
        return int(text, 0)
    except ValueError:
        return None


def describe_native_dialog(hwnd):
    """Title, Static texts and Button children of one ``#32770`` window."""
    hwnd = _hwnd_value(hwnd)
    texts, buttons = [], []
    for child in _children(hwnd):
        cls = _class_name(child)
        if cls == "Button":
            ctrl_id = int(_user32.GetDlgCtrlID(child))
            caption = _window_text(child)
            buttons.append({"text": clean_caption(caption), "raw_text": caption, "ctrl_id": ctrl_id,
                            "name": canonical_button_name(caption, ctrl_id),
                            "id": "win:0x{:X}".format(child),
                            "enabled": bool(_user32.IsWindowEnabled(child))})
        elif cls == "Static":
            text = _window_text(child)
            if text.strip():
                texts.append(text)
    owner = _user32.GetWindow(hwnd, GW_OWNER)
    return {"id": native_dialog_id(hwnd), "kind": "native", "hwnd": hwnd, "class": DIALOG_CLASS,
            "title": _window_text(hwnd), "text": texts, "buttons": buttons,
            "visible": bool(_user32.IsWindowVisible(hwnd)), "enabled": bool(_user32.IsWindowEnabled(hwnd)),
            "owner": "win:0x{:X}".format(_hwnd_value(owner)) if owner else None}


def list_native_dialogs(pid=None, include_hidden=False):
    """Every ``#32770`` top-level window of ``pid`` (default: this process)."""
    if not IS_WINDOWS:
        return []
    pid = int(pid or os.getpid())
    dialogs = []
    for hwnd in _top_level_windows():
        if _window_pid(hwnd) != pid or _class_name(hwnd) != DIALOG_CLASS:
            continue
        if not include_hidden and not _user32.IsWindowVisible(hwnd):
            continue
        dialogs.append(describe_native_dialog(hwnd))
    return dialogs


def _wait_closed(check, seconds=CLOSE_WAIT_SECONDS, sleep=time.sleep, clock=time.monotonic):
    deadline = clock() + seconds
    while True:
        if check():
            return True
        if clock() >= deadline:
            return False
        sleep(0.02)


def answer_native_dialog(dialog, button, pid=None, wait_seconds=CLOSE_WAIT_SECONDS):
    """Press ``button`` on ``dialog`` (a listing dict or an id) by posting WM_COMMAND.

    Falls back to ``BM_CLICK`` when the dialog is still open afterwards (custom
    dialog procedures that ignore WM_COMMAND from an unknown source).
    """
    if not IS_WINDOWS:
        raise DialogError(501, "unsupported", "native dialogs exist only on Windows")
    hwnd = dialog.get("hwnd") if isinstance(dialog, dict) else _parse_native_id(dialog)
    if not hwnd or not _user32.IsWindow(hwnd):
        raise DialogError(404, "no_dialog", "dialog {!r} is gone".format(dialog if not isinstance(dialog, dict)
                                                                        else dialog.get("id")))
    if _window_pid(hwnd) != int(pid or os.getpid()):
        raise DialogError(403, "foreign_window", "only this PokeCon's own dialogs can be answered")
    info = describe_native_dialog(hwnd)
    matches = [item for item in info["buttons"] if button_matches(item, button)]
    if not matches:
        raise DialogError(404, "no_button", "dialog {!r} has no button {!r}; buttons: {}".format(
            info["title"], button, [item["text"] or item["name"] for item in info["buttons"]]))
    target = matches[0]
    if not target["enabled"]:
        raise DialogError(409, "button_disabled", "button {!r} is disabled".format(target["text"]))
    button_hwnd = int(target["id"][4:], 16)
    wparam = (BN_CLICKED << 16) | (target["ctrl_id"] & 0xFFFF)
    _user32.PostMessageW(hwnd, WM_COMMAND, wparam, button_hwnd)
    method = "wm_command"
    closed = _wait_closed(lambda: not _user32.IsWindow(hwnd) or not _user32.IsWindowVisible(hwnd), wait_seconds)
    if not closed:
        result = ctypes.c_size_t(0)
        _user32.SendMessageTimeoutW(button_hwnd, BM_CLICK, 0, 0, SMTO_ABORTIFHUNG, 500, ctypes.byref(result))
        method = "bm_click"
        closed = _wait_closed(lambda: not _user32.IsWindow(hwnd) or not _user32.IsWindowVisible(hwnd), wait_seconds)
    return {"dialog": {key: info[key] for key in ("id", "kind", "title", "text")},
            "button": {key: target[key] for key in ("text", "name", "ctrl_id", "id")},
            "method": method, "closed": closed}


# ------------------------------------------------------------------ tkinter
def _iter_toplevels(root):
    """Toplevel windows anywhere under ``root`` (dialogs may be children of frames)."""
    import tkinter as tk
    stack = [root]
    seen = set()
    while stack:
        widget = stack.pop()
        try:
            children = widget.winfo_children()
        except Exception:
            continue
        for child in children:
            if str(child) in seen:
                continue
            seen.add(str(child))
            if isinstance(child, tk.Toplevel):
                yield child
            stack.append(child)


def _widget_text(widget):
    try:
        return str(widget.cget("text"))
    except Exception:
        return ""


def _is_button(widget):
    import tkinter as tk
    from tkinter import ttk
    return isinstance(widget, (tk.Button, ttk.Button))


def _is_label(widget):
    import tkinter as tk
    from tkinter import ttk
    return isinstance(widget, (tk.Label, ttk.Label, tk.Message))


def _button_enabled(widget):
    try:
        state = widget.cget("state")
    except Exception:
        return True
    try:
        if callable(getattr(widget, "instate", None)) and widget.instate(["disabled"]):
            return False
    except Exception:
        pass
    return str(state) != "disabled"


def describe_tk_dialog(toplevel, root=None):
    """A Toplevel dialog, or an embedded panel (LabelFrame) that behaves like one."""
    import tkinter as tk
    if not isinstance(toplevel, tk.Toplevel):
        return describe_embedded_panel(toplevel)
    texts, buttons = [], []
    stack = [toplevel]
    while stack:
        widget = stack.pop()
        try:
            children = widget.winfo_children()
        except Exception:
            continue
        for child in children:
            if isinstance(child, tk.Toplevel):
                continue   # nested popups are listed on their own
            if _is_button(child):
                caption = _widget_text(child)
                buttons.append({"text": clean_caption(caption), "raw_text": caption, "ctrl_id": None,
                                "name": canonical_button_name(caption), "id": "tk:" + str(child),
                                "enabled": _button_enabled(child)})
            elif _is_label(child):
                text = _widget_text(child)
                if text.strip():
                    texts.append(text)
            stack.append(child)
    try:
        grab = toplevel.grab_current()
        modal = grab is not None and (str(grab) == str(toplevel) or str(grab).startswith(str(toplevel) + "."))
    except Exception:
        modal = False
    try:
        transient = toplevel.wm_transient()
    except Exception:
        transient = ""
    try:
        title = toplevel.wm_title()
    except Exception:
        title = ""
    try:
        state = toplevel.state()
    except Exception:
        state = ""
    return {"id": "tk:" + str(toplevel), "kind": "tk", "class": toplevel.winfo_class() if hasattr(toplevel, "winfo_class") else "Toplevel",
            "title": title, "text": texts, "buttons": buttons, "visible": state in ("normal", "zoomed"),
            "modal": bool(modal), "transient": str(transient or ""), "state": state}


def _collect_widgets(widget, texts, buttons):
    import tkinter as tk
    stack = [widget]
    while stack:
        current = stack.pop()
        try:
            children = current.winfo_children()
        except Exception:
            continue
        for child in children:
            if isinstance(child, tk.Toplevel):
                continue
            if _is_button(child):
                caption = _widget_text(child)
                buttons.append({"text": clean_caption(caption), "raw_text": caption, "ctrl_id": None,
                                "name": canonical_button_name(caption), "id": "tk:" + str(child),
                                "enabled": _button_enabled(child)})
            elif _is_label(child):
                text = _widget_text(child)
                if text.strip():
                    texts.append(text)
            stack.append(child)


def describe_embedded_panel(frame):
    """A confirmation embedded in a tab (``開始画面の確認``): labels and buttons of a LabelFrame."""
    texts, buttons = [], []
    _collect_widgets(frame, texts, buttons)
    try:
        title = str(frame.cget("text"))
    except Exception:
        title = ""
    try:
        visible = bool(frame.winfo_ismapped())
    except Exception:
        visible = False
    return {"id": "tk:" + str(frame), "kind": "embedded", "class": frame.winfo_class() if hasattr(frame, "winfo_class") else "Frame",
            "title": title, "text": texts, "buttons": buttons, "visible": visible, "modal": False,
            "transient": "", "state": "mapped" if visible else "unmapped"}


def _iter_embedded_panels(root, app=None):
    """The pending embedded start confirmation: CommandQuickRun.start_preview_box, else a LabelFrame by title."""
    panel = getattr(app, "command_quick_run", None) if app is not None else None
    box = getattr(panel, "start_preview_box", None)
    seen = set()
    if box is not None:
        try:
            if box.winfo_exists():
                seen.add(str(box))
                yield box
        except Exception:
            pass
    import tkinter as tk
    from tkinter import ttk
    stack = [root]
    while stack:
        widget = stack.pop()
        try:
            children = widget.winfo_children()
        except Exception:
            continue
        for child in children:
            if isinstance(child, tk.Toplevel):
                continue
            if isinstance(child, (ttk.LabelFrame, tk.LabelFrame)) and str(child) not in seen:
                try:
                    if str(child.cget("text")) == EMBEDDED_PREVIEW_TITLE:
                        seen.add(str(child))
                        yield child
                        continue
                except Exception:
                    pass
            stack.append(child)


def list_embedded_panels(root, app=None, include_hidden=False):
    """Call on the Tk thread.  Embedded confirmations (not Toplevels) that ``dialogs`` should show too."""
    panels = []
    for frame in _iter_embedded_panels(root, app):
        try:
            info = describe_embedded_panel(frame)
        except Exception:
            continue
        if not include_hidden and not info["visible"]:
            continue
        panels.append(info)
    return panels


def list_tk_dialogs(root, include_hidden=False, app=None):
    """Call on the Tk thread.  Toplevel windows under ``root`` (and embedded confirmations) with labels and buttons."""
    dialogs = []
    for toplevel in _iter_toplevels(root):
        try:
            if not toplevel.winfo_exists():
                continue
            info = describe_tk_dialog(toplevel, root)
        except Exception:
            continue
        if not include_hidden and not info["visible"]:
            continue
        dialogs.append(info)
    dialogs.extend(list_embedded_panels(root, app, include_hidden))
    return dialogs


def preview_button(info, action):
    """The キャンセル or 確認して実行 button of a start-confirmation listing, or None."""
    captions = PREVIEW_CANCEL_CAPTIONS if action == "cancel" else PREVIEW_CONFIRM_CAPTIONS
    return caption_button(info, captions)


def caption_button(info, captions):
    """The first button of a listing whose caption is one of ``captions`` (in caption order)."""
    buttons = info.get("buttons", [])
    for caption in captions:
        for button in buttons:
            if clean_caption(button.get("text", "")) == caption:
                return button
    return None


def run_dialog_button(info, action):
    captions = (RUN_DIALOG_SOURCE_CAPTIONS.get(info.get("source"), {}).get(action)
                or (RUN_DIALOG_CANCEL_CAPTIONS if action == "cancel" else RUN_DIALOG_CONFIRM_CAPTIONS))
    return caption_button(info, captions)


def invoke_close_protocol(toplevel):
    """Run the Toplevel's WM_DELETE_WINDOW handler (what the title-bar × does); False when none."""
    try:
        command = toplevel.protocol("WM_DELETE_WINDOW")
    except Exception:
        return False
    if not command:
        return False
    toplevel.tk.call(command)
    return True


def answer_tk_dialog(root, dialog, button):
    """Call on the Tk thread.  ``invoke()`` the button of ``dialog`` (a listing dict or ``tk:`` id)."""
    dialog_id = dialog.get("id") if isinstance(dialog, dict) else str(dialog or "")
    path = dialog_id[3:] if dialog_id.lower().startswith("tk:") else dialog_id
    try:
        toplevel = root.nametowidget(path)
    except Exception:
        raise DialogError(404, "no_dialog", "dialog {!r} is gone".format(dialog_id))
    try:
        if not toplevel.winfo_exists():
            raise DialogError(404, "no_dialog", "dialog {!r} is gone".format(dialog_id))
    except DialogError:
        raise
    except Exception:
        raise DialogError(404, "no_dialog", "dialog {!r} is gone".format(dialog_id))
    info = describe_tk_dialog(toplevel, root)   # Toplevel dialog or embedded panel alike
    matches = [item for item in info["buttons"] if button_matches(item, button)]
    if not matches:
        raise DialogError(404, "no_button", "dialog {!r} has no button {!r}; buttons: {}".format(
            info["title"], button, [item["text"] for item in info["buttons"]]))
    target = matches[0]
    if not target["enabled"]:
        raise DialogError(409, "button_disabled", "button {!r} is disabled".format(target["text"]))
    widget = root.nametowidget(target["id"][3:])
    widget.invoke()
    try:
        if info.get("kind") == "embedded":
            closed = not toplevel.winfo_exists() or not toplevel.winfo_ismapped()
        else:
            closed = not toplevel.winfo_exists() or toplevel.state() != "normal"
    except Exception:
        closed = True
    return {"dialog": {key: info[key] for key in ("id", "kind", "title", "text")},
            "button": {key: target[key] for key in ("text", "name", "ctrl_id", "id")},
            "method": "invoke", "closed": closed}


def choose_dialog(dialogs, dialog_id=None, title=None, button=None):
    """Pick the one dialog a request means; ``DialogError`` when none or several fit."""
    candidates = list(dialogs)
    if dialog_id:
        wanted = str(dialog_id).strip().lower()
        candidates = [item for item in candidates if str(item.get("id", "")).lower() == wanted]
        if not candidates:
            raise DialogError(404, "no_dialog", "no open dialog with id {!r}".format(dialog_id))
    if title:
        wanted = str(title).strip()
        candidates = [item for item in candidates if wanted in str(item.get("title", ""))]
    if button:
        candidates = [item for item in candidates
                      if any(button_matches(item_button, button) for item_button in item.get("buttons", []))]
    if not candidates:
        raise DialogError(404, "no_dialog", "no open dialog matches" + (
            " title {!r}".format(title) if title else "") + (" with a button {!r}".format(button) if button else ""))
    if len(candidates) > 1:
        raise DialogError(409, "ambiguous_dialog", "several dialogs match; pass id: {}".format(
            [(item.get("id"), item.get("title")) for item in candidates]))
    return candidates[0]
