"""赤枠・次の一致／不一致・縮小画像の一覧・条件の欄を、本物の Tk と本物の動画で確かめる。"""
import copy
import json
import os
import threading
import tkinter as tk
import tkinter.font as tkfont
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from VideoAnalysisStudio import catalog, detection, model, samples
from VideoAnalysisStudio.app import Studio
from tests import test_video_analysis_gui as basic  # クラスを直接 import すると、そのテストまでここで動く
from tests.test_video_analysis_studio import make_video

MASKS = catalog.COMMANDS / 'LocalFunction/MaskedTemplate.py'

# 試験の動画: 10fps・8秒。見本は 2.0〜3.9秒 と 6.0〜6.9秒 に、動画の画素で (50,30)〜(74,48) に写る
MARKER = 50, 30, 74, 48


class MatchGuiTests(unittest.TestCase):
    close, pump = basic.StudioGuiTests.close, basic.StudioGuiTests.pump

    def setUp(self):
        basic.StudioGuiTests.setUp(self)
        self.path = str(self.directory / 'videos/sample.avi')
        self.template = self.directory / 'videos/marker.png'
        self.warnings = []
        patch = mock.patch('VideoAnalysisStudio.app.messagebox.showwarning', side_effect=lambda *a, **k: self.warnings.append(a))
        patch.start(); self.addCleanup(patch.stop)

    def shown(self, seconds, timeout=30):
        """そのコマが、照合の結果つきで表示されるまで待つ。"""
        self.pump(lambda: not self.app.pending and self.app.detail and abs(self.app.clock.position - seconds) < 1e-6, timeout)

    def open(self, seconds=0.0):
        self.app.open_video(self.path)
        if seconds: self.app.seek_to(seconds)
        self.shown(seconds)

    def scan(self, **options):
        self.app.scan(**options); self.pump(lambda: not self.app.busy, 60)
        self.assertEqual((self.errors, self.warnings), ([], []))

    def jump(self, want, forward):
        self.app.jump(want, forward); self.pump(lambda: not self.app.jumping, 60)
        return self.app.jump_text.get()

    def boxes(self):
        """枠の色 → 動画の画素での位置。"""
        left, top, scale = self.app.view_place
        result = {}
        for item in self.app.canvas.find_withtag('box'):
            if self.app.canvas.type(item) == 'rectangle' and self.app.canvas.itemcget(item, 'outline') not in ('', 'white'):
                x1, y1, x2, y2 = self.app.canvas.coords(item)
                result[self.app.canvas.itemcget(item, 'outline')] = [
                    round(v, 1) for v in ((x1 + 1 - left) / scale, (y1 + 1 - top) / scale, (x2 - 1 - left) / scale, (y2 - 1 - top) / scale)]
        return result

    def use_condition(self, condition):
        self.app.project['rules'][0]['condition'] = condition
        self.app.choose_rule()
        self.pump(lambda: not self.app.pending and self.app.detail and self.app.detail.get('key') == detection.build_matcher(condition).key, 30)

    def test_boxes_belong_to_the_frame_on_screen(self):
        self.open()
        self.assertEqual(self.boxes(), {}); self.assertIn('不一致', self.app.match_text.get())
        self.app.seek_to(2.5); self.shown(2.5)
        self.assertEqual(self.boxes(), {'#ff2828': list(MARKER)}); self.assertTrue(self.app.match_text.get().startswith('一致'))
        self.app.show_near.set(True); self.app.boxes_changed(); self.shown(2.5)
        self.assertEqual(self.boxes(), {'#ff2828': list(MARKER)})
        self.app.seek_to(4.5); self.shown(4.5)
        self.assertEqual(list(self.boxes()), ['#ffd21f'])  # 合わなかった画像の、いちばん近い所
        self.app.show_near.set(False); self.app.boxes_changed(); self.shown(4.5)
        self.assertEqual(self.boxes(), {})
        marker = copy.deepcopy(self.app.view_rule()['condition']['children'][0])
        self.app.seek_to(2.5); self.shown(2.5)
        self.app.project['rules'][0]['condition'] = {'op': 'not', 'name': '除外', 'children': [marker]}
        self.app.choose_rule()
        self.assertEqual((self.boxes(), self.app.match_text.get()), ({}, ''))  # 調べ直す間も、前の条件の枠と文を残さない
        self.shown(2.5)
        self.assertEqual(self.boxes(), {'#2882ff': list(MARKER)}); self.assertIn('不一致', self.app.match_text.get())
        self.app.show_boxes.set(False); self.app.boxes_changed(); self.pump(lambda: not self.app.pending)
        self.assertEqual((self.boxes(), self.app.match_text.get()), ({}, ''))
        self.app.show_boxes.set(True); self.app.boxes_changed(); self.shown(2.5)
        self.template.unlink()  # 見本が消えたら、前の枠を残さず理由を出す
        self.app.seek_to(2.6); self.pump(lambda: '枠を出せません' in self.app.match_text.get())
        self.assertEqual(self.boxes(), {}); self.assertIn('marker.png', self.app.match_text.get())

    def test_boxes_follow_during_playback(self):
        self.open()
        seen, shown = {}, self.app.clock.shown

        def record(seconds):
            shown(seconds); seen[round(seconds, 3)] = '#ff2828' in self.boxes()
        self.app.speed.set('2')
        with mock.patch.object(self.app.clock, 'shown', record):
            self.app.start_playlist([dict(self.app.play_items[0])], True)
            self.pump(lambda: not self.app.playing, 60)
        self.assertGreater(len(seen), 2)
        for seconds, boxed in seen.items():
            self.assertEqual(boxed, 2 <= seconds < 4 or 6 <= seconds < 7, seconds)
        # 再生中に条件を変えた時、前の条件で頼んだコマが後から届いても、その枠は出さない
        self.app.start_playlist([dict(self.app.play_items[0])], False, 2.5)
        while self.app.decoder.results.empty(): self.app.decoder.closed.wait(.01)
        self.app.playing = True
        self.app.project['rules'][0]['condition'] = {'op': 'not', 'name': '除外', 'children': [copy.deepcopy(self.app.view_condition['children'][0])]}
        self.app.set_view_rule(self.app.view_rule_id); self.app.playing = False
        self.app.tick()
        self.assertEqual((self.app.pending, self.app.detail, self.boxes()), (False, None, {}))

    def test_moves_are_the_same_before_and_after_the_scan(self):
        self.app.clip_tree.selection_set(self.app.project['clips'][0]['id']); self.root.update()

        def walk():
            self.open()
            for want, forward, seconds in ((True, True, 2), (True, True, 6), (True, True, None), (False, False, 4), (False, False, 0),
                                           (False, False, None), (False, True, 4), (False, True, 7), (False, True, None), (True, False, 6), (True, False, 2), (True, False, None)):
                before, text = self.app.clock.position, self.jump(want, forward)
                if seconds is None:
                    self.assertIn('ありません', text)
                    self.assertEqual(self.app.clock.position, before)
                else:
                    self.shown(seconds); self.assertIn('{:.3f}秒'.format(seconds), text)
                    self.assertEqual(self.app.detail['matched'], want)
        walk()
        self.app.refresh(); self.root.update()  # 候補の一覧を作り直しても、動画全体の表示のまま
        self.assertEqual(self.app.play_items[0]['clip_id'], '')
        self.scan()
        with mock.patch.object(samples.Reader, 'screen', side_effect=AssertionError('解析済みの動画を読んだ')):
            walk()
        self.app.seek_to(2.5); self.shown(2.5)
        self.jump(True, False); self.shown(2)  # 区間の途中からは、今の区間の最初へ

    def test_stopped_or_failed_move_stays_and_says_why(self):
        self.open(2.5)
        real = detection.Matcher.evaluate

        started, stopped = threading.Event(), threading.Event()

        def slow(matcher, screen):
            started.set(); stopped.wait(60); return real(matcher, screen)
        with mock.patch.object(detection.Matcher, 'evaluate', slow):
            self.app.jump(False, True); self.pump(started.is_set, 60)
            self.app.stop_work(); stopped.set()
            self.pump(lambda: not self.app.jumping, 60)
        self.assertIn('中止しました', self.app.jump_text.get()); self.assertEqual(self.app.clock.position, 2.5)
        self.assertIn('4.000秒', self.jump(False, True))  # 止めた後も、もう一度探せる
        self.shown(4)
        os.utime(self.path, ns=(1, 1))
        self.assertIn('元動画が変更', self.jump(True, True)); self.assertEqual(self.app.clock.position, 4)
        self.app.open_video(self.path); self.shown(0)
        self.template.unlink()
        self.jump(True, True)
        self.assertTrue(self.errors); self.assertIn('条件画像を読めません', str(self.errors)); self.assertEqual(self.app.clock.position, 0)

    def test_move_is_dropped_when_something_else_is_chosen_first(self):
        """見つけた後でも、画面へ届く前に中止・別の場面・別の条件・別のプロジェクトを選んでいたら移らない。"""
        app = self.app
        rule = copy.deepcopy(app.project['rules'][0]); rule.update(id='second', name='2つめ')
        rule['condition'] = {'op': 'not', 'name': '除外', 'children': [copy.deepcopy(rule['condition']['children'][0])]}
        app.project['rules'] += [rule, dict(copy.deepcopy(app.project['rules'][0]), id='third', name='間隔だけ違う', interval=.5)]
        app._refresh_rules(0)
        self.scan(only=[self.path])

        def choose(index):
            app.rule_combo.current(index); app.choose_rule()

        def change_interval():
            app.interval.set('0.2'); self.assertTrue(app.apply_rule())
        for action, place in ((app.stop_work, 2.5), (lambda: app.seek_to(5), 5), (lambda: choose(1), 2.5), (lambda: choose(2), 2.5), (change_interval, 2.5),
                              (lambda: app.start_playlist([dict(app.play_items[0])], False, 1), 1)):
            app.rule_combo.current(0); app.choose_rule(); self.open(2.5)
            app.jump(False, True)
            for thread in threading.enumerate():
                if thread.name == 'VideoSearch': thread.join(60)
            action(); self.pump(lambda: not app.jumping, 60)
            self.assertEqual(app.clock.position, place); self.assertIn('中止しました', app.jump_text.get())
        app.rule_combo.current(0); app.choose_rule(); self.open(2.5)
        app.jump(False, True)
        for thread in threading.enumerate():
            if thread.name == 'VideoSearch': thread.join(60)
        app._replace_project(copy.deepcopy(app.project), self.directory / 'next.json', None)
        self.assertFalse(app.jumping)
        for _ in range(20): self.root.update(); app.decoder.closed.wait(.01)
        self.assertEqual((app.play_items, app.jump_text.get()), ([], ''))

    def test_stop_ends_the_search_first_and_the_scan_next(self):
        app, real = self.app, detection.Matcher.evaluate
        self.open(2.5)
        scanning, searching, go = threading.Event(), threading.Event(), threading.Event()

        def slow(matcher, screen):
            (searching if threading.current_thread().name == 'VideoSearch' else scanning).set(); go.wait(60)
            return real(matcher, screen)
        with mock.patch.object(detection.Matcher, 'evaluate', slow):
            app.scan(only=[self.path]); self.pump(scanning.is_set, 60)
            app.jump(False, True); self.pump(searching.is_set, 60)
            app.stop_work()
            self.assertEqual((app.jump_cancel.is_set(), app.cancel.is_set()), (True, False))
            app.busy, busy = True, app.busy
            go.set(); self.pump(lambda: not app.jumping, 60)
            self.assertIn('解析は続いています', app.jump_text.get()); self.assertTrue(busy)
            self.pump(lambda: not app.busy, 60)
        self.assertEqual((app.project['scans'][-1]['status'], self.errors), ('complete', []))  # 解析は最後まで続いた
        app.stop_work(); self.assertTrue(app.cancel.is_set())  # 探していない時は、解析を止めるボタン

    def test_edited_condition_is_applied_with_a_message_before_a_move(self):
        self.open(2.5)
        self.app.rule_tree.selection_set('node_1'); self.app.select_condition(); self.app.node_threshold.set('0.9')
        self.app.status.set('')
        self.assertIn('4.000秒', self.jump(False, True))
        self.assertIn('条件を適用しました', self.app.status.get())
        self.assertEqual(self.app.selected_rule()['condition']['children'][0]['variant']['threshold'], .9)

    def test_looking_at_the_condition_does_not_change_it(self):
        """条件の行を見ただけなら、移動しても条件は同じまま。「確認済み」と個別の前後秒数も、解析し直しで消えない。"""
        app = self.app
        self.scan(only=[self.path])
        app.clip_tree.selection_set(app.clip_tree.get_children()[0]); app.mark_reviewed()
        clip = next(clip for clip in app.project['clips'] if clip.get('reviewed')); clip['before'] = 1.5
        before = copy.deepcopy(app.project['rules'])
        self.assertNotIn('template_crop', before[0]['condition']['children'][0]['variant'])
        for iid in ('node_0', 'node_1'):
            self.open(2.5); app.rule_tree.selection_set(iid); app.select_condition(); app.capture_rule_draft(); app.status.set('')
            self.assertIn('4.000秒', self.jump(False, True)); self.assertEqual(app.status.get(), '')
            self.assertEqual((app.project['rules'], app.rule_tree.selection()), (before, (iid,)))
        app.force_scan.set(True); self.scan(only=[self.path])
        kept = next(value for value in app.project['clips'] if value['id'] == clip['id'])
        self.assertEqual((kept.get('reviewed'), kept.get('before')), (True, 1.5))
        app.rule_tree.selection_set('node_1'); app.select_condition()
        for field, key, value, saved in ((app.node_gray, 'use_gray', False, False), (app.node_gray, 'use_gray', True, True), (app.node_template_crop, 'template_crop', '1,1,20,15', [1, 1, 20, 15]),
                                         (app.node_template_crop, 'template_crop', '0,0,0,0', [0, 0, 0, 0]), (app.node_threshold, 'threshold', '0', 0), (app.node_threshold, 'threshold', '0.8', .8)):
            field.set(value); self.assertTrue(app.apply_rule())  # 既定値へ戻す変更も、前の値のまま残らない
            self.assertEqual(app.project['rules'][0]['condition']['children'][0]['variant'][key], saved, (key, value))
            app.rule_tree.selection_set('node_1'); app.select_condition()

    @unittest.skipUnless(catalog.ZA_SOURCE.is_file(), 'ZA_story がありません')
    def test_outdated_field_check_of_a_saved_project_is_announced(self):
        """前の版で保存した ZA のフィールドチェックは、今の ZA_story と画像の組が違うことを、映像の下と一覧に出す。"""
        app, project = self.app, copy.deepcopy(self.app.project)
        project['rules'].append(dict(copy.deepcopy(project['rules'][0]), id='za-hard-field', name='ZA', origin={'path': str(catalog.ZA_SOURCE)}))
        project['rules'][1]['condition']['name'] = '前の版'
        app._replace_project(project, self.directory / 'old.json', None)
        self.open(2.5); self.assertEqual(app.note_text.get(), '')
        app.rule_combo.current(1); app.choose_rule(); self.shown(2.5)
        self.assertIn('今の ZA_story のフィールドチェックと違います（足りない画像: ', app.note_text.get())
        self.scan(only=[self.path]); app.tabs.select(app.gallery_tab); self.root.update(); self.gallery_ready()
        self.assertIn('今の ZA_story のフィールドチェックと違います', app.gallery.summary.get())
        app.rule_combo.current(0); app.choose_rule(); self.shown(2.5); self.assertEqual(app.note_text.get(), '')

    @unittest.skipUnless(MASKS.is_file(), 'git に入れていない MaskedTemplate.py がありません')
    def test_relative_mask_of_the_previous_version_survives_editing(self):
        app, mask = self.app, self.directory / 'mask.png'
        cv2.imwrite(str(mask), np.full((18, 24), 255, np.uint8))
        try: relative = os.path.relpath(mask, catalog.SERIAL_ROOT)
        except ValueError: self.skipTest('一時フォルダーが別のドライブにあります')
        app.project['rules'][0]['condition']['children'][0]['variant']['mask_path'] = relative
        app.load_rule_form(); app.rule_tree.selection_set('node_1'); app.select_condition()
        self.assertEqual(Path(app.node_mask.get()), mask.resolve())
        self.assertTrue(app.apply_rule()); self.assertTrue(app.save())
        app._replace_project(model.load_project(self.project_path), self.project_path, model.signature(self.project_path))
        self.open(); self.assertIn('2.000秒', self.jump(True, True)); self.scan(only=[self.path])
        self.assertEqual(self.errors, [])

    def test_reason_for_an_unreadable_project_stays_on_screen(self):
        broken = self.directory / 'broken.json'; broken.write_text('{', encoding='utf-8')
        root = tk.Tk(); root.withdraw()
        with mock.patch.object(Studio, 'starting_rules', staticmethod(lambda: ([detection.new_rule()], ''))):
            app = Studio(root, broken, self.directory / 'settings.ini')
        try:
            self.assertIn('プロジェクトを読めません', app.status.get()); self.assertEqual(broken.read_text(encoding='utf-8'), '{')
            with mock.patch.object(Studio, 'starting_rules', staticmethod(lambda: ([detection.new_rule()], 'ZA の条件を読めません'))):
                app.new_project()
            self.assertEqual(app.status.get(), 'ZA の条件を読めません')
        finally:
            app.shutdown(); app.decoder.thread.join(3)

    def test_long_messages_are_not_cut_in_the_smallest_window(self):
        """いちばん小さい窓でも、結果・断り書き・理由が途中で切れない。短い文では映像の大きさを変えない。"""
        app, root = self.app, self.root
        root.overrideredirect(True); root.geometry('1000x720+9000+9000'); root.deiconify(); root.update()
        self.open(2.5)
        texts, todo = {}, [root]
        while todo:
            widget = todo.pop(); todo += widget.winfo_children()
            if widget.winfo_class() in ('Label', 'TLabel'): texts[str(widget.cget('textvariable'))] = widget
        line, long = tkfont.nametofont('TkDefaultFont'), 'この文は、小さい窓の欄に入りきらない長さの、断り書きや理由の文です。' * 5
        for variable, count in ((app.match_text, 2), (app.note_text, 1), (app.jump_text, 2), (app.clip_label, 3), (app.status, 1)):
            label = texts[str(variable)]
            for text in ('短い文', long, '短い文'):
                variable.set(text); root.update_idletasks()  # 表示中のコマの結果で上書きされる前に測る
                needed = max(count, line.measure(text) / label.winfo_width()) * line.metrics('linespace')
                self.assertGreaterEqual(label.winfo_height(), needed, (count, text[:6]))
                if text == '短い文': self.assertLess(label.winfo_height(), needed + line.metrics('linespace'), count)
        self.pump(lambda: not app.pending); full = app.canvas.winfo_height()
        with mock.patch.object(detection.ScreenFinder, 'note', lambda finder, matcher: long):
            app.redraw(); self.pump(lambda: app.note_text.get() and app.canvas.winfo_height() < full and not app.pending)
            self.assertLessEqual(app.photo.height(), app.canvas.winfo_height())  # 欄が広がっても、映像の端を切らない
        app.redraw(); self.pump(lambda: not app.note_text.get() and app.canvas.winfo_height() == full and not app.pending)

    def gallery_ready(self):
        self.pump(lambda: self.app.gallery.track is not None and self.app.gallery.tiles or
                  self.app.gallery.message.get() not in ('', '解析結果を読み込んでいます…'), 30)

    def test_gallery_lists_the_sections_and_opens_the_scene(self):
        app, gallery = self.app, self.app.gallery
        self.root.overrideredirect(True); self.root.geometry('1320x900+9000+9000'); self.root.deiconify()  # 画面の外に出して、本物のクリックを送る
        app.tabs.select(app.gallery_tab); self.root.update(); self.gallery_ready()
        self.assertIn('まだ解析していません', gallery.message.get())
        gallery.scan(); self.pump(lambda: not app.busy, 60); self.gallery_ready()
        self.assertEqual((self.errors, self.warnings), ([], []))
        self.assertEqual([item[0] for item in gallery.items], [0, 40, 70])  # 不一致の区間の最初
        self.assertEqual((len(gallery.tiles), len(gallery.photos)), (3, 3))
        self.assertIn('一致 2区間・合計3.0秒', gallery.summary.get())
        gallery.kind.set('一致'); gallery.rearrange()
        self.assertEqual([item[0] for item in gallery.items], [20, 60])
        picture = cv2.imdecode(np.frombuffer(gallery.track.thumbnails[20][0], np.uint8), 1)
        blue, green, red = picture[60:96, 98:101].reshape(-1, 3).mean(axis=0)  # 枠の左の辺（320x180 に縮めた画像）
        self.assertTrue(red > 150 and red > blue + 60 and red > green + 60, (blue, green, red))
        gallery.kind.set('ぎりぎり（しきい値の前後0.05）'); gallery.rearrange()
        self.assertEqual(gallery.tiles, []); self.assertIn('場面はありません', gallery.message.get())
        gallery.kind.set('一致'); gallery.rearrange(); self.root.update()  # 縮小画像が画面に出てから押す
        gallery.tiles[1].picture.event_generate('<Button-1>', x=20, y=20); self.root.update()
        self.assertEqual(app.tabs.select(), str(app.review_tab)); self.shown(6)
        app.tabs.select(app.gallery_tab); self.root.update()
        self.assertEqual((len(gallery.tiles), gallery.kind.get()), (2, '一致'))  # 戻っても同じ一覧のまま
        original, tiles = self.template.read_bytes(), list(gallery.tiles)
        changed = cv2.imdecode(np.frombuffer(original, np.uint8), 1); changed[0, 0] ^= 64
        self.template.write_bytes(cv2.imencode('.png', changed)[1].tobytes())  # 条件はそのままで、見本の画像だけを差し替える
        app.tabs.select(app.review_tab); self.root.update(); app.tabs.select(app.gallery_tab); self.root.update()
        self.pump(lambda: gallery.track is None and '見本の画像が変わっています' in gallery.message.get(), 30)
        self.assertEqual(gallery.tiles, [])
        self.template.write_bytes(original)
        app.tabs.select(app.review_tab); self.root.update(); app.tabs.select(app.gallery_tab); self.root.update()
        self.pump(lambda: gallery.track is not None and len(gallery.tiles) == len(tiles), 30)
        app.rule_tree.selection_set('node_1'); app.select_condition(); app.node_threshold.set('0.9')
        self.assertTrue(app.apply_rule())
        app.tabs.select(app.review_tab); self.root.update(); app.tabs.select(app.gallery_tab); self.root.update(); self.gallery_ready()
        self.assertEqual(gallery.tiles, []); self.assertIn('条件か見本の画像が変わっています', gallery.message.get())
        app.rule_tree.selection_set('node_1'); app.select_condition(); app.node_threshold.set('0.85')
        self.assertTrue(app.apply_rule())  # 条件を戻せば、前の結果がそのまま使える
        app.tabs.select(app.review_tab); self.root.update(); app.tabs.select(app.gallery_tab); self.root.update()
        self.pump(lambda: gallery.track is not None and gallery.tiles, 30)
        app.tracks.clear(); Path(app.project['scans'][-1]['samples_file']).unlink()
        gallery.refresh(); self.gallery_ready()
        self.assertEqual(gallery.tiles, []); self.assertIn('記録がありません', gallery.message.get())
        os.utime(self.path, ns=(1, 1))
        gallery.refresh(); self.gallery_ready()
        self.assertEqual(gallery.tiles, []); self.assertIn('動画のファイルが、解析した後に変わっています', gallery.message.get())

    def test_gallery_scans_the_video_and_condition_it_shows(self):
        app, gallery = self.app, self.app.gallery
        other = str(make_video(self.directory / 'other', 'other.avi')[0])
        rule = copy.deepcopy(app.project['rules'][0]); rule.update(id='second', name='2つめ')
        app.project['rules'].append(rule); app._refresh_rules(0)
        app.open_video(self.path)
        app.show_video(detection.probe(self.path), 0, 'second')  # 再生画面は sample.avi・枠の条件は 2つめ
        gallery.sources = {}; gallery.show(detection.probe(other)); gallery.sources[gallery.video.get()] = detection.probe(other)
        gallery.scan(); self.pump(lambda: not app.busy, 60); self.gallery_ready()
        self.assertEqual((Path(app.project['scans'][-1]['path']).name, app.project['scans'][-1]['rule_id']), ('other.avi', 'second'))
        self.assertEqual((app.rule_name.get(), Path(gallery.track.source['path']).name, len(gallery.tiles)), ('2つめ', 'other.avi', 3))
        # 候補（2つめの条件）を見ている時に、上の欄で別の条件を選んで解析したら、枠もその条件に変わる
        clip = next(c for c in app.project['clips'] if c['rule_id'] == 'second')
        app.start_playlist([dict(app.play_items[0], rule_id='second')], False, 2.5); self.shown(2.5)
        self.assertEqual(list(self.boxes()), ['#ff2828']); self.assertEqual(clip['rule_name'], '2つめ')
        first = app.project['rules'][0]
        first['condition'] = {'op': 'not', 'name': '除外', 'children': [copy.deepcopy(first['condition']['children'][0])]}
        app.rule_combo.current(0); app.load_rule_form(); app.scan(only=[self.path])
        self.assertEqual((app.view_rule_id, self.boxes()), (first['id'], {})); self.pump(lambda: not app.busy, 60); self.shown(2.5)
        self.assertEqual(list(self.boxes()), ['#2882ff'])
        self.assertEqual((self.errors, self.warnings), ([], []))

    def test_rescan_for_another_cut_does_not_read_the_video(self):
        app = self.app
        self.open()
        while 'ありません' not in self.jump(True, True): self.root.update()  # 移動だけで最後まで調べた結果（保存はまだ）
        self.assertTrue(next(iter(app.tracks.values())).complete)
        with mock.patch.object(detection, 'scan_video', side_effect=AssertionError('動画を読み直した')):
            self.scan(only=[self.path])
            self.assertEqual([clip['edge'] for clip in app.project['clips'] if clip['rule_id'] == app.selected_rule()['id']], ['enter', 'exit'] * 2)
            self.assertTrue(Path(app.project['scans'][-1]['samples_file']).is_file())
            app.event.set('不一致区間全体'); self.scan(only=[self.path])
        clips = [clip for clip in app.project['clips'] if clip['rule_id'] == app.selected_rule()['id']]
        self.assertEqual([(clip['start'], clip['end']) for clip in clips], [(0, 2), (4, 6), (7, 8)])
        app.clip_tree.selection_set(clips[1]['id']); self.root.update(); self.pump(lambda: not app.pending and app.detail)
        self.assertNotIn('変わる前の解析結果', app.clip_label.get())
        app.rule_tree.selection_set('node_1'); app.select_condition(); app.node_threshold.set('0.9'); self.assertTrue(app.apply_rule())
        self.pump(lambda: '変わる前の解析結果' in app.clip_label.get())  # 条件を変える前の候補だと分かる
        app.show_boxes.set(False); app.boxes_changed(); self.pump(lambda: not app.pending)
        self.assertIn('変わる前の解析結果', app.clip_label.get())  # 枠を消していても分かる
        app.show_boxes.set(True); app.boxes_changed(); self.pump(lambda: not app.pending and app.detail)
        rule = copy.deepcopy(app.selected_rule()); rule.update(id='second', name='2つめ')
        rule['condition']['children'][0]['variant']['threshold'] = .5
        app.project['rules'].append(rule); app.rule_combo['values'] = [r['name'] for r in app.project['rules']]
        app.rule_combo.current(1); app.choose_rule(); self.pump(lambda: not app.pending and app.detail)
        self.assertNotIn('変わる前の解析結果', app.clip_label.get())  # 別の条件を当てて見ているだけなら出さない

    @unittest.skipUnless(MASKS.is_file(), 'git に入れていない MaskedTemplate.py がありません')
    def test_condition_fields_and_old_drafts(self):
        app = self.app
        mask = self.directory / 'mask.png'
        cv2.imwrite(str(mask), np.full((18, 24), 255, np.uint8))
        app.rule_tree.selection_set('node_1'); app.select_condition()
        app.node_mask.set(str(mask)); app.node_screen.set('動画と同じ')
        self.assertTrue(app.apply_rule())
        variant = app.selected_rule()['condition']['children'][0]['variant']
        self.assertEqual((variant['mask_path'], variant['frame_size']), (str(mask), 'video'))
        app.rule_tree.selection_set('node_1'); app.select_condition()
        self.assertEqual((app.node_mask.get(), app.node_screen.get()), (str(mask), '動画と同じ'))
        app.node_screen.set('大きい'); self.assertFalse(app.apply_rule()); self.assertIn('幅x高さ', str(self.errors))
        app.node_screen.set('1920x1080'); app.node_mask.set('')
        self.assertTrue(app.update_node())
        variant = app.condition_nodes['node_1']['variant']
        self.assertEqual((variant.get('mask_path'), variant['frame_size']), (None, [1920, 1080]))
        node = {'op': 'image', 'name': 'x', 'variant': {'template_path': str(self.template), 'mask_path': str(mask), 'frame_size': 'video'},
                '_raw_form': {'name': 'x', 'path': str(self.template), 'threshold': '0.9', 'crop': '0,0,0,0', 'template_crop': '0,0,0,0', 'gray': True}}
        app.normalize_node_form(node)  # 前の版の下書き（マスクと画面の欄が無い）は、今の値を保つ
        self.assertEqual((node['variant']['mask_path'], node['variant']['frame_size'], node['variant']['threshold']), (str(mask), 'video', .9))

    @unittest.skipUnless(catalog.SSR_SOURCE.is_file(), 'SSR_Story v3 がありません')
    def test_registered_images_can_be_searched_previewed_and_added(self):
        app = self.app
        source = self.directory / 'Command.py'
        source.write_text('IMAGE_DETECTION_TARGETS = {{\n"SSR3_FIELD_MENU": [{0}], "SSR3_TALK_WINDOW": [{0}], "SSR3_BATTLE_ACTIVE": [{0}, {0}], "BAD": [{{"x": 1}}]}}\n'.format(
            {'template_path': str(self.template), 'threshold': .85}), encoding='utf-8')
        app.load_catalog_source(str(source)); self.pump(lambda: not app.busy, 30)
        self.assertIn('BAD', str(self.warnings))
        self.assertEqual(list(app.catalog_combo['values']), ['★ SSR v3 フィールドチェック（メニューあり・会話窓なし）', 'SSR3_BATTLE_ACTIVE', 'SSR3_FIELD_MENU', 'SSR3_TALK_WINDOW'])
        app.catalog_filter.set('battle act')
        self.assertEqual((list(app.catalog_combo['values']), app.catalog_choice.get()), (['SSR3_BATTLE_ACTIVE'], 'SSR3_BATTLE_ACTIVE'))
        self.assertIn('SSR3_BATTLE_ACTIVE\n見本 2枚', app.template_preview.cget('text'))  # 絞り込みで選択が変われば、見本も変わる
        app.catalog_filter.set('ない名前'); self.assertIn('合う登録画像はありません', app.template_preview.cget('text'))
        app.catalog_filter.set('battle act'); app.preview_catalog(); self.assertIn('見本 2枚', app.template_preview.cget('text'))
        with mock.patch.object(detection, 'ssr_rule', lambda: dict(detection.new_rule(), id=app.project['rules'][0]['id'], name='SSR')):
            app.add_rule(lambda: detection.ssr_rule()); self.pump(lambda: not app.busy, 30)
        self.assertEqual(len({rule['id'] for rule in app.project['rules']}), 2); self.assertEqual(app.rule_name.get(), 'SSR')
        app.add_catalog(); self.assertTrue(app.apply_rule())
        self.assertEqual(app.selected_rule()['condition']['children'][0]['name'], 'SSR3_BATTLE_ACTIVE')
        self.open(2.5)
        app.test_condition(); self.pump(lambda: not app.busy, 30)
        self.assertEqual(app.rule_tree.heading('result')['text'], '2.500秒の結果')
        self.assertEqual([app.rule_tree.set(iid, 'result')[0] for iid in ('node_0', 'node_1', 'node_2', 'node_3')], ['○'] * 4)
        library = self.directory / 'library.json'  # 登録ライブラリの「A＋文字」は、実行時と見本が違うことを画面に出す
        library.write_text(json.dumps({'targets': {'POKEMON_ZA_IN_MARKER': {'variants': [{'template_path': str(self.template), 'threshold': .85}]}}}), encoding='utf-8')
        with mock.patch('VideoAnalysisStudio.app.filedialog.askopenfilename', lambda **k: str(library)):
            app.catalog_filter.set(''); app.load_catalog_library(); self.pump(lambda: not app.busy, 30)
        self.assertIn('別の見本', app.template_preview.cget('text')); app.rule_tree.selection_set('node_0'); app.add_catalog()
        app.test_condition(); self.pump(lambda: not app.busy and app.note_text.get(), 30)
        self.assertTrue(app.rule_tree.set('node_5', 'result').endswith('＊')); self.assertFalse(app.rule_tree.set('node_2', 'result').endswith('＊'))
        self.assertIn('POKEMON_ZA_IN_MARKER＊', app.note_text.get()); self.assertIn('POKEMON_ZA_IN_MARKER＊', app.status.get())
        app.test_condition(); app.rule_combo.current(0); app.choose_rule(); self.pump(lambda: not app.busy, 30)
        self.assertEqual((app.rule_tree.heading('result')['text'], app.rule_tree.set('node_0', 'result')), ('照合の結果', ''))  # 別の条件の一覧には書かない
        self.assertIn('（SSR）: 一致', app.status.get())
        self.assertEqual(self.errors, [])


if __name__ == '__main__':
    unittest.main()
