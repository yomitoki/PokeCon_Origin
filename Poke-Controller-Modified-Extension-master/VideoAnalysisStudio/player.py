"""Single decoder thread with stale-result rejection and a displayed-frame clock."""
import queue
import threading
import time

import cv2

from .detection import ScreenFinder, build_matcher, read_at
from .model import number, require_source


class Decoder:
    def __init__(self):
        self.requests = queue.Queue(maxsize=1)
        self.results = queue.Queue(maxsize=2)
        self.closed = threading.Event()
        self._condition, self._matcher = None, None
        self.thread = threading.Thread(target=self._run, name='VideoReviewDecoder', daemon=True)
        self.thread.start()

    def request(self, token, source, seconds, size, condition=None, boxes=True):
        """condition を渡すと、表示するそのコマを照合し、結果の 5 番目に Matcher.inspect の内容を付ける。

        boxes=False なら照合はせず、今の条件の鍵だけを付ける（候補が古い条件の物かを見分けるため）。
        """
        while True:
            try:
                self.requests.get_nowait()
            except queue.Empty:
                break
        self.requests.put_nowait((token, source, seconds, size, condition, boxes))

    def _inspect(self, condition, source, frame, boxes):
        """照合の結果。照合できない理由は {'error': …} で返し、映像の表示は止めない。"""
        try:
            if condition is not self._condition or self._matcher is None or self._matcher.changed():
                self._condition, self._matcher = condition, None
                self._matcher = build_matcher(condition)
            if not boxes:
                return {'error': '', 'key': self._matcher.key}
            finder = ScreenFinder(source)
            detail = self._matcher.inspect(finder.screen(frame))
            return dict(detail, error='', note=finder.note(self._matcher), key=self._matcher.key)
        except Exception as error:
            return {'error': str(error)}

    def _run(self):
        cap, previous = None, None
        try:
            while not self.closed.is_set():
                try:
                    token, source, seconds, size, condition, boxes = self.requests.get(timeout=.1)
                except queue.Empty:
                    continue
                try:
                    require_source(source)
                    if previous != source['signature']:
                        if cap is not None:
                            cap.release()
                        cap = cv2.VideoCapture(source['path'])
                        previous = source['signature']
                    frame, actual = read_at(cap, source, seconds)
                    detail = () if condition is None else (self._inspect(condition, source, frame, boxes),)
                    width, height = size
                    ratio = min(width / frame.shape[1], height / frame.shape[0])
                    frame = cv2.resize(frame, (max(1, int(frame.shape[1] * ratio)),
                                              max(1, int(frame.shape[0] * ratio))))
                    result = (token, actual, cv2.cvtColor(frame, cv2.COLOR_BGR2RGB), None) + detail
                except Exception as error:
                    result = (token, seconds, None, str(error))
                    previous = None
                try:
                    self.results.put_nowait(result)
                except queue.Full:
                    try:
                        self.results.get_nowait()
                    except queue.Empty:
                        pass
                    self.results.put_nowait(result)
        finally:
            if cap is not None:
                cap.release()

    def close(self):
        self.closed.set()


class PlaybackClock:
    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.speed, self.position, self.anchor, self.started = 1.0, 0.0, 0.0, None

    def seek(self, seconds):
        self.position = self.anchor = float(seconds)
        self.started = None

    def shown(self, seconds):
        self.position = float(seconds)
        if self.started is None:
            self.anchor, self.started = self.position, self.clock()

    def set_speed(self, speed):
        self.speed = number(speed, 1, 10, '再生速度')
        self.anchor = self.position
        self.started = self.clock() if self.started is not None else None

    def target(self):
        return self.position if self.started is None else self.anchor + (self.clock() - self.started) * self.speed
