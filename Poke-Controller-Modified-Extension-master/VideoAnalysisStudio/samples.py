"""標本（一定の間隔で調べたコマ）ごとの結果。次／前の区間への移動と、縮小画像の一覧に使う。

解析した標本を全部残すので、切り抜きの候補（連続確認数で短い変化を除く）と違い、1 標本だけの変化も見落とさない。
"""
import io
import json
import os
import tempfile
from pathlib import Path

import cv2
import numpy as np

from .detection import GAME_SIZE, ScreenFinder, read_at
from .model import digest, require_source

UNKNOWN, NO, YES = -1, 0, 1
NEAR = .05               # しきい値からこの差までを「ぎりぎり」とする
TILE_SECONDS = 10.0      # 長い区間は、この秒数ごとに 1 枚を一覧へ出す
THUMBNAIL_WIDTH = 320
THUMBNAIL_LIMIT = 4000   # 1 本の動画で残す縮小画像の上限（約 60MB）。超えた分は、一覧に出す時に動画から読む
BACK_SAMPLES = 60        # 後ろへ探す時に、1 度に調べる標本の数（標本ごとに戻って読み直すと遅いため）
MATCH_COLOR, EXCLUDED_COLOR = (40, 40, 255), (255, 130, 40)  # BGR。赤=合った画像 / 青=除外の条件に合った画像
VERSION = 1


def marked(images):
    """枠を出す画像。(結果, 除外の条件か) の一覧。"""
    return [(image, image['excluded']) for image in images if image['matched'] and image['box']]


def thumbnail(screen, result):
    """枠を描いた縮小画像（JPEG）。ログ付き録画は、ゲーム画面の所だけを元の縦横比に戻して使う。"""
    x1, y1, x2, y2 = screen.area
    whole = (x1, y1, x2, y2) == (0, 0, screen.frame.shape[1], screen.frame.shape[0])
    ratio = (y2 - y1) / (x2 - x1) if whole else GAME_SIZE[1] / GAME_SIZE[0]
    size = THUMBNAIL_WIDTH, max(1, round(THUMBNAIL_WIDTH * ratio))
    image = cv2.resize(screen.frame[y1:y2, x1:x2], size, interpolation=cv2.INTER_AREA)
    fx, fy = size[0] / (x2 - x1), size[1] / (y2 - y1)
    for item, excluded in marked(result['images']):
        left, top, right, bottom = item['box']
        corners = (round((left - x1) * fx) - 1, round((top - y1) * fy) - 1), (round((right - x1) * fx), round((bottom - y1) * fy))
        cv2.rectangle(image, *corners, EXCLUDED_COLOR if excluded else MATCH_COLOR, 2)
    ok, data = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 82])
    if not ok:
        raise ValueError('縮小画像を作れません。')
    return data.tobytes()


def reason(result):
    """合否の決め手になった画像の、一覧に出す短い説明。"""
    image = result['decisive']
    if image is None:
        return ''
    text = '{} {:.3f}/{:.3f}'.format(image['name'], image['score'], image['threshold'])
    return text + ('（{}）'.format(image['note']) if image['note'] else '')


class Track:
    """1 本の動画を、1 つの条件で step コマごとに調べた結果。"""
    def __init__(self, source, key, step):
        self.source, self.key, self.step = source, key, int(step)
        self.count = len(range(0, source['frames'], self.step))
        self.states = np.full(self.count, UNKNOWN, np.int8)
        self.margins = np.zeros(self.count, np.float32)
        self.thumbnails = {}  # 標本番号 → (JPEG, 決め手の説明)
        self.note = ''        # 実行時と同じ大きさで比べられない録画の断り書き
        self.every = max(1, int(round(TILE_SECONDS * source['fps'] / self.step)))
        self._run_start, self._near = 0, None

    @staticmethod
    def identity(source, key, step):
        return digest([VERSION, source['signature'], key, int(step)])

    @property
    def id(self):
        return self.identity(self.source, self.key, self.step)

    @property
    def complete(self):
        return bool(self.count) and not (self.states == UNKNOWN).any()

    def seconds(self, sample):
        return sample * self.step / self.source['fps']

    def put(self, sample, matched, margin):
        self.states[sample], self.margins[sample] = (YES if matched else NO), margin

    # ---- 解析しながら縮小画像を残す（tiles() が選ぶ標本と同じ標本を選ぶ）
    def recorder(self, matcher):
        def record(sample, screen, matched, margin):
            self.put(sample, matched, margin)
            picture = []

            def keep():
                if sample not in self.thumbnails and len(self.thumbnails) < THUMBNAIL_LIMIT:
                    if not picture:
                        result = matcher.inspect(screen)
                        picture.append((thumbnail(screen, result), reason(result)))
                    self.thumbnails[sample] = picture[0]
            if sample == 0 or self.states[sample] != self.states[sample - 1]:
                self._run_start = sample
            if (sample - self._run_start) % self.every == 0:
                keep()
            size = abs(self.margins[sample])  # 保存する値で比べる（tiles() と同じ標本になるように）
            if size > NEAR:
                self._near = None
                return
            # ぎりぎりの続きは every 標本ごとに区切り、いちばん近い 1 枚だけを残す
            near = self._near
            if near is None or (sample - near['start']) % self.every == 0:
                near = self._near = {'start': sample if near is None else near['start'], 'best': None, 'extra': False}
            if near['best'] is None or size < near['size']:
                if near['extra']:
                    self.thumbnails.pop(near['best'], None)
                near.update(best=sample, size=size, extra=(sample - self._run_start) % self.every != 0)
                keep()
        return record

    def runs(self):
        """同じ状態が続く区間。(状態, 最初の標本, 最後の標本) の一覧。"""
        if not self.count:
            return []
        starts = np.concatenate(([0], np.flatnonzero(np.diff(self.states)) + 1))
        ends = np.concatenate((starts[1:] - 1, [self.count - 1]))
        return [(int(self.states[first]), int(first), int(last)) for first, last in zip(starts, ends)]

    def tiles(self, kind):
        """一覧に出す標本。kind は 'match'・'nonmatch'・'all'（区間の最初と、長い区間は TILE_SECONDS ごと）か 'near'（ぎりぎり）。

        戻り値は (標本番号, その区間の最初, その区間の最後) の一覧（時刻順）。
        """
        if kind != 'near':
            wanted = {'match': (YES,), 'nonmatch': (NO,), 'all': (NO, YES)}[kind]
            return [(sample, first, last) for state, first, last in self.runs() if state in wanted
                    for sample in range(first, last + 1, self.every)]
        near = (self.states != UNKNOWN) & (np.abs(self.margins) <= NEAR)
        edges = np.flatnonzero(np.diff(np.concatenate(([0], near.astype(np.int8), [0]))))
        result = []
        for first, stop in zip(edges[::2], edges[1::2]):
            for begin in range(int(first), int(stop), self.every):
                end = min(int(stop), begin + self.every)
                result.append((begin + int(np.argmin(np.abs(self.margins[begin:end]))), begin, end - 1))
        return result

    # ---- 保存（プロジェクトの JSON には入れない）
    def save(self, directory):
        """directory の下へ保存し、そのパスを返す。途中で止まっても壊れたファイルを残さない。"""
        path = Path(directory) / (self.id + '.npz')
        path.parent.mkdir(parents=True, exist_ok=True)
        numbers = sorted(self.thumbnails)
        sizes = [len(self.thumbnails[n][0]) for n in numbers]
        meta = {'version': VERSION, 'id': self.id, 'key': self.key, 'step': self.step,
                'signature': self.source['signature'], 'note': self.note, 'reasons': [self.thumbnails[n][1] for n in numbers]}
        stream = io.BytesIO()
        np.savez(stream, states=self.states, margins=self.margins, numbers=np.array(numbers, np.int64),
                 sizes=np.array(sizes, np.int64), meta=np.frombuffer(json.dumps(meta).encode('utf-8'), np.uint8),
                 images=np.frombuffer(b''.join(self.thumbnails[n][0] for n in numbers), np.uint8))
        fd, temporary = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=str(path.parent))
        try:
            with os.fdopen(fd, 'wb') as file:
                file.write(stream.getbuffer())
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return path

    @classmethod
    def load(cls, path, source, key, step):
        """保存した結果。動画・条件・見本・間隔のどれかが違えば ValueError。"""
        track = cls(source, key, step)
        with np.load(path, allow_pickle=False) as data:
            meta = json.loads(data['meta'].tobytes().decode('utf-8'))
            if meta.get('version') != VERSION or meta.get('id') != track.id or data['states'].shape != track.states.shape:
                raise ValueError('解析した時と、動画か条件が違います。')
            track.states, track.margins, track.note = data['states'], data['margins'], meta['note']
            images, position = data['images'], 0
            for sample, size, text in zip(data['numbers'].tolist(), data['sizes'].tolist(), meta['reasons']):
                track.thumbnails[sample] = images[position:position + size].tobytes(), text
                position += size
        if not track.complete:
            raise ValueError('解析が最後まで終わっていません。')
        return track


class Reader:
    """まだ調べていない標本を、動画を読んで調べる（移動の検索と、残していない縮小画像）。"""
    def __init__(self, track, matcher, check=lambda: None, progress=None):
        if matcher.key != track.key:
            raise ValueError('条件か見本の画像が、解析した時から変わっています。')
        self.track, self.matcher, self.check, self.progress = track, matcher, check, progress
        self.finder = ScreenFinder(track.source)
        self.capture = None

    def __enter__(self):
        require_source(self.track.source)
        return self

    def __exit__(self, *_):
        if self.capture is not None:
            self.capture.release()

    def screen(self, sample):
        self.check()
        if self.capture is None:
            self.capture = cv2.VideoCapture(self.track.source['path'])
        frame, _ = read_at(self.capture, self.track.source, self.track.seconds(sample))
        return self.finder.screen(frame)

    def fill(self, first, last):
        for sample in range(first, last + 1):
            if self.track.states[sample] == UNKNOWN:
                self.track.put(sample, *self.matcher.evaluate(self.screen(sample)))
                if self.progress:
                    seconds = self.track.seconds(sample)
                    self.progress(sample / max(1, self.track.count - 1), '{:.1f}秒を調べています'.format(seconds))

    def picture(self, sample):
        """一覧の 1 枚（残していなければ、動画から読む）。"""
        if sample not in self.track.thumbnails:
            screen = self.screen(sample)
            result = self.matcher.inspect(screen)
            self.track.thumbnails[sample] = thumbnail(screen, result), reason(result)
        return self.track.thumbnails[sample]


def find(track, frame, want, forward, fill):
    """表示中のコマ番号 frame から、次／前にある「合う（want=True）／合わない」区間の最初の標本番号。無ければ None。

    前へは、今の区間の途中ならその区間の最初、最初にいればもう 1 つ前の区間の最初へ移る。
    """
    want = YES if want else NO

    def state(sample):
        if track.states[sample] == UNKNOWN:
            fill(sample if forward else max(0, sample - BACK_SAMPLES + 1), sample)
        return track.states[sample]
    if forward:
        sample = min(frame // track.step, track.count - 1)
        current = state(sample)
        for sample in range(sample + 1, track.count):
            previous, current = current, state(sample)
            if current == want and previous != want:
                return sample
        return None
    for sample in range(min((frame - 1) // track.step, track.count - 1), -1, -1):
        if state(sample) == want and (sample == 0 or state(sample - 1) != want):
            return sample
    return None
