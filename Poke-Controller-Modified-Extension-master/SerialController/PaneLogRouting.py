"""副画面（CompanionPane）の Command のログを主画面のログから分ける（2026-11-18）。

ユーザー: 「ログが主画面副画面で混在しているので、分けられるようにしたい」。

原因は二つある。

* 副画面の Command が ``print()`` すると、``sys.stdout`` は主画面の Output 欄
  （``Window.StdoutRedirector``）を向いているので、主画面のログに混ざる。
* ``self._logger`` のログ記録は、プロセスに一つのファイル ``log/log_<時刻>.log`` に入る。

ここでは「どのスレッドがどの画面のものか」を登録し、

* ``route_stdout(text)``: 副画面のスレッドから書かれた文字列を副画面のログ欄へ送る
  （``StdoutRedirector.write`` の先頭で呼ぶ。送ったら True）。
* ``install_log_files(logger)``: ルートロガーのファイル出力を
  主画面用（副画面のスレッドを除く）と副画面用 ``log_<時刻>_pane2.log`` に分ける。

副画面のスレッドは ``wrap_thread_target`` で包んだ関数（Command の ``do_safe``）を
実行している間と、``bound(pane)`` の ``with`` の中だけ登録される。
Command が自分で作った子スレッドは登録されない（主画面側に出る）。
"""
import contextlib
import logging
import os
import threading

COMPANION_PANE = "2"
PANE_LOG_SUFFIX = {COMPANION_PANE: "pane2"}

_lock = threading.Lock()
_threads = {}   # thread ident -> [pane, depth]
_sinks = {}     # pane -> callable(text)


def register_sink(pane, sink):
    """``sink(text)`` receives the raw stdout text of ``pane``'s threads (any thread may call it)."""
    with _lock:
        _sinks[str(pane)] = sink


def unregister_sink(pane, sink=None):
    with _lock:
        if sink is None or _sinks.get(str(pane)) is sink:
            _sinks.pop(str(pane), None)


def bind_current_thread(pane):
    ident = threading.get_ident()
    with _lock:
        entry = _threads.get(ident)
        if entry is not None and entry[0] == str(pane):
            entry[1] += 1
        else:
            _threads[ident] = [str(pane), 1]


def release_current_thread():
    ident = threading.get_ident()
    with _lock:
        entry = _threads.get(ident)
        if entry is None:
            return
        entry[1] -= 1
        if entry[1] <= 0:
            _threads.pop(ident, None)


@contextlib.contextmanager
def bound(pane):
    """Route this thread's output to ``pane`` inside the ``with`` (e.g. the pane's Stop on the Tk thread)."""
    bind_current_thread(pane)
    try:
        yield
    finally:
        release_current_thread()


def wrap_thread_target(pane, function):
    """``function`` wrapped so the thread running it is ``pane``'s for the whole call."""
    def run(*args, **kwargs):
        bind_current_thread(pane)
        try:
            return function(*args, **kwargs)
        finally:
            release_current_thread()
    run.__wrapped__ = function
    run.pokecon_pane = str(pane)
    return run


def pane_for_thread(ident=None):
    """The pane the thread belongs to, or "" for the main window."""
    with _lock:
        entry = _threads.get(threading.get_ident() if ident is None else ident)
        return entry[0] if entry is not None else ""


def route_stdout(text):
    """Send ``text`` to the current thread's pane log; False when it belongs to the main window."""
    if not text:
        return False
    pane = pane_for_thread()
    if not pane:
        return False
    with _lock:
        sink = _sinks.get(pane)
    if sink is None:
        return False
    try:
        sink(str(text))
    except Exception:
        return False
    return True


class PaneThreadFilter(logging.Filter):
    """Pass only ``pane``'s records, or (``exclude=True``) only the main window's."""

    def __init__(self, pane="", exclude=False):
        super().__init__()
        self.pane = str(pane)
        self.exclude = bool(exclude)

    def filter(self, record):
        pane = pane_for_thread(getattr(record, "thread", None))
        if self.exclude:
            return not pane
        return pane == self.pane


def pane_log_path(base_path, pane=COMPANION_PANE):
    stem, ext = os.path.splitext(base_path)
    return "{}_{}{}".format(stem, PANE_LOG_SUFFIX.get(str(pane), "pane" + str(pane)), ext or ".log")


def install_log_files(logger=None, pane=COMPANION_PANE):
    """Split every file handler of ``logger`` into a main-window file and a ``pane`` file.

    The pane file is opened only when its first record arrives (``delay=True``), so a
    PokeCon that never runs a Command on the companion pane leaves no empty file.
    Returns the new handlers (none when already installed).
    """
    logger = logger or logging.getLogger()
    added = []
    for handler in list(logger.handlers):
        if not isinstance(handler, logging.FileHandler) or getattr(handler, "_pokecon_pane_split", False):
            continue
        if any(isinstance(item, PaneThreadFilter) for item in handler.filters):
            continue
        handler.addFilter(PaneThreadFilter(exclude=True))
        pane_handler = logging.FileHandler(
            pane_log_path(handler.baseFilename, pane), encoding=getattr(handler, "encoding", None) or "utf-8",
            delay=True)
        pane_handler.setFormatter(handler.formatter)
        pane_handler.setLevel(handler.level)
        pane_handler.addFilter(PaneThreadFilter(pane))
        pane_handler._pokecon_pane_split = True
        logger.addHandler(pane_handler)
        added.append(pane_handler)
    return added


def pane_log_files(logger=None, pane=COMPANION_PANE):
    """Paths of ``pane``'s log files (they may not exist yet)."""
    logger = logger or logging.getLogger()
    return [handler.baseFilename for handler in logger.handlers
            if getattr(handler, "_pokecon_pane_split", False)
            and any(isinstance(item, PaneThreadFilter) and item.pane == str(pane) and not item.exclude
                    for item in handler.filters)]
