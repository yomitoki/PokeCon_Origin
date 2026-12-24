"""Frozen image predicates, safe source imports and cancellable file scanning."""
import copy
import configparser
import hashlib
import importlib
import math
import os
import sys
import time
import types
import uuid
from pathlib import Path

import cv2
import numpy as np

from .catalog import (COMMANDS, SERIAL_ROOT, SSR_SOURCE, ZA_SOURCE, image_node, presets, read_targets,
                      runtime_note, source_targets, ssr_field, target_node, za_field)
from .model import canonical, digest, make_clip, number, require_source, signature

GAME_SIZE = (1280, 720)  # 実行時に照合するカメラ画像の大きさ。Commands の表の範囲はこの座標
MATCH_REVISION = 3       # 照合の手順の版。変えたら上げる（前の手順の解析結果を使い回さない）
BOX_SHARE, BOX_LIMIT = .7, 8  # ログ付き録画に描かれた緑の枠とみなす、枠の線の緑の割合と、調べる数
MARGIN_LIMIT = .1        # evaluate の余裕（一致度−しきい値）は、これより離れていれば ±MARGIN_LIMIT とする
SKIP_LIMIT = 120         # これ以内の前進は、探し直さずに読み飛ばす（探し直しは毎回キーフレームからの復号になる）


def _origin(path):
    return {'path': str(path), 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'note': '同一保存フレームの画像条件。実機の複数fresh frame確認とは別。'}


def default_rule():
    """Static frame equivalent of ZA's HardGuard; runtime confirmation is separate."""
    return {'id': 'za-hard-field', 'name': 'ZA 非戦闘フィールド HARD CHECK',
            'condition': za_field(source_targets(ZA_SOURCE)),
            'event': 'both', 'interval': 0.5, 'stable_samples': 2, 'origin': _origin(ZA_SOURCE)}


def ssr_rule():
    """SSR_Story v3 の Vision.field_visible と同じ、保存した 1 コマのフィールドチェック。"""
    return {'id': 'ssr3-field', 'name': 'SSR v3 フィールドチェック（メニューあり・会話窓なし）',
            'condition': ssr_field(source_targets(SSR_SOURCE)),
            'event': 'both', 'interval': 0.5, 'stable_samples': 2, 'origin': _origin(SSR_SOURCE)}


def new_rule():
    return {'id': uuid.uuid4().hex, 'name': '新しい切り抜き条件', 'event': 'both',
            'interval': 0.5, 'stable_samples': 2,
            'condition': {'op': 'all', 'name': 'すべて一致', 'children': []}}


def import_pokecon_rule(settings_path):
    """Copy the recording feature's AND/OR, stability and THEN settings."""
    config = configparser.ConfigParser(interpolation=None)
    with open(settings_path, encoding='utf-8-sig') as stream:
        config.read_file(stream)
    import json
    saved = json.loads(config.get('Recording', 'event_clip_rule', fallback='{}'))
    if not saved.get('stages'):
        raise ValueError('このPokeCon設定には保存済みの切り抜き条件がありません。')
    rule = new_rule()
    groups, plain = [], 0
    saved_rule = copy.deepcopy(saved)
    for target in [t for stage in saved['stages'] for t in stage['targets']]:
        for variant in target['variants']:
            # 本体の条件クリップ（EventClips）はマスクや輪郭の照合を使わない。同じ結果になるように外す。
            dropped = [variant.pop(key, None) for key in ('mask_path', 'match_mode', 'min_mean_luma')]
            plain += any(value not in (None, 'zncc') for value in dropped)
    for index, stage in enumerate(saved['stages']):
        groups.append({'op': 'all' if stage.get('operator', 'AND') == 'AND' else 'any',
                       'name': '段階{}'.format(index + 1), 'stable_seconds': stage.get('stable_seconds', 0),
                       'children': [target_node(target.get('name', '画像'), target['variants'],
                                                target.get('operator', 'OR')) for target in stage['targets']]})
    rule.update(name='PokeCon 条件クリップ（コピー）', event='enter', interval=saved.get('interval_seconds', .1),
                condition={'op': 'sequence', 'name': 'PokeConと同じ順序・継続条件', 'children': groups,
                           'within_seconds': saved.get('within_seconds', 30),
                           'cooldown_seconds': saved.get('cooldown_seconds', 5)},
                origin={'settings_path': str(settings_path), 'saved_rule': saved_rule, 'without_mask': plain},
                suggested_before=saved.get('pre_seconds', 5), suggested_after=saved.get('post_seconds', 5))
    build_matcher(rule['condition'])
    return rule


def region(image, rect):
    if not rect or not any(rect):
        return image, (0, 0)
    if len(rect) != 4:
        raise ValueError('画像範囲は x1,y1,x2,y2 の4値です。')
    x1, y1, x2, y2 = [int(v) for v in rect]
    h, w = image.shape[:2]
    x2, y2 = (x2 if x2 > 0 else w), (y2 if y2 > 0 else h)
    if x1 < 0 or y1 < 0 or x2 <= x1 or y2 <= y1 or x2 > w or y2 > h:
        raise ValueError('条件画像の範囲が動画／画像の外です。解像度と範囲を確認してください。')
    return image[y1:y2, x1:x2], (x1, y1)


def _local_function(name):
    """実行時と同じ照合の部品（LocalFunction）を読み込む。

    パッケージごと読み込むと、ImageDetection が実行中の判定の記録（DetectionMarginLog）へ書く準備をするので、
    必要なファイルだけを別の名前のパッケージとして読み込む。
    """
    path = COMMANDS / 'LocalFunction' / (name + '.py')
    if not path.is_file():
        raise ValueError('照合に使うファイルがありません: {}'.format(path))
    package = __package__ + '._local_function'
    if package not in sys.modules:
        module = types.ModuleType(package)
        module.__path__ = [str(path.parent)]
        sys.modules[package] = module
    return importlib.import_module(package + '.' + name)


def screen_size(variant):
    """見本と範囲が書かれている画面の大きさ。None は動画そのものの座標。

    frame_size があればそれ（'video' は動画そのもの）。無ければ、SerialController の下の画像（Commands の表・
    PokeCon のキャプチャー）は実行時と同じ 1280x720、それ以外のファイルは動画そのものの座標とみなす。
    """
    if variant.get('match_mode', 'zncc') != 'zncc':
        return GAME_SIZE  # 輪郭の照合は 1280x720 の画面だけを受け付ける
    size = variant.get('frame_size')
    if size == 'video':
        return None
    if size:
        width, height = [int(number(v, 16, 16384, '画面の大きさ')) for v in size]
        return width, height
    path = os.path.normcase(os.path.abspath(variant['template_path']))
    return GAME_SIZE if path.startswith(os.path.normcase(str(SERIAL_ROOT)) + os.sep) else None


class Screen:
    """動画の 1 コマ。見本の座標の画面（1280x720 など）は、必要になった時に 1 回だけ作る。"""
    def __init__(self, frame, area=None):
        self.frame = frame
        self.area = area or (0, 0, frame.shape[1], frame.shape[0])
        self.views = {None: (frame, 1.0, 1.0)}
        self.drawn = None

    def view(self, size):
        """(画像, 横の倍率, 縦の倍率)。倍率 = 動画の画素 / 見本の座標の画素。"""
        if size not in self.views:
            x1, y1, x2, y2 = self.area
            image, fx, fy = self.frame[y1:y2, x1:x2], (x2 - x1) / size[0], (y2 - y1) / size[1]
            if (fx, fy) != (1.0, 1.0):
                image = cv2.resize(image, size, interpolation=cv2.INTER_AREA if min(fx, fy) >= 1 else cv2.INTER_CUBIC)
            self.views[size] = image, fx, fy
        return self.views[size]

    def box_layers(self):
        """ログ付き録画のコマと、PokeCon が描き込んだ検知枠・文字の画素。(コマ, 緑, 緑か赤)。枠がはみ出す分の余白つき。

        緑は実行時が一致と判定した枠、赤は不一致の枠。1280x720 の画面を横 3/5 に縮めた録画だけで、ほかの録画は空。
        """
        if self.drawn is None:
            x1, y1, x2, y2 = self.area
            self.drawn = ()
            if self.frame.shape[1::-1] == GAME_SIZE and (x2 - x1, y2 - y1) == (GAME_SIZE[0] * 3 // 5, GAME_SIZE[1]):
                frame = cv2.copyMakeBorder(self.frame[y1:y2, x1:x2], 4, 4, 3, 9, cv2.BORDER_REPLICATE)
                blue, green, red = cv2.split(frame)
                match = (cv2.subtract(green, cv2.max(blue, red)) > 30) & (green > 70)
                other = (cv2.subtract(red, cv2.max(blue, green)) > 38) & (red > 80)
                self.drawn = frame, match.astype(np.uint8), (match | other).astype(np.uint8)
        return self.drawn

    def to_video(self, size, box):
        """見本の座標の枠を、動画の画素の枠へ直す。"""
        if size is None:
            return tuple(float(v) for v in box)
        _image, fx, fy = self.view(size)
        left, top = self.area[:2]
        return (left + box[0] * fx, top + box[1] * fy, left + box[2] * fx, top + box[3] * fy)


def log_panel_left(width):
    """PokeCon の「Video + logs」録画で、右のログ欄が始まる x（Window._compose_recording_frame と同じ式）。"""
    return width - min(560, max(260, int(width * .40)))


def has_log_panel(frame):
    """ログ欄の左端の余白（上から下まで一様な暗い灰色 32,32,32）があるか。圧縮で少し揺れた値も認める。"""
    left = log_panel_left(frame.shape[1])
    if left < frame.shape[1] * .3:
        return False
    strip = frame[:, left + 2:left + 8].astype(np.float32)
    means = strip.reshape(-1, 3).mean(axis=0)
    return bool(24 <= means.min() and means.max() <= 40 and strip.std() < 4)


class ScreenFinder:
    """動画のコマの中の、ゲーム画面の範囲。

    全体か、PokeCon のログ付き録画の左側（ゲーム画面が横だけ縮んで入っている）。暗い灰色一色の場面を
    ログ欄と取り違えないように、それらしいコマが出たら動画のほかの 3 か所でも確かめる。
    """
    confirmed = {}  # 動画の署名 → ログ付き録画か

    def __init__(self, source):
        self.source, self.key = source, digest(source['signature'])

    def logs(self, frame):
        if not has_log_panel(frame):
            return False
        if self.key not in self.confirmed:
            cap = cv2.VideoCapture(self.source['path'])
            try:
                hits = [has_log_panel(read_at(cap, self.source, self.source['duration'] * part)[0])
                        for part in (.2, .5, .8)]
            finally:
                cap.release()
            self.confirmed[self.key] = sum(hits) >= 2
        return self.confirmed[self.key]

    def screen(self, frame):
        height, width = frame.shape[:2]
        return Screen(frame, (0, 0, log_panel_left(width), height) if self.logs(frame) else None)

    def note(self, matcher):
        """実行時の判定と同じにならない時の断り書き（画面の大きさと、別の確認がある名前）。同じなら空。"""
        parts, names = [], {}
        if any(check.size for check in matcher.checks):
            if self.confirmed.get(self.key):
                parts.append('ログ付き録画の横に縮んだ画面を、広げて比べています。描き込まれた枠や文字が重なった画像は、合っていても不一致になることがあります。')
            elif (self.source['width'], self.source['height']) != GAME_SIZE:
                parts.append('{}x{} の録画を {}x{} に合わせて比べています。実行時の判定と少し違うことがあります。'.format(
                    self.source['width'], self.source['height'], *GAME_SIZE))
        for check in matcher.checks:
            text, name = runtime_note(check.name, check.variant['template_path']), check.name.split(' [')[0]
            if text and name not in names.setdefault(text, []):
                names[text].append(name)
        parts += ['{}{}＊：{}。'.format('・'.join(found[:2]), ' ほか{}件'.format(len(found) - 2) if len(found) > 2 else '', text)
                  for text, found in names.items()]
        return ' '.join(parts)


class ImageCheck:
    """見本 1 枚の照合。手順は実行時の detect_image（LocalFunction/ImageDetection.py）と同じ。

    detect_image そのものは、呼ぶたびに実行中の判定の記録へ書くので使わない（同じ結果になることはテストで確かめる）。
    """
    def __init__(self, node, assets):
        self.name = node.get('name', '画像')
        self.variant = image_node(node['variant'], self.name)['variant']  # 前の版の条件は、マスクが相対パスのまま入っている
        self.threshold = number(self.variant.get('threshold', .8), 0, 1, '一致度')
        self.gray = self.variant.get('use_gray', True)
        self.mode = self.variant.get('match_mode', 'zncc')
        self.size = screen_size(self.variant)
        luma = self.variant.get('min_mean_luma')
        self.luma = None if luma is None else number(luma, 0, 255, '明るさの下限')
        self.mask, self.templates, self.squeezed = None, {}, {}
        if self.mode in ('lockon_left', 'lockon_right'):
            if (self.variant.get('mask_path') or any(self.variant.get('template_crop') or [])
                    or self.variant.get('exclude_regions')):
                raise ValueError('輪郭の照合（{}）では、マスク・画像内の範囲・除外範囲を使えません: {}'.format(self.mode, self.name))
            self.lockon = _local_function('LockOnDetection')
            return
        if self.mode != 'zncc':
            raise ValueError('対応していない照合の方式です: {}（{}）'.format(self.mode, self.name))
        path = Path(self.variant['template_path'])
        raw = self._read(path, assets, '条件画像')
        if self.variant.get('sha256') and assets[str(path)] != self.variant['sha256']:
            raise ValueError('PokeConで保存した条件画像が変更されています。条件を保存し直してください: ' + str(path))
        template = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR) if raw else None
        if template is None:
            raise ValueError('条件画像を読めません: ' + str(path))
        crop = self.variant.get('template_crop')
        if self.variant.get('mask_path'):
            self.masked = _local_function('MaskedTemplate')
            mask_path = Path(self.variant['mask_path'])
            raw = self._read(mask_path, assets, 'マスク画像')
            mask = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_GRAYSCALE) if raw else None
            if mask is None:
                raise ValueError('マスク画像を読めません: ' + str(mask_path))
            try:
                self.masked.validate_mask(mask, template.shape)
            except ValueError as error:
                raise ValueError('{}（{}）'.format(error, mask_path)) from None
            self.mask, _ = region(mask, crop)
        self.template, _ = region(template, crop)
        image = self._template(1.0, 1.0)
        if float(np.std(image)) < .01:
            raise ValueError('単色の条件画像では画像一致を判定できません: ' + str(path))
        if self.mask is not None:
            self.masked.masked_template_scores(image, image, self.mask)  # 比べる所がほぼ単色なら、ここで知らせる

    def identity(self, assets):
        """判定に効く中身だけ（名前・画像の置き場所・「範囲なし」の書き方の違いでは変わらない）。"""
        rects = self._exclusions()
        crop, inner = [[int(v) for v in self.variant.get(key) or []] for key in ('crop', 'template_crop')]
        shared = [self.mode, self.threshold, self.size, crop if any(crop) else []]
        if self.mode != 'zncc':
            return shared + [self.variant.get('lockon_mode', 'normal'), self.luma]
        mask = self.variant.get('mask_path')
        return shared + [assets[str(Path(self.variant['template_path']))], mask and assets[str(Path(mask))],
                         inner if any(inner) else [], bool(self.gray), rects, self.luma]

    @staticmethod
    def _read(path, assets, label):
        try:
            raw = path.read_bytes()
        except OSError as error:
            raise ValueError('{}を読めません: {}（{}）'.format(label, path, error.strerror)) from None
        if len(raw) > 16 * 1024 * 1024:
            raise ValueError(label + 'は16MB以内にしてください。')
        assets[str(path)] = hashlib.sha256(raw).hexdigest()
        return raw

    def _template(self, fx, fy):
        """縮んだ録画と比べる時は、見本も同じだけ細かさを落とす（録画に残っていない細かさで外れないように）。"""
        key = round(min(1.0, fx), 4), round(min(1.0, fy), 4)
        if key not in self.templates:
            image = self.template
            height, width = image.shape[:2]
            if key != (1.0, 1.0):
                small = max(1, round(width * key[0])), max(1, round(height * key[1]))
                image = cv2.resize(cv2.resize(image, small, interpolation=cv2.INTER_AREA), (width, height),
                                   interpolation=cv2.INTER_CUBIC)
            self.templates[key] = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if self.gray else image
        return self.templates[key]

    def _squeezed(self, phase):
        """横の位置を 5 で割って phase 余る所に置いた見本を、ログ付き録画と同じ細かさ（横 3/5）にした物。

        戻り値は (見本, 比べる画素, 検知枠の線のかかり方 0〜255)。上下に 4、左右に 5 画素以上の余白つき。
        """
        if phase not in self.squeezed:
            height, width = self.template.shape[:2]
            left, shape = 5 + phase, (height + 8, 5 * math.ceil((phase + width + 10) / 5))
            place, inside, line = np.zeros(shape + (3,), np.uint8), np.zeros(shape, np.uint8), np.zeros(shape, np.uint8)
            place[4:4 + height, left:left + width] = self.template
            inside[4:4 + height, left:left + width] = 255 if self.mask is None else self.mask
            cv2.rectangle(line, (left, 4), (left + width, 4 + height), 255, 2, cv2.LINE_AA)  # Window.py の描き方と同じ
            place, inside, line = [cv2.resize(image, (shape[1] * 3 // 5, shape[0]), interpolation=cv2.INTER_AREA)
                                   for image in (place, inside, line)]
            self.squeezed[phase] = cv2.cvtColor(place, cv2.COLOR_BGR2GRAY) if self.gray else place, inside > 250, line
        return self.squeezed[phase]

    def _boxes(self, marks, area):
        """この見本と同じ大きさの緑の枠が描かれている位置（枠の線に緑が多い順に、離れた物を BOX_LIMIT か所まで）。"""
        height, width = self.template.shape[:2]
        x1, y1, x2, y2 = area
        run = np.ones((1, max(3, int(width * .3))), np.uint8)
        if not cv2.erode(marks[y1:y2 + 8, 3 * (x1 // 5):3 * (x2 // 5) + 9], run).any():
            return []  # 枠の横線になる長さの続きが無い
        found = []
        for phase in range(5):
            line = self._squeezed(phase)[2]
            first, last = -((phase - x1) // 5), (x2 - width - phase) // 5  # 横の位置 = 5 * 番号 + phase
            if first > last:
                continue
            kernel = (line > 100).astype(np.float32)
            searched = marks[y1:y2 + 8, 3 * first:3 * last + line.shape[1]].astype(np.float32)
            share = cv2.matchTemplate(searched, kernel, cv2.TM_CCORR)[:, ::3] / kernel.sum()
            rows, columns = np.nonzero(share >= BOX_SHARE)
            found += [(float(share[row, column]), 5 * (first + column) + phase, y1 + row)
                      for row, column in zip(rows.tolist(), columns.tolist())]
        places = []
        for _share, x, y in sorted(found, reverse=True):
            if all(abs(x - a) > 2 or abs(y - b) > 2 for a, b in places):
                places.append((x, y))
                if len(places) == BOX_LIMIT:
                    break
        return places

    def _inside_box(self, screen, area):
        """ログ付き録画に描かれた緑の枠の内側だけを比べた (一致度, 位置)。この見本の大きさの緑の枠が無ければ None。

        PokeCon は、判定した位置に太さ 2 の枠を 3 秒ほど描いて録画する。小さい見本は枠で隠れて合わなくなるので、
        実行時が一致と判定した枠（緑）の所だけ、枠の線を除いた画素を、見本も録画と同じ細かさにして比べる。
        （赤い枠の内側も比べると、残る画素が少ないため、合わない所まで合うことがある）
        """
        layers = screen.box_layers()
        if not layers:
            return None
        frame, match, marks = layers
        height, width = self.template.shape[:2]
        best = None
        shifts = [(x, y) for x in (-1, 0, 1) for y in (-1, 0, 1)]  # 圧縮で、枠の位置が 1 画素ずれて見えることがある
        for x, y in [(left + dx, top + dy) for left, top in self._boxes(match, area) for dx, dy in shifts]:
            if not (area[0] <= x <= area[2] - width and area[1] <= y <= area[3] - height) or any(
                    x1 < x2 and y1 < y2 and x1 - width < x < x2 and y1 - height < y < y2
                    for x1, y1, x2, y2 in self._exclusions()):
                continue
            template, inside, line = self._squeezed(x % 5)
            where = slice(y, y + line.shape[0]), slice(3 * (x // 5), 3 * (x // 5) + line.shape[1])
            image = cv2.cvtColor(frame[where], cv2.COLOR_BGR2GRAY) if self.gray else frame[where]
            free = inside & (line < 26)
            drawn = cv2.dilate(marks[where] * free, np.ones((3, 3), np.uint8)) > 0
            # 枠の色は内側へもにじむ。にじんだ所も比べた時と、枠の中に重なった別の文字ごと除いた時の、合う方を使う
            for seen in (free, free & ~drawn):
                if np.count_nonzero(seen) < max(8, .1 * np.count_nonzero(inside)):
                    continue
                one, two = [values[seen].astype(np.float64) for values in (image, template)]
                one, two = one - one.mean(axis=0), two - two.mean(axis=0)
                power = float((one * one).sum()), float((two * two).sum())
                if min(power) > 4 * len(one):  # ほぼ単色なら比べられない
                    score = float((one * two).sum()) / math.sqrt(power[0] * power[1])
                    if best is None or score > best[0]:
                        best = score, (x, y)
        return best

    def _exclusions(self):
        return [[int(v) for v in rect] for rect in self.variant.get('exclude_regions') or [] if len(rect) == 4]

    def _region(self, frame):
        crop = self.variant.get('crop')
        if self.size and crop and len(crop) == 4 and any(crop):
            # 実行時と同じく、画面からはみ出した範囲は画面の中に切り詰める
            height, width = frame.shape[:2]
            x1, y1, x2, y2 = [int(v) for v in crop]
            crop = [max(0, x1), max(0, y1), width if x2 <= 0 else min(width, x2), height if y2 <= 0 else min(height, y2)]
        return region(frame, crop)

    def run(self, screen):
        """この見本の結果。position は見本の座標の左上、box は動画の画素の枠（枠を出せない時は None）。"""
        frame, fx, fy = screen.view(self.size)
        threshold, note = self.threshold, ''
        if self.mode != 'zncc':
            detail = self.lockon.detect_lockon(
                frame, mode=self.variant.get('lockon_mode', 'normal'), side=self.mode.split('_')[1],
                crop=self.variant.get('crop'), threshold=threshold)
            matched, score, threshold = detail['matched'], float(detail['score']), float(detail['threshold'])
            position, (width, height) = detail['position'], detail['template_size']
        else:
            source, offset = self._region(frame)
            if self.gray:
                source = cv2.cvtColor(source, cv2.COLOR_BGR2GRAY)
            template = self._template(fx, fy)
            height, width = template.shape[:2]
            if source.shape[0] < height or source.shape[1] < width:
                raise ValueError('検索範囲が条件画像より小さいです: ' + self.name)
            response = (cv2.matchTemplate(source, template, cv2.TM_CCOEFF_NORMED) if self.mask is None
                        else self.masked.masked_template_scores(source, template, self.mask))
            for x1, y1, x2, y2 in self._exclusions():
                left, right = max(0, x1 - offset[0] - width + 1), min(response.shape[1], x2 - offset[0])
                top, bottom = max(0, y1 - offset[1] - height + 1), min(response.shape[0], y2 - offset[1])
                if x1 < x2 and y1 < y2 and left < right and top < bottom:
                    response[top:bottom, left:right] = -2
            _low, score, _where, location = cv2.minMaxLoc(response)
            matched = math.isfinite(score) and score >= threshold and not (self.mask is not None and score < -1)
            position = location[0] + offset[0], location[1] + offset[1]
            inside = None
            if not matched and self.size == GAME_SIZE:
                inside = self._inside_box(screen, offset + (offset[0] + source.shape[1], offset[1] + source.shape[0]))
            if inside and inside[0] > score:
                score, position = inside
                matched, note = score >= threshold, '録画に描かれた緑の枠の内側で比較'
        x, y = int(position[0]), int(position[1])
        margin = max(0.0, score - threshold) if matched else min(-1e-6, score - threshold if math.isfinite(score) else -2.0)
        if matched and self.luma is not None:
            patch = frame[y:y + height, x:x + width]
            mean = float(cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY).mean()) if patch.size else 0.0
            if mean < self.luma:
                matched, margin = False, min(-1e-6, (mean - self.luma) / max(1.0, self.luma))
                note = '明るさ {:.1f} が下限 {:g} より暗い'.format(mean, self.luma)
        size = int(width), int(height)
        box = screen.to_video(self.size, (x, y, x + size[0], y + size[1])) if min(size) > 0 and score >= -1 else None
        return {'name': self.name, 'matched': bool(matched), 'score': float(score), 'threshold': threshold,
                'position': (x, y), 'size': size, 'box': box, 'margin': float(margin), 'note': note}


class Matcher:
    """AND／OR／除外／指定数以上の木を、1 コマに対して判定する。"""
    def __init__(self, condition):
        self.condition = copy.deepcopy(condition)
        self.checks, self.by_node, self.assets = [], {}, {}
        self._prepare(self.condition, 0)
        self.key = digest([MATCH_REVISION, self._identity(self.condition)])
        self.stamps = {path: self._stamp(path) for path in self.assets}

    def _prepare(self, node, depth):
        if depth > 24 or len(self.checks) > 512:
            raise ValueError('条件が大きすぎます。深さ24／画像512個以内にしてください。')
        op = node['op']
        if op == 'image':
            self.checks.append(ImageCheck(node, self.assets))
            self.by_node[id(node)] = self.checks[-1]
        else:
            if op not in ('all', 'any', 'not', 'atleast') or not node.get('children'):
                raise ValueError('条件グループに画像またはグループを追加してください。')
            if op == 'not' and len(node['children']) != 1:
                raise ValueError('除外グループは1個の条件グループを指定してください。')
            if op == 'atleast':
                number(node.get('count', 0), 1, len(node['children']), '必要一致数')
            for child in node['children']:
                self._prepare(child, depth + 1)

    def _identity(self, node):
        if node['op'] == 'image':
            return self.by_node[id(node)].identity(self.assets)
        return [node['op'], int(node.get('count', 0)) if node['op'] == 'atleast' else 0,
                [self._identity(child) for child in node['children']]]

    @staticmethod
    def _stamp(path):
        try:
            state = os.stat(path)
            return state.st_mtime_ns, state.st_size
        except OSError:
            return None

    def changed(self):
        """見本やマスクのファイルが、読み込んだ後に変わったか（毎コマ確かめられるように、更新時刻と大きさだけを見る）。"""
        return any(self._stamp(path) != stamp for path, stamp in self.stamps.items())

    def verify_assets(self):
        for path, expected in self.assets.items():
            if hashlib.sha256(Path(path).read_bytes()).hexdigest() != expected:
                raise ValueError('解析中に条件画像が変更されました: ' + path)

    def match(self, frame):
        return self._match(self.condition, frame if isinstance(frame, Screen) else Screen(frame))

    def _match(self, node, screen):
        op = node['op']
        if op == 'image':
            return self.by_node[id(node)].run(screen)['matched']
        if op == 'all':
            return all(self._match(c, screen) for c in node['children'])
        if op == 'any':
            return any(self._match(c, screen) for c in node['children'])
        if op == 'not':
            return not self._match(node['children'][0], screen)
        return sum(self._match(c, screen) for c in node['children']) >= node['count']

    def evaluate(self, frame):
        """(合うか, 余裕)。余裕は 一致度−しきい値 を、AND は最小・OR は最大・除外は逆にまとめた値（±MARGIN_LIMIT まで）。"""
        return self._evaluate(self.condition, frame if isinstance(frame, Screen) else Screen(frame))

    def _evaluate(self, node, screen):
        op = node['op']
        if op == 'image':
            result = self.by_node[id(node)].run(screen)
            return result['matched'], max(-MARGIN_LIMIT, min(MARGIN_LIMIT, result['margin']))
        if op == 'not':
            matched, margin = self._evaluate(node['children'][0], screen)
            return not matched, -margin
        results = []
        for child in node['children']:
            matched, margin = self._evaluate(child, screen)
            if (op == 'all' and not matched and margin <= -MARGIN_LIMIT) or (op == 'any' and matched and margin >= MARGIN_LIMIT):
                return matched, margin  # 残りを調べても、合否も余裕も変わらない
            results.append((matched, margin))
        return self._combine(node, results)[:2]

    @staticmethod
    def _combine(node, results):
        """子の結果（合うか, 余裕, …）をまとめる。戻り値は (合うか, 余裕, 決め手になった子)。"""
        ranked = sorted(results, key=lambda result: -result[1])
        count = {'all': len(results), 'any': 1}.get(node['op']) or int(node['count'])
        return sum(result[0] for result in results) >= count, ranked[count - 1][1], ranked[count - 1]

    def inspect(self, frame):
        """全部の見本を調べた結果。images は木の順、nodes は木の全部の節（条件の一覧と同じ順）の合否と余裕。"""
        screen = frame if isinstance(frame, Screen) else Screen(frame)
        images, nodes = [], []

        def visit(node, excluded):
            index = len(nodes)
            nodes.append(None)
            if node['op'] == 'image':
                image = dict(self.by_node[id(node)].run(screen), node=index, excluded=excluded)
                images.append(image)
                result = image['matched'], image['margin'], image
            elif node['op'] == 'not':
                matched, margin, image = visit(node['children'][0], not excluded)
                result = not matched, -margin, image
            else:
                matched, margin, child = self._combine(node, [visit(c, excluded) for c in node['children']])
                result = matched, margin, child[2]
            nodes[index] = {'matched': result[0], 'margin': result[1]}
            return result
        matched, margin, decisive = visit(self.condition, False)
        return {'matched': matched, 'margin': margin, 'decisive': decisive, 'images': images, 'nodes': nodes}


class SequenceMatcher:
    def __init__(self, condition):
        if not 1 <= len(condition.get('children', [])) <= 2:
            raise ValueError('順序条件は1〜2段階です。')
        self.matchers = [Matcher(stage) for stage in condition['children']]
        self.sequence_rule = {'within_seconds': number(condition.get('within_seconds', 30), .01, 3600),
                              'cooldown_seconds': number(condition.get('cooldown_seconds', 5), 0, 3600),
                              'stages': [{'stable_seconds': number(c.get('stable_seconds', 0), 0, 60)}
                                         for c in condition['children']]}
        self.assets = {path: sha for matcher in self.matchers for path, sha in matcher.assets.items()}
        self.checks = [check for matcher in self.matchers for check in matcher.checks]
        self.key = digest([MATCH_REVISION, self.sequence_rule, [matcher.key for matcher in self.matchers]])

    def match(self, frame):
        screen = frame if isinstance(frame, Screen) else Screen(frame)
        return [matcher.match(screen) for matcher in self.matchers]

    def inspect(self, frame):
        """段階ごとの合否（順序と継続の成立は、全体の解析でだけ分かる）。"""
        screen = frame if isinstance(frame, Screen) else Screen(frame)
        images, nodes, matched = [], [{'matched': None, 'margin': None}], []
        for matcher in self.matchers:
            stage = matcher.inspect(screen)
            images += [dict(image, node=image['node'] + len(nodes)) for image in stage['images']]
            nodes += stage['nodes']
            matched.append(stage['matched'])
        return {'matched': matched, 'margin': None, 'decisive': None, 'images': images, 'nodes': nodes}

    def changed(self):
        return any(matcher.changed() for matcher in self.matchers)

    def verify_assets(self):
        for matcher in self.matchers: matcher.verify_assets()


def build_matcher(condition):
    return SequenceMatcher(condition) if condition.get('op') == 'sequence' else Matcher(condition)


def probe(path):
    before = signature(path)
    cap = cv2.VideoCapture(str(path))
    try:
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if not cap.isOpened() or not math.isfinite(fps) or fps <= 0 or frames <= 0:
            raise ValueError('動画を読めません: ' + str(path))
        result = {'path': str(Path(path).resolve()), 'signature': before,
                  'fps': fps, 'frames': frames, 'duration': frames / fps,
                  'width': width, 'height': height}
        require_source(result)
        return result
    finally:
        cap.release()


def read_at(cap, source, seconds):
    index = max(0, min(source['frames'] - 1, int(seconds * source['fps'] + 1e-6)))
    position = int(round(cap.get(cv2.CAP_PROP_POS_FRAMES)))
    if 0 < position < index <= position + SKIP_LIMIT:
        while position < index and cap.grab():
            position += 1
        ok, frame = cap.read()
        actual = int(round(cap.get(cv2.CAP_PROP_POS_FRAMES))) - 1
        # 数えた番号と、コマの時刻から出した番号が同じ時だけ使う（コマの間隔が一定でない動画は探し直す）
        timed = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000 * source['fps']
        if ok and frame is not None and actual == index and abs(timed - index) < .5:
            return frame, index / source['fps']
        position = -1
    if position != index:
        cap.set(cv2.CAP_PROP_POS_FRAMES, index)
    ok, frame = cap.read()
    actual = int(round(cap.get(cv2.CAP_PROP_POS_FRAMES))) - 1
    if not ok or frame is None or actual != index:
        raise ValueError('動画のframe {}を正確に復号できません。'.format(index))
    return frame, index / source['fps']


class EventCollector:
    """Debounce both edges; retain the first supporting sample's time."""
    def __init__(self, rule, source):
        self.rule, self.source = rule, source
        self.clips, self.state, self.candidate = [], None, None
        self.count, self.since, self.active_start = 0, 0.0, None

    def emit(self, start, end, edge):
        self.clips.append(make_clip(canonical(self.source['path']), self.rule,
                                    start, end, edge, self.source['signature']))

    def feed(self, when, matched):
        if matched != self.candidate:
            self.candidate, self.count, self.since = matched, 1, when
        else:
            self.count += 1
        if self.count < self.rule['stable_samples'] or matched == self.state:
            return
        previous, self.state = self.state, matched
        event = self.rule['event']
        if event in ('match', 'nonmatch'):
            desired = event == 'match'
            if matched == desired:
                self.active_start = self.since
            elif self.active_start is not None:
                self.emit(self.active_start, self.since, event)
                self.active_start = None
        elif ((matched and event in ('enter', 'both')) or
              (not matched and previous is not None and event in ('exit', 'both'))):
            self.emit(self.since, self.since, 'enter' if matched else 'exit')

    def finish(self):
        if self.active_start is not None:
            self.emit(self.active_start, self.source['duration'], self.rule['event'])
            self.active_start = None


def sample_step(interval, source):
    """解析間隔（秒）を、何コマごとに調べるかへ直す（0 は全コマ）。"""
    return max(1, int(round(float(interval) * source['fps'])))


def checked_rule(rule):
    rule = copy.deepcopy(rule)
    number(rule['interval'], 0, 3600, '解析間隔')
    rule['stable_samples'] = int(number(rule['stable_samples'], 1, 120, '連続確認数'))
    if rule['event'] not in ('enter', 'exit', 'both', 'match', 'nonmatch'):
        raise ValueError('切り抜き方法が不正です。')
    return rule


def new_report(path, rule, source, matcher, step):
    return {'path': str(path), 'rule_id': rule['id'], 'rule': rule,
            'predicate_key': matcher.key, 'assets': matcher.assets,
            'source_signature': source['signature'], 'sample_stride_frames': step,
            'all_frames': step == 1, 'samples': 0, 'status': 'running',
            'started': time.time()}


def clips_from_samples(path, rule, matcher, source, step, states):
    """前の解析の標本ごとの結果から、候補だけを作り直す（切り抜き方法・連続確認数・名前だけを変えた時。動画は読まない）。"""
    rule = checked_rule(rule)
    require_source(source)
    collector, report = EventCollector(rule, source), new_report(path, rule, source, matcher, step)
    for sample, state in enumerate(states):
        collector.feed(sample * step / source['fps'], bool(state))
    collector.finish()
    report.update(status='complete', samples=len(states), from_samples=True, ended=time.time(), partial_candidates=0)
    return source, collector.clips, report


def scan_video(path, rule, cancel, progress=None, recorder=None):
    """recorder(source, matcher, step) を渡すと、標本ごとに record(番号, 画面, 合うか, 余裕) を呼ぶ（縮小画像の一覧と移動に使う）。"""
    rule = checked_rule(rule)
    matcher = build_matcher(rule['condition'])
    source = probe(path)
    step = sample_step(rule['interval'], source)
    collector = EventCollector(rule, source)
    sequence = None
    if isinstance(matcher, SequenceMatcher):
        if rule['event'] != 'enter':
            raise ValueError('順序条件の抽出方法は「成立の前後」を選択してください。')
        if str(SERIAL_ROOT) not in sys.path: sys.path.insert(0, str(SERIAL_ROOT))
        from EventClips import EventSequence
        sequence = EventSequence(matcher.sequence_rule)
    report = new_report(path, rule, source, matcher, step)
    finder = ScreenFinder(source)
    record = recorder(source, matcher, step) if recorder and sequence is None else None
    cap = cv2.VideoCapture(str(path))
    try:
        for index in range(0, source['frames'], step):
            if cancel.is_set():
                report['status'] = 'cancelled'
                break
            frame, when = read_at(cap, source, index / source['fps'])
            screen = finder.screen(frame)
            if record is None:
                matched = matcher.match(screen)
            else:
                matched, margin = matcher.evaluate(screen)
                record(index // step, screen, matched, margin)
            if sequence is None:
                collector.feed(when, matched)
            else:
                event = sequence.update(when, matched)
                if event is not None:
                    collector.emit(event['confirmed_seconds'], event['confirmed_seconds'], 'sequence')
            report['samples'] += 1
            if progress and (report['samples'] % 10 == 0 or index == 0):
                progress(when / source['duration'], '{} / {:.1f}秒'.format(Path(path).name, when))
            if len(collector.clips) > 100000:
                raise ValueError('1動画の候補が10万件を超えました。条件を絞ってください。')
        else:
            collector.finish()
            matcher.verify_assets()
            require_source(source)
            report['status'] = 'complete'
        report['screen_note'] = finder.note(matcher)
    except Exception as error:
        report.update(status='failed', error=str(error))
    finally:
        cap.release()
    report['ended'] = time.time()
    report['partial_candidates'] = len(collector.clips) if report['status'] != 'complete' else 0
    return source, collector.clips, report
