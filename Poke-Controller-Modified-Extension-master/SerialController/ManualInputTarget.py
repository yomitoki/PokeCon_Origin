"""PCからの手動操作の送り先（主画面 / 副画面）と、画面ごとの操作記録の状態（2026-11-18）。

ユーザー: 「PCからコントローラーで操作する際に主画面、副画面どちらに送るかを切り替えられるようにしたい。
および操作記録の録画状態を切り替えられるようにしたい（PCからの操作と録画状態をすぐ確認できるよう、
画面を分けることもできるようにしたい）」。

* ``ManualInputRouter``: ProController（PCゲームパッド→Switch）に Sender の代わりに渡す。
  パケットを、選んだ画面の Sender へ送る。送り先を替えたら、前の画面へ一度だけニュートラルを送り、
  ゲームパッド側に「ニュートラル確認」をやり直させる（押したままのボタンが別の Switch へ移らない）。
  送り先の画面の Commands が動いている間は送らない（副画面）。
* ``ManualInputTarget``: PokeCon 本体に一つ。送り先の Tk 変数、キーボードの送り先、
  切替時の後始末（主画面 Commands 実行中のゲームパッド停止・再開）と、PC操作パネルを持つ。
* ``PcOperationPanel``: 送り先の切替と、主画面・副画面それぞれの操作記録
  （開始 / 一時停止 / 再開 / 完了・結合）をまとめた欄。Manual Control タブの中と、
  別ウィンドウ（``open_window``）の両方に置ける。

操作記録は主画面・副画面のどちらか一方でも、両方同時でもできる。ゲームパッドは一つなので、
入力ログに入るのは送り先の画面だけ（映像はどちらも撮り続ける）。

2026-11-21 ユーザー: 最終的に2つの記録を使って2画面の連係動作を作りたいので、
「両方の記録を残す（どちらに送っているかを含めた記録）」を用意する。変換は1本ずつでよい。

* 送り先の切替は、記録中の両方の記録の ``events.jsonl`` に ``input_target`` として残す
  （区間の開始時の送り先も ``reason: segment_start`` で残す）。
* 切替で前の画面へ送ったニュートラルは実際に Switch へ届いた入力なので、前の画面の記録の
  ``inputs.jsonl`` にも入れる（1本ずつ変換したとき、押したままに見えないように）。
* ［両方］: 2本をまとめて開始 / 一時停止 / 再開 / 完了・結合し、開始時に同じ組番号
  （``session.json`` の ``pair``）を両方へ書く。保存先は今までどおり別々。ボタンは副画面が
  開いている前提なので、副画面の［● 記録開始］の横に置く（CompanionPane。ユーザー指定）。
"""
import datetime
import threading
import time
import tkinter as tk
from tkinter import ttk

MAIN = "main"
COMPANION = "companion"
LABELS = {MAIN: "主画面", COMPANION: "副画面"}
NEUTRAL_MESSAGE = "0x0003 8 80 80 80 80"

_MISSING = object()


def normalize_target(value):
    text = str(value or "").strip().lower()
    if text in (COMPANION, "2", "sub", "secondary", "pane2", "副画面"):
        return COMPANION
    return MAIN


def sender_is_open(sender):
    """Open check without ``Sender.isOpened()``'s per-call debug log (called for every packet)."""
    if sender is None:
        return False
    port = getattr(sender, "ser", _MISSING)
    try:
        if port is not _MISSING:
            return port is not None and bool(port.isOpen())
        return bool(sender.isOpened())
    except Exception:
        return False


class ManualInputRouter:
    """A Sender-like object for ``ProController.controller_loop``.

    ``sender_for(target)`` returns that pane's Sender (or None) and
    ``blocked_reason(target)`` a non-empty text while that pane must not receive
    manual input.  Only ``writeRow_wo_perf_counter`` is used by ProController.
    """

    def __init__(self, sender_for, blocked_reason=None):
        self._sender_for = sender_for
        self._blocked_reason = blocked_reason or (lambda _target: "")
        self._lock = threading.RLock()
        self._target = MAIN
        self._last_sent = {}         # id(sender) -> last packet this router sent there
        self._was_blocked = False
        self._regate_callback = None
        # The pane that received the most recent packet, or None when it was dropped.
        # ProController reports a packet right after sending it (same thread), so the
        # operation recorder can tell where it went.
        self.last_delivery = None
        self.dropped_reason = ""
        # 2026-11-21: the pane that got a releasing neutral on the last switch (or None),
        # so the operation recorder can write that real packet into that pane's record.
        self.released_on_switch = None

    @property
    def target(self):
        with self._lock:
            return self._target

    def set_regate_callback(self, callback):
        self._regate_callback = callback

    def _request_regate(self):
        callback = self._regate_callback
        if callback is not None:
            try:
                callback()
            except Exception:
                pass

    def _release_locked(self, target):
        sender = self._sender_for(target)
        if not sender_is_open(sender):
            return False
        last = self._last_sent.get(id(sender))
        if last is None or last == NEUTRAL_MESSAGE:
            # Nothing of ours is held there.  Never send a neutral packet that
            # could cut into a Command running on that pane.
            return False
        sender.writeRow_wo_perf_counter(NEUTRAL_MESSAGE, is_show=False, priority=True)
        self._last_sent[id(sender)] = NEUTRAL_MESSAGE
        return True

    def release(self, target=None):
        """Release what this router holds on ``target`` (default: the current one) and re-check neutral."""
        with self._lock:
            released = self._release_locked(self._target if target is None else normalize_target(target))
        if released:
            self._request_regate()
        return released

    def set_target(self, target):
        target = normalize_target(target)
        with self._lock:
            if target == self._target:
                return False
            released = self._release_locked(self._target)
            self.released_on_switch = self._target if released else None
            self._target = target
            self._was_blocked = False
            self.last_delivery = None
            self.dropped_reason = ""
        self._request_regate()
        return True

    def writeRow_wo_perf_counter(self, row, is_show=False, priority=True):
        regate = False
        with self._lock:
            target = self._target
            sender = self._sender_for(target)
            if not sender_is_open(sender):
                reason = "{}が未接続".format(LABELS[target])
            else:
                try:
                    reason = str(self._blocked_reason(target) or "")
                except Exception as error:
                    reason = str(error) or "送信不可"
            if reason:
                self._was_blocked = True
                self.dropped_reason = reason
                self.last_delivery = None
                return False
            if self._was_blocked:
                # The pane just became available (its Command ended, it connected).
                # Start from a fresh neutral check instead of replaying a held state.
                self._was_blocked = False
                self.dropped_reason = ""
                self.last_delivery = None
                regate = True
            else:
                sender.writeRow_wo_perf_counter(row, is_show=is_show, priority=priority)
                self._last_sent[id(sender)] = str(row)
                self.last_delivery = target
        if regate:
            self._request_regate()
            return False
        return True


def operation_state(session):
    """``none`` / ``recording`` / ``paused`` / other manifest status of an OperationCaptureSession."""
    if session is None:
        return "none"
    try:
        if session.active:
            return "recording"
        return str(session.status or "none")
    except Exception:
        return "none"


STATE_BADGES = {
    "recording": ("● 操作記録中", "#c62828", "white"),
    "paused": ("Ⅱ 一時停止中", "#b26a00", "white"),
    "finalizing": ("◐ 結合中", "#1565c0", "white"),
    "none": ("○ 操作記録なし", "#616161", "white"),
}
TOGGLE_TEXT = {"none": "● 記録開始", "recording": "Ⅱ 一時停止", "paused": "▶ 画像確認して再開"}
# 2026-11-21: ［両方］のボタン（副画面の操作記録の行。主画面・副画面の記録をまとめて操作する）
BOTH_TOGGLE_TEXT = {"none": "● 両方開始", "recording": "Ⅱ 両方一時停止", "paused": "▶ 両方再開"}
BOTH_COMPLETE_TEXT = "■ 両方完了"
BOTH_REFUSED = {
    "mixed": "主画面と副画面の記録の状態が違います",
    "unavailable": "副画面が開いていないか未接続です",
    "pending": "保存先ドライブの容量を確認しています",
}
RECORDING_STATES = ("recording", "paused")


def operation_badge(state, summary=None, finalizing=False):
    if state == "none" and finalizing:
        state = "finalizing"
    text, background, foreground = STATE_BADGES.get(state, (state, "#616161", "white"))
    if summary and state in ("recording", "paused"):
        text += "  区間{} / 入力{}行".format(summary.get("segments", 0), summary.get("input_count", 0))
    return text, background, foreground


class ManualInputTarget:
    """PokeCon-wide owner of the PC manual-input target (one per process)."""

    def __init__(self, app):
        self.app = app
        self.router = ManualInputRouter(self.sender_for, self.blocked_reason)
        self.router.set_regate_callback(self._regate_gamepad)
        root = getattr(app, "root", None)
        self.variable = tk.StringVar(master=root, value=MAIN)
        self.status = tk.StringVar(master=root, value="PC操作の送り先: 主画面")
        # 2026-11-21: ［両方］の最後の結果（副画面の状態の欄にも出す）
        self.both_message = ""
        self.window = None

    # ------------------------------------------------------------ panes
    def companion(self):
        pane = getattr(self.app, "companion_pane", None)
        if pane is None or getattr(pane, "closing", False):
            return None
        return pane

    def sender_for(self, target):
        if target == COMPANION:
            pane = self.companion()
            if pane is None or not getattr(pane, "connected", False):
                return None
            return getattr(pane, "sender", None)
        return getattr(self.app, "ser", None)

    def blocked_reason(self, target):
        if target == COMPANION:
            pane = self.companion()
            if pane is None:
                return "副画面が開いていません"
            if not getattr(pane, "connected", False):
                return "副画面が未接続"
            running = getattr(pane, "command_running", None)
            if callable(running) and running():
                return "副画面のCommands実行中"
        # The main pane keeps its long-standing rule: a main Command start
        # disconnects the gamepad (Window._suspend_pc_gamepad_for_command).
        return ""

    @property
    def target(self):
        return self.router.target

    def target_label(self):
        target = self.target
        label = LABELS[target]
        if target == COMPANION:
            pane = self.companion()
            name = getattr(getattr(pane, "name", None), "get", lambda: "")() if pane is not None else ""
            if name:
                label += "（{}）".format(name)
        return label

    def _regate_gamepad(self):
        request = getattr(getattr(self.app, "procon", None), "request_neutral_gate", None)
        if callable(request):
            request()

    def keyboard_route(self):
        """(target, KeyPress) for the global keyboard listener; KeyPress None = do not listen."""
        target = self.target
        if target == COMPANION:
            if self.blocked_reason(COMPANION):
                return COMPANION, None
            return COMPANION, getattr(self.companion(), "manual_key_press", None)
        return MAIN, getattr(self.app, "keyPress", None)

    def release(self, target):
        """Called before a pane's Command starts: free what the PC gamepad holds there."""
        return self.router.release(target)

    # ------------------------------------------------------------ switching
    def set_target(self, target, announce=True):
        target = normalize_target(target)
        if target == COMPANION and self.companion() is None:
            self._sync_variable()
            self.status.set("PC操作の送り先: 主画面（副画面を開いて接続すると切り替えられます）")
            return False
        previous = self.router.target
        changed = self.router.set_target(target)
        self._sync_variable()
        if changed:
            self._after_change(previous, target, announce)
        self.refresh_status()
        return changed

    def toggle_target(self):
        return self.set_target(MAIN if self.target == COMPANION else COMPANION)

    def _variable_changed(self):
        self.set_target(self.variable.get())

    def _sync_variable(self):
        try:
            if self.variable.get() != self.router.target:
                self.variable.set(self.router.target)
        except tk.TclError:
            pass

    def _after_change(self, previous, target, announce):
        app = self.app
        self._record_target_change(previous, target)
        sync_keyboard = getattr(app, "_sync_keyboard_listener_for_focus", None)
        if callable(sync_keyboard):
            try:
                sync_keyboard()
            except Exception:
                pass
        try:
            command_active = bool(app._command_execution_active())
        except Exception:
            command_active = False
        try:
            gamepad_on = bool(app.is_use_Pro_Controller.get())
        except Exception:
            gamepad_on = False
        if target == MAIN and command_active and gamepad_on:
            # Back to the main pane while its Command runs: the same stop as a
            # main Command start; it reconnects when the Command ends.
            suspend = getattr(app, "_suspend_pc_gamepad_for_command", None)
            if callable(suspend):
                suspend()
        elif (target == COMPANION and not gamepad_on
              and getattr(app, "_pc_gamepad_restore_after_command", False)):
            # The gamepad was stopped only for the main Command; the companion
            # pane does not need that, so give it back now.
            app._pc_gamepad_restore_after_command = False
            try:
                app.is_use_Pro_Controller.set(True)
                app.mode_change_Pro_Controller()
            except Exception:
                pass
        pane = self.companion()
        if pane is not None:
            note = getattr(pane, "note_pc_target", None)
            if callable(note):
                note(target)
        if announce:
            print("[PC操作] 送り先を{}に切り替えました。".format(self.target_label()))

    def pane_closed(self, pane=None):
        """The companion pane is gone: PC input goes back to the main pane."""
        if self.router.target == COMPANION:
            previous = self.router.target
            self.router.set_target(MAIN)
            self._sync_variable()
            self._after_change(previous, MAIN, announce=True)
        self.refresh_status()

    # ------------------------------------------------- 送り先の記録（2026-11-21）
    def _recording_sessions(self):
        """[(MAIN / COMPANION, OperationCaptureSession)] of the panes that have a session."""
        sessions = []
        main = getattr(self.app, "operation_capture_session", None)
        if main is not None:
            sessions.append((MAIN, main))
        pane = self.companion()
        companion = getattr(pane, "operation_session", None) if pane is not None else None
        if companion is not None:
            sessions.append((COMPANION, companion))
        return sessions

    def _record_release(self, target, occurred):
        """The neutral the router sent to ``target`` on a switch is a real packet: record it there."""
        if target == COMPANION:
            pane = self.companion()
            record = getattr(pane, "record_operation_input", None) if pane is not None else None
            if callable(record):
                try:
                    record(NEUTRAL_MESSAGE, occurred)
                except Exception:
                    pass
            return
        app = self.app
        session = getattr(app, "operation_capture_session", None)
        writer = getattr(app, "_operation_input_queue", None)
        try:
            accepting = (bool(getattr(app, "_operation_input_accepting", False))
                         and session is not None and session.active)
        except Exception:
            accepting = False
        if accepting and writer is not None:
            # Same path as a gamepad packet: the writer thread does the file I/O.
            writer.put((session, NEUTRAL_MESSAGE, float(occurred), "pc_gamepad"))

    def _record_target_change(self, previous, target):
        occurred = time.monotonic()
        released = getattr(self.router, "released_on_switch", None)
        self.router.released_on_switch = None
        if released is not None and released == previous:
            self._record_release(released, occurred)
        for _role, session in self._recording_sessions():
            record = getattr(session, "record_input_target", None)
            if callable(record):
                try:
                    record(target, occurred=occurred, reason="switch")
                except Exception:
                    pass

    def note_segment_started(self, session):
        """Called right after a pane's record (re)starts a section: write where PC input goes now."""
        record = getattr(session, "record_input_target", None)
        if not callable(record):
            return None
        try:
            return record(self.target, reason="segment_start")
        except Exception:
            return None

    # ------------------------------------------------- ［両方］（2026-11-21）
    def _both_note(self, text):
        """Show the result where the ［両方］ buttons are: the companion pane's status line."""
        self.both_message = str(text)
        pane = self.companion()
        status = getattr(pane, "status", None) if pane is not None else None
        if status is not None:
            try:
                status.set(text)
            except (tk.TclError, AttributeError):
                pass

    def both_operation(self):
        """State of the ［両方］ row: none / recording / paused / mixed / unavailable."""
        companion_state = self.companion_operation()[0]
        pane = self.companion()
        if companion_state == "unavailable" or not getattr(pane, "connected", False):
            return "unavailable"
        if self.both_pending():
            return "pending"      # waiting for the main pane's save-drive check
        main_state = self.main_operation()[0]
        if main_state == companion_state and main_state in BOTH_TOGGLE_TEXT:
            return main_state
        return "mixed"

    def both_can_complete(self):
        if self.both_operation() == "unavailable":
            return False
        return (self.main_operation()[0] in RECORDING_STATES
                and self.companion_operation()[0] in RECORDING_STATES)

    def toggle_both(self):
        state = self.both_operation()
        if state == "none":
            return self.start_both()
        if state == "recording":
            return self.pause_both()
        if state == "paused":
            return self.resume_both()
        self._both_note(BOTH_REFUSED.get(state, BOTH_REFUSED["mixed"])
                        + "。主画面・副画面の記録を1本ずつ操作してください。")
        return False

    @staticmethod
    def _pane_message(pane):
        status = getattr(pane, "status", None)
        try:
            return str(status.get()) if status is not None else ""
        except Exception:
            return ""

    def _pair(self, main_session, companion_session):
        pair_id = "pair_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        clock = time.monotonic()
        main_session.set_pair(
            pair_id, MAIN, COMPANION, companion_session.manifest.get("session_id", ""),
            companion_session.session_dir, clock=clock)
        companion_session.set_pair(
            pair_id, COMPANION, MAIN, main_session.manifest.get("session_id", ""),
            main_session.session_dir, clock=clock)
        return pair_id

    BOTH_PENDING_SECONDS = 15.0

    def both_pending(self):
        return time.monotonic() < float(getattr(self, "_both_pending_until", 0.0) or 0.0)

    def _when_main_disk_ready(self, key, action, then):
        """Call ``then()`` once the main pane's save-drive check has passed.

        2026-11-21 実機: 主画面の開始・再開は、保存先ドライブの容量確認（別スレッド）が済んで
        から行われる（_operation_disk_space_ok の on_ready）。待たずに主画面の状態を見ると
        「開始できなかった」と判断して副画面を始めず、主画面だけが後から始まっていた。
        先に同じ確認を頼み、済んだら主画面→副画面の順に進める（容量不足なら呼ばれない）。
        """
        check = getattr(self.app, "_operation_disk_space_ok", None)
        if not callable(check):
            return then()

        def ready():
            self._both_pending_until = 0.0
            then()
        result = check(show_popup=True, force=True, continuation_key=key, on_ready=ready)
        if result is None:
            # Expires by itself: a capacity violation drops the continuation (with its popup).
            self._both_pending_until = time.monotonic() + self.BOTH_PENDING_SECONDS
            self._both_note("保存先ドライブの容量を確認しています。済んだら両方の記録を{}します。".format(action))
            return None
        if not result:
            self._both_note("保存先ドライブの容量が足りないため、両方とも{}していません。".format(action))
            return False
        return then()

    def start_both(self):
        """主画面→副画面の順に記録を始め、同じ組番号を両方に書く。送り先は押す前のまま。"""
        if self.both_operation() != "none":
            self._both_note("［両方開始］は、主画面・副画面とも記録していない時だけ使えます。")
            return False
        previous = self.target
        return self._when_main_disk_ready(
            "both-operation-start", "開始", lambda: self._start_both_now(previous))

    def _start_both_now(self, previous):
        if self.both_operation() != "none":
            self._both_note("主画面・副画面の記録の状態が変わったため、両方開始をやめました。")
            return False
        app = self.app
        app.start_operation_capture()
        main_session = getattr(app, "operation_capture_session", None)
        if operation_state(main_session) != "recording":
            self._both_note("主画面の記録を開始できなかったため、副画面は開始していません。")
            return False
        pane = self.companion()
        if pane is None or not pane.start_operation_capture():
            self._both_note("副画面の記録を開始できませんでした（主画面だけ記録中です）: "
                            + self._pane_message(pane))
            return False
        companion_session = pane.operation_session
        try:
            pair_id = self._pair(main_session, companion_session)
        except Exception as error:
            pair_id = ""
            self._both_note("両方の記録を開始しましたが、組番号を書けませんでした: " + str(error))
        # Each start pointed the PC input at its own pane; give back the user's choice.
        self.set_target(previous)
        if pair_id:
            self._both_note("● 両方の記録を開始しました（組 {}）。PC操作の送り先: {}".format(
                pair_id, self.target_label()))
        return True

    def pause_both(self):
        pane = self.companion()
        if self.both_operation() != "recording" or pane is None:
            self._both_note("［両方一時停止］は、主画面・副画面とも記録中の時だけ使えます。")
            return False
        # The companion pane pauses on a worker thread; start it first so both sections end together.
        companion_ok = bool(pane.pause_operation_capture())
        main_ok = bool(self.app.pause_operation_capture(quiet=True))
        if companion_ok and main_ok:
            self._both_note("Ⅱ 両方の記録を一時停止しました。")
            return True
        self._both_note("一時停止できなかった画面があります（主画面: {} / 副画面: {}）。".format(
            "済" if main_ok else "未", "済" if companion_ok else "未"))
        return False

    def resume_both(self):
        pane = self.companion()
        if self.both_operation() != "paused" or pane is None:
            self._both_note("［両方再開］は、主画面・副画面とも一時停止中の時だけ使えます。")
            return False
        previous = self.target
        return self._when_main_disk_ready(
            "both-operation-resume", "再開", lambda: self._resume_both_now(previous))

    def _resume_both_now(self, previous):
        pane = self.companion()
        if self.both_operation() != "paused" or pane is None:
            self._both_note("主画面・副画面の記録の状態が変わったため、両方再開をやめました。")
            return False
        app = self.app
        app.resume_operation_capture()
        if operation_state(getattr(app, "operation_capture_session", None)) != "recording":
            self._both_note("主画面を再開しなかったため、副画面も再開していません。")
            return False
        if not pane.resume_operation_capture():
            self._both_note("副画面を再開できませんでした（主画面だけ記録中です）: "
                            + self._pane_message(pane))
            return False
        self.set_target(previous)
        self._both_note("▶ 両方の記録を再開しました。PC操作の送り先: " + self.target_label())
        return True

    def complete_both(self, ask=True):
        if not self.both_can_complete():
            self._both_note("［両方完了・結合］は、主画面・副画面とも記録中か一時停止中の時だけ使えます。")
            return False
        if ask:
            from tkinter import messagebox
            if not messagebox.askyesno(
                    "両方の操作記録を完了",
                    "主画面・副画面の入力記録と全録画区間を、それぞれ結合します（保存先は別々）。\n"
                    "完了後はDevStudioで1本ずつ編集できます。続行しますか？",
                    parent=getattr(self.app, "root", None)):
                return False
        pane = self.companion()
        companion_ok = bool(pane.complete_operation_capture(ask=False))
        self.app.complete_operation_capture(ask=False)
        main_ok = getattr(self.app, "operation_capture_session", None) is None
        if companion_ok and main_ok:
            self._both_note("◐ 両方の記録を結合しています（保存先は別々）。")
            return True
        self._both_note("完了できなかった画面があります（主画面: {} / 副画面: {}）。{}".format(
            "済" if main_ok else "未", "済" if companion_ok else "未", self._pane_message(pane)))
        return False

    # ------------------------------------------------------------ status
    def refresh_status(self):
        text = "PC操作の送り先: " + self.target_label()
        reason = self.blocked_reason(self.target) if self.target == COMPANION else ""
        if not reason and self.router.dropped_reason and self.router.last_delivery is None:
            reason = self.router.dropped_reason
        if reason:
            text += "（送信停止中: {}）".format(reason)
        try:
            if self.status.get() != text:
                self.status.set(text)
        except tk.TclError:
            pass
        return text

    def main_operation(self):
        app = self.app
        session = getattr(app, "operation_capture_session", None)
        state = operation_state(session)
        summary = session.summary() if session is not None else None
        finalizing = False
        alive = getattr(app, "_operation_finalize_jobs", None) or {}
        try:
            finalizing = any(thread.is_alive() for thread in alive.values())
        except Exception:
            finalizing = False
        return state, summary, finalizing

    def companion_operation(self):
        pane = self.companion()
        if pane is None:
            return "unavailable", None, False
        session = getattr(pane, "operation_session", None)
        state = operation_state(session)
        summary = session.summary() if session is not None else None
        finalizing = bool(getattr(pane, "operation_finalizing", None))
        return state, summary, finalizing

    # ------------------------------------------------------------ actions
    def toggle_operation(self, target):
        target = normalize_target(target)
        if target == COMPANION:
            pane = self.companion()
            toggle = getattr(pane, "toggle_operation_capture", None)
            return toggle() if callable(toggle) else False
        app = self.app
        state = operation_state(getattr(app, "operation_capture_session", None))
        if state == "none":
            return app.start_operation_capture()
        if state == "recording":
            return app.pause_operation_capture()
        if state == "paused":
            return app.resume_operation_capture()
        return False

    def complete_operation(self, target):
        target = normalize_target(target)
        if target == COMPANION:
            pane = self.companion()
            complete = getattr(pane, "complete_operation_capture", None)
            return complete() if callable(complete) else False
        return self.app.complete_operation_capture()

    def open_window(self):
        window = self.window
        if window is not None:
            try:
                if window.winfo_exists():
                    window.deiconify()
                    window.lift()
                    return window
            except tk.TclError:
                pass
        window = tk.Toplevel(self.app.root)
        window.title("PC操作パネル")
        # Opened by the user's click on this PokeCon, so keeping it with the
        # parent is allowed (CODEX_HANDOFF 表示FPS要件 11: no system topmost).
        window.transient(self.app.root)
        window.resizable(True, False)
        PcOperationPanel(window, self, separate=True).pack(fill="both", expand=True, padx=6, pady=6)
        window.protocol("WM_DELETE_WINDOW", self._close_window)
        self.window = window
        return window

    def _close_window(self):
        window, self.window = self.window, None
        if window is not None:
            try:
                window.destroy()
            except tk.TclError:
                pass


class PcOperationPanel(ttk.Frame):
    """送り先の切替と、主画面・副画面それぞれの操作記録をまとめた欄。"""

    POLL_MS = 250

    def __init__(self, parent, controller, separate=False):
        super().__init__(parent)
        self.controller = controller
        self.columnconfigure(1, weight=1)
        target_row = ttk.Frame(self)
        target_row.grid(row=0, column=0, columnspan=3, sticky="ew")
        ttk.Label(target_row, text="PC操作の送り先:").pack(side="left", padx=(0, 4))
        self.target_buttons = {}
        for target in (MAIN, COMPANION):
            button = tk.Radiobutton(
                target_row, text=LABELS[target] + "へ送る", value=target,
                variable=controller.variable, indicatoron=False, width=12,
                selectcolor="#2e7d32", command=controller._variable_changed)
            button.pack(side="left", padx=2)
            self.target_buttons[target] = button
        if not separate:
            ttk.Button(target_row, text="別ウィンドウで表示",
                       command=controller.open_window).pack(side="right")
        ttk.Label(self, textvariable=controller.status, wraplength=440).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(2, 0))
        gamepad = getattr(controller.app, "pc_gamepad_input_status", None)
        if gamepad is not None:
            gamepad_row = ttk.Frame(self)
            gamepad_row.grid(row=2, column=0, columnspan=3, sticky="w")
            ttk.Label(gamepad_row, text="ゲームパッド:").pack(side="left")
            ttk.Label(gamepad_row, textvariable=gamepad).pack(side="left")
        self.rows = {}
        for index, target in enumerate((MAIN, COMPANION)):
            name = ttk.Label(self, text=LABELS[target], width=6)
            name.grid(row=3 + index, column=0, sticky="w", pady=2)
            badge = tk.Label(self, text="", anchor="w", padx=6)
            badge.grid(row=3 + index, column=1, sticky="ew", pady=2)
            buttons = ttk.Frame(self)
            buttons.grid(row=3 + index, column=2, sticky="e")
            toggle = ttk.Button(buttons, text=TOGGLE_TEXT["none"], width=16,
                                command=lambda value=target: controller.toggle_operation(value))
            toggle.pack(side="left", padx=1)
            complete = ttk.Button(buttons, text="■ 完了・結合",
                                  command=lambda value=target: controller.complete_operation(value))
            complete.pack(side="left", padx=1)
            self.rows[target] = (name, badge, toggle, complete)
        # 2026-11-21: ［両方開始］は副画面が開いている前提なので、副画面の［● 記録開始］の横に置く。
        ttk.Label(self, text="操作記録は主画面・副画面のどちらか一方でも両方でも撮れます。"
                             "入力ログに入るのは送り先の画面だけです（記録を開始・再開すると送り先もその画面に切り替わります）。"
                             "2本をまとめて撮るときは、副画面の［● 両方開始］を使います。送り先の切替は両方の記録に残ります。",
                  wraplength=440, foreground="#555555").grid(row=5, column=0, columnspan=3, sticky="w", pady=(2, 0))
        self._shown = {}
        self._after = None
        self.refresh()

    def _set(self, widget, key, **options):
        if self._shown.get(key) != options:
            self._shown[key] = options
            try:
                widget.configure(**options)
            except tk.TclError:
                pass

    def refresh(self):
        self._after = None
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        controller = self.controller
        controller._sync_variable()
        controller.refresh_status()
        companion = controller.companion()
        connected = companion is not None and getattr(companion, "connected", False)
        self._set(self.target_buttons[COMPANION], "target_companion",
                  state="normal" if connected or controller.target == COMPANION else "disabled")
        for target in (MAIN, COMPANION):
            name, badge, toggle, complete = self.rows[target]
            if target == MAIN:
                state, summary, finalizing = controller.main_operation()
            else:
                state, summary, finalizing = controller.companion_operation()
            if state == "unavailable":
                self._set(badge, target + "badge", text="副画面が開いていません", bg="#9e9e9e", fg="white")
                self._set(toggle, target + "toggle", text=TOGGLE_TEXT["none"], state="disabled")
                self._set(complete, target + "complete", state="disabled")
                continue
            text, background, foreground = operation_badge(state, summary, finalizing)
            if state == "recording" and controller.target != target:
                text += "（入力は{}へ送信中）".format(LABELS[controller.target])
            self._set(badge, target + "badge", text=text, bg=background, fg=foreground)
            usable = state in TOGGLE_TEXT and (target == MAIN or connected)
            self._set(toggle, target + "toggle", text=TOGGLE_TEXT.get(state, TOGGLE_TEXT["none"]),
                      state="normal" if usable else "disabled")
            self._set(complete, target + "complete",
                      state="normal" if state in ("recording", "paused") else "disabled")
        try:
            self._after = self.after(self.POLL_MS, self.refresh)
        except tk.TclError:
            self._after = None

    def destroy(self):
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        super().destroy()
