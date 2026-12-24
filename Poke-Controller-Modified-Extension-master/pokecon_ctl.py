#!/usr/bin/env python3
"""pokecon_ctl.py - drive a running PokeCon through its external control bridge.

Standard library only, so any Python 3 can run it.  The target PokeCon must
have the bridge turned on: Manual Control tab -> "Claude Code操作を許可", or
``pokecon_ctl.py on`` (PokeCon_ブリッジON.bat) while that PokeCon is running.
When it is off, the descriptor file is absent and every call fails fast.

Examples
--------
  python pokecon_ctl.py on               # turn the bridge on in the running PokeCon
  python pokecon_ctl.py on --idle-minutes 0 --wait 20
  python pokecon_ctl.py list
  python pokecon_ctl.py status
  python pokecon_ctl.py press A                      # one 150 ms tap
  python pokecon_ctl.py press A --ms 100 --repeat 3 --interval-ms 400
  python pokecon_ctl.py press UP                     # D-pad
  python pokecon_ctl.py press A B --ms 120           # simultaneous
  python pokecon_ctl.py stick L --angle 90 --ms 500  # left stick up for 0.5 s
  python pokecon_ctl.py seq A:150 wait:500 B:150 LS@90:800 hold:ZL A:100 release:ZL
  python pokecon_ctl.py frame --out frame.png --scale 0.5
  python pokecon_ctl.py commands
  python pokecon_ctl.py select ZA_story
  python pokecon_ctl.py start            # or: start ZA_story
  python pokecon_ctl.py stop
  python pokecon_ctl.py reload           # the main pane's Commands only
  python pokecon_ctl.py --pane 2 reload  # the companion pane's Commands only (main may keep running)
  python pokecon_ctl.py output --tail 40
  python pokecon_ctl.py off              # turn the bridge off from here
  python pokecon_ctl.py --pane 2 status  # the companion pane (2画面目 / 副画面)
  python pokecon_ctl.py --pane 2 press A # its Switch, not the main one
  python pokecon_ctl.py --pane 2 frame --out sub.png
  python pokecon_ctl.py dialogs               # popups PokeCon is showing (title, text, buttons)
  python pokecon_ctl.py dialog-answer --button OK          # press OK on the one open popup
  python pokecon_ctl.py dialog-answer --button yes --id win:0x1234
  python pokecon_ctl.py start-preview          # is a start confirmation (開始画面の確認) pending?
  python pokecon_ctl.py start-preview --confirm   # press 確認して実行 (409 while still loading)
  python pokecon_ctl.py start-preview --cancel    # press キャンセル
  python pokecon_ctl.py run-dialog                # is the Step実行設定 / 開始位置 dialog holding Start & Reload?
  python pokecon_ctl.py run-dialog --cancel       # キャンセル / 開始をやめる (or the window's ×)
  python pokecon_ctl.py run-dialog --confirm      # この設定で開始 / この内容で開始
  python pokecon_ctl.py run-dialog --list-steps --filter CANARI      # start Step candidates and debug items
  python pokecon_ctl.py run-dialog --step 3_STORY_CANARI_28 --debug ResetDebug=1 --debug BATTLE_DEBUG=0   # select only
  python pokecon_ctl.py run-dialog --step 3_STORY_CANARI_28 --confirm  # select, then press the start button
  python pokecon_ctl.py start ZA_story --step 3_STORY_CANARI_28 --debug ResetDebug=1 --debug BATTLE_DEBUG=1 --debug Debug_A_Check=1 --confirm
  python pokecon_ctl.py --pane 2 start ZA_story --step 3_STORY_CANARI_28 --debug ResetDebug=1 --confirm
  python pokecon_ctl.py start "SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)" --mode trade_send --confirm   # start tab (the name as `commands` lists it); a tab confirmation is reported (tab_start)
  python pokecon_ctl.py run-dialog --confirm --id tk:.!...                  # then press it (内容を確認して実行)
  python pokecon_ctl.py --pane 2 start "SSR3_Story_v3 (SSR/SSR3_Story_v3/Command/SSR_Story)" --mode trade_receive --confirm   # the companion pane's 「実行内容」
  python pokecon_ctl.py --profile switch_no3 input-set Switch_No3 --from-profile default   # 2台目: InputSet を取り込んで適用
  python pokecon_ctl.py recordings                 # old-recording cleanup: retention hours and what would be deleted
  python pokecon_ctl.py recordings --keep-hours 2  # change the retention window (saved to settings.ini)
  python pokecon_ctl.py recordings --prune         # delete now (also runs at startup and after every Commands stop)
  python pokecon_ctl.py restart                # ask PokeCon to restart itself; then answer its popups
  python pokecon_ctl.py pane-open --input-set Switch_No3   # open 2画面 and connect that InputSet
  python pokecon_ctl.py pane-state
  python pokecon_ctl.py pane-close

Target selection: --pid / --profile, or POKECON_BRIDGE_PID /
POKECON_BRIDGE_PROFILE.  With exactly one live PokeCon bridge nothing is
needed.  --pane (or POKECON_BRIDGE_PANE) picks the pane inside that PokeCon:
``main`` (default) or ``2`` / ``companion`` for the companion pane, which has
its own Serial, camera, Commands and log.  Output is JSON so a program (or
Claude Code) can read it.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

TOKEN_HEADER = "X-PokeCon-Token"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_UNREACHABLE = 2
PANE_MAIN = "main"
PANE_COMPANION = "2"
_PANE_ALIASES = {"": None, "main": None, "1": None, "primary": None, "first": None, "主画面": None,
                 "2": PANE_COMPANION, "companion": PANE_COMPANION, "secondary": PANE_COMPANION,
                 "second": PANE_COMPANION, "sub": PANE_COMPANION, "副画面": PANE_COMPANION}
LIST_PROBE_TIMEOUT = 2.0


def normalize_pane(value):
    """``None`` for the main pane (nothing is sent), ``"2"`` for the companion pane."""
    if value is None:
        return None
    try:
        return _PANE_ALIASES[str(value).strip().lower()]
    except KeyError:
        raise ValueError("--pane must be main or 2 (companion), not {!r}".format(value))


def chosen_pane(args):
    return normalize_pane(getattr(args, "pane", None) or os.environ.get("POKECON_BRIDGE_PANE"))


def descriptor_dir():
    base = os.environ.get("LOCALAPPDATA") or tempfile.gettempdir()
    return os.path.join(base, "PokeConModifiedExtension", "control_bridge")


ENABLE_REQUEST_NAME = "enable_request.json"   # read by ExternalControlBridge.poll_enable_request
ENABLE_REQUEST_POLL_SECONDS = 2.0             # how often the PokeCon GUI looks for it


def enable_request_path(directory=None):
    return os.path.join(directory or descriptor_dir(), ENABLE_REQUEST_NAME)


def write_enable_request(directory=None, pid=None, profile=None, idle_minutes=None):
    """Ask the running PokeCon to turn its bridge on (format shared with ExternalControlBridge)."""
    directory = directory or descriptor_dir()
    os.makedirs(directory, exist_ok=True)
    requested_at = time.time()
    payload = {"version": 1, "requested_at": requested_at,
               "requested_at_text": datetime.datetime.fromtimestamp(requested_at).isoformat(timespec="seconds"),
               "pid": int(pid) if pid else None, "profile": str(profile) if profile else None,
               "idle_minutes": None if idle_minutes is None else float(idle_minutes),
               "requested_by_pid": os.getpid()}
    path = enable_request_path(directory)
    temporary = "{}.{}.tmp".format(path, os.getpid())
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    os.replace(temporary, path)
    return path


def matching_descriptors(pid=None, profile=None, directory=None):
    found = [item for item in load_descriptors(directory) if item.get("alive")]
    if pid:
        return [item for item in found if str(item.get("pid")) == str(pid)]
    if profile:
        return [item for item in found if str(item.get("profile")) == str(profile)]
    return found


def request_enable(args, directory=None, sleep=time.sleep, clock=time.monotonic):
    """``on``: write the request file, then wait for the PokeCon GUI to publish its descriptor."""
    pid = args.pid or os.environ.get("POKECON_BRIDGE_PID")
    profile = args.profile or os.environ.get("POKECON_BRIDGE_PROFILE")
    known = {item.get("descriptor") for item in matching_descriptors(pid, profile, directory)}
    path = write_enable_request(directory, pid=pid, profile=profile, idle_minutes=args.idle_minutes)
    deadline = clock() + max(0.0, float(args.wait))
    while True:
        pending = os.path.exists(path)
        matches = matching_descriptors(pid, profile, directory)
        if any(item.get("descriptor") not in known for item in matches) or (matches and not pending):
            break
        if clock() >= deadline:
            break
        sleep(min(0.5, ENABLE_REQUEST_POLL_SECONDS / 4.0))
    if pending:
        try:
            os.remove(path)   # never leave a request behind for a PokeCon started later
        except OSError:
            pass
    if not matches:
        raise Unreachable("no PokeCon turned the bridge on within {:g} s; it is not running, or it was "
                          "started before this feature was added (restart PokeCon once)".format(args.wait)
                          + (" (pid {})".format(pid) if pid else "")
                          + (" (profile {})".format(profile) if profile else ""),
                          {"request": path, "candidates": [public_view(item) for item in load_descriptors(directory)]})
    result = {"ok": True, "request": path, "request_consumed": not pending,
              "bridges": [public_view(item) for item in matches]}
    if pending:
        result["note"] = ("the bridge was already on but nobody read the request; that PokeCon was "
                          "probably started before this feature was added")
    if len(matches) == 1:
        result["status"] = Client(matches[0], timeout=args.timeout).get("/status")
    return result


def pid_alive(pid):
    """Check a process without signalling it (os.kill would terminate on Windows)."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def load_descriptors(directory=None):
    directory = directory or descriptor_dir()
    found = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return found
    for name in names:
        stem, extension = os.path.splitext(name)
        if extension != ".json" or not stem.isdigit():
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        data["alive"] = pid_alive(data.get("pid"))
        data["descriptor"] = path
        found.append(data)
    return found


def public_view(descriptor):
    view = {key: value for key, value in descriptor.items() if key != "token"}
    view["has_token"] = bool(descriptor.get("token"))
    return view


def choose_target(args):
    descriptors = [item for item in load_descriptors() if item.get("alive")]
    pid = args.pid or os.environ.get("POKECON_BRIDGE_PID")
    profile = args.profile or os.environ.get("POKECON_BRIDGE_PROFILE")
    if pid:
        matches = [item for item in descriptors if str(item.get("pid")) == str(pid)]
    elif profile:
        matches = [item for item in descriptors if str(item.get("profile")) == str(profile)]
    else:
        matches = descriptors
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise Unreachable("no PokeCon with the bridge enabled was found"
                          + (" (pid {})".format(pid) if pid else "")
                          + (" (profile {})".format(profile) if profile else "")
                          + "; enable it in Manual Control -> Claude Code操作を許可",
                          {"candidates": [public_view(item) for item in descriptors]})
    raise Unreachable("several PokeCon bridges are enabled; pass --pid or --profile",
                      {"candidates": [public_view(item) for item in matches]})


class Unreachable(Exception):
    def __init__(self, message, details=None):
        super().__init__(message)
        self.details = details or {}


class RequestFailed(Exception):
    def __init__(self, status, payload):
        super().__init__("HTTP {}".format(status))
        self.status = status
        self.payload = payload


class Client:
    def __init__(self, descriptor, timeout=15.0, pane=None):
        self.descriptor = descriptor
        self.base = "http://{}:{}".format(descriptor.get("addr", "127.0.0.1"), descriptor["port"])
        self.token = descriptor.get("token", "")
        self.timeout = float(timeout)
        self.pane = pane   # None = main pane; "2" = companion pane, sent with every request

    def request(self, method, path, body=None, query=None, timeout=None, raw=False):
        url = self.base + path
        query = dict(query or {})
        if self.pane and method != "POST" and query.get("pane") is None:
            query["pane"] = self.pane
        if query:
            url += "?" + urllib.parse.urlencode({k: v for k, v in query.items() if v is not None})
        data = None
        headers = {TOKEN_HEADER: self.token, "Accept": "application/json"}
        if method == "POST":
            body = dict(body or {})
            if self.pane and body.get("pane") is None:
                body["pane"] = self.pane
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout or self.timeout) as response:
                payload = response.read()
                if raw:
                    return payload, dict(response.headers)
                return json.loads(payload.decode("utf-8")) if payload else {}
        except urllib.error.HTTPError as error:
            payload = error.read()
            try:
                parsed = json.loads(payload.decode("utf-8"))
            except ValueError:
                parsed = {"error": "http_{}".format(error.code), "message": payload.decode("utf-8", "replace")}
            raise RequestFailed(error.code, parsed)
        except urllib.error.URLError as error:
            raise Unreachable("bridge at {} is not reachable ({}); PokeCon may have turned it off".format(
                self.base, getattr(error, "reason", error)))
        except TimeoutError:
            raise Unreachable("bridge at {} did not answer within {} s".format(self.base, timeout or self.timeout))

    def get(self, path, query=None, timeout=None):
        return self.request("GET", path, query=query, timeout=timeout)

    def ensure_pane(self):
        """Refuse a PokeCon that ignores ``pane`` (started before --pane existed) instead of hitting its main Switch."""
        if not self.pane:
            return None
        status = self.get("/status")
        if status.get("pane") != self.pane:
            raise RequestFailed(409, {"error": "pane_unsupported",
                                      "message": "this PokeCon ignores pane (it was started before --pane was added on "
                                                 "2026-11-02); restart PokeCon, or drop --pane to use the main pane",
                                      "status_pane": status.get("pane")})
        return status

    def post(self, path, body=None, timeout=None):
        return self.request("POST", path, body=body, timeout=timeout)


def split_controls(text):
    parts = [part.strip() for part in str(text).split("+")]
    controls = [part for part in parts if part]
    if not controls:
        raise ValueError("no control in {!r}".format(text))
    return controls


def parse_step(text):
    """'A:150' / 'A+B:100' / 'UP' / 'LS@90:500' / 'wait:500' / 'hold:ZL' / 'release:ZL' / 'neutral'."""
    raw = str(text).strip()
    if not raw:
        raise ValueError("empty step")
    if raw.lower() == "neutral":
        return {"neutral": True}
    head, separator, tail = raw.partition(":")
    key = head.strip().lower()
    if key == "wait":
        if not separator:
            raise ValueError("wait needs milliseconds: wait:500")
        return {"wait": float(tail)}
    if key == "hold":
        return {"hold": split_controls(tail)}
    if key == "release":
        return {"release": split_controls(tail)}
    step = {"press": split_controls(head)}
    if separator:
        step["ms"] = float(tail)
    return step


def input_timeout(total_ms, base=15.0):
    return base + float(total_ms) / 1000.0


def default_frame_name():
    return "pokecon_frame_{}.png".format(datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f"))


def save_frame(client, out=None, scale=1.0, fmt=None, quality=85, crop=None, allow_stale=False):
    """GET /frame and write it to ``out``; returns what was saved."""
    out = out or default_frame_name()
    fmt = fmt or ("jpg" if out.lower().endswith((".jpg", ".jpeg")) else "png")
    query = {"format": fmt, "scale": scale, "quality": quality, "crop": crop,
             "allow_stale": "1" if allow_stale else None}
    data, headers = client.request("GET", "/frame", query=query, raw=True)
    directory = os.path.dirname(os.path.abspath(out))
    os.makedirs(directory, exist_ok=True)
    with open(out, "wb") as handle:
        handle.write(data)
    result = {"saved": os.path.abspath(out), "bytes": len(data),
              "width": int(headers.get("X-Frame-Width", 0) or 0),
              "height": int(headers.get("X-Frame-Height", 0) or 0)}
    if headers.get("X-Frame-Crop"):
        result["crop"] = headers["X-Frame-Crop"]
    return result


def wait_for_dialog(client, title, timeout, include_hidden=False, give_up=None,
                    sleep=time.sleep, clock=time.monotonic):
    """Poll ``/dialogs`` until a popup whose title contains ``title`` shows; None on timeout / give_up()."""
    deadline = clock() + max(0.0, float(timeout))
    while True:
        listing = client.get("/dialogs", {"include_hidden": "1" if include_hidden else None})
        for item in listing.get("dialogs", []):
            if title in str(item.get("title", "")):
                return item
        if give_up is not None and give_up():
            return None
        if clock() >= deadline:
            return None
        sleep(0.5)


def wait_for_pane(client, done, timeout, sleep=time.sleep, clock=time.monotonic):
    """Poll ``/pane/state`` until ``done(state)`` or the timeout; returns the last state."""
    deadline = clock() + max(0.0, float(timeout))
    while True:
        state = client.get("/pane/state")
        if done(state) or clock() >= deadline:
            return state
        sleep(0.5)


def add_snapshot_options(subparser):
    """--snap saves the capture frame right after the input finished."""
    subparser.add_argument("--snap", metavar="PATH", help="save a frame after the input (png/jpg)")
    subparser.add_argument("--snap-delay-ms", type=float, default=0.0,
                           help="wait this long after the input before capturing")
    subparser.add_argument("--snap-scale", type=float, default=0.5)
    subparser.add_argument("--snap-crop", metavar="X,Y,W,H", default=None)


def snapshot_after(client, args, result):
    if not getattr(args, "snap", None):
        return result
    if args.snap_delay_ms > 0:
        time.sleep(args.snap_delay_ms / 1000.0)
    result["snapshot"] = save_frame(client, args.snap, scale=args.snap_scale, crop=args.snap_crop)
    return result


_DEBUG_TRUE = ("1", "true", "on", "yes", "y")
_DEBUG_FALSE = ("0", "false", "off", "no", "n")


def add_selection_options(subparser):
    """--step / --debug: the start Step and debug items of the 開始位置 / Step実行設定 dialog."""
    subparser.add_argument("--step", default=None,
                           help="start Step by name (state name such as 3_STORY_CANARI_28, its id or label); "
                                "the 開始位置 panel also takes current / first / default")
    subparser.add_argument("--debug", action="append", default=None, metavar="NAME=1|0",
                           help="turn a debug item on/off (repeatable, e.g. --debug ResetDebug=1 --debug BATTLE_DEBUG=0); "
                                "items not given keep their current value")
    subparser.add_argument("--mode", default=None, metavar="KEY",
                           help="start tab (COMMAND_RUN_MODES key or label, e.g. trade_send) instead of a Step; "
                                "with --pane 2 the companion pane's 「実行内容」 (e.g. trade_receive); story = the Story "
                                "tab (a tab chosen earlier stays until changed). Not with --step / --debug")


def ensure_step_selection(client, mode=False):
    """Refuse a PokeCon started before --step / --debug (--mode) existed: it would ignore them and just press Start."""
    state = client.get("/run-dialog")
    if not state.get("step_selection"):
        raise RequestFailed(409, {"error": "selection_unsupported",
                                  "message": "this PokeCon ignores --step / --debug (it was started before they were "
                                             "added on 2026-11-10) and would only press Start; restart PokeCon, or "
                                             "choose the Step in the GUI"})
    if mode and not state.get("run_mode_selection"):
        raise RequestFailed(409, {"error": "run_mode_unsupported",
                                  "message": "this PokeCon ignores --mode (it was started before it was added on "
                                             "2026-12-06) and would start the Story tab; restart PokeCon"})
    return state


def refuse_restart_while_running(client):
    """No restart while a Command runs in either pane (user rule 2026-12-23).

    The bridge refuses it as well, but a PokeCon started before that would stop the Command and restart.
    """
    status = client.get("/status")
    panes = status.get("panes") if isinstance(status.get("panes"), dict) else {}
    running = []
    for name, info in (panes or {PANE_MAIN: status}).items():
        command = info.get("command") if isinstance(info, dict) else None
        if isinstance(command, dict) and command.get("running"):
            running.append("{}: {}".format(info.get("label") or name, command.get("name") or "Commands"))
    if running:
        raise RequestFailed(409, {"error": "command_running", "running": running,
                                  "message": "PokeCon does not restart while Commands run (stop them in both panes "
                                             "first): " + ", ".join(running)})


def parse_debug_args(values):
    """['ResetDebug=1', 'BATTLE_DEBUG=off'] -> {'ResetDebug': True, 'BATTLE_DEBUG': False}."""
    result = {}
    for entry in values or []:
        for part in str(entry).split(","):
            name, separator, raw = part.partition("=")
            name, raw = name.strip(), raw.strip().lower()
            if not separator or not name:
                raise ValueError("--debug needs NAME=1|0 (e.g. ResetDebug=1), not {!r}".format(part))
            if raw in _DEBUG_TRUE:
                result[name] = True
            elif raw in _DEBUG_FALSE:
                result[name] = False
            else:
                raise ValueError("--debug {} needs 1/0 (on/off, true/false), not {!r}".format(name, raw))
    return result


def selection_body(args):
    """The step / debug / mode part of a request body (empty when none was given)."""
    body = {}
    if getattr(args, "step", None):
        body["step"] = args.step
    debug = parse_debug_args(getattr(args, "debug", None))
    if debug:
        body["debug"] = debug
    mode = getattr(args, "mode", None)
    if mode is not None:
        if not str(mode).strip():
            raise ValueError("--mode needs a start tab key or label (or story for the Story tab)")
        if body:
            raise ValueError("--mode starts a tab at the Command's default; use it without --step / --debug")
        body["mode"] = str(mode).strip()
    return body


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pid", help="target PokeCon process id")
    parser.add_argument("--profile", help="target PokeCon profile name")
    parser.add_argument("--pane", default=None,
                        help="pane inside that PokeCon: main (default) or 2 / companion for the "
                             "companion pane (副画面); also POKECON_BRIDGE_PANE")
    parser.add_argument("--timeout", type=float, default=15.0, help="HTTP timeout seconds (default 15)")
    parser.add_argument("--pretty", action="store_true", help="indent the JSON output")
    commands = parser.add_subparsers(dest="command", required=True)

    on = commands.add_parser("on", help="turn the bridge on in the running PokeCon (enable request file)")
    on.add_argument("--idle-minutes", type=float, default=None,
                    help="auto-off after this many idle minutes (0 = never; default: the GUI Spinbox value)")
    on.add_argument("--wait", type=float, default=15.0,
                    help="seconds to wait for PokeCon to pick the request up (default 15)")
    commands.add_parser("list", help="show PokeCon bridges found on this machine")
    commands.add_parser("status", help="bridge, serial, command and camera state")
    commands.add_parser("controls", help="permitted control names and limits")

    press = commands.add_parser("press", help="tap one or more controls for --ms")
    press.add_argument("controls", nargs="+")
    press.add_argument("--ms", type=float, default=150.0)
    press.add_argument("--repeat", type=int, default=1)
    press.add_argument("--interval-ms", type=float, default=300.0)
    press.add_argument("--wait-after-ms", type=float, default=0.0)
    press.add_argument("--pause-command", action="store_true", help="pause a running Command while pressing")
    press.add_argument("--allow-long-home", action="store_true")
    add_snapshot_options(press)

    hold = commands.add_parser("hold", help="hold controls until release/neutral")
    hold.add_argument("controls", nargs="+")
    hold.add_argument("--pause-command", action="store_true")

    release = commands.add_parser("release", help="release held controls")
    release.add_argument("controls", nargs="+")

    neutral = commands.add_parser("neutral", help="release everything the bridge holds")
    neutral.add_argument("--reset", action="store_true",
                         help="also drop the on-screen controller state, send an all-released packet and "
                              "end the manual override (when bridge presses stop reaching the Switch)")
    neutral.add_argument("--pause-command", action="store_true")

    stick = commands.add_parser("stick", help="tilt a stick (press for --ms, or hold)")
    stick.add_argument("stick", choices=["L", "R", "l", "r"])
    stick.add_argument("--angle", type=float, help="degrees: 90 up, 0 right, -90 down, 180 left")
    stick.add_argument("--mag", type=float, default=1.0)
    stick.add_argument("--x", type=int, help="raw axis 0..255 (with --y)")
    stick.add_argument("--y", type=int)
    stick.add_argument("--ms", type=float, help="tilt duration; omit to hold")
    stick.add_argument("--pause-command", action="store_true")
    add_snapshot_options(stick)

    seq = commands.add_parser("seq", help="run steps like A:150 wait:500 hold:ZL release:ZL neutral")
    seq.add_argument("steps", nargs="+")
    seq.add_argument("--pause-command", action="store_true")
    seq.add_argument("--allow-long-home", action="store_true")
    add_snapshot_options(seq)

    frame = commands.add_parser("frame", help="save the current capture frame")
    frame.add_argument("--out", help="output file (png/jpg); default pokecon_frame_<time>.png")
    frame.add_argument("--scale", type=float, default=1.0)
    frame.add_argument("--format", choices=["png", "jpg"], default=None)
    frame.add_argument("--quality", type=int, default=85)
    frame.add_argument("--crop", metavar="X,Y,W,H", default=None,
                       help="cut a region (source pixels) before scaling, e.g. 400,200,480,270")
    frame.add_argument("--allow-stale", action="store_true")

    commands.add_parser("commands", help="list loaded Commands and the selected one")
    select = commands.add_parser("select", help="select a Command by name")
    select.add_argument("name")
    select.add_argument("--tab", default=None)
    start = commands.add_parser("start", help="press Start (optionally select NAME first); with --step / --debug / "
                                              "--confirm also choose the start Step and debug items")
    start.add_argument("name", nargs="?")
    start.add_argument("--confirm-restart", action="store_true",
                       help="also confirm the first Start after a PokeCon restart (409 restart_confirmation)")
    add_selection_options(start)
    start.add_argument("--confirm", action="store_true",
                       help="with the selection: press the start button (この内容で開始 / この設定で開始 / Start). "
                            "Without it Start only opens the dialog (or, in the Commands tab, nothing is pressed)")
    start.add_argument("--wait", type=float, default=10.0,
                       help="seconds to wait for the dialog Start opens (with --step / --debug / --confirm)")
    commands.add_parser("stop", help="press Stop")
    commands.add_parser("reload", help="reload this pane's Commands only (--pane 2: the companion pane; "
                                       "the other pane may keep running)")
    output = commands.add_parser("output", help="tail of the Output panel")
    output.add_argument("--tail", type=int, default=50)
    output.add_argument("--panel", choices=["1", "2"], default="2")
    off = commands.add_parser("off", help="turn the bridge off in that PokeCon")
    off.add_argument("--reason", default="client_request")
    dialogs = commands.add_parser("dialogs", help="list the popups (Tk dialogs / native message boxes) PokeCon shows")
    dialogs.add_argument("--include-hidden", action="store_true", help="also list withdrawn / invisible dialogs")
    answer = commands.add_parser("dialog-answer", help="press a popup button by name (OK / yes / no / cancel / caption)")
    answer.add_argument("--button", required=True, help="button name, caption or control id")
    answer.add_argument("--id", default=None, help="dialog id from `dialogs` (win:0x... / tk:...); needed when several are open")
    answer.add_argument("--title", default=None, help="only a dialog whose title contains this text")
    answer.add_argument("--include-hidden", action="store_true", help=argparse.SUPPRESS)
    restart = commands.add_parser(
        "restart", help="restart this PokeCon with the same InputSet (Window's restart_pokecon_same_settings). "
                        "Refused (409 command_running) while a Command runs in either pane. "
                        "Its confirmation popups are NOT answered for you: use dialogs / dialog-answer. "
                        "Only with the user's permission.")
    restart.add_argument("--wait", type=float, default=20.0,
                         help="seconds to wait for the 「このPokeConの再起動許可」 popup to appear (0 = do not wait)")
    restart.add_argument("--include-hidden", action="store_true", help=argparse.SUPPRESS)
    pane_open = commands.add_parser("pane-open", help="open the companion pane (2画面) and, with --input-set, connect it")
    pane_open.add_argument("--input-set", default=None, help="saved InputSet name for the companion pane")
    pane_open.add_argument("--wait", type=float, default=20.0, help="seconds to wait for the connection (with --input-set)")
    pane_close = commands.add_parser("pane-close", help="close the companion pane")
    pane_close.add_argument("--force", action="store_true", help="close even while its Command is running")
    pane_close.add_argument("--wait", type=float, default=10.0, help="seconds to wait until it is closed")
    commands.add_parser("pane-state", help="companion pane: open / connected / InputSet / status text")
    preview = commands.add_parser("start-preview", help="the start confirmation (開始画面の確認, embedded or dialog): "
                                                       "show it, or press --confirm / --cancel")
    group = preview.add_mutually_exclusive_group()
    group.add_argument("--confirm", action="store_true", help="press 確認して実行 (409 button_disabled while loading)")
    group.add_argument("--cancel", action="store_true", help="press キャンセル")
    preview.add_argument("--id", default=None, help="which confirmation, when several are listed")
    preview.add_argument("--include-hidden", action="store_true", help=argparse.SUPPRESS)
    run_dialog = commands.add_parser("run-dialog", help="the Step実行設定 dialog (_command_run_dialog) or the quick-run "
                                                       "panel's 開始位置 dialog that holds Start / Reload: show, or "
                                                       "--cancel / --confirm / --activate")
    group = run_dialog.add_mutually_exclusive_group()
    group.add_argument("--cancel", action="store_true", help="press キャンセル / 開始をやめる (or close it like ×)")
    group.add_argument("--confirm", action="store_true", help="press この設定で開始 / この内容で開始 / Commands既定で開始")
    group.add_argument("--activate", action="store_true", help="bring the hidden pending dialog back (its activate())")
    run_dialog.add_argument("--id", default=None, help="which dialog, when several are listed")
    run_dialog.add_argument("--include-hidden", action="store_true", help="list withdrawn windows too")
    add_selection_options(run_dialog)
    run_dialog.add_argument("--list-steps", action="store_true",
                            help="list the start Step candidates and the debug items (with their current values)")
    run_dialog.add_argument("--filter", default=None, help="with --list-steps: only Steps containing this text")
    run_dialog.add_argument("--limit", type=int, default=100, help="with --list-steps: at most this many (default 100)")
    run_dialog.add_argument("--name", default=None, help="with --list-steps: read this Command's candidates instead")
    input_set = commands.add_parser("input-set", help="show the InputSets of this PokeCon's profile, or apply NAME "
                                                      "(camera / Serial / recording of that set) like the GUI's 呼び出し")
    input_set.add_argument("name", nargs="?", help="InputSet to apply; omit to list")
    input_set.add_argument("--from-profile", default=None,
                           help="copy NAME from another profile's input_sets.json into this profile first")
    input_set.add_argument("--wait", type=float, default=20.0, help="seconds to wait for Serial and camera to open")
    recordings = commands.add_parser("recordings", help="time-based cleanup of old recording folders (録画の時間保持)")
    recordings.add_argument("--keep-hours", type=float, default=None, help="set the retention window (0 = never delete)")
    recordings.add_argument("--prune", action="store_true", help="delete folders older than the window now")
    recordings.add_argument("--dry-run", action="store_true", help="with --prune: only list what would be deleted")
    return parser


def pane_overview(descriptor, timeout=LIST_PROBE_TIMEOUT):
    """Ask a live bridge which panes it has (``/status`` → ``panes``); None when it does not answer."""
    try:
        status = Client(descriptor, timeout=timeout).get("/status")
    except (Unreachable, RequestFailed, ValueError):
        return None
    panes = status.get("panes")
    if not isinstance(panes, dict):
        return {PANE_MAIN: {"available": True}}   # a bridge from before panes existed
    overview = {}
    for name, info in panes.items():
        if not isinstance(info, dict):
            continue
        entry = {"available": bool(info.get("available"))}
        for key in ("label", "reason", "serial_open", "connected"):
            if key in info:
                entry[key] = info[key]
        command = info.get("command")
        if isinstance(command, dict):
            entry["command"] = command.get("name", "")
            entry["running"] = bool(command.get("running"))
        camera = info.get("camera")
        if isinstance(camera, dict):
            entry["camera_fps"] = camera.get("fps")
        overview[name] = entry
    return overview


def run(args):
    pane = chosen_pane(args)
    if args.command == "list":
        bridges = []
        for item in load_descriptors():
            view = public_view(item)
            view["panes"] = pane_overview(item) if item.get("alive") else None
            bridges.append(view)
        return {"bridges": bridges, "descriptor_dir": descriptor_dir(),
                "pane": pane or PANE_MAIN}
    if args.command == "on":
        return request_enable(args)
    client = Client(choose_target(args), timeout=args.timeout, pane=pane)
    if pane:
        pane_status = client.ensure_pane()   # never act on the main Switch by mistake
        if args.command == "status":
            return pane_status
    if args.command == "status":
        return client.get("/status")
    if args.command == "controls":
        return client.get("/controls")
    if args.command == "press":
        body = {"controls": args.controls, "ms": args.ms, "repeat": args.repeat,
                "interval_ms": args.interval_ms, "wait_after_ms": args.wait_after_ms,
                "pause_command": args.pause_command, "allow_long_home": args.allow_long_home}
        total = args.repeat * args.ms + max(0, args.repeat - 1) * args.interval_ms + args.wait_after_ms
        result = client.post("/press", body, timeout=input_timeout(total, args.timeout))
        return snapshot_after(client, args, result)
    if args.command == "hold":
        return client.post("/hold", {"controls": args.controls, "pause_command": args.pause_command})
    if args.command == "release":
        return client.post("/release", {"controls": args.controls})
    if args.command == "neutral":
        return client.post("/neutral", {"reset": args.reset, "pause_command": args.pause_command})
    if args.command == "stick":
        body = {"stick": args.stick.upper(), "mag": args.mag, "pause_command": args.pause_command}
        if args.x is not None or args.y is not None:
            body["x"] = 128 if args.x is None else args.x
            body["y"] = 127 if args.y is None else args.y
        else:
            body["angle"] = 90.0 if args.angle is None else args.angle
        if args.ms is not None:
            body["ms"] = args.ms
        result = client.post("/stick", body, timeout=input_timeout(args.ms or 0, args.timeout))
        return snapshot_after(client, args, result)
    if args.command == "seq":
        steps = [parse_step(text) for text in args.steps]
        total = sum(float(step.get("ms", 150 if "press" in step else 0)) + float(step.get("wait", 0))
                    for step in steps)
        body = {"steps": steps, "pause_command": args.pause_command, "allow_long_home": args.allow_long_home}
        result = client.post("/sequence", body, timeout=input_timeout(total, args.timeout))
        return snapshot_after(client, args, result)
    if args.command == "frame":
        return save_frame(client, args.out, scale=args.scale, fmt=args.format, quality=args.quality,
                          crop=args.crop, allow_stale=args.allow_stale)
    if args.command == "commands":
        return client.get("/commands")
    if args.command == "select":
        return client.post("/command/select", {"name": args.name, "tab": args.tab})
    if args.command == "start":
        body = {"name": args.name} if args.name else {}
        if args.confirm_restart:
            body["confirm_restart"] = True
        selection = selection_body(args)
        if selection or args.confirm:
            # Start -> wait for its dialog -> select there; the start button only with --confirm.
            ensure_step_selection(client, mode="mode" in selection)
            body.update(selection)
            body.update({"confirm": bool(args.confirm), "wait": args.wait})
            # --mode --confirm also waits (up to --wait again) for the tab to start or ask its confirmation.
            waits = 2 if "mode" in selection else 1
            return client.post("/command/start", body, timeout=args.timeout + waits * max(0.0, args.wait))
        return client.post("/command/start", body)
    if args.command == "stop":
        return client.post("/command/stop", {})
    if args.command == "reload":
        if client.pane:
            # A PokeCon started before per-pane Reload answers --pane 2 by
            # reloading the main window's Commands; refuse before posting.
            listing = client.get("/commands")
            if "reload" not in listing:
                raise RequestFailed(409, {"error": "pane_reload_unsupported",
                                          "message": "this PokeCon reloads only the main window's Commands (it was "
                                                     "started before per-pane Reload was added on 2026-11-03); "
                                                     "restart PokeCon to reload the companion pane alone"})
        return client.post("/command/reload", {})
    if args.command == "output":
        return client.get("/output", {"tail": args.tail, "panel": args.panel})
    if args.command == "off":
        return client.post("/disable", {"reason": args.reason})
    if args.command == "dialogs":
        return client.get("/dialogs", {"include_hidden": "1" if args.include_hidden else None})
    if args.command == "dialog-answer":
        return client.post("/dialog/answer", {"button": args.button, "id": args.id, "title": args.title,
                                              "include_hidden": bool(args.include_hidden)})
    if args.command == "restart":
        refuse_restart_while_running(client)
        result = client.post("/restart", {"source": "pokecon_ctl"})
        result["dialog"] = None
        if args.wait > 0:
            settled = lambda: (client.get("/status").get("restart") or {}).get("result") is not None  # noqa: E731
            result["dialog"] = wait_for_dialog(client, "再起動許可", args.wait, include_hidden=args.include_hidden,
                                               give_up=settled)
        result["restart"] = client.get("/status").get("restart")
        if result["dialog"] is not None:
            result["answer_with"] = "pokecon_ctl.py dialog-answer --button yes --id {}".format(result["dialog"]["id"])
            result["note"] = ("after 「はい」 PokeCon closes the recording, then exit() asks 「確認」 (answer it the same way); "
                              "it relaunches with the bridge OFF: run PokeCon_ブリッジON.bat afterwards")
        elif (result["restart"] or {}).get("result") is False:
            result["note"] = "restart_pokecon_same_settings declined before asking; see the command debug status / Output"
        return result
    if args.command == "pane-open":
        result = client.post("/pane/open", {"input_set": args.input_set})
        if args.input_set and args.wait > 0 and not result.get("connected"):
            result.update(wait_for_pane(client, lambda state: not state.get("open") or state.get("connected")
                                        or not state.get("busy"), args.wait))
        return result
    if args.command == "pane-close":
        result = client.post("/pane/close", {"force": bool(args.force)})
        if args.wait > 0 and result.get("requested"):
            result.update(wait_for_pane(client, lambda state: not state.get("open"), args.wait))
        return result
    if args.command == "pane-state":
        return client.get("/pane/state")
    if args.command == "start-preview":
        if args.confirm or args.cancel:
            return client.post("/start-preview", {"action": "confirm" if args.confirm else "cancel", "id": args.id,
                                                  "include_hidden": bool(args.include_hidden)})
        return client.get("/start-preview", {"include_hidden": "1" if args.include_hidden else None})
    if args.command == "run-dialog":
        selection = selection_body(args)
        if args.list_steps:
            if selection or args.cancel or args.confirm or args.activate:
                raise ValueError("--list-steps only lists; use it without --step / --debug / --cancel / --confirm / --activate")
            ensure_step_selection(client)
            return client.get("/run-dialog/steps", {"filter": args.filter, "limit": args.limit, "name": args.name,
                                                    "id": args.id,
                                                    "include_hidden": "1" if args.include_hidden else None})
        if selection:
            if args.cancel or args.activate:
                raise ValueError("--step / --debug / --mode select in the dialog; they go with --confirm, not "
                                 "--cancel / --activate")
            ensure_step_selection(client, mode="mode" in selection)
            body = dict(selection)
            body.update({"confirm": bool(args.confirm), "id": args.id, "include_hidden": bool(args.include_hidden)})
            # --mode --confirm waits (up to 10 s) for the tab to start or ask its confirmation.
            return client.post("/run-dialog/select", body,
                               timeout=args.timeout + (10.0 if "mode" in selection and args.confirm else 0.0))
        action = "cancel" if args.cancel else "confirm" if args.confirm else "activate" if args.activate else None
        if action:
            return client.post("/run-dialog", {"action": action, "id": args.id, "include_hidden": bool(args.include_hidden)})
        return client.get("/run-dialog", {"include_hidden": "1" if args.include_hidden else None})
    if args.command == "input-set":
        if not args.name:
            return client.get("/input-set")
        result = client.post("/input-set", {"name": args.name, "from_profile": args.from_profile})
        if args.wait > 0:
            deadline = time.monotonic() + args.wait
            while True:
                status = client.get("/status")
                opened = bool(status.get("serial_open")) and bool((status.get("camera") or {}).get("opened"))
                dialogs = client.get("/dialogs").get("count", 0)
                if opened or dialogs or time.monotonic() >= deadline:
                    break
                time.sleep(0.5)
            result.update({"serial_open": status.get("serial_open"), "camera": status.get("camera"),
                           "dialogs_open": dialogs, "state": client.get("/input-set")})
        return result
    if args.command == "recordings":
        result = {}
        if args.keep_hours is not None:
            result["retention"] = client.post("/recordings/retention", {"hours": args.keep_hours})
        if args.prune:
            result["prune"] = client.post("/recordings/prune", {"dry_run": bool(args.dry_run), "reason": "pokecon_ctl"})
        if not result:
            return client.get("/recordings")
        return result
    raise SystemExit("unknown command")


def emit(payload, pretty=False):
    text = json.dumps(payload, ensure_ascii=False, indent=2 if pretty else None)
    try:
        sys.stdout.write(text + "\n")
    except UnicodeEncodeError:
        sys.stdout.buffer.write((text + "\n").encode("utf-8", "replace"))


def main(argv=None):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    args = build_parser().parse_args(argv)
    try:
        emit(run(args), args.pretty)
        return EXIT_OK
    except RequestFailed as error:
        emit({"ok": False, "http_status": error.status, **error.payload}, args.pretty)
        return EXIT_ERROR
    except Unreachable as error:
        emit({"ok": False, "error": "unreachable", "message": str(error), **error.details}, args.pretty)
        return EXIT_UNREACHABLE
    except ValueError as error:
        emit({"ok": False, "error": "bad_argument", "message": str(error)}, args.pretty)
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main())
