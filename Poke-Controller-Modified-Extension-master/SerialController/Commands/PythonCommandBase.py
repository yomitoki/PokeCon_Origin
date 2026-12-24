#!/usr/bin/env python3
# -*- coding: utf-8 -*-
from __future__ import annotations
from typing import TYPE_CHECKING

from abc import abstractclassmethod
from typing import List, Tuple, Optional
import threading
import time
from time import sleep
import random
from logging import getLogger, DEBUG, NullHandler
import os
import os.path
import datetime
import linecache
import string
import sys

try:
    from plyer import notification

    flag_import_plyer = True
except Exception:
    flag_import_plyer = False
from Settings import GuiSettings
from ImageProcessing import ImageProcessing, crop_image, getImage, opneImage

from LineNotify import Line_Notify
from DiscordNotify import Discord_Notify
from Commands import CommandBase
from Commands.Keys import Hat, KeyPress
from ThreadCancellation import raise_in_thread, request_stop_flags
import DetectionMarginLog

if TYPE_CHECKING:
    from Window import PokeControllerApp
    from GuiAssets import CaptureArea
    from Camera import Camera
    from Commands.Sender import Sender
    from Commands.Keys import Button, Hat, Stick, Direction


# the class For notifying stop signal is sent from Main window
class StopThread(Exception):
    pass


# Python command


class PythonCommand(CommandBase.Command):
    def __init__(self):
        super(PythonCommand, self).__init__()
        self._logger = getLogger(__name__)
        self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        self.keys = None
        self.thread = None
        self.alive = True
        # CommandsAssist can pause one command without freezing replacement
        # commands that use the same process-wide Command.isPause flag.
        self.pause_requested = False
        # A Step-debug worker may use the initialized command while its main
        # thread is intentionally paused at the state-function boundary.
        self._pause_bypass_threads = set()
        self._cleanup_started = False
        self.postProcess = None
        # DevStudio execution-path capture is opt-in and is installed by the
        # Commands worker itself.  This avoids a 0.1-second stack sampler that
        # tends to observe only wait/sleep lines and miss short branches.
        self._execution_trace_request = None
        self._execution_trace_active = False
        self._execution_trace_complete = False
        self._execution_trace_stop_requested = False
        self._execution_trace_started = 0.0
        self._execution_trace_deadline = 0.0
        self._execution_trace_previous = None
        self._execution_trace_events = []
        self._execution_trace_event_by_key = {}
        self._execution_trace_file_cache = {}
        self._execution_trace_lock = threading.Lock()
        # Commands focused-repair capture is also opt-in.  Unlike the full
        # ten-second execution-path trace, its global hook returns a local
        # tracer only for the named functions.  Calls outside those functions
        # therefore do not pay a per-line collection cost.
        self._focus_trace_request = None
        self._focus_trace_active = False
        self._focus_trace_complete = False
        self._focus_trace_stop_requested = False
        self._focus_trace_targets = set()
        self._focus_trace_root = ""
        self._focus_trace_previous = None
        self._focus_trace_thread_ident = 0
        self._focus_trace_events = []
        self._focus_trace_sequence = 0
        self._focus_trace_dropped = 0
        self._focus_trace_depths = {}
        self._focus_trace_file_cache = {}
        self._focus_trace_lock = threading.Lock()
        try:
            self.Line = Line_Notify()
        except Exception:
            # LINE Notify API終了後もCommandsを起動できるようにする。
            self.Line = None
        self.Discord = Discord_Notify()

    @staticmethod
    def _normalize_focus_trace_target(value):
        value = str(value or "").strip()
        if value.startswith("self."):
            value = value[5:]
        value = value.split("(", 1)[0].strip().rstrip(".")
        if "." in value:
            value = value.rsplit(".", 1)[-1]
        return value

    def request_focus_repair_trace(self, targets, project_root=""):
        """Ask the Commands worker to trace lines in selected functions.

        The request is installed by the worker at its next normal pause/stop
        checkpoint.  Tk only drains the resulting in-memory events.
        """
        # PokeCon arms focused recording immediately before start(), when the
        # worker object does not exist yet.  Keeping this as a pending request
        # lets do_safe() install the hook before the first command line runs.
        normalized = []
        for value in targets or ():
            name = self._normalize_focus_trace_target(value)
            if name and name not in normalized:
                normalized.append(name)
        if not normalized:
            return False
        with self._focus_trace_lock:
            if self._focus_trace_request or self._focus_trace_active:
                return False
            self._focus_trace_events = []
            self._focus_trace_sequence = 0
            self._focus_trace_dropped = 0
            self._focus_trace_depths = {}
            self._focus_trace_file_cache = {}
            self._focus_trace_complete = False
            self._focus_trace_stop_requested = False
            self._focus_trace_request = {
                "targets": normalized,
                "project_root": os.path.normcase(os.path.abspath(
                    str(project_root or os.getcwd()))),
            }
        return True

    def request_focus_repair_trace_stop(self):
        self._focus_trace_stop_requested = True

    def focus_repair_trace_snapshot(self, drain=False):
        """Return focused events; ``drain`` transfers them to the recorder."""
        with self._focus_trace_lock:
            events = [dict(event) for event in self._focus_trace_events]
            if drain:
                self._focus_trace_events = []
            return {
                "requested": bool(self._focus_trace_request),
                "active": bool(self._focus_trace_active),
                "complete": bool(self._focus_trace_complete),
                "targets": sorted(self._focus_trace_targets),
                "event_count": len(events),
                "dropped": int(self._focus_trace_dropped),
                "events": events,
            }

    def _service_focus_repair_trace(self):
        if self.thread is not threading.current_thread():
            return
        with self._focus_trace_lock:
            request = self._focus_trace_request
            if not request or self._focus_trace_active:
                return
            self._focus_trace_request = None
            self._focus_trace_active = True
            self._focus_trace_complete = False
            self._focus_trace_targets = set(request["targets"])
            self._focus_trace_root = str(request["project_root"])
            self._focus_trace_previous = (
                self._execution_trace_previous
                if self._execution_trace_active else sys.gettrace())
            self._focus_trace_thread_ident = threading.get_ident()
        # A full execution-path trace already receives every event.  It also
        # forwards matching events to the focused collector below.
        if not self._execution_trace_active:
            sys.settrace(self._focus_repair_global_trace)
            # The request is commonly serviced by wait()/checkIfAlive() after
            # a target function has already entered.  Attach the local tracer
            # to matching active callers so the first in-flight occurrence is
            # represented instead of waiting for the next call.
            current = sys._getframe().f_back
            while current is not None:
                if self._focus_trace_frame_is_target(current):
                    current.f_trace = self._focus_repair_local_trace
                    self._append_focus_trace_event(current, "call")
                current = current.f_back

    def _focus_trace_file_is_target(self, filename):
        filename = os.path.normcase(os.path.abspath(str(filename or "")))
        cached = self._focus_trace_file_cache.get(filename)
        if cached is not None:
            return cached
        try:
            target = (filename.lower().endswith(".py") and os.path.commonpath(
                [filename, self._focus_trace_root]) == self._focus_trace_root)
        except (OSError, ValueError):
            target = False
        self._focus_trace_file_cache[filename] = target
        return target

    def _focus_trace_frame_is_target(self, frame):
        return (str(frame.f_code.co_name) in self._focus_trace_targets
                and self._focus_trace_file_is_target(frame.f_code.co_filename))

    def _focus_trace_location(self, frame, include_callers=False):
        """Snapshot the target and its project-local runtime callers.

        Caller capture is limited to call/return boundaries.  Per-line events
        stay as cheap as the existing focused trace, while common-function
        monitoring can still resolve every concrete Step caller dynamically.
        """
        filename = os.path.abspath(frame.f_code.co_filename)
        line = int(frame.f_lineno)
        location = {
            "file": filename,
            "function": str(frame.f_code.co_name),
            "line": line,
            "source": linecache.getline(filename, line).strip(),
        }
        if not include_callers:
            return location
        stack = []
        current = frame.f_back
        while current is not None and len(stack) < 32:
            caller_file = os.path.abspath(current.f_code.co_filename)
            if self._focus_trace_file_is_target(caller_file):
                caller_line = int(current.f_lineno)
                stack.append({
                    "file": caller_file,
                    "function": str(current.f_code.co_name),
                    "line": caller_line,
                    "source": linecache.getline(
                        caller_file, caller_line).strip(),
                })
            current = current.f_back
        if stack:
            location["stack"] = stack
            location["direct_caller"] = str(
                stack[0].get("function", "") or "")
        return location

    def _append_focus_trace_event(self, frame, event):
        if not self._focus_trace_frame_is_target(frame):
            return
        now = time.monotonic()
        filename = os.path.abspath(frame.f_code.co_filename)
        line = int(frame.f_lineno)
        function_name = str(frame.f_code.co_name)
        with self._focus_trace_lock:
            # Tk drains this list every camera update.  Bound a stalled GUI or
            # recorder so tracing can never grow memory without limit.
            if len(self._focus_trace_events) >= 40000:
                self._focus_trace_dropped += 1
                return
            depth = int(self._focus_trace_depths.get(function_name, 0) or 0)
            if event == "call":
                depth += 1
                self._focus_trace_depths[function_name] = depth
            elif event == "return":
                depth = max(1, depth)
            self._focus_trace_sequence += 1
            self._focus_trace_events.append({
                "sequence": self._focus_trace_sequence,
                "monotonic": now,
                "time": datetime.datetime.now().isoformat(
                    timespec="milliseconds"),
                "phase": str(event),
                "focus_function": function_name,
                "focus_depth": depth,
                "location": self._focus_trace_location(
                    frame, include_callers=event in ("call", "return")),
            })
            if event == "return":
                remaining = max(0, depth - 1)
                if remaining:
                    self._focus_trace_depths[function_name] = remaining
                else:
                    self._focus_trace_depths.pop(function_name, None)

    def _focus_repair_global_trace(self, frame, event, _argument):
        if self._focus_trace_stop_requested:
            previous = self._focus_trace_previous
            self._finish_focus_repair_trace()
            return previous
        if event == "call" and self._focus_trace_frame_is_target(frame):
            self._append_focus_trace_event(frame, event)
            return self._focus_repair_local_trace
        return None

    def _focus_repair_local_trace(self, frame, event, _argument):
        if self._focus_trace_stop_requested:
            previous = self._focus_trace_previous
            self._finish_focus_repair_trace()
            return previous
        if event in ("line", "return"):
            self._append_focus_trace_event(frame, event)
        return self._focus_repair_local_trace

    def _finish_focus_repair_trace(self):
        if (self.thread is not threading.current_thread()
                and self._focus_trace_thread_ident != threading.get_ident()):
            self._focus_trace_stop_requested = True
            return
        with self._focus_trace_lock:
            active = bool(self._focus_trace_active)
            requested = bool(self._focus_trace_request)
        if not active and not requested:
            return
        if requested and not active:
            with self._focus_trace_lock:
                self._focus_trace_request = None
                self._focus_trace_complete = True
                self._focus_trace_stop_requested = False
            return
        previous = self._focus_trace_previous
        # Do not replace the temporary full execution-path hook.  Its finish
        # method restores the previous hook after its own capture ends.
        if not self._execution_trace_active:
            sys.settrace(previous)
        with self._focus_trace_lock:
            self._focus_trace_active = False
            self._focus_trace_request = None
            self._focus_trace_complete = True
            self._focus_trace_stop_requested = False
            self._focus_trace_targets = set()
            self._focus_trace_depths = {}
            self._focus_trace_previous = None
            self._focus_trace_thread_ident = 0

    def request_execution_path_trace(self, duration=10.0, project_root=""):
        """Ask the running Commands thread to collect executed source lines."""
        worker = self.thread
        if worker is None or not worker.is_alive():
            return False
        duration = min(30.0, max(1.0, float(duration)))
        with self._execution_trace_lock:
            if self._execution_trace_request or self._execution_trace_active:
                return False
            self._execution_trace_events = []
            self._execution_trace_event_by_key = {}
            self._execution_trace_file_cache = {}
            self._execution_trace_complete = False
            self._execution_trace_stop_requested = False
            self._execution_trace_request = {
                "duration": duration,
                "project_root": os.path.normcase(os.path.abspath(
                    str(project_root or os.getcwd()))),
            }
        return True

    def request_execution_path_trace_stop(self):
        """Request an early stop; the Commands thread removes its own hook."""
        self._execution_trace_stop_requested = True

    def execution_path_trace_snapshot(self, include_events=False):
        """Return trace progress without inspecting the worker's call stack."""
        with self._execution_trace_lock:
            events = ([dict(event) for event in self._execution_trace_events]
                      if include_events else [])
            request = bool(self._execution_trace_request)
            active = bool(self._execution_trace_active)
            complete = bool(self._execution_trace_complete)
            started = float(self._execution_trace_started or 0.0)
            deadline = float(self._execution_trace_deadline or 0.0)
        return {
            "requested": request,
            "active": active,
            "complete": complete,
            "started": started,
            "deadline": deadline,
            "elapsed": max(0.0, time.monotonic() - started) if started else 0.0,
            "event_count": len(events) if include_events else len(
                self._execution_trace_events),
            "events": events,
        }

    def _service_execution_path_trace(self):
        """Install the line hook from the Commands worker, never Tk's thread."""
        if self.thread is not threading.current_thread():
            return
        self._service_focus_repair_trace()
        with self._execution_trace_lock:
            request = self._execution_trace_request
            if not request or self._execution_trace_active:
                return
            self._execution_trace_request = None
            self._execution_trace_active = True
            self._execution_trace_complete = False
            self._execution_trace_started = time.monotonic()
            self._execution_trace_deadline = (
                self._execution_trace_started + float(request["duration"]))
            self._execution_trace_root = str(request["project_root"])
            self._execution_trace_previous = sys.gettrace()
        sys.settrace(self._execution_path_line_trace)

    def _execution_path_file_is_target(self, filename):
        filename = os.path.normcase(os.path.abspath(str(filename or "")))
        cached = self._execution_trace_file_cache.get(filename)
        if cached is not None:
            return cached
        try:
            target = (filename.lower().endswith(".py") and os.path.commonpath(
                [filename, self._execution_trace_root]) == self._execution_trace_root)
        except (OSError, ValueError):
            target = False
        self._execution_trace_file_cache[filename] = target
        return target

    def _execution_path_line_trace(self, frame, event, _argument):
        if self._focus_trace_active and event in ("call", "line", "return"):
            self._append_focus_trace_event(frame, event)
        if (self._execution_trace_stop_requested
                or time.monotonic() >= self._execution_trace_deadline):
            previous = self._execution_trace_previous
            self._finish_execution_path_trace()
            return previous
        if event != "line" or not self._execution_path_file_is_target(
                frame.f_code.co_filename):
            return self._execution_path_line_trace
        filename = os.path.abspath(frame.f_code.co_filename)
        line = int(frame.f_lineno)
        key = (os.path.normcase(filename), line)
        existing = self._execution_trace_event_by_key.get(key)
        if existing is not None:
            existing["hit_count"] = int(existing.get("hit_count", 1)) + 1
            return self._execution_path_line_trace
        if len(self._execution_trace_events) >= 12000:
            self._execution_trace_stop_requested = True
            return self._execution_path_line_trace
        now = time.monotonic()
        try:
            from CommandMonitorRecording import runtime_state_snapshot, state_path_text
            states = runtime_state_snapshot(self)
            step_path = state_path_text(states)
        except (ImportError, TypeError, ValueError):
            states = {}
            step_path = ""
        trace_event = {
            "time": datetime.datetime.now().isoformat(timespec="milliseconds"),
            "event": "execution_path",
            "states": states,
            "step_path": step_path,
            "chunk_time": max(0.0, now - self._execution_trace_started),
            "command_time": max(0.0, now - self._execution_trace_started),
            "video_time": max(0.0, now - self._execution_trace_started),
            "hit_count": 1,
            "location": {
                "file": filename,
                "function": str(frame.f_code.co_name),
                "line": line,
                "source": linecache.getline(filename, line).strip(),
            },
        }
        self._execution_trace_event_by_key[key] = trace_event
        self._execution_trace_events.append(trace_event)
        return self._execution_path_line_trace

    def _finish_execution_path_trace(self):
        """Remove a worker-local hook and retain the collected coverage."""
        if self.thread is not threading.current_thread():
            self._execution_trace_stop_requested = True
            return
        with self._execution_trace_lock:
            active = bool(self._execution_trace_active)
            requested = bool(self._execution_trace_request)
        if not active and not requested:
            return
        if requested and not active:
            with self._execution_trace_lock:
                self._execution_trace_request = None
                self._execution_trace_complete = True
                self._execution_trace_stop_requested = False
            return
        previous = self._execution_trace_previous
        if self._focus_trace_active:
            sys.settrace(self._focus_repair_global_trace)
        else:
            sys.settrace(previous)
        with self._execution_trace_lock:
            self._execution_trace_active = False
            self._execution_trace_request = None
            self._execution_trace_complete = True
            self._execution_trace_stop_requested = False
            self._execution_trace_previous = None

    def pausedecorator(func):
        """
        一時停止を実現するためのデコレータです。
        戻り値が3つある関数に使用されます。
        """

        def inner(self, *args, **kwargs):
            # Check before the next controller operation as well as after it.
            # Manual control can therefore take ownership without waiting for
            # another complete press/wait cycle.
            self.checkIfAlive()
            result = func(self, *args, **kwargs)
            self.checkIfAlive()
            return result

        return inner

    @classmethod
    def get_detection_targets(cls):
        """Return image-match definitions for Commands > Image match debug.

        Override in a command without constructing/running the command:
        ``[{"name": "target", "path": "...png", "threshold": 0.8,
        "roi": (x, y, width, height)}]``.  ``roi`` is optional; all-zero
        means the whole camera frame.  The base default keeps older commands
        compatible and simply exposes no targets.
        """
        return []

    def show_var(self):
        """
        一時停止時に内部変数の一覧を表示します。
        表示対象は自動化スクリプト側でselfにて定義した変数のみです。
        """
        var_dict = vars(self)  # 重い
        del_dict = [
            "isRunning",
            "message_dialogue",
            "socket0",
            "mqtt0",
            "keys",
            "thread",
            "alive",
            "postProcess",
            "Line",
            "Discord",
            "_logger",
            "_pause_bypass_threads",
            "camera",
            "gui",
            "ImgProc",
        ]
        print("--------内部変数一覧--------")
        for k, v in var_dict.items():
            if k not in del_dict:
                print(k, "=", v)
        print("----------------------------")

    @abstractclassmethod
    def do(self):
        """
        自動化スクリプト側でオーバーライトされるため、処理の記述はありません。
        """
        pass

    def do_safe(self, ser: Sender):
        """
        自動化スクリプト実行準備→実行→終了処理を順番に行います。
        """
        if self.keys is None:
            self.keys = KeyPress(ser)
            self.keys.init_hat()
        self._service_execution_path_trace()

        global flag_import_plyer
        try:
            if self.alive:
                if self.isWinNotStart:
                    if flag_import_plyer:
                        notification.notify(
                            title=f"{self.app_name} (profile:{self.profilename})",
                            message=f"{self.cur_command_name} started.",
                            timeout=5,
                        )
                    else:
                        print('"plyer" is not installed.')
                if self.isLineNotStart:
                    self.LINE_text(f"{self.app_name} (profile:{self.profilename})\n{self.cur_command_name} started.")
                if self.isDiscordNotStart:
                    self.discord_text(f"{self.app_name} (profile:{self.profilename})\n{self.cur_command_name} started.")
                while True:
                    try:
                        self.do()
                        break
                    except StopThread:
                        raise
                    except Exception as command_error:
                        try:
                            from CommandRunOptions import perform_failure_save_recovery
                            retry = perform_failure_save_recovery(
                                self, command_error)
                        except (ImportError, TypeError, ValueError):
                            retry = False
                        if not retry:
                            raise
                self.finish()
        except StopThread:
            print("-- finished successfully. --")
            self._logger.info("Command finished successfully")
            if self.isWinNotEnd:
                if flag_import_plyer:
                    notification.notify(
                        title=f"{self.app_name} (profile:{self.profilename})",
                        message=f"{self.cur_command_name} finished.",
                        timeout=5,
                    )
                else:
                    print('"plyer" is not installed.')
            if self.isLineNotEnd:
                self.LINE_text(f"{self.app_name} (profile:{self.profilename})\n{self.cur_command_name} finished.")
            if self.isDiscordNotEnd:
                self.discord_text(f"{self.app_name} (profile:{self.profilename})\n{self.cur_command_name} finished.")
        except Exception as e:
            if self.keys is None:
                self.keys = KeyPress(ser)
                self.keys.init_hat()
            print("Interrupt:cmd(黒い画面)を確認してください。")
            print(e)
            self._logger.warning("Command stopped unexpectedly", exc_info=True)
            import traceback

            traceback.print_exc()
            # Window.py may redirect sys.stderr into an Output panel.  Keep
            # the same traceback visible in the original black console too.
            if sys.__stderr__ is not None and sys.stderr is not sys.__stderr__:
                print("Interrupt: コマンド実行中に例外が発生しました。", file=sys.__stderr__)
                traceback.print_exc(file=sys.__stderr__)
            self.alive = False
        finally:
            self._finish_execution_path_trace()
            self._finish_focus_repair_trace()
            self._cleanup_started = True
            self.alive = False
            self.pause_requested = False
            try:
                if self.keys is not None:
                    self.keys.end()
            except Exception as error:
                self._logger.warning("Command key release failed: %s", error)
            self.keys = None
            collection = getattr(self, "_native_image_collection", None)
            if collection is not None:
                # PNGs drain on their own bounded writer; never hold command
                # cleanup, recording finalization, or the Tk thread on disk.
                collection.close()
            if self.thread is threading.current_thread():
                self.thread = None
            post_process = self.postProcess
            self.postProcess = None
            if post_process is not None:
                post_process()

    def start(self, ser: Sender, postProcess: PokeControllerApp.stopPlayPost):
        """
        自動化スクリプトをスレッドに割り当てて実行します。
        """
        self.alive = True
        self.pause_requested = False
        self._cleanup_started = False
        self.socket0.alive = True
        self.mqtt0.alive = True
        self.postProcess = postProcess
        self.template_path_name = "./Template/"
        if not self.thread:
            self._begin_graphics()
            self.thread = threading.Thread(target=self.do_safe, args=(ser,))
            self.thread.start()

    def end(self, ser: Sender):
        self.socket0.alive = False
        self.mqtt0.alive = False
        self.sendStopRequest()

    def sendStopRequest(self):
        # This method can be called from Tk's GUI thread.  It must only set
        # cancellation flags and must never enter checkIfAlive(), which may be
        # waiting on a CommandsAssist/Step-debug pause owned by another thread.
        request_stop_flags(self)
        print("-- sent a stop request. --")
        self._logger.info("Sending stop request")

    def force_stop(self):
        """Request stop and interrupt a Python-bytecode worker immediately."""
        self.sendStopRequest()
        worker = self.thread
        interrupted = False if self._cleanup_started else raise_in_thread(worker, StopThread)
        self._logger.warning("Force stop async interruption: %s", interrupted)
        return interrupted

    # NOTE: Use this function if you want to get out from a command loop by yourself
    def finish(self):
        """
        自動化スクリプトを終了します。(自動化スクリプト内で意図的に終了したい場合に使用。)
        """
        self.alive = False
        self.socket0.alive = False
        self.mqtt0.alive = False
        self.end(self.keys.ser)

    # press button at duration times(s)
    @pausedecorator
    def press(self, buttons: Button | Hat | Stick | Direction, duration: float = 0.1, wait: float = 0.1):
        """
        ボタンを押す。
        """
        self.keys.input(buttons)
        self.wait(duration)
        self.keys.inputEnd(buttons)
        self.wait(wait)
        self.checkIfAlive()

    # press button at duration times(s) repeatedly
    def pressRep(
        self,
        buttons: Button | Hat | Stick | Direction,
        repeat: int,
        duration: float = 0.1,
        interval: float = 0.1,
        wait: float = 0.1,
    ):
        """
        ボタンを複数回押す。
        """
        for i in range(0, repeat):
            self.press(buttons, duration, 0 if i == repeat - 1 else interval)
        self.wait(wait)

    # add hold buttons
    @pausedecorator
    def hold(self, buttons: Button | Hat | Stick | Direction, wait: float = 0.1):
        """
        ボタンを押したままの状態にする。
        """
        self.keys.hold(buttons)
        self.wait(wait)

    # release holding buttons
    @pausedecorator
    def holdEnd(self, buttons: Button | Hat | Stick | Direction):
        """
        ボタンを離した状態にする。
        """
        self.keys.holdEnd(buttons)
        self.checkIfAlive()

    # do nothing at wait time(s)
    @pausedecorator
    def short_wait(self, wait: float):
        """
        指定時間待機する。
        """
        # The old busy loop monopolized the interpreter and made Software-
        # Controller input visibly lag while a command was running.
        self._interruptible_sleep(wait)
        self.checkIfAlive()

    # do nothing at wait time(s)
    @pausedecorator
    def wait(self, wait: float):
        """
        指定時間待機する。
        """
        self._interruptible_sleep(wait)
        self.checkIfAlive()

    def etc_sendCommand(self, command_name, wait: float = 0.04,
                        duration: Optional[float] = None):
        """Send a readable D-pad command used by generated story sources.

        ``duration`` is explicit for operation-recording output.  Omitting it
        retains the familiar ZA_story rhythm: hold for ``wait`` seconds and
        wait the same amount once more after release.
        """
        hats = {
            "Lbutton_up": Hat.TOP,
            "Lbutton_up_right": Hat.TOP_RIGHT,
            "Lbutton_right": Hat.RIGHT,
            "Lbutton_down_right": Hat.BTM_RIGHT,
            "Lbutton_down": Hat.BTM,
            "Lbutton_down_left": Hat.BTM_LEFT,
            "Lbutton_left": Hat.LEFT,
            "Lbutton_up_left": Hat.TOP_LEFT,
        }
        command_name = str(command_name)
        if command_name.endswith("_push"):
            base_name = command_name[:-5]
            if base_name in hats:
                self.hold(hats[base_name], wait=wait)
                return
        if command_name.endswith("_pull") or command_name.endswith("_release"):
            suffix = "_pull" if command_name.endswith("_pull") else "_release"
            base_name = command_name[:-len(suffix)]
            if base_name in hats:
                self.holdEnd(hats[base_name])
                self.wait(wait)
                return
        if command_name not in hats:
            raise ValueError("Unknown Switch command: " + command_name)
        explicit_duration = duration is not None
        duration = max(0.0, float(wait if duration is None else duration))
        self.press(
            hats[command_name], duration=duration,
            wait=max(0.0, float(wait)) if explicit_duration else duration)

    def _interruptible_sleep(self, seconds: float):
        """Yield the GIL while retaining prompt pause/stop checkpoints."""
        deadline = time.perf_counter() + max(0.0, float(seconds))
        while self.alive:
            self._service_execution_path_trace()
            if (self.pause_requested or self.isPause) and \
                    threading.get_ident() not in self._pause_bypass_threads:
                self.checkIfAlive()
            remaining = deadline - time.perf_counter()
            if remaining <= 0:
                return
            sleep(min(remaining, 0.01))

    def request_pause(self):
        self.pause_requested = True

    def resume(self):
        self.pause_requested = False

    def begin_pause_bypass(self):
        self._pause_bypass_threads.add(threading.get_ident())

    def end_pause_bypass(self):
        self._pause_bypass_threads.discard(threading.get_ident())

    def checkIfAlive(self):
        """
        Aliveフラグの状態を確認する。
        AliveフラグがFalseなら終了処理を行う。
        """
        self._service_execution_path_trace()
        showed_variables = False
        bypass_pause = threading.get_ident() in self._pause_bypass_threads
        while self.alive and (self.isPause or self.pause_requested) and not bypass_pause:
            if not showed_variables:
                self.show_var()
                showed_variables = True
            # A short sleeping checkpoint keeps manual controller and camera
            # threads responsive; no interpreter/GIL spin is required.
            sleep(0.02)
        if not self.alive:
            self._cleanup_started = True
            self.keys.end()
            self.keys = None
            self.thread = None

            if self.postProcess is not None:
                self.postProcess()
                self.postProcess = None

            # raise exception for exit working thread
            self._logger.info("Exit from command successfully")
            raise StopThread("exit successfully")
        else:
            return True

    # direct serial
    def direct_serial(self, serialcommands: list, waittime: list):
        # 余計なものが付いている可能性があるので確認して削除する
        checkedcommands = []
        for row in serialcommands:
            checkedcommands.append(row.replace("\r", "").replace("\n", ""))
        self.keys.serialcommand_direct_send(checkedcommands, waittime)

    # Reload COM port (temporary function)
    def reload_com_port(self):
        if self.keys.ser.isOpened():
            print("Port is already opened and being closed.")
            self.keys.ser.closeSerial()
            # self.keyPress = None (ここでNoneはNGなはず)
            self.reload_com_port()
        else:
            if self.keys.ser.openSerial(
                GuiSettings().com_port.get(), GuiSettings().com_port_name.get(), GuiSettings().baud_rate.get()
            ):
                print("COM Port " + str(GuiSettings().com_port.get()) + " connected successfully")
                self._logger.debug("COM Port " + str(GuiSettings().com_port.get()) + " connected successfully")
                # self.keyPress = None (ここでNoneはNGなはず)

    def LINE_text(self, txt: str, token: str = "token"):
        # 送信
        try:
            self.Line.send_message(txt, token=token)
        except Exception:
            pass

    def discord_text(self, content: str = "", index: int = 0, keys: str = "DISCORD_WEBHOOK"):
        # webhook_urlのindex指定とkey設定
        if index != 0 and keys == "DISCORD_WEBHOOK":
            keys = f"DISCORD_WEBHOOK{index}"
        elif index == 0 and keys != "DISCORD_WEBHOOK":
            pass
        elif index != 0 and keys != "DISCORD_WEBHOOK":
            keys = f"DISCORD_WEBHOOK{index}"
        else:
            pass

        # 送信
        try:
            self.Discord.send_message(notification_message=content, keys=keys)
        except Exception:
            pass


def generateRandomCharacter(n: int):
    """
    指定数のランダムな文字列を生成する
    Contributor: kochan (敬称略)
    """
    c = string.ascii_lowercase + string.ascii_uppercase + string.digits
    return "".join([random.choice(c) for _ in range(n)])


def convertCv2Format(crop_fmt: int | str = "", crop: List[int] = []) -> Tuple(List[int], List[int]):  # type: ignore
    """
    リストをopencv/pillow形式に対応するよう変換する。
    ・Pillow形式
    x軸(横軸),y軸(縦軸),画像の左上が原点
    crop_fmt=1: [x軸始点, y軸始点, x軸終点, y軸終点] (res_pillowとして出力されるリスト)
    crop_fmt=2: [x軸始点, y軸始点, トリミング後の画像のサイズ(横), トリミング後の画像のサイズ(縦)]
    crop_fmt=3: [x軸始点, x軸終点, y軸始点, y軸終点]
    crop_fmt=4: [x軸始点, トリミング後の画像のサイズ(横), y軸始点, トリミング後の画像のサイズ(縦)]
    ・opencv形式(y, xの順番)
    crop_fmt=11: [y軸始点, x軸始点, y軸終点, x軸終点]
    crop_fmt=12: [y軸始点, x軸始点, トリミング後の画像のサイズ(縦), トリミング後の画像のサイズ(横)]
    crop_fmt=13: [y軸始点, y軸終点, x軸始点, x軸終点] (res_cv2として出力されるリスト)
    crop_fmt=14: [y軸始点, トリミング後の画像のサイズ(縦), x軸始点, トリミング後の画像のサイズ(横)]
    """

    try:
        # pillow形式
        if crop_fmt == 1 or crop_fmt == "1":
            res_cv2 = [crop[1], crop[3], crop[0], crop[2]]
        elif crop_fmt == 2 or crop_fmt == "2":
            res_cv2 = [crop[1], crop[1] + crop[3], crop[0], crop[0] + crop[2]]
        elif crop_fmt == 3 or crop_fmt == "3":
            res_cv2 = [crop[2], crop[3], crop[0], crop[1]]
        elif crop_fmt == 4 or crop_fmt == "4":
            res_cv2 = [crop[2], crop[2] + crop[3], crop[0], crop[0] + crop[1]]
        # opencv形式
        elif crop_fmt == 11 or crop_fmt == "11":
            res_cv2 = [crop[0], crop[2], crop[1], crop[3]]
        elif crop_fmt == 12 or crop_fmt == "12":
            res_cv2 = [crop[0], crop[0] + crop[2], crop[1], crop[1] + crop[3]]
        elif crop_fmt == 13 or crop_fmt == "13":
            res_cv2 = [crop[0], crop[1], crop[2], crop[3]]
        elif crop_fmt == 14 or crop_fmt == "14":
            res_cv2 = [crop[0], crop[0] + crop[1], crop[2], crop[2] + crop[3]]
        else:
            res_cv2 = [crop[1], crop[3], crop[0], crop[2]]
        res_pillow = [res_cv2[2], res_cv2[0], res_cv2[3], res_cv2[1]]
    except Exception:
        res_cv2 = []
        res_pillow = []

    return res_cv2, res_pillow


class ImageProcPythonCommand(PythonCommand):
    template_path_name = "./Template/"
    capture_path_name = "./Captures/"

    def __init__(self, cam: Camera, gui: CaptureArea = None):
        super(ImageProcPythonCommand, self).__init__()

        self._logger = getLogger(__name__)
        self._logger.addHandler(NullHandler())
        self._logger.setLevel(DEBUG)
        self._logger.propagate = True

        self.camera = cam
        self.gui = gui
        self._camera_frame_unavailable_logged = False
        self._command_start_frame_sequence = None
        self._require_new_frame_after_start = False

    def start(self, ser, postProcess):
        """Start after marking the current camera frame as pre-command data."""
        frame_sequence = getattr(self.camera, "frameSequence", None)
        wait_for_frame = getattr(self.camera, "waitForFrame", None)
        if callable(frame_sequence) and callable(wait_for_frame):
            self._command_start_frame_sequence = frame_sequence()
            self._require_new_frame_after_start = True
        else:
            self._command_start_frame_sequence = None
            self._require_new_frame_after_start = False
        return super().start(ser, postProcess)

    def _read_camera_frame(self):
        """Return only live input; never reuse a stalled camera's last frame."""
        if self._require_new_frame_after_start:
            baseline = self._command_start_frame_sequence
            try:
                sequence, frame = self.camera.waitForFrame(
                    baseline, timeout=0.75)
            except (AttributeError, TypeError, ValueError):
                sequence, frame = baseline, None
            if sequence != baseline:
                self._command_start_frame_sequence = sequence
            if frame is not None and sequence != baseline:
                self._require_new_frame_after_start = False
            else:
                frame = None
        elif hasattr(self.camera, "readFreshFrame"):
            frame = self.camera.readFreshFrame(timeout=0.75)
        else:
            frame = self.camera.readFrame()
        if frame is None:
            if not self._camera_frame_unavailable_logged:
                message = "Cameraの新しい映像がないため画像処理を待機します。"
                print(message)
                self._logger.warning(message)
                self._camera_frame_unavailable_logged = True
            return None
        if self._camera_frame_unavailable_logged:
            self._logger.info("Cameraの映像入力が復帰しました。")
            self._camera_frame_unavailable_logged = False
        return frame

    def pausedecorator2(func):
        """
        一時停止を実現するためのデコレータです。
        戻り値が1つある関数に使用されます。
        """

        def inner(self, *args, **kwargs):
            res = func(self, *args, **kwargs)
            if self.isPause:
                self.show_var()
            while self.isPause:
                sleep(0.5)
                self.checkIfAlive()
            return res

        return inner

    def pausedecorator3(func):
        """
        一時停止を実現するためのデコレータです。
        戻り値が3つある関数に使用されます。
        """

        def inner(self, *args, **kwargs):
            res1, res2, res3 = func(self, *args, **kwargs)
            if self.isPause:
                self.show_var()
            while self.isPause:
                sleep(0.5)
                self.checkIfAlive()
            return res1, res2, res3

        return inner

    def get_filespec(self, filename: str, mode: str = "t") -> str:
        """
        画像ファイルの保存パスを取得する。

        入力が絶対パスの場合は、modeに合わせて、`template_path_name/capture_path_name`につなげずに返す。

        Args:
            filename (str): 保存名／保存パス
            mode (str): 相対パスの種類

        Returns:
            str: _description_
        """
        if os.path.isabs(filename):
            return filename
        elif mode == "c":
            return os.path.join(self.capture_path_name, filename)
        elif mode == "t":
            return os.path.join(self.template_path_name, filename)
        else:
            return filename

    def setTemplateDir(self, path):
        self.template_path_name = path

    def getCameraImage(self, crop_fmt: int | str = "", crop: List[int] = []) -> ImageProcessing.image_type:
        """
        カメラから画像データを取得する
        """
        # crop_fmtに応じてcropの中身を並び替える
        crop_cv2, _ = convertCv2Format(crop_fmt=crop_fmt, crop=crop)

        # カメラの画像を取得
        src = self._read_camera_frame()
        if src is None:
            return None

        # トリミング
        cropped_image = crop_image(src, crop=crop_cv2)

        return cropped_image

    def openImage(self, filename: str, mode: str = "t") -> ImageProcessing.image_type:
        """
        指定されたパスの画像データを取得する
        """
        image = getImage(self.get_filespec(filename, mode=mode), mode="color")
        return image

    @pausedecorator2
    def isContainTemplate(
        self,
        template_path: str,
        threshold: float = 0.7,
        use_gray: bool = True,
        show_value: bool = False,
        show_position: bool = True,
        show_only_true_rect: bool = True,
        ms: float = 2000,
        crop_fmt: int | str = "",
        crop: List[int] = [],
        mask_path: str = None,
        use_gpu: bool = False,
        BGR_range: Optional[dict] = None,
        threshold_binary: Optional[int] = None,
        crop_template: List[int] = [],
        show_image: bool = False,
        color: List[str] = ["blue", "red", "orange"],
    ) -> bool:
        """
        現在のスクリーンショットと指定した画像のテンプレートマッチングを行います。
        色の違いを考慮しないのであればパフォーマンスの点からuse_grayをTrueにしてグレースケール画像を使うことを推奨します。
        """

        # crop_fmtに応じてcropの中身を並び替える
        crop_cv2, crop_pillow = convertCv2Format(crop_fmt=crop_fmt, crop=crop)
        crop_template_cv2, _ = convertCv2Format(crop_fmt=crop_fmt, crop=crop_template)

        # カメラの画像を取得
        src = self._read_camera_frame()
        if src is None:
            return False

        # テンプレート画像を取得
        if isinstance(template_path, ImageProcessing.image_type):
            template_image = template_path
        else:
            template_image = getImage(self.get_filespec(template_path, mode="t"), mode="color")

        # マスク画像を取得
        if isinstance(mask_path, ImageProcessing.image_type):
            mask_image = mask_path
        else:
            mask_image = (
                getImage(self.get_filespec(mask_path, mode="t"), mode="binary") if mask_path is not None else None
            )

        # テンプレートマッチング
        res, max_loc, width, height, max_val = ImageProcessing(use_gpu=use_gpu).isContainTemplate(
            src,
            template_image,
            mask_image=mask_image,
            threshold=threshold,
            use_gray=use_gray,
            crop=crop_cv2,
            BGR_range=BGR_range,
            threshold_binary=threshold_binary,
            crop_template=crop_template_cv2,
            show_image=show_image,
        )

        # テンプレートマッチングの結果(類似度)を表示する
        if show_value or self.isSimilarity:
            tm_mode = "NCC" if mask_path is not None else "ZNCC"
            print(f"{template_path} {tm_mode} value: {max_val}")

        # 検知の余裕を集計する（判定は変えない）
        if isinstance(template_path, str):
            DetectionMarginLog.record(self, template_path, template_path, max_val, threshold, res)

        # canvasに検出位置を表示
        if show_position:
            if crop_pillow != []:
                max_loc = list(max_loc)
                max_loc[0] += crop_pillow[0]
                max_loc[1] += crop_pillow[1]
            tag = str(time.perf_counter()) + str(random.random())
            if res:
                self.displayRectangle(max_loc, width, height, tag, ms, color=[color[0], color[2]], crop=crop_pillow)
            elif not show_only_true_rect:
                self.displayRectangle(max_loc, width, height, tag, ms, color=[color[1], color[2]], crop=crop_pillow)
            else:
                pass

        return res

    @pausedecorator3
    def isContainTemplate_max(
        self,
        template_path_list: List[str],
        threshold: float = 0.7,
        use_gray: bool = True,
        show_value: bool = False,
        show_position: bool = True,
        show_only_true_rect: bool = True,
        ms: float = 2000,
        crop_fmt: int | str = "",
        crop: List[int] = [],
        mask_path_list: List[str] = [],
        BGR_range: Optional[dict] = None,
        threshold_binary: Optional[int] = None,
        crop_template: List[int] = [],
        show_image: bool = False,
        color: List[str] = ["blue", "red", "orange"],
    ) -> Tuple(int, List[float], List[bool]):  # type: ignore
        """
        # 現在のスクリーンショットと指定した複数の画像のテンプレートマッチングを行います。
        # 相関値が最も大きい値となった画像のインデックス、各画像のテンプレートマッチングの閾値、閾値判定結果を返します。
        # 色の違いを考慮しないのであればパフォーマンスの点からuse_grayをTrueにしてグレースケール画像を使うことを推奨します。
        """

        # crop_fmtに応じてcropの中身を並び替える
        crop_cv2, crop_pillow = convertCv2Format(crop_fmt=crop_fmt, crop=crop)
        crop_template_cv2, _ = convertCv2Format(crop_fmt=crop_fmt, crop=crop_template)

        # カメラの画像を取得
        src = self._read_camera_frame()
        if src is None:
            count = len(template_path_list)
            return (0 if count else -1), [0.0] * count, [False] * count

        # テンプレート画像を取得
        template_image_list = []
        for i in template_path_list:
            if isinstance(i, ImageProcessing.image_type):
                template_image_list.append(i)
            else:
                template_image_list.append(getImage(self.get_filespec(i, mode="t"), mode="color"))

        # マスク画像を取得
        mask_image_list = []
        if mask_path_list is not None:
            for i in mask_path_list:
                if isinstance(i, ImageProcessing.image_type):
                    mask_image_list.append(i)
                else:
                    mask_image_list.append(getImage(self.get_filespec(i, mode="t"), mode="binary"))

        # テンプレートマッチング
        max_idx, max_val_list, max_loc_list, width_list, height_list, judge_list = ImageProcessing(
            use_gpu=False
        ).isContainTemplate_max(
            src,
            template_image_list,
            mask_image_list=mask_image_list,
            threshold=threshold,
            use_gray=use_gray,
            crop=crop_cv2,
            BGR_range=BGR_range,
            threshold_binary=threshold_binary,
            crop_template=crop_template_cv2,
            show_image=show_image,
        )

        # テンプレートマッチングの結果(類似度)を表示する
        if show_value or self.isSimilarity:
            tm_mode = "ZNCC" if (mask_path_list == [] or mask_path_list is None) else "NCC"
            for template_path, max_val in zip(template_path_list, max_val_list):
                print(f"{template_path} {tm_mode} value: {max_val}")

        # 検知の余裕を集計する（判定は変えない）
        for template_path, max_val, judge in zip(template_path_list, max_val_list, judge_list):
            if isinstance(template_path, str):
                DetectionMarginLog.record(self, template_path, template_path, max_val, threshold, judge)

        # canvasに検出位置を表示
        if show_position:
            if crop_pillow != []:
                max_loc_list[max_idx] = list(max_loc_list[max_idx])
                max_loc_list[max_idx][0] += crop_pillow[0]
                max_loc_list[max_idx][1] += crop_pillow[1]
            tag = str(time.perf_counter()) + str(random.random())
            if True in judge_list:
                self.displayRectangle(
                    max_loc_list[max_idx],
                    width_list[max_idx],
                    height_list[max_idx],
                    tag,
                    ms,
                    color=[color[0], color[2]],
                    crop=crop_pillow,
                )
            elif not show_only_true_rect:
                self.displayRectangle(
                    max_loc_list[max_idx],
                    width_list[max_idx],
                    height_list[max_idx],
                    tag,
                    ms,
                    color=[color[1], color[2]],
                    crop=crop_pillow,
                )
            else:
                pass

        return max_idx, max_val_list, judge_list

    @pausedecorator2
    def isContainTemplateGPU(
        self,
        template_path: str,
        threshold: float = 0.7,
        use_gray: bool = True,
        show_value: bool = False,
        show_position: bool = True,
        show_only_true_rect: bool = True,
        ms: float = 2000,
        crop_fmt: int | str = "",
        crop: List[int] = [],
        mask_path: str = None,
        BGR_range: Optional[dict] = None,
        threshold_binary: Optional[int] = None,
        crop_template: List[int] = [],
        show_image: bool = False,
        color: List[str] = ["blue", "red", "orange"],
    ) -> bool:
        """
        現在のスクリーンショットと指定した画像のテンプレートマッチングを行います。
        テンプレートマッチングにGPUを使用します。
        色の違いを考慮しないのであればパフォーマンスの点からuse_grayをTrueにしてグレースケール画像を使うことを推奨します。
        """
        # テンプレートマッチング
        res = self.isContainTemplate(
            template_path,
            threshold=threshold,
            use_gray=use_gray,
            show_value=show_value,
            show_position=show_position,
            show_only_true_rect=show_only_true_rect,
            ms=ms,
            crop_fmt=crop_fmt,
            crop=crop,
            mask_path=mask_path,
            use_gpu=True,
            BGR_range=BGR_range,
            threshold_binary=threshold_binary,
            crop_template=crop_template,
            show_image=show_image,
            color=color,
        )

        return res

    @pausedecorator2
    def isContainedImage(
        self,
        image_path: str,
        threshold: float = 0.7,
        use_gray: bool = True,
        show_value: bool = False,
        show_position: bool = True,
        show_only_true_rect: bool = True,
        ms: float = 2000,
        crop_fmt: int | str = "",
        crop: List[int] = [],
        mask_path: str = None,
        use_gpu: bool = False,
        BGR_range: Optional[dict] = None,
        threshold_binary: Optional[int] = None,
        crop_template: List[int] = [],
        show_image: bool = False,
        color: List[str] = ["blue", "red", "orange"],
    ) -> bool:
        """
        指定した画像に対して現在のスクリーンショットから生成したテンプレート画像を用いてテンプレートマッチングを行います。
        色の違いを考慮しないのであればパフォーマンスの点からuse_grayをTrueにしてグレースケール画像を使うことを推奨します。
        """

        # crop_fmtに応じてcropの中身を並び替える
        crop_cv2, crop_pillow = convertCv2Format(crop_fmt=crop_fmt, crop=crop)
        crop_template_cv2, crop_template_pillow = convertCv2Format(crop_fmt=crop_fmt, crop=crop_template)

        # カメラの画像を取得
        template_image = self._read_camera_frame()
        if template_image is None:
            return False

        # テンプレートマッチング対象画像を取得
        if isinstance(image_path, ImageProcessing.image_type):
            image = image_path
        else:
            image = getImage(self.get_filespec(image_path, mode="t"), mode="color")

        # マスク画像を取得
        if isinstance(mask_path, ImageProcessing.image_type):
            mask_image = mask_path
        else:
            mask_image = (
                getImage(self.get_filespec(mask_path, mode="t"), mode="binary") if mask_path is not None else None
            )

        # テンプレートマッチング
        res, _, width, height, max_val = ImageProcessing(use_gpu=use_gpu).isContainTemplate(
            image,
            template_image,
            mask_image=mask_image,
            threshold=threshold,
            use_gray=use_gray,
            crop=crop_cv2,
            BGR_range=BGR_range,
            threshold_binary=threshold_binary,
            crop_template=crop_template_cv2,
            show_image=show_image,
        )

        # テンプレートマッチングの結果(類似度)を表示する
        if show_value or self.isSimilarity:
            tm_mode = "NCC" if mask_path is not None else "ZNCC"
            print(f"capture_image {tm_mode} value: {max_val}")

        # canvasに検出位置を表示
        if show_position:
            tag = str(time.perf_counter()) + str(random.random())
            if res:
                self.displayRectangle(
                    crop_template_pillow[0:2], width, height, tag, ms, color=[color[0], color[2]], crop=[]
                )
            elif not show_only_true_rect:
                self.displayRectangle(
                    crop_template_pillow[0:2], width, height, tag, ms, color=[color[1], color[2]], crop=[]
                )
            else:
                pass

        return res

    def displayRectangle(
        self,
        max_loc: tuple,
        width: int,
        height: int,
        tag: str = None,
        ms: float = 2000,
        color: List[str] = ["blue", "orange"],
        crop_fmt: int | str = "",
        crop: List[int] = [],
    ):
        """
        GUIの画面に四角形を表示します。
        互換性維持のため、gui/canvas(元をたどると同じ変数)の両方に対応します。
        """
        # crop_fmtに応じてcropの中身を並び替える
        _, crop_pillow = convertCv2Format(crop_fmt=crop_fmt, crop=crop)

        top_left = max_loc
        bottom_right = (top_left[0] + width + 1, top_left[1] + height + 1)
        if self.gui is not None:
            canvas = self.gui
        else:
            canvas = self.canvas

        if tag is None:
            tag = generateRandomCharacter(10)

        if self.gui is not None or self.isGuide:
            if crop_pillow != []:
                canvas.ImgRect(*crop_pillow[0:2], *crop_pillow[2:4], outline=color[1], tag=tag, ms=int(ms), flag=False)
            canvas.ImgRect(*top_left, *bottom_right, outline=color[0], tag=tag, ms=int(ms))
        else:
            pass

    def displayText(
        self,
        position: tuple,
        txt: str,
        tag: str = None,
        ms: int = 2000,
        font: str = "UD デジタル 教科書体 NP-B",
        fontsize: int = 20,
        color: str = "black",
    ):
        if self.gui is not None:
            canvas = self.gui
        else:
            canvas = self.canvas

        ft = (font, fontsize)

        if tag is None:
            tag = generateRandomCharacter(10)

        if self.gui is not None or self.isGuide:
            canvas.ImgText(position[0], position[1], txt=txt, tag=tag, ms=int(ms), ft=ft, color=color)
        else:
            pass

    def saveCapture(self, filename: str = None, crop_fmt: int | str = "", crop: List[int] = [], mode: bool = True):
        """
        画面をキャプチャします。
        (camera.saveCaptureと同じ機能。)
        """

        # crop_fmtに応じてcropの中身を並び替える
        crop_cv2, _ = convertCv2Format(crop_fmt=crop_fmt, crop=crop)

        # カメラの画像を取得
        src = self._read_camera_frame()
        if src is None:
            return False

        # ファイル名を設定する
        if filename is None or filename == "":
            dt_now = datetime.datetime.now()
            filename = dt_now.strftime("%Y-%m-%d_%H-%M-%S") + ".png"
        else:
            filename = filename + ".png"
        if mode:
            save_path = self.get_filespec(filename, mode="c")
        else:
            save_path = self.get_filespec(filename, mode="n")

        # 画像を保存する
        ImageProcessing().saveImage(src, filename=save_path, crop=crop_cv2)

    def popupImage(self, crop_fmt: int | str = "", crop: List[int] = [], title: str = "image"):
        """
        popupで画像を表示する
        """
        # crop_fmtに応じてcropの中身を並び替える
        crop_cv2, _ = convertCv2Format(crop_fmt=crop_fmt, crop=crop)

        # カメラの画像を取得
        src = self._read_camera_frame()
        if src is None:
            return False

        opneImage(src, crop=crop_cv2, title=title)

    def LINE_image(self, txt: str, crop_fmt: int | str = "", crop: List[int] = [], token: str = "token"):
        """
        Lineにテキストと画像を通知します。
        """
        # crop_fmtに応じてcropの中身を並び替える
        crop_cv2, _ = convertCv2Format(crop_fmt=crop_fmt, crop=crop)

        # カメラの画像を取得
        src = self._read_camera_frame()
        if src is None:
            return False

        # トリミング
        cropped_image = crop_image(src, crop=crop_cv2)

        # 送信
        try:
            self.Line.send_message(txt, cropped_image, token)
        except Exception:
            pass

    def discord_image(
        self,
        content: str = "",
        index: int = 0,
        crop_fmt: int | str = "",
        crop: List[int] = [],
        keys: str | list = "DISCORD_WEBHOOK",
    ):
        """
        Discordにテキストと画像を通知します。
        """
        # crop_fmtに応じてcropの中身を並び替える
        crop_cv2, _ = convertCv2Format(crop_fmt=crop_fmt, crop=crop)

        # カメラの画像を取得
        src = self._read_camera_frame()
        if src is None:
            return False

        # トリミング
        cropped_image = crop_image(src, crop=crop_cv2)

        # webhook_urlのindex指定とkey設定
        if index != 0 and keys == "DISCORD_WEBHOOK":
            keys = f"DISCORD_WEBHOOK{index}"
        elif index == 0 and keys != "DISCORD_WEBHOOK":
            pass
        elif index != 0 and keys != "DISCORD_WEBHOOK":
            keys = f"DISCORD_WEBHOOK{index}"
        else:
            pass

        # 送信
        try:
            self.Discord.send_message(notification_message=content, image=cropped_image, keys=keys)
        except Exception:
            pass
