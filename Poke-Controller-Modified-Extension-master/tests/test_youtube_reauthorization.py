"""認証が切れた YouTube チャンネルを、JSON や設定名なしで再認証し、続きから再開する（台帳 F182・F188）。

2026-12-23 ユーザー「Youtubeのチャンネル認証が切れた際にそのまま再認証を行う手順が必要？」
Google には接続しない（トークンの答え・チャンネルの答え・ブラウザーの操作を模擬する）。
"""
import json
import os
import queue
import sys
import tempfile
import threading
import time
import tkinter as tk
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from tkinter import ttk
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERIAL = os.path.join(ROOT, "SerialController")
if SERIAL not in sys.path:
    sys.path.insert(0, SERIAL)

import YouTubeArchive as archive  # noqa: E402


class FakeGoogle:
    """The token endpoint, the channels API and the person at the browser."""

    def __init__(self):
        self.channel = ("channel-main", "Main channel")   # ブラウザーで選ばれるチャンネル
        self.refresh_error = "invalid_grant"               # 保存済みトークンの更新の答え（None なら今も有効）
        self.offline = False
        self.consent = "allow"                             # allow / deny / ignore（窓を閉じた）
        self.before_answer = []                            # 答えの前にブラウザーが送る要求
        self.opened = []
        self.issued = 0
        self.scopes = None                                 # 許可された権限（None なら答えに付かない）

    def post(self, _url, fields, timeout=60):
        if self.offline:
            raise urllib.error.URLError("offline")
        if fields["grant_type"] == "refresh_token":
            if self.refresh_error is None:
                return {"access_token": "still-valid"}
            detail = json.dumps({"error": self.refresh_error, "error_description": "expired"}).encode()
            error = urllib.error.HTTPError("https://oauth2.googleapis.com/token", 400, "bad", {}, mock.Mock(
                read=lambda: detail, close=lambda: None))
            with mock.patch.object(archive.urllib.request, "urlopen", side_effect=error):
                return REAL_POST("https://oauth2.googleapis.com/token", fields)
        assert fields["code"] == "the-code" and fields["client_secret"] == "secret-1", fields
        self.issued += 1
        answer = {"access_token": "access", "refresh_token": "refresh-new-{}".format(self.issued)}
        return answer if self.scopes is None else dict(answer, scope=" ".join(self.scopes))

    def api(self, _url, _token, **_options):
        identity, title = self.channel
        return {"items": [{"id": identity, "snippet": {"title": title}}]}, {}

    def browser(self, url):
        self.opened.append(url)
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        redirect, state = query["redirect_uri"][0], query["state"][0]

        def visit():
            for path in self.before_answer:
                try:
                    urllib.request.urlopen(redirect + path, timeout=5).read()
                except (urllib.error.URLError, OSError):
                    pass
            answer = {"allow": {"code": "the-code"}, "deny": {"error": "access_denied"}}.get(self.consent)
            if answer:
                try:
                    urllib.request.urlopen(redirect + "?" + urllib.parse.urlencode(
                        dict(answer, state=state)), timeout=5).read()
                except (urllib.error.URLError, OSError):
                    pass
        threading.Thread(target=visit, daemon=True).start()
        return True


REAL_POST = archive._urlencoded_post


class Case(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.store_path = os.path.join(self.folder.name, "channels.json")
        self.queue = os.path.join(self.folder.name, "queue")
        self.google = FakeGoogle()
        for name, value in (("_urlencoded_post", self.google.post), ("_api_json", self.google.api)):
            patcher = mock.patch.object(archive, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        archive.save_channel_store(self.store_path, {"default_profile": "main", "profiles": {"main": {
            "channel_id": "channel-main", "channel_title": "Main channel",
            "client_id": archive._protect_secret("client-1"), "client_secret": archive._protect_secret("secret-1"),
            "refresh_token": archive._protect_secret("refresh-old"),
            "token_uri": "https://oauth2.googleapis.com/token", "updated_at": "2026-12-01T00:00:00"}}})
        self.client_json = os.path.join(self.folder.name, "client.json")
        with open(self.client_json, "w", encoding="utf-8") as stream:
            json.dump({"installed": {"client_id": "client-1", "client_secret": "secret-1"}}, stream)

    def saved(self):
        with open(self.store_path, "rb") as stream:
            return stream.read()

    def token(self, name="main"):
        return archive._unprotect_secret(archive.load_channel_store(self.store_path)["profiles"][name]["refresh_token"])

    def job(self, name, **values):
        session = os.path.join(self.folder.name, name)
        os.makedirs(session)
        media = os.path.join(session, "recording.mp4")
        with open(media, "wb") as stream:
            stream.write(b"x" * 4096)
        path = archive.enqueue_upload_job(self.queue, media, session, channel_profile="main")
        self.write(path, **values)
        return path

    def write(self, path, **values):
        job = self.read(path)
        job.update(values)
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(job, stream)

    @staticmethod
    def read(path):
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)

    def jobs(self):
        return [(name, self.read(os.path.join(self.queue, name)))
                for name in sorted(os.listdir(self.queue)) if name.endswith(".json")]


class ReauthorizeProfileTests(Case):
    def renew(self, **options):
        options.setdefault("open_browser", self.google.browser)
        options.setdefault("timeout", 20)
        return archive.reauthorize_profile(self.store_path, **options)

    def test_an_expired_channel_is_renewed_without_a_json_or_a_name(self):
        result = self.renew()
        self.assertEqual((result["profile"], result["channel_id"]), ("main", "channel-main"))
        store = archive.load_channel_store(self.store_path)
        profile = store["profiles"]["main"]
        self.assertEqual(self.token(), "refresh-new-1")
        self.assertEqual(archive._unprotect_secret(profile["client_id"]), "client-1")
        self.assertEqual(archive._unprotect_secret(profile["client_secret"]), "secret-1")
        self.assertGreater(profile["updated_at"], "2026-12-01T00:00:00")
        self.assertEqual((store["default_profile"], list(store["profiles"])), ("main", ["main"]))
        self.assertEqual(len(self.google.opened), 1)

    def test_a_channel_that_still_works_can_be_renewed_before_it_expires(self):
        self.google.refresh_error = None
        self.renew()
        self.assertEqual(self.token(), "refresh-new-1")

    def test_other_requests_do_not_end_the_wait(self):
        self.google.before_answer = ["favicon.ico", "?code=wrong&state=someone-else", "?error=x"]
        self.renew()
        self.assertEqual(self.token(), "refresh-new-1")

    def test_every_failure_keeps_the_saved_channel_and_the_next_try_works(self):
        before = self.saved()
        cancel = threading.Event()
        cases = (
            ("denied", dict(consent="deny"), {}, "拒否"),
            ("closed", dict(consent="ignore"), {"timeout": 0.3}, "完了しませんでした"),
            ("cancelled", dict(consent="ignore"), {"cancel_event": cancel}, "中止しました"),
            ("offline", dict(offline=True), {}, "接続できない"),
            ("no browser", {}, {"open_browser": lambda _url: False}, "ブラウザーを開けません"),
            ("other channel", dict(channel=("channel-other", "Other")), {}, "Other"),
            ("no channel", dict(channel=("", "")), {}, "確認できません"))
        for name, google, options, message in cases:
            with self.subTest(name):
                normal = {key: getattr(self.google, key) for key in google}
                vars(self.google).update(google)
                if "cancel_event" in options:
                    threading.Timer(0.3, cancel.set).start()
                started = time.monotonic()
                with self.assertRaisesRegex(Exception, message):
                    self.renew(**options)
                self.assertLess(time.monotonic() - started, 15.0)
                self.assertEqual(self.saved(), before)
                vars(self.google).update(normal)
        self.assertEqual(self.google.offline, False)
        self.renew()
        self.assertTrue(self.token().startswith("refresh-new-"))

    def test_a_deleted_client_asks_for_a_json_without_opening_the_browser(self):
        before = self.saved()
        for refused in ("invalid_client", "deleted_client"):
            with self.subTest(refused):
                self.google.refresh_error = refused
                with self.assertRaisesRegex(archive.YouTubeClientRejected, "JSON") as raised:
                    self.renew()
                self.assertEqual((raised.exception.oauth_error, raised.exception.profile_name), (refused, "main"))
        self.assertEqual((self.google.opened, self.saved()), ([], before))

    def test_a_profile_removed_while_the_browser_waits_is_not_created_again(self):
        def remove_then_allow(url):
            archive.remove_channel_profile(self.store_path, "main")
            return self.google.browser(url)
        with self.assertRaisesRegex(RuntimeError, "削除"):
            self.renew(open_browser=remove_then_allow)
        self.assertEqual(archive.load_channel_store(self.store_path)["profiles"], {})


class AuthorizeFromJsonTests(Case):
    """今までの「OAuth JSONを読込して認証…」。"""

    def authorize(self, name="main", **options):
        return archive.authorize_installed_app(
            self.client_json, name, self.store_path, open_browser=self.google.browser, timeout=20, **options)

    def test_a_favicon_request_does_not_end_the_wait(self):
        self.google.before_answer = ["favicon.ico"]
        self.assertEqual(self.authorize()["channel_id"], "channel-main")
        self.assertEqual(self.token(), "refresh-new-1")

    def test_a_denied_request_fails_at_once(self):
        self.google.consent = "deny"
        with self.assertRaisesRegex(RuntimeError, "拒否"):
            self.authorize()

    def test_a_saved_name_is_not_moved_to_another_channel(self):
        before = self.saved()
        self.google.channel = ("channel-other", "Other")
        with self.assertRaisesRegex(RuntimeError, "Other"):
            self.authorize("main")
        self.assertEqual(self.saved(), before)
        self.authorize("second")                       # 別の設定名なら今までどおり登録できる
        store = archive.load_channel_store(self.store_path)
        self.assertEqual(store["profiles"]["second"]["channel_id"], "channel-other")
        self.assertEqual((store["default_profile"], store["profiles"]["main"]["channel_id"]), ("main", "channel-main"))


class BrowserAnswerTests(Case):
    def renew(self, timeout=20):
        return archive.reauthorize_profile(self.store_path, open_browser=self.google.browser, timeout=timeout)

    def test_the_answer_counts_even_if_the_browser_closes_before_reading_the_reply(self):
        with mock.patch.object(archive.http.server.BaseHTTPRequestHandler, "send_response",
                               side_effect=ConnectionAbortedError("closed")), \
                mock.patch("socketserver.BaseServer.handle_error"):
            self.renew(timeout=3)
        self.assertEqual(self.token(), "refresh-new-1")

    def test_a_consent_without_every_permission_is_not_reported_as_done(self):
        before = self.saved()
        self.google.scopes = archive.YOUTUBE_SCOPES[1:]          # アップロードの許可を外した
        with self.assertRaisesRegex(RuntimeError, "権限"):
            self.renew()
        self.assertEqual(self.saved(), before)
        self.google.scopes = archive.YOUTUBE_SCOPES + ("openid",)
        self.renew()
        self.assertEqual(self.token(), "refresh-new-2")


class QueueTests(Case):
    def test_a_refused_client_waits_for_a_person_instead_of_30_retries(self):
        path = self.job("a")
        self.google.refresh_error = "deleted_client"
        with mock.patch.object(archive.time, "sleep", side_effect=AssertionError("retry")):
            archive.run_upload_queue(self.queue, self.store_path, max_wait_seconds=0)
        job = self.read(path)
        self.assertEqual((job["status"], job["authentication_error"]), ("authentication_required", "deleted_client"))
        self.assertFalse(archive.upload_job_is_actionable(job))
        block, = archive.authentication_blocks(archive.load_channel_store(self.store_path), self.jobs())
        self.assertEqual((block["profile"], block["jobs"], block["client_rejected"]), ("main", 1, True))

    def test_blocks_name_only_channels_a_new_consent_can_resume(self):
        store = archive.load_channel_store(self.store_path)
        blocked = {"status": "authentication_required", "authentication_profile": "main",
                   "authentication_required_at": "2026-12-08T00:00:00", "authentication_error": "invalid_grant"}
        jobs = [("1", dict(blocked)), ("2", dict(blocked)),
                ("3", dict(blocked, authentication_error="channel_identity_mismatch")),
                ("old", dict(blocked, authentication_required_at="2026-11-30T00:00:00")),   # 前の認証で解決済み
                ("4", {"status": "cancelled", "error": "invalid_grant", "updated_at": "2026-12-09"}),
                ("5", {"status": "completed", "error": "invalid_grant", "updated_at": "2026-12-09"}),
                ("6", {"status": "pending"}), ("7", None), ("8", "broken")]
        block, = archive.authentication_blocks(store, jobs)
        self.assertEqual((block["title"], block["jobs"], block["renewable"], block["client_rejected"]),
                         ("Main channel", 3, 2, False))
        for broken in (None, {}, {"profiles": None}, "x"):
            self.assertEqual(archive.authentication_blocks(broken, None), [])

    def test_channels_authorized_again_elsewhere_are_named_until_their_jobs_resume(self):
        store = archive.load_channel_store(self.store_path)
        left = {"status": "authentication_required", "authentication_profile": "main",
                "authentication_required_at": "2026-11-30T00:00:00"}
        named = lambda *jobs: archive.repaired_profiles(store, [("x", job) for job in jobs])   # noqa: E731
        self.assertEqual(named(left, dict(left)), ["main"])
        self.assertEqual(named({"status": "failed", "error": "invalid_grant", "updated_at": "2026-11-30"}), ["main"])
        self.assertEqual(named(dict(left, authentication_required_at="2026-12-08T00:00:00"),    # まだ切れている
                               dict(left, status="cancelled"), dict(left, status="completed"),
                               {"status": "upload_attention_required", "error": "invalid_grant", "updated_at": "2026-11-30"},
                               dict(left, authentication_profile="gone"), None), [])
        self.assertEqual(archive.repaired_profiles(None, None), [])

    def test_a_job_the_consent_cannot_resume_is_not_promised(self):
        store = archive.load_channel_store(self.store_path)
        block, = archive.authentication_blocks(store, [
            ("1", {"status": "upload_attention_required", "error": "invalid_grant", "updated_at": "2026-12-09"})])
        self.assertEqual((block["jobs"], block["renewable"]), (1, 0))

    def test_renewing_resumes_each_blocked_upload_once_where_it_stopped(self):
        segments = [{"part": 1, "start_seconds": 0.0, "duration_seconds": 1.0, "uploaded_bytes": 128,
                     "upload_url": "https://upload.invalid/session"}]
        blocked = dict(status="authentication_required", authentication_profile="main", channel_id_resolved="channel-main",
                       channel_profile_resolved="main", authentication_required_at="2026-12-08T00:00:00")
        waiting = [self.job("a", segments=segments, **blocked), self.job("b", **blocked)]
        done = self.job("done", status="completed")
        archive.reauthorize_profile(self.store_path, open_browser=self.google.browser, timeout=20)
        resumed = archive.resume_upload_jobs_for_profile(self.queue, self.store_path, "main")
        self.assertEqual(sorted(resumed), sorted(waiting))
        self.assertEqual(archive.resume_upload_jobs_for_profile(self.queue, self.store_path, "main"), [])
        self.assertEqual([self.read(path)["status"] for path in waiting], ["pending", "pending"])
        self.assertEqual(self.read(waiting[0])["segments"], segments)      # 送った続きから（新しい動画を作らない）
        self.assertEqual(self.read(done)["status"], "completed")
        self.assertEqual(len(self.jobs()), 3)


class WindowTests(Case):
    """知らせ・ボタン・再認証の流れ（本物の Tk。ブラウザーと Google は模擬）。"""

    @classmethod
    def setUpClass(cls):
        import Window
        cls.Window, cls.App = Window, Window.PokeControllerApp

    def setUp(self):
        super().setUp()
        try:
            self.root = tk.Tk()
        except tk.TclError as error:
            self.skipTest("Tk is not available: {}".format(error))
        self.addCleanup(self.root.destroy)
        self.root.withdraw()
        self.front = True
        self.launched = []
        self.json_dialog = mock.Mock()
        self.app = types.SimpleNamespace(
            root=self.root, _gui_action_queue=queue.Queue(), _logger=mock.Mock(), _preview_shutdown_mode=False,
            record_youtube_channel_profile=tk.StringVar(self.root, ""), record_youtube_status=tk.StringVar(self.root, ""),
            _youtube_channel_store_path=lambda: self.store_path, _youtube_upload_queue_dir=lambda: self.queue,
            _open_youtube_channel_settings=self.json_dialog, _update_youtube_recording_status=lambda: None)
        os.makedirs(self.queue, exist_ok=True)
        for name, value in (("foreground_process_matches", lambda: self.front),
                            ("launch_upload_worker", lambda *args: self.launched.append(args)),
                            ("reauthorize_profile", lambda path, name="", **options: archive.reauthorize_profile(
                                path, name, open_browser=self.google.browser, timeout=20, **options))):
            patcher = mock.patch.object(self.Window, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def snapshot(self):
        value = {"store": archive.load_channel_store(self.store_path), "jobs": self.jobs()}
        self.app._youtube_channel_store_cache = value["store"]
        self.App._notify_youtube_authentication(self.app, value)

    def pump(self, until, seconds=20.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.root.update()
            try:
                self.app._gui_action_queue.get_nowait()()
            except queue.Empty:
                pass
            if until():
                return True
            time.sleep(0.01)
        return False

    def notice(self):
        """(title, text, {button caption: button}) of the only open notice, or None."""
        windows = [child for child in self.root.winfo_children() if isinstance(child, tk.Toplevel)]
        self.assertLessEqual(len(windows), 1)
        if not windows:
            return None
        self.assertIsNone(windows[0].grab_current())
        label = next(child for child in windows[0].winfo_children() if isinstance(child, ttk.Label))
        frame = next(child for child in windows[0].winfo_children() if isinstance(child, ttk.Frame))
        return windows[0].title(), str(label.cget("text")), {
            str(button.cget("text")): button for button in frame.winfo_children()}

    def blocked(self, name, **values):
        return self.job(name, **dict(dict(
            status="authentication_required", authentication_profile="main", channel_id_resolved="channel-main",
            channel_profile_resolved="main", authentication_required_at="2026-12-08T00:00:00",
            authentication_error="invalid_grant"), **values))

    def test_an_expired_channel_is_told_once_and_renewed_with_one_button(self):
        paths = [self.blocked("a"), self.blocked("b")]
        self.snapshot()
        title, text, buttons = self.notice()
        self.assertEqual(title, "YouTubeの再認証が必要です")
        self.assertIn("Main channelのYouTube認証が切れた", text)
        self.assertIn("2件", text)
        self.assertEqual(list(buttons), ["再認証する", "閉じる"])
        buttons["再認証する"].invoke()
        self.assertTrue(self.pump(lambda: (self.notice() or ("",))[0] == "YouTubeを再認証しました"))
        self.assertIn("再開待ち2件", self.notice()[1])
        self.assertEqual([self.read(path)["status"] for path in paths], ["pending", "pending"])
        self.assertEqual((self.token(), len(self.google.opened), len(self.launched)), ("refresh-new-1", 1, 1))
        self.json_dialog.assert_not_called()

    def test_it_is_not_repeated_and_goes_away_when_repaired_elsewhere(self):
        path = self.blocked("a")
        self.snapshot()
        self.notice()[2]["閉じる"].invoke()
        for _ in range(3):
            self.snapshot()
        self.assertIsNone(self.notice())
        archive.reauthorize_profile(self.store_path, open_browser=self.google.browser, timeout=20)
        self.write(path, authentication_required_at="2099-01-01T00:00:00")      # 新しい認証も切れた
        self.snapshot()
        self.assertEqual(self.notice()[0], "YouTubeの再認証が必要です")
        self.write(path, status="pending")                                       # 別の PokeCon が直した
        self.snapshot()
        self.assertIsNone(self.notice())

    def test_it_waits_until_this_pokecon_is_in_front(self):
        self.front = False
        self.blocked("a")
        self.snapshot()
        self.snapshot()
        self.assertIsNone(self.notice())
        self.front = True
        self.assertTrue(self.pump(lambda: self.notice() is not None, 5.0))

    def second_channel(self):
        store = archive.load_channel_store(self.store_path)
        store["profiles"]["sub"] = dict(store["profiles"]["main"], channel_id="channel-sub", channel_title="Sub channel")
        archive.save_channel_store(self.store_path, store)
        return self.blocked("s", authentication_profile="sub", channel_profile="sub", channel_profile_resolved="sub",
                            channel_id_resolved="channel-sub")

    def test_two_expired_channels_are_told_one_after_the_other(self):
        self.blocked("a")
        self.second_channel()
        self.snapshot()
        self.assertIn("Main channel", self.notice()[1])
        self.snapshot()
        self.pump(lambda: False, 2.5)
        self.assertIn("Main channel", self.notice()[1])                 # 返事をするまで、別のチャンネルで上書きしない
        self.notice()[2]["再認証する"].invoke()
        self.assertTrue(self.pump(lambda: (self.notice() or ("",))[0] == "YouTubeを再認証しました"))
        self.pump(lambda: False, 2.5)
        self.assertEqual(self.notice()[0], "YouTubeを再認証しました")    # 結果も読めるまで残る
        self.notice()[2]["OK"].invoke()
        self.assertTrue(self.pump(lambda: self.notice() is not None, 5.0))
        self.assertIn("Sub channel", self.notice()[1])
        self.notice()[2]["閉じる"].invoke()
        self.snapshot()
        self.pump(lambda: False, 2.5)
        self.assertIsNone(self.notice())

    def test_a_result_after_the_window_was_closed_waits_until_this_pokecon_is_in_front(self):
        self.google.consent = "ignore"
        self.App._start_youtube_reauthorization(self.app)
        self.assertTrue(self.pump(lambda: self.google.opened))
        self.notice()[2]["閉じる"].invoke()
        self.front = False
        running = self.app._youtube_reauthorization
        self.App._youtube_reauthorization_finished(self.app, running, None, RuntimeError("offline"))
        running["cancel"].set()
        self.pump(lambda: False, 2.5)
        self.assertIsNone(self.notice())
        self.front = True
        self.assertTrue(self.pump(lambda: self.notice() is not None, 5.0))
        self.assertIn("offline", self.notice()[1])

    def test_a_waiting_failure_is_shown_before_the_next_channel(self):
        """台帳 F182: 窓を閉じて別の画面を使っている間に失敗した結果が、次のチャンネルの知らせで消えた。"""
        self.google.consent = "ignore"
        self.blocked("a")
        self.second_channel()
        self.snapshot()
        self.notice()[2]["再認証する"].invoke()
        self.assertTrue(self.pump(lambda: self.google.opened))
        self.notice()[2]["閉じる"].invoke()
        self.front = False
        running = self.app._youtube_reauthorization
        self.App._youtube_reauthorization_finished(self.app, running, None, RuntimeError("offline"))
        running["cancel"].set()
        self.front = True
        self.App._show_pending_youtube_authentication(self.app)             # 次のチャンネルの番が先に来た時
        self.assertTrue(self.pump(lambda: self.notice() is not None, 5.0))
        self.assertIn("offline", self.notice()[1])
        self.notice()[2]["閉じる"].invoke()
        self.assertTrue(self.pump(lambda: self.notice() is not None, 5.0))
        self.assertIn("Sub channel", self.notice()[1])

    def test_a_question_replaced_by_another_channel_comes_back(self):
        self.blocked("a")
        self.second_channel()
        self.snapshot()
        self.assertIn("Main channel", self.notice()[1])
        self.google.channel = ("channel-sub", "Sub channel")
        self.App._start_youtube_reauthorization(self.app, "sub")            # 録画の画面のボタンから、別のチャンネルを
        self.assertTrue(self.pump(lambda: (self.notice() or ("",))[0] == "YouTubeを再認証しました"))
        self.notice()[2]["OK"].invoke()
        self.snapshot()
        self.assertTrue(self.pump(lambda: self.notice() is not None, 5.0))
        self.assertIn("Main channel", self.notice()[1])
        self.notice()[2]["閉じる"].invoke()
        self.snapshot()
        self.pump(lambda: False, 2.5)
        self.assertIsNone(self.notice())                                    # 自分で閉じた知らせは、繰り返さない

    def replaced_failure(self, shown):
        self.google.consent = "ignore"
        self.blocked("a")
        self.second_channel()
        self.snapshot()
        self.notice()[2]["再認証する"].invoke()
        self.assertTrue(self.pump(lambda: self.google.opened))
        self.front = shown
        if not shown:
            self.notice()[2]["閉じる"].invoke()
        running = self.app._youtube_reauthorization
        self.App._youtube_reauthorization_finished(self.app, running, None, RuntimeError("offline"))
        running["cancel"].set()
        self.assertEqual(self.notice() is not None, shown)
        self.front, self.google.consent, self.google.channel = True, "allow", ("channel-sub", "Sub channel")
        self.App._start_youtube_reauthorization(self.app, "sub")
        self.assertTrue(self.pump(lambda: (self.notice() or ("",))[0] == "YouTubeを再認証しました"))
        self.notice()[2]["OK"].invoke()
        self.snapshot()
        self.assertTrue(self.pump(lambda: self.notice() is not None, 5.0))
        self.assertIn("Main channel", self.notice()[1])
        self.notice()[2]["閉じる"].invoke()
        self.snapshot()
        self.pump(lambda: False, 2.5)
        self.assertIsNone(self.notice())                                    # 自分で閉じた知らせは、繰り返さない

    def test_a_failure_replaced_by_another_channel_comes_back(self):
        """台帳 F182: 失敗を読む前に別のチャンネルの再認証を押すと、前のチャンネルが止まったままだと二度と知らせなかった。"""
        self.replaced_failure(shown=True)

    def test_a_waiting_failure_replaced_by_another_channel_comes_back(self):
        self.replaced_failure(shown=False)

    def test_a_failure_of_a_channel_that_works_now_stays_until_it_is_read(self):
        """台帳 F182: 直ったチャンネルをもう一度認証して失敗すると、前に切れた時の印が残っていて、失敗の知らせが勝手に閉じた。"""
        self.blocked("a")
        self.snapshot()
        self.notice()[2]["再認証する"].invoke()
        self.assertTrue(self.pump(lambda: (self.notice() or ("",))[0] == "YouTubeを再認証しました"))
        self.notice()[2]["OK"].invoke()
        for front in (True, False):                 # 1回目は、成功の後の確認（録画しない設定では最大5分後）より前
            with self.subTest(front=front):
                self.front, self.google.consent = front, "ignore"
                self.App._start_youtube_reauthorization(self.app, "main")
                if not front:
                    self.notice()[2]["閉じる"].invoke()
                running = self.app._youtube_reauthorization
                self.App._youtube_reauthorization_finished(self.app, running, None, RuntimeError("offline"))
                running["cancel"].set()
                self.snapshot()
                self.front = True
                self.assertTrue(self.pump(lambda: self.notice() is not None, 5.0))
                self.snapshot()
                self.assertIn("offline", self.notice()[1])
                self.notice()[2]["閉じる"].invoke()

    def test_the_json_window_opens_on_the_expired_channel(self):
        self.second_channel()
        for name in ("sub", "消した設定"):       # 消した設定も、待っている動画と同じ名前で認証し直せる
            dialog = self.App._open_youtube_channel_settings(self.app, name)
            combo = next(child for child in dialog.winfo_children() if isinstance(child, ttk.Combobox))
            self.assertTrue(self.pump(lambda: combo.get() and combo.cget("values")))
            self.assertEqual((combo.get(), combo.cget("values")), (name, ("main", "sub")))
            dialog.destroy()

    def test_a_waiting_result_does_not_replace_a_newer_notice(self):
        self.front = False
        self.App._show_notice_when_front(self.app, "youtube_auth", "古い", "古い結果")
        self.App._show_notice(self.app, "youtube_auth", "新しい", "新しい知らせ")
        self.front = True
        self.pump(lambda: False, 2.5)
        self.assertEqual(self.notice()[0], "新しい")
        self.front = False
        self.App._close_notice(self.app, "youtube_auth")
        self.App._show_notice_when_front(self.app, "youtube_auth", "古い", "古い結果")
        self.App._close_notice(self.app, "youtube_auth")
        self.front = True
        self.pump(lambda: False, 2.5)
        self.assertIsNone(self.notice())

    def check(self):
        self.done = False
        self.App._request_youtube_queue_snapshot(
            self.app, callback=lambda _value: setattr(self, "done", True), resume_uploads=True)
        self.assertTrue(self.pump(lambda: self.done))

    def test_uploads_left_after_an_authorization_elsewhere_resume_by_themselves(self):
        path = self.blocked("a", authentication_required_at="2026-11-30T00:00:00")     # 前の認証より古い失敗
        other = self.blocked("b", authentication_required_at="2026-11-30T00:00:00", channel_id_resolved="channel-other")
        with mock.patch.object(self.Window, "resume_upload_jobs_for_profile", side_effect=PermissionError("in use")):
            self.check()                                                               # 失敗しても、次の確認でやり直す
        self.assertEqual((self.read(path)["status"], self.launched), ("authentication_required", []))
        self.check()
        self.assertEqual((self.read(path)["status"], len(self.launched)), ("pending", 1))
        self.assertEqual(self.read(other)["status"], "authentication_required")
        with mock.patch.object(self.Window, "resume_upload_jobs_for_profile") as again:
            self.check()
        again.assert_not_called()                                                      # 直らない物を繰り返さない
        self.assertIsNone(self.notice())

    def test_nothing_is_shown_for_an_ordinary_queue(self):
        self.job("a")
        self.job("b", status="completed", error="invalid_grant")
        self.blocked("c", authentication_error="channel_identity_mismatch")      # 同じチャンネルの再認証では直らない
        self.snapshot()
        self.assertIsNone(self.notice())

    def test_a_second_press_does_not_start_another_browser_and_it_can_be_stopped(self):
        self.google.consent = "ignore"
        before = self.saved()
        self.assertTrue(self.App._start_youtube_reauthorization(self.app))
        self.assertTrue(self.pump(lambda: self.google.opened))
        self.assertFalse(self.App._start_youtube_reauthorization(self.app))
        self.notice()[2]["再認証をやめる"].invoke()
        self.assertTrue(self.pump(lambda: self.app._youtube_reauthorization is None, 10.0))
        self.assertEqual((len(self.google.opened), self.saved(), self.notice()), (1, before, None))
        self.google.consent = "allow"
        self.assertTrue(self.App._start_youtube_reauthorization(self.app))
        self.assertTrue(self.pump(lambda: (self.notice() or ("",))[0] == "YouTubeを再認証しました"))

    def test_the_wrong_channel_can_be_tried_again_and_a_dead_client_leads_to_the_json(self):
        path = self.blocked("a")
        self.google.channel = ("channel-other", "Other")
        done = []
        self.App._start_youtube_reauthorization(self.app, "main", on_done=done.append)
        failed = "YouTubeを再認証できませんでした"
        self.assertTrue(self.pump(lambda: (self.notice() or ("",))[0] == failed))
        self.assertEqual(list(self.notice()[2]), ["もう一度", "OAuth JSONから認証…", "閉じる"])
        self.assertIn("Other", self.notice()[1])
        self.assertEqual((self.token(), self.read(path)["status"]), ("refresh-old", "authentication_required"))
        self.google.refresh_error = "deleted_client"
        self.notice()[2]["もう一度"].invoke()
        self.assertTrue(self.pump(lambda: len(done) == 2))
        self.assertEqual(list(self.notice()[2]), ["OAuth JSONから認証…", "閉じる"])
        self.notice()[2]["OAuth JSONから認証…"].invoke()
        self.json_dialog.assert_called_once_with("main")
        self.assertEqual(len(self.google.opened), 1)

    def test_a_client_the_uploader_saw_refused_is_not_offered_the_one_button_way(self):
        self.blocked("a", authentication_error="invalid_client")
        self.snapshot()
        self.assertEqual(list(self.notice()[2]), ["OAuth JSONから認証…", "閉じる"])
        self.notice()[2]["OAuth JSONから認証…"].invoke()
        self.json_dialog.assert_called_once_with("main")


if __name__ == "__main__":
    unittest.main()
