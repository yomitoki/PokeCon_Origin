"""赤枠・次の一致／不一致・縮小画像の一覧の土台（画像の表・照合・標本ごとの結果）。カメラと実機には触らない。"""
import ast
import copy
import importlib.util
import itertools
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import cv2
import numpy as np

from VideoAnalysisStudio import catalog, detection, media, model, samples
from VideoAnalysisStudio.player import Decoder
from tests.test_video_analysis_studio import make_video

LOCAL_PARTS = [catalog.COMMANDS / 'LocalFunction' / (name + '.py') for name in ('ImageDetection', 'MaskedTemplate', 'LockOnDetection')]
needs_local_parts = unittest.skipUnless(all(path.is_file() for path in LOCAL_PARTS),
                                        'git に入れていない LocalFunction の照合の部品がありません')
PLACE = (400, 240, 96, 64)  # 見本を切り出す場所（x, y, 幅, 高さ）


def scene(seed=1):
    """細かい模様のある 1280x720 のゲーム画面の代わり。"""
    noise = np.random.default_rng(seed).integers(0, 256, (90, 160, 3), dtype=np.uint8)
    return cv2.resize(noise, (1280, 720), interpolation=cv2.INTER_CUBIC)


def save(path, image):
    """日本語のフォルダーにも書けるように、符号化してから書く。"""
    path.write_bytes(cv2.imencode('.png', image)[1].tobytes())
    return str(path)


def write_video(path, frames, fps=10):
    height, width = frames[0].shape[:2]
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*'MJPG'), fps, (width, height))
    if not writer.isOpened():
        raise RuntimeError('Fixture encoder unavailable')
    for frame in frames:
        writer.write(frame)
    writer.release()
    return str(path)


def log_frame(game):
    """PokeCon の「Video + logs」録画の 1 コマ（左 60% に横だけ縮めたゲーム画面、右に暗い灰色のログ欄）。"""
    frame = np.full((720, 1280, 3), 32, np.uint8)
    left = detection.log_panel_left(1280)
    frame[:, :left] = cv2.resize(game, (left, 720), interpolation=cv2.INTER_AREA)
    for row in range(40, 700, 26):
        cv2.putText(frame, '12:34:56 [INFO] step {}'.format(row), (left + 14, row), cv2.FONT_HERSHEY_SIMPLEX, .5, (225, 225, 225), 1)
    return frame


def holds(node, shown, names):
    """names の登録名のうち shown だけが合っている時に、条件が成り立つか。"""
    if node['name'] in names:
        return node['name'] in shown
    values = [holds(child, shown, names) for child in node['children']]
    return {'all': all, 'any': any, 'not': lambda v: not any(v)}[node['op']](values)


def every_case(names):
    return (set(shown) for count in range(len(names) + 1) for shown in itertools.combinations(sorted(names), count))


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(); self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def variant(self, **extra):
        """scene() から切り出した見本。1280x720 の画面で比べる。"""
        x, y, w, h = PLACE
        path = self.root / 'marker.png'
        if not path.exists():
            save(path, scene()[y:y + h, x:x + w])
        return dict({'template_path': str(path), 'threshold': .8, 'frame_size': [1280, 720]}, **extra)

    def matcher(self, **extra):
        return detection.Matcher(detection.image_node(self.variant(**extra), '見本'))


class CatalogTests(Case):
    def test_source_table_reads_constants_and_reports_what_it_cannot_read(self):
        source = self.root / 'Command.py'
        source.write_text('''
BASE = "Template/a"
AREA = [1, 2, 30, 40]
IMAGE_DETECTION_TARGETS = {
    "PLAIN": [{"template_path": BASE + "/x.png", "crop": AREA, "threshold": 0.7}],
    "BAD": [{"template_path": make_path("y.png")}],
}
IMAGE_DETECTION_TARGETS.update({"LATER": [{"template_path": "Template/z.png"}, {"template_path": "Template/w.png", "mask_path": "Template/m.png"}]})
if 'IMAGE_DETECTION_OPERATORS' in locals():
    IMAGE_DETECTION_OPERATORS.update({"PLAIN": "この時点では表が無いので、実行されない"})
IMAGE_DETECTION_OPERATORS = {}
if 'IMAGE_DETECTION_OPERATORS' in locals():
    IMAGE_DETECTION_OPERATORS.update({"LATER": "AND"})
IMAGE_DETECTION_TARGETS["DIRECT"] = [{"template_path": "Template/z.png"}]
for name in list(IMAGE_DETECTION_TARGETS):
    IMAGE_DETECTION_TARGETS.pop(name)
if True:
    class Child:
        IMAGE_DETECTION_TARGETS = IMAGE_DETECTION_TARGETS
raise RuntimeError("実行してはいけない")
''', encoding='utf-8')
        nodes, problems = catalog.read_targets(source)
        self.assertEqual(sorted(nodes), ['LATER', 'PLAIN'])
        self.assertEqual(nodes['PLAIN']['children'][0]['variant'], {
            'template_path': str((catalog.SERIAL_ROOT / 'Template/a/x.png').resolve()), 'crop': [1, 2, 30, 40], 'threshold': .7})
        self.assertEqual(nodes['LATER']['op'], 'all')
        self.assertTrue(os.path.isabs(nodes['LATER']['children'][1]['variant']['mask_path']))
        self.assertEqual(len(problems), 3); self.assertIn('BAD', problems[0])  # 黙って落とさない
        self.assertEqual([problem.split('行目')[0] for problem in problems[1:]], ['14', '15'])

    def test_image_file_replaces_same_names_and_reports_missing_images(self):
        (self.root / 'vision').mkdir()
        for name in ('a.png', 'b.png', 'mask.png'):
            save(self.root / 'vision' / name, np.zeros((4, 4, 3), np.uint8))
        source = self.root / 'Command.py'
        source.write_text('IMAGE_DETECTION_TARGETS = {"ONE": [{"template_path": "Template/old.png"}], "KEEP": [{"template_path": "Template/keep.png"}],'
                          ' "OLD": [{"template_path": "Template/old.png"}]}\n'
                          'IMAGE_DETECTION_OPERATORS = {"ONE": "AND"}\n', encoding='utf-8')
        (self.root / 'image_targets.txt').write_text('\n'.join([
            '#!ssr-images 1', '# 説明', 'ONE\ta.png\t0,0,100,50\t0.8', 'TWO\ta.png\t0,0,100,50\t0.8\tmask.png\tcolor',
            'TWO\tb.png\t10,0,100,50\t0.9', '@op TWO AT_LEAST_2', 'THREE\tmissing.png\t0,0,10,10\t0.8', 'FOUR\ta.png\t0,0,2000,10\t0.8',
            # 一部の行だけが読めない名前は、読めた行だけの条件にも、.py の前の見本にも、まとめ方の違う条件にもしない
            'FOUR\ta.png\t0,0,100,50\t0.8', 'OLD\ta.png\t0,0,100,50\t0.8', 'OLD\tb.png\t0,0,100\t0.8',
            'FIVE\ta.png\t0,0,100,50\t0.8', '@op FIVE BOTH', '@op NOWHERE AND']), encoding='utf-8')
        nodes, problems = catalog.read_targets(source)
        self.assertEqual(sorted(nodes), ['KEEP', 'ONE', 'TWO'])
        self.assertEqual(nodes['ONE']['op'], 'any')  # 見本を置き換えたら、前のまとめ方も使わない
        self.assertEqual((nodes['TWO']['op'], nodes['TWO']['count']), ('atleast', 2))
        first = nodes['TWO']['children'][0]['variant']
        self.assertEqual((Path(first['mask_path']).name, first['use_gray'], first['crop']), ('mask.png', False, [0, 0, 100, 50]))
        for name, problem in zip(('THREE', 'FOUR', 'OLD', 'FIVE', 'NOWHERE'), problems):
            self.assertIn(name, problem)
        self.assertEqual(len(problems), 5); self.assertIn('missing.png', problems[0])
        (self.root / 'image_targets.txt').write_text('ONE\ta.png\t0,0,100,50\t0.8', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, '1行目'): catalog.read_targets(source)

    @unittest.skipUnless(catalog.ZA_SOURCE.is_file(), 'ZA_story がありません')
    def test_za_table_is_the_same_as_the_running_command(self):
        """ZA_story の class のうち表に触る文だけを本当に実行した結果と、「A＋文字」の見本の選び方・照合が同じ。"""
        nodes, problems = catalog.read_targets(catalog.ZA_SOURCE)
        self.assertEqual(problems, [])
        source = next(node for node in ast.parse(catalog.ZA_SOURCE.read_text(encoding='utf-8-sig')).body
                      if isinstance(node, ast.ClassDef) and node.name == 'ZA_story_Base')
        body = [node for node in source.body if not isinstance(node, (ast.FunctionDef, ast.ClassDef))
                and any(isinstance(inner, ast.Name) and inner.id in catalog.TABLES for inner in ast.walk(node))]
        space, table = {}, ast.parse('class Table: pass')
        table.body[0].body = body
        exec(compile(table, 'ZA_story の表', 'exec'), space)
        targets, operators = space['Table'].IMAGE_DETECTION_TARGETS, space['Table'].IMAGE_DETECTION_OPERATORS
        check, ranker = detection._local_function('ActionPromptCheck'), detection._local_function('ActionPromptDebug')
        prompts = [name for name in nodes if name in check.ACTION_TARGETS]
        self.assertTrue({'POKEMON_ZA_IN_MARKER', 'POKEMON_ZA_DOOR_A', 'ZA_RESEARCH_A'} <= set(prompts))
        self.assertEqual(set(nodes) - set(prompts), {name for name, variants in targets.items() if variants} - set(prompts))
        for name in set(nodes) - set(prompts):
            self.assertEqual([child['variant'] for child in nodes[name]['children']], [dict(variant, **{
                key: str((catalog.SERIAL_ROOT / variant[key]).resolve()) for key in ('template_path', 'mask_path') if variant.get(key)})
                for variant in targets[name]], name)
            self.assertEqual(nodes[name]['op'], {'OR': 'any', 'AND': 'all'}.get(operators.get(name, 'OR'), 'atleast'), name)
        root, frame = str(catalog.SERIAL_ROOT), scene()
        rows = check._catalog(root)
        sign = cv2.imdecode(np.fromfile(str(catalog.PROMPTS.parent / 'enter_ja.png'), np.uint8), 1)
        frame[400:400 + sign.shape[0], 660:660 + sign.shape[1]] = sign  # 「A はいる」が出ている画面
        found = set()
        for name in prompts:
            wanted = check.select_candidates(rows, check._normalize_pictures((name,))[1])
            ranking = {'{} [{}]'.format(name, row['id']): row for row in ranker.rank_action_prompt_candidates(frame, wanted, template_root=root)}
            result = detection.Matcher(nodes[name]).inspect(frame)
            self.assertEqual([image['name'] for image in result['images']], ['{} [{}]'.format(name, row['id']) for row in wanted])
            for image in result['images']:
                row = ranking[image['name']]
                self.assertEqual((image['matched'], image['score'], image['position'], image['size'], image['threshold']),
                                 (row['matched'], row['score'], tuple(row['position']), tuple(row['template_size']), row['threshold']), image['name'])
            if result['matched']: found.add(name)
        self.assertEqual(found, {'POKEMON_ZA_IN_MARKER', 'POKEMON_ZA_DOOR_A', 'POKEMON_ZA_OTHER_A_MARKER'})
        # フィールドチェックは、画像が合う・合わないの全部の組み合わせで、実行時の関数を本当に動かした結果と同じ
        wanted, table = [catalog.ZA_FIELD, catalog.ZA_NO_BATTLE], ast.parse('class Running: pass')
        table.body[0].body = [node for node in source.body if isinstance(node, ast.FunctionDef) and node.name in wanted]
        exec(compile(table, 'ZA_story のフィールドチェック', 'exec'), space)
        found = catalog.presets(nodes, problems); self.assertEqual((len(found), problems), (2, []))
        for running, condition, helper in zip((space['Running'](), space['Running']()), found.values(), (False, True)):
            running.LEVEL_SUPPORT_HELPER, asked, shown = helper, set(), set(nodes)
            running.image_check = lambda name: (asked.add(name), name in shown)[1]
            names = {'POKEMON_ZA_EYE_CHECK_HIGH_POKE'} | {name for name in nodes if '"{}"'.format(name) in str(
                json.dumps(condition, ensure_ascii=False))}
            self.assertEqual(len(names), 6 if helper else 13)
            for shown in every_case(names):
                self.assertEqual(holds(condition, shown, names), running.ZA_no_battle_filed_check_HardGaurd(), (helper, shown))
            self.assertLessEqual(asked, names)  # 関数が見る画像は、全部この組に入っている
        self.assertEqual(detection.default_rule()['condition'], next(iter(found.values())))
        with mock.patch.object(catalog, 'PROMPTS', self.root / 'none.json'):  # 読めない時は、表の見本に戻さず知らせる
            nodes, problems = catalog.read_targets(catalog.ZA_SOURCE)
        self.assertFalse(set(nodes) & set(prompts)); self.assertIn('POKEMON_ZA_IN_MARKER', ' '.join(problems))

    @unittest.skipUnless(catalog.SSR_SOURCE.is_file(), 'SSR_Story v3 がありません')
    def test_ssr_table_is_the_same_as_the_running_command(self):
        nodes, problems = catalog.read_targets(catalog.SSR_SOURCE)
        self.assertEqual(problems, [])
        spec = importlib.util.spec_from_file_location('ssr_story_for_test', catalog.SSR_SOURCE)
        story = importlib.util.module_from_spec(spec)
        with mock.patch.dict(sys.modules, {'ssr_story_for_test': story, 'Commands': None}):
            spec.loader.exec_module(story)
            story.load_image_targets()
        self.assertEqual(set(nodes), {name for name, variants in story.IMAGE_DETECTION_TARGETS.items() if variants})

        def absolute(variant):
            return {key: str((catalog.SERIAL_ROOT / value).resolve()) if key.endswith('_path') else value for key, value in variant.items()}
        for name, node in nodes.items():
            self.assertEqual([child['variant'] for child in node['children']],
                             [absolute(v) for v in story.IMAGE_DETECTION_TARGETS[name]], name)
            operator = story.IMAGE_DETECTION_OPERATORS.get(name, 'OR')
            self.assertEqual(node['op'], {'OR': 'any', 'AND': 'all'}.get(operator, 'atleast'), name)
        rule = detection.ssr_rule()
        self.assertEqual([child['op'] for child in rule['condition']['children']], ['any', 'not'])
        detection.build_matcher(rule['condition'])
        found, vision = catalog.presets(nodes, problems), story.Vision(self.root)
        self.assertEqual((len(found), problems), (3, [])); field, keyword, battle = found.values()
        names = {name for name in nodes if name in ('SSR3_FIELD_MENU', 'SSR3_FIELD_KEYWORD', 'SSR3_TALK_WINDOW', 'SSR3_BATTLE_ACTIVE', 'SSR3_BATTLE_CUSTOM')}
        for shown in every_case(names):
            vision.image_check = lambda name, frame: name in shown
            self.assertEqual([holds(condition, shown, names) for condition in (field, keyword, battle)],
                             [vision.field_visible(None), vision.field_visible(None, keyword=True), vision.battle_visible(None)], shown)

    @unittest.skipUnless(catalog.ZA_SOURCE.is_file(), 'ZA_story がありません')
    def test_changed_field_check_is_followed_or_reported_but_never_outdated(self):
        nodes = dict.fromkeys(('POKEMON_ZA_' + name for name in ('FIELD_W', 'BATTLE', 'NEW_ICON', 'BATTLE_BALL_CHECK', 'ESCAPE', 'FIELD')))
        nodes = {name: catalog.target_node(name, [self.variant()]) for name in nodes}
        text = """class ZA_story_Base:
    def ZA_story_Template_Field_HardGaurd(self, mode=0):
# 行の頭からの注記
        if bool(getattr(self, "LEVEL_SUPPORT_HELPER", False)):
            return bool(self.image_check("POKEMON_ZA_FIELD"))
        if ((mode==0 and self.image_check("POKEMON_ZA_FIELD_W")) or mode==1) and (self.image_check("POKEMON_ZA_BATTLE")):
            return True
        else:
            return False

    def ZA_no_battle_filed_check_HardGaurd(self, mode=0):
        return not (self.image_check("POKEMON_ZA_BATTLE_BALL_CHECK") or self.image_check("POKEMON_ZA_ESCAPE")
                    or self.image_check("POKEMON_ZA_EYE_CHECK_HIGH_POKE"))
"""
        source = self.root / 'ZA_story.py'
        with mock.patch.object(catalog, 'ZA_SOURCE', source):
            source.write_text(text, encoding='utf-8')
            self.assertEqual([child['name'] for child in catalog.za_field(nodes)['children']], ['POKEMON_ZA_FIELD_W', 'POKEMON_ZA_BATTLE', '戦闘表示を除外'])
            saved = {'origin': {'path': str(source)}, 'condition': catalog.za_field(nodes)}
            self.assertEqual(catalog.outdated(saved), '')
            icon = '(self.image_check("POKEMON_ZA_BATTLE"))'
            source.write_text(text.replace(icon, icon[:-1] + ' or not self.image_check("POKEMON_ZA_NEW_ICON"))'), encoding='utf-8')
            icons = catalog.za_field(nodes)['children'][1]
            self.assertIn('（足りない画像: POKEMON_ZA_NEW_ICON）', catalog.outdated(saved))  # 前に保存した条件は、組が古いと知らせる
            self.assertEqual(catalog.outdated(dict(saved, condition=catalog.za_field(nodes))), '')
            self.assertEqual(catalog.outdated(dict(saved, origin={'settings_path': str(source)})), '')
            self.assertEqual((icons['op'], icons['name'], [child['op'] for child in icons['children']]), ('any', '手持ちアイコン', ['any', 'not']))
            for old, new, wrong in ((icon, '(self.other_check())', 1), ('            return False', '            return self.other_check()', 2),
                                    ('self.image_check("POKEMON_ZA_ESCAPE")', 'self.image_check("POKEMON_ZA_NEW_ICON")', 2),
                                    ('def ZA_no_battle', 'def renamed', 2)):
                self.assertIn(old, text); source.write_text(text.replace(old, new), encoding='utf-8'); problems = []
                self.assertEqual((len(catalog.presets(nodes, problems)), len(problems)), (2 - wrong, wrong), new)
                self.assertTrue(problems[0].startswith('★ ZA フィールドチェック（非戦闘 HARD CHECK）: ZA_story'), problems[0])


class MatchingTests(Case):
    @needs_local_parts
    def test_same_result_as_the_running_detection(self):
        """実行時の detect_image と、合否・一致度・しきい値・位置・大きさが 1 つも違わない。"""
        x, y, w, h = PLACE
        mask = np.where(np.random.default_rng(3).random((h, w)) < .6, 255, 0).astype(np.uint8)
        mask_path = save(self.root / 'mask.png', mask)
        cases = {'範囲なし': {}, 'カラー': {'use_gray': False}, '範囲': {'crop': [380, 200, 560, 330]},
                 '見本の一部': {'template_crop': [8, 4, 70, 60]}, '範囲が画面の外へ出る': {'crop': [300, 100, 1500, 900]},
                 'マスク': {'mask_path': mask_path}, 'マスクとカラーと一部': {'mask_path': mask_path, 'use_gray': False, 'template_crop': [8, 4, 70, 60]},
                 '除外範囲': {'exclude_regions': [[390, 230, 420, 260]]}, 'マスクと除外範囲': {'mask_path': mask_path, 'exclude_regions': [[390, 230, 420, 260], []]},
                 'しきい値 0': {'threshold': 0, 'crop': [380, 200, 560, 330], 'exclude_regions': [[0, 0, 1280, 720]]},
                 '輪郭（左）': {'match_mode': 'lockon_left', 'crop': [0, 0, 1280, 720]}, '輪郭（右）': {'match_mode': 'lockon_right', 'lockon_mode': 'normal'}}
        noisy = np.clip(scene().astype(int) + np.random.default_rng(5).integers(-60, 60, (720, 1280, 3)), 0, 255).astype(np.uint8)
        screens = {'同じ画面': scene(), 'ざらつき': noisy, '別の画面': scene(2)}
        found = set()
        runtime = detection._local_function('ImageDetection')  # 実行時の detect_image そのもの
        with mock.patch.object(runtime, '_margin_log', None):  # 実行中の判定の記録には書かない
            for label, extra in cases.items():
                variant = self.variant(**extra)
                check = detection.ImageCheck(detection.image_node(variant, label), {})
                options = {key: value for key, value in variant.items() if key != 'frame_size'}
                for name, frame in screens.items():
                    with self.subTest(label=label, screen=name):
                        command = SimpleNamespace(camera=SimpleNamespace(readFrame=lambda f=frame: f))
                        want = runtime.detect_image(command, label, show_position=False, **options)
                        got = check.run(detection.Screen(frame))
                        self.assertEqual((got['matched'], got['score'], got['threshold'], got['position'], got['size']),
                                         (want['matched'], want['score'], want['threshold'], tuple(want['position']), tuple(want['template_size'])))
                        found.add((label, got['matched']))
        self.assertTrue({('範囲なし', True), ('範囲なし', False), ('マスク', True), ('マスク', False), ('カラー', True)} <= found)

    def test_box_is_in_video_pixels_even_when_the_recording_is_shrunk(self):
        x, y, w, h = PLACE
        matcher, other = self.matcher(), scene(2)
        for size in ((1280, 720), (960, 540), (1920, 1080)):
            with self.subTest(size=size):
                interpolation = cv2.INTER_AREA if size[0] < 1280 else cv2.INTER_CUBIC
                image = matcher.inspect(cv2.resize(scene(), size, interpolation=interpolation))['images'][0]
                scale = size[0] / 1280
                self.assertTrue(image['matched'], image)
                for got, want in zip(image['box'], (x * scale, y * scale, (x + w) * scale, (y + h) * scale)):
                    self.assertAlmostEqual(got, want, delta=1.5)
                self.assertFalse(matcher.match(cv2.resize(other, size)))

    def test_logged_recording_uses_only_the_game_area(self):
        x, y, w, h = PLACE
        frames = [scene(1)] + [log_frame(scene(1 if 4 <= index < 8 else 2)) for index in range(1, 12)]
        source = detection.probe(write_video(self.root / 'logged.avi', frames))
        rule = dict(detection.new_rule(), interval=0, stable_samples=1, event='match', condition=self.matcher().condition)
        tracks = []

        def recorder(found, matcher, step):
            tracks.append(samples.Track(found, matcher.key, step))
            return tracks[0].recorder(matcher)
        _source, clips, report = detection.scan_video(source['path'], rule, threading.Event(), recorder=recorder)
        self.assertEqual(report['status'], 'complete', report)
        self.assertEqual(tracks[0].states.tolist(), [1, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0])
        self.assertIn('ログ付き録画', report['screen_note'])  # 実行時と少し違うことがあると知らせる
        cap = cv2.VideoCapture(source['path']); self.addCleanup(cap.release)
        frame, _ = detection.read_at(cap, source, .5)
        box = self.matcher().inspect(detection.ScreenFinder(source).screen(frame))['images'][0]['box']
        for got, want in zip(box, (x * .6, y, (x + w) * .6, y + h)):
            self.assertAlmostEqual(got, want, delta=1.5)

    def test_green_box_drawn_into_a_logged_recording_does_not_hide_the_match(self):
        """録画に描かれた検知枠（Window.py と同じ描き方）で小さい見本が隠れても、緑の枠の内側が合えば一致にする。"""
        noise = np.random.default_rng(3).integers(40, 160, (720, 1280, 3), np.uint8)
        game = cv2.GaussianBlur(noise, (0, 0), 3)
        marker = np.full((11, 11, 3), 90, np.uint8)
        cv2.circle(marker, (5, 5), 5, (250, 250, 250), -1)
        cv2.fillPoly(marker, [np.array([[5, 3], [2, 8], [8, 8]])], (40, 40, 40))
        shown = game.copy(); shown[693:704, 323:334] = marker
        path = self.root / 'small.png'; cv2.imencode('.png', marker)[1].tofile(str(path))
        matcher = detection.Matcher({'op': 'image', 'name': 'small', 'variant': {
            'template_path': str(path), 'threshold': .9, 'frame_size': [1280, 720], 'crop': [50, 680, 350, 720]}})

        def result(picture, color):
            picture = picture.copy()
            if color:
                cv2.rectangle(picture, (323, 693), (334, 704), color, 2, cv2.LINE_AA)
            frame = cv2.cvtColor(log_frame(picture), cv2.COLOR_BGR2YUV_I420)  # 動画と同じく、色の細かさを半分に落とす
            frame = cv2.cvtColor(frame, cv2.COLOR_YUV2BGR_I420)
            return matcher.inspect(detection.Screen(frame, (0, 0, 768, 720)))['images'][0]
        green, red = (60, 220, 70), (40, 80, 245)
        self.assertTrue(result(shown, None)['matched'])
        with mock.patch.object(detection.ImageCheck, '_inside_box', return_value=None):
            self.assertFalse(result(shown, green)['matched'])  # 枠ごと比べると合わない
        found = result(shown, green)
        self.assertTrue(found['matched'], found)
        self.assertIn('緑の枠の内側', found['note'])
        self.assertLessEqual(abs(found['position'][0] - 323) + abs(found['position'][1] - 693), 1)
        with mock.patch.object(detection.ImageCheck, '_boxes', return_value=[(324, 694)]):
            self.assertTrue(result(shown, green)['matched'])  # 圧縮で枠の位置が 1 画素ずれて見つかっても合わせ直す
        self.assertFalse(result(game, green)['matched'])  # 枠だけ残っていて、画像はもう無い
        self.assertNotIn('緑の枠', result(shown, red)['note'])  # 実行時が不一致と判定した枠は、手がかりにしない

    def test_dark_gray_scene_is_not_taken_for_a_log_panel(self):
        gray = np.full((720, 1280, 3), 32, np.uint8)
        source = detection.probe(write_video(self.root / 'gray.avi', [gray, gray] + [scene(2)] * 8))
        self.assertTrue(detection.has_log_panel(gray))
        finder = detection.ScreenFinder(source)
        self.assertEqual(finder.screen(gray).area, (0, 0, 1280, 720))
        self.assertEqual(finder.note(self.matcher()), '')

    def test_names_judged_differently_at_run_time_are_announced(self):
        source = {'path': '', 'signature': 'x', 'width': 1280, 'height': 720, 'duration': 1}
        names = ('POKEMON_ZA_1_SELECT', 'POKEMON_ZA_3_SELECT_TUTORIAL', 'POKEMON_ZA_MOVEPOINT_PIC_W_ZONE18', 'SSR3_TRADE_COUNT_R0_ONES', 'SSR3_FIELD_MENU')
        condition = {'op': 'any', 'children': [catalog.target_node(name, [self.variant()] * 2) for name in names]}
        note = detection.ScreenFinder(source).note(detection.Matcher(condition))
        self.assertIn('POKEMON_ZA_1_SELECT・POKEMON_ZA_3_SELECT_TUTORIAL ほか1件＊：実行時は、画像が合った後に別の確認もします。', note)
        self.assertIn('SSR3_TRADE_COUNT_R0_ONES＊：実行時は、数字だけを白黒にした画面と比べます', note)
        self.assertNotIn('SSR3_FIELD_MENU', note)
        for name in ('POKEMON_ZA_ESCAPE_SELECT', 'POKEMON_ZA_MOVEPOINT_PIC_W_ZONE1', 'SSR3_TRADE_BOX', 'SSR3_AFTER_FOLDER_EMPTY'):
            self.assertEqual(catalog.runtime_note(name, 'marker.png'), '', name)
        # 「A＋文字」の名前で、登録ライブラリや前の版の条件にある古い見本を使う時も断る
        old = detection.Matcher(catalog.target_node('POKEMON_ZA_IN_MARKER', [self.variant()]))
        self.assertIn('POKEMON_ZA_IN_MARKER＊：実行時は、「A＋文字」の別の見本で判定します', detection.ScreenFinder(source).note(old))

    @needs_local_parts  # ActionPromptCheck は ImageDetection を読み込む
    def test_action_prompt_names_are_announced_unless_the_running_sample_is_used(self):
        for name in sorted(detection._local_function('ActionPromptCheck').ACTION_TARGETS):
            self.assertEqual(catalog.runtime_note(name + ' [enter_ja]', str(catalog.PROMPTS.parent / 'enter_ja.png')), '', name)
            self.assertIn('別の見本', catalog.runtime_note(name + ' [1]', str(catalog.SERIAL_ROOT / 'Template/inmarker.png')), name)

    def test_too_dark_match_is_rejected_with_the_reason(self):
        dark = (scene() * .2).astype(np.uint8)
        self.assertTrue(self.matcher().match(dark))
        image = self.matcher(min_mean_luma=60).inspect(dark)['images'][0]
        self.assertFalse(image['matched']); self.assertIn('明るさ', image['note']); self.assertLess(image['margin'], 0)
        self.assertTrue(self.matcher(min_mean_luma=60).match(scene()))

    def test_match_evaluate_and_inspect_always_agree(self):
        """AND／OR／除外／指定数以上を無作為に組んで、合否・余裕・節の並びが食い違わない。"""
        random = np.random.default_rng(11)

        def clamp(value): return max(-detection.MARGIN_LIMIT, min(detection.MARGIN_LIMIT, value))

        def build(depth, checks, order):
            kind = 'image' if depth == 3 else random.choice(['image', 'all', 'any', 'not', 'atleast'])
            node = {'op': str(kind)}
            order.append(node)
            if kind == 'image':
                margin = float(random.uniform(-.2, .2))
                checks[id(node)] = mock.Mock(run=lambda screen, m=margin: {'name': '', 'matched': m >= 0, 'margin': m})
                return node, clamp(margin)
            children = [build(depth + 1, checks, order) for _ in range(1 if kind == 'not' else random.integers(1, 5))]
            node['children'] = [child for child, _ in children]
            margins = sorted((margin for _, margin in children), reverse=True)
            if kind == 'not': return node, -margins[0]
            node['count'] = {'all': len(margins), 'any': 1}.get(kind) or int(random.integers(1, len(margins) + 1))
            return node, margins[node['count'] - 1]
        for _ in range(400):
            matcher, order = detection.Matcher.__new__(detection.Matcher), []
            matcher.by_node = {}
            matcher.condition, expected = build(0, matcher.by_node, order)
            matched, margin = matcher.evaluate(detection.Screen(np.zeros((2, 2, 3), np.uint8)))
            result = matcher.inspect(np.zeros((2, 2, 3), np.uint8))
            self.assertEqual({matched, matcher.match(np.zeros((2, 2, 3), np.uint8)), result['matched']}, {expected > 0})
            self.assertAlmostEqual(margin, expected); self.assertAlmostEqual(clamp(result['margin']), expected)
            self.assertEqual(len(result['nodes']), len(order))
            for image in result['images']:
                self.assertEqual(order[image['node']]['op'], 'image')

    def test_excluded_image_is_marked_and_named_as_the_reason(self):
        condition = {'op': 'not', 'name': '除外', 'children': [detection.image_node(self.variant(), '会話窓')]}
        result = detection.Matcher(condition).inspect(scene())
        self.assertFalse(result['matched'])
        self.assertTrue(result['images'][0]['matched'] and result['images'][0]['excluded'])
        self.assertIn('会話窓', samples.reason(result))

    def test_key_follows_what_changes_the_result_only(self):
        base = self.matcher().key
        copied = self.root / 'copy.png'; copied.write_bytes(Path(self.variant()['template_path']).read_bytes())
        same = detection.image_node(self.variant(template_path=str(copied), crop=[0, 0, 0, 0], template_crop=[0, 0, 0, 0], show_position=False), '別の名前')
        self.assertEqual(detection.Matcher(same).key, base)
        for extra in ({'threshold': .81}, {'crop': [0, 0, 640, 720]}, {'use_gray': False}, {'frame_size': 'video'}, {'min_mean_luma': 5},
                      {'exclude_regions': [[0, 0, 9, 9]]}):
            self.assertNotEqual(self.matcher(**extra).key, base, extra)
        save(copied, scene(4)[:64, :96])
        self.assertNotEqual(detection.Matcher(same).key, base)

    @needs_local_parts
    def test_unusable_conditions_say_which_image_and_why(self):
        small = save(self.root / 'small.png', np.full((8, 8), 255, np.uint8))
        flat = save(self.root / 'flat.png', np.full((20, 20, 3), 90, np.uint8))
        text = self.root / 'text.png'; text.write_text('画像ではない', encoding='utf-8')
        for extra, words in (({'template_path': str(self.root / 'none.png')}, ('条件画像を読めません', 'none.png')),
                             ({'template_path': str(text)}, ('条件画像を読めません', 'text.png')),
                             ({'template_path': flat}, ('単色', 'flat.png')),
                             ({'mask_path': str(self.root / 'nomask.png')}, ('マスク画像を読めません', 'nomask.png')),
                             ({'mask_path': small}, ('同じ縦横サイズ', 'small.png')),
                             ({'match_mode': 'lockon_left', 'mask_path': small}, ('輪郭', 'マスク')),
                             ({'match_mode': 'unknown'}, ('対応していない', 'unknown'))):
            with self.subTest(extra=extra), self.assertRaises(ValueError) as caught:
                self.matcher(**extra)
            for word in words:
                self.assertIn(word, str(caught.exception))

    def test_missing_part_of_the_matching_is_named(self):
        with mock.patch.object(detection, 'COMMANDS', self.root), self.assertRaisesRegex(ValueError, 'MaskedTemplate.py'):
            detection.ImageCheck({'op': 'image', 'variant': self.variant(mask_path=self.variant()['template_path'])}, {})

    @needs_local_parts
    def test_mask_path_saved_by_the_previous_version_is_still_found(self):
        x, y, w, h = PLACE
        save(self.root / 'mask.png', np.full((h, w), 255, np.uint8))
        node = {'op': 'image', 'name': 'x', 'variant': self.variant(mask_path='mask.png')}
        with mock.patch.object(detection, 'image_node', lambda variant, name: catalog.image_node(variant, name, self.root)):
            self.assertTrue(detection.Matcher(node).match(scene()))

    def test_recording_rule_copy_ignores_masks_like_pokecon_does(self):
        x, y, w, h = PLACE
        variant = {'template_path': self.variant()['template_path'], 'threshold': .8, 'mask_path': str(self.root / 'nomask.png')}
        saved = {'stages': [{'operator': 'AND', 'targets': [{'name': 'x', 'variants': [variant]}]}]}
        settings = self.root / 'settings.ini'
        settings.write_text('[Recording]\nevent_clip_rule = ' + json.dumps(saved) + '\n', encoding='utf-8')
        rule = detection.import_pokecon_rule(settings)
        self.assertEqual(rule['origin']['without_mask'], 1)
        self.assertNotIn('mask_path', rule['condition']['children'][0]['children'][0]['children'][0]['variant'])


class TrackTests(Case):
    def track(self, count, step=1, every=None):
        source = {'signature': {'path': 'x', 'size': count, 'mtime_ns': step}, 'frames': count * step, 'fps': 10.0, 'path': 'x'}
        track = samples.Track(source, 'key', step)
        track.every = every or track.every
        return track

    @staticmethod
    def values(random, count):
        """区間の長さも余裕もばらばらな、標本ごとの余裕（0 以上が一致）。"""
        parts = []
        while sum(len(p) for p in parts) < count:
            level = random.choice([-.1, -.04, -.01, .01, .04, .1])
            parts.append(np.clip(level + random.uniform(-.02, .02, random.integers(1, 30)), -.1, .1))
        return np.concatenate(parts)[:count]

    def test_pictures_kept_while_scanning_are_exactly_the_listed_ones(self):
        random = np.random.default_rng(7)
        matcher = mock.Mock(); matcher.inspect.return_value = {'decisive': None, 'images': []}
        with mock.patch.object(samples, 'thumbnail', return_value=b'jpeg'):
            for _ in range(60):
                track = self.track(int(random.integers(1, 200)), every=int(random.integers(1, 12)))
                record = track.recorder(matcher)
                for sample, margin in enumerate(self.values(random, track.count)):
                    record(sample, None, margin >= 0, float(margin))
                self.assertTrue(track.complete)
                wanted = {tile[0] for kind in ('all', 'near') for tile in track.tiles(kind)}
                self.assertEqual(set(track.thumbnails), wanted)
                self.assertEqual(sorted(track.tiles('match') + track.tiles('nonmatch')), track.tiles('all'))
                for sample, first, last in track.tiles('all'):
                    self.assertTrue(first <= sample <= last and len(set(track.states[first:last + 1].tolist())) == 1)

    def test_moves_go_to_the_first_sample_of_a_section_and_read_only_what_is_needed(self):
        random = np.random.default_rng(9)
        for _ in range(40):
            step = int(random.integers(1, 6)); truth = self.track(int(random.integers(1, 90)), step)
            truth.states[:] = self.values(random, truth.count) >= 0
            starts = {want: [first for state, first, _last in truth.runs() if state == want] for want in (0, 1)}
            for frame in random.integers(0, truth.count * step, 12).tolist():
                now = min(frame // step, truth.count - 1)
                for want in (0, 1):
                    after = next((s for s in starts[want] if s > now), None)
                    before = next((s for s in reversed(starts[want]) if s * step < frame), None)
                    for forward, answer in ((True, after), (False, before)):
                        lazy, seen = self.track(truth.count, step), []

                        def fill(first, last):
                            for sample in range(first, last + 1):
                                if lazy.states[sample] == samples.UNKNOWN:
                                    seen.append(sample); lazy.states[sample] = truth.states[sample]
                        self.assertEqual(samples.find(truth, frame, want, forward, None), answer)
                        self.assertEqual(samples.find(lazy, frame, want, forward, fill), answer)
                        self.assertEqual(len(seen), len(set(seen)))
                        if forward and answer is not None:
                            self.assertLessEqual(max(seen), answer)

    def test_saved_result_is_used_only_for_the_same_video_condition_and_interval(self):
        track = self.track(50)
        for sample in range(50): track.put(sample, sample % 7 < 3, .01 * (sample % 7 - 3))
        track.thumbnails = {0: (b'abc', '見本 0.900/0.800'), 9: (b'defg', '')}; track.note = 'ログ付き録画です。'
        path = track.save(self.root / 'samples')
        self.assertEqual([p.name for p in path.parent.iterdir()], [track.id + '.npz'])  # 書きかけを残さない
        loaded = samples.Track.load(path, track.source, 'key', 1)
        self.assertEqual((loaded.states.tolist(), loaded.margins.tolist(), loaded.thumbnails, loaded.note),
                         (track.states.tolist(), track.margins.tolist(), track.thumbnails, track.note))
        changed = copy.deepcopy(track.source); changed['signature']['mtime_ns'] += 1
        for source, key, step in ((changed, 'key', 1), (track.source, 'other', 1), (track.source, 'key', 2)):
            with self.assertRaises(ValueError): samples.Track.load(path, source, key, step)
        empty = self.track(3); empty.states[:] = 1  # 移動だけで調べ終えた結果には、縮小画像が無い
        self.assertEqual(samples.Track.load(empty.save(self.root), empty.source, 'key', 1).thumbnails, {})
        empty.states[1] = samples.UNKNOWN
        with self.assertRaises(ValueError): samples.Track.load(empty.save(self.root), empty.source, 'key', 1)

    def test_candidates_rebuilt_from_samples_equal_a_full_scan(self):
        path, template = make_video(self.root)
        condition = detection.image_node({'template_path': str(template), 'threshold': .85, 'crop': [45, 25, 80, 55]}, 'marker')
        for event in ('both', 'enter', 'exit', 'match', 'nonmatch'):
            for stable in (1, 3):
                rule = dict(detection.new_rule(), id='r', interval=.1, event=event, stable_samples=stable, condition=condition)
                tracks = []

                def recorder(source, matcher, step):
                    tracks.append(samples.Track(source, matcher.key, step))
                    return tracks[0].recorder(matcher)
                source, clips, report = detection.scan_video(path, rule, threading.Event(), recorder=recorder)
                self.assertEqual((report['status'], tracks[0].complete), ('complete', True))
                with mock.patch.object(detection.cv2, 'VideoCapture', side_effect=AssertionError('動画を読んだ')):
                    again = detection.clips_from_samples(path, rule, detection.build_matcher(condition), source, 1, tracks[0].states)
                self.assertEqual(again[1], clips); self.assertEqual(again[2]['predicate_key'], report['predicate_key'])
        self.assertEqual([(state, first, last) for state, first, last in tracks[0].runs()],
                         [(0, 0, 19), (1, 20, 39), (0, 40, 59), (1, 60, 69), (0, 70, 79)])

    def test_reader_refuses_another_condition_and_a_changed_video(self):
        path, template = make_video(self.root)
        source = detection.probe(path)
        matcher = detection.Matcher(detection.image_node({'template_path': str(template), 'threshold': .85}, 'marker'))
        with self.assertRaises(ValueError): samples.Reader(samples.Track(source, 'other', 1), matcher)
        track = samples.Track(source, matcher.key, 5)
        with samples.Reader(track, matcher) as reader:
            self.assertEqual(samples.find(track, 0, True, True, reader.fill), 4)
            data, reason = reader.picture(4)
        self.assertEqual(cv2.imdecode(np.frombuffer(data, np.uint8), 1).shape, (180, 320, 3)); self.assertIn('marker', reason)
        os.utime(path, ns=(1, 1))
        with self.assertRaises(ValueError), samples.Reader(track, matcher): pass


class VideoTests(Case):
    def test_skipping_forward_reads_the_same_frames_as_seeking(self):
        """読み飛ばしと探し直しで同じコマになる。コマの間隔が一定でない動画は、食い違いに気づいて探し直す。"""
        paths = [make_video(self.root)[0]]
        for name, extra in (('constant.mp4', []), ('gap.mp4', ['-vf', "setpts='if(gte(N,60),PTS+2/TB,PTS)'", '-fps_mode', 'vfr'])):
            paths.append(self.root / name)
            media.run_process([media.ffmpeg_path(), '-y', '-f', 'lavfi', '-i', 'testsrc=size=320x180:rate=30:duration=5'] + extra
                              + ['-c:v', 'libx264', '-threads', '1', '-g', '50', '-bf', '3', str(paths[-1])], threading.Event())
        for path in paths:
            source = detection.probe(path)
            for step in (1, 7, 40)[path.name == 'gap.mp4':]:  # 全コマを続けて読む時は、前の版と同じく数えた番号のまま
                cap, seek = cv2.VideoCapture(str(path)), cv2.VideoCapture(str(path))
                self.addCleanup(cap.release); self.addCleanup(seek.release)
                for index in range(0, source['frames'], step):
                    with self.subTest(path=path.name, step=step, index=index):
                        frame, when = detection.read_at(cap, source, index / source['fps'])
                        seek.set(cv2.CAP_PROP_POS_FRAMES, index)
                        self.assertAlmostEqual(when, index / source['fps'])
                        self.assertTrue(np.array_equal(frame, seek.read()[1]))
                    if step == 1 and index > 90: break

    def test_scan_fails_with_the_reason_when_files_change_while_reading(self):
        path, template = make_video(self.root)
        rule = dict(detection.new_rule(), interval=.5, condition=detection.image_node({'template_path': str(template), 'threshold': .85}, 'marker'))
        real = detection.Matcher.match
        for target, word in ((template, '条件画像が変更'), (path, '元動画が変更')):
            before = Path(target).read_bytes()

            def match(matcher, screen, target=target, before=before):
                if Path(target).read_bytes() == before:
                    Path(target).write_bytes(before + b'\0'); os.utime(target, ns=(5, 5))
                return real(matcher, screen)
            with mock.patch.object(detection.Matcher, 'match', match):
                report = detection.scan_video(path, rule, threading.Event())[2]
            self.assertEqual(report['status'], 'failed'); self.assertIn(word, report['error'])
            Path(target).write_bytes(before)

    def test_unreadable_video_is_reported(self):
        path = self.root / 'broken.mp4'; path.write_bytes(b'not a video')
        with self.assertRaisesRegex(ValueError, '動画を読めません'): detection.probe(path)

    def test_decoder_returns_the_result_of_the_very_frame_it_shows(self):
        path, template = make_video(self.root)
        source, decoder = detection.probe(path), Decoder()
        condition = detection.image_node({'template_path': str(template), 'threshold': .85}, 'marker')
        try:
            for seconds, matched in ((2.5, True), (4.5, False), (6.5, True)):
                decoder.request(1, source, seconds, (320, 180), condition)
                _token, when, frame, error, detail = decoder.results.get(timeout=30)
                self.assertIsNone(error); self.assertAlmostEqual(when, seconds); self.assertEqual(frame.shape, (180, 320, 3))
                self.assertEqual((detail['error'], detail['matched']), ('', matched))
            self.assertEqual(detail['images'][0]['box'], (50, 30, 74, 48))
            decoder.request(3, source, 2.5, (320, 180), condition, False)  # 枠を出さない時は、照合せずに条件の鍵だけ
            with mock.patch.object(detection.Matcher, 'inspect', side_effect=AssertionError('照合した')):
                self.assertEqual(decoder.results.get(timeout=30)[4], {'error': '', 'key': detection.Matcher(condition).key})
            os.unlink(template)  # 見本が無くなったら、映像は出したまま理由を返す
            decoder.request(2, source, 2.5, (320, 180), condition)
            _token, _when, frame, error, detail = decoder.results.get(timeout=30)
            self.assertIsNone(error); self.assertIsNotNone(frame); self.assertIn('条件画像を読めません', detail['error'])
            self.assertNotIn('matched', detail)
        finally:
            decoder.close(); decoder.thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
