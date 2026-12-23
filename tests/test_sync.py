"""가짜 IMAP 서버로 동기화 동작을 점검한다. 실행: python -m unittest discover tests"""
import calendar
import email.utils
import imaplib
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

TMP = tempfile.mkdtemp(prefix="mailfetcher-test-")
os.environ["MAILFETCHER_DATA"] = TMP

from mailfetcher import engine, mail, storage  # noqa: E402

SECRETS = {}


def fake_get_secret(kind, item_id):
    return SECRETS.get(f"{kind}:{item_id}")


class FakeServerMailbox:
    """imaplib.IMAP4_SSL 흉내. 실제 imaplib 응답 형식을 그대로 돌려준다."""

    servers = {}

    def __init__(self, host, port, ssl_context=None, timeout=None):
        import ssl
        assert ssl_context is not None, "인증서 확인 설정 없이 연결하면 안 된다"
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED and ssl_context.check_hostname
        self.host = host
        self.srv = self.servers[host]
        self.untagged = {}

    def login(self, user, pw):
        if pw != self.srv["password"]:
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials")
        return "OK", [b"LOGIN completed"]

    def select(self, mailbox, readonly=False):
        assert readonly is True, "원본 메일함은 읽기 전용으로 열어야 한다"
        if "appended" in self.srv:  # Gmail
            self.srv["selected"] = mailbox
            return "OK", [b"1"]
        self.untagged["UIDVALIDITY"] = [str(self.srv["uidvalidity"]).encode()]
        return "OK", [str(len(self.srv["msgs"])).encode()]

    def response(self, code):
        return code, self.untagged.pop(code, [None])

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                      b'(\\All \\HasNoChildren) "/" "[Gmail]/&yATMtLz0rQDVaA-"']

    def uid(self, cmd, *args):
        if "appended" in self.srv:
            assert args[1] == "X-GM-RAW"
            mid = args[2].strip('"').removeprefix("rfc822msgid:").encode()
            hit = any(mid in m for _, _, m in self.srv["appended"])
            return "OK", [b"1" if hit else b""]
        msgs = self.srv["msgs"]
        dates = self.srv.get("dates", {})
        if cmd == "SEARCH":
            crit = args[1]
            uids = sorted(msgs)
            if crit.startswith("SINCE "):
                if self.srv.get("no_since"):
                    raise imaplib.IMAP4.error("BAD SINCE")
                lo = calendar.timegm(time.strptime(crit[6:], "%d-%b-%Y"))
                uids = [u for u in uids if dates[u] >= lo]
            if crit.startswith("UID "):
                lo = int(crit[4:].split(":")[0])
                sel = [u for u in uids if u >= lo]
                if not sel and uids:
                    sel = [uids[-1]]  # 실제 서버처럼 "n:*"는 마지막 메일을 돌려줌
                uids = sel
            return "OK", [" ".join(map(str, uids)).encode()]
        if cmd == "FETCH":
            u = int(args[0])
            if u not in msgs:
                return "OK", [None]
            raw = msgs[u]
            when = imaplib.Time2Internaldate(dates[u]) if u in dates else '"15-Dec-2026 09:30:00 +0900"'
            meta = (f"1 (UID {u} INTERNALDATE {when} "
                    f"BODY[] {{{len(raw)}}}").encode()
            return "OK", [(meta, raw), b")"]
        raise AssertionError(cmd)

    def append(self, mailbox, flags, date_time, message):
        if self.srv.get("fail_append"):
            return "NO", [self.srv.get("reason", b"too big")]
        if self.srv.pop("drop_before", False):
            raise ConnectionResetError("reset")
        self.srv["appended"].append((mailbox, date_time, message))
        if self.srv.pop("drop_after", False):  # 받아 놓고 대답 전에 끊김
            raise TimeoutError("timed out")
        return "OK", [b"APPEND completed"]

    def logout(self):
        return "BYE", []


def msg(n):
    return f"From: a@naver.com\r\nSubject: test {n}\r\n\r\nbody {n}\r\n".encode()


def dated(n, when):
    return (f"Message-ID: <m{n}@naver.com>\r\nDate: {email.utils.formatdate(when)}\r\n").encode() + msg(n)


class SyncTest(unittest.TestCase):
    def setUp(self):
        SECRETS.clear()
        for f in os.listdir(TMP):
            os.remove(os.path.join(TMP, f))
        FakeServerMailbox.servers = {
            "imap.naver.com": {"password": "npw", "uidvalidity": 7, "msgs": {1: msg(1), 2: msg(2)}},
            "imap.daum.net": {"password": "dpw", "uidvalidity": 9, "msgs": {5: msg(5)}},
            "imap.gmail.com": {"password": "gmailapppw", "appended": []},
        }
        self.patches = [
            mock.patch.object(imaplib, "IMAP4_SSL", FakeServerMailbox),
            mock.patch.object(storage, "get_secret", fake_get_secret),
            mock.patch.object(engine, "MAX_TEMP_FAILS", 6, create=True),  # 144번을 다 돌리면 느리다
        ]
        for p in self.patches:
            p.start()
        SECRETS.update({"src:nv": "npw", "src:dm": "dpw", "dst:g1": "gmai lapp pw"})
        self.cfg = {
            "interval_minutes": 10,
            "destinations": [{"id": "g1", "name": "개인 Gmail", "email": "me@gmail.com", "type": "imap"}],
            "sources": [
                {"id": "nv", "name": "네이버", "host": "imap.naver.com", "port": 993, "user": "me",
                 "folder": "INBOX", "dest_id": "g1", "initial": "new", "enabled": True},
                {"id": "dm", "name": "다음", "host": "imap.daum.net", "port": 993, "user": "me",
                 "folder": "INBOX", "dest_id": "g1", "initial": "all", "enabled": True},
            ],
        }
        self.gmail = FakeServerMailbox.servers["imap.gmail.com"]["appended"]

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def run_sync(self):
        return engine.SyncEngine().run_once(self.cfg, threading.Event())

    def test_first_run_new_only_vs_all(self):
        r = self.run_sync()
        self.assertEqual(r.errors, [])
        # 네이버는 '지금 이후만' → 0통, 다음은 '기존 메일도' → 1통
        self.assertEqual([x.copied for x in r.results], [0, 1])
        self.assertEqual(self.gmail[0][2], msg(5))
        self.assertEqual(self.gmail[0][0], "INBOX")
        self.assertIsNotNone(self.gmail[0][1])  # 원래 받은 시각 유지

    def test_only_new_mail_copied_once(self):
        self.run_sync()
        self.gmail.clear()
        FakeServerMailbox.servers["imap.naver.com"]["msgs"][3] = msg(3)
        r = self.run_sync()
        self.assertEqual(r.copied, 1)
        self.assertEqual(self.gmail[0][2], msg(3))
        self.gmail.clear()
        r = self.run_sync()  # 새 메일이 없으면 아무것도 안 넣는다 (n:* 함정 포함)
        self.assertEqual(r.copied, 0)
        self.assertEqual(self.gmail, [])

    def test_wrong_password_reports_error_other_account_continues(self):
        SECRETS["src:nv"] = "wrong"
        r = self.run_sync()
        self.assertIn("로그인 실패", r.errors[0])
        self.assertEqual(r.results[1].copied, 1)

    def test_failed_append_retried_then_skipped(self):
        self.run_sync()
        srv = FakeServerMailbox.servers
        srv["imap.naver.com"]["msgs"][3] = msg(3)
        srv["imap.naver.com"]["msgs"][4] = msg(4)
        srv["imap.gmail.com"]["fail_append"] = True
        for _ in range(engine.MAX_FAILS - 1):
            r = self.run_sync()
            self.assertEqual(r.copied, 0)
            self.assertTrue(r.errors)
        srv["imap.gmail.com"]["fail_append"] = False
        r = self.run_sync()  # 이번엔 성공 → 3, 4 모두 들어감
        self.assertEqual(r.copied, 2)

    def test_permanently_bad_mail_skipped(self):
        self.run_sync()
        srv = FakeServerMailbox.servers
        srv["imap.naver.com"]["msgs"][3] = msg(3)
        srv["imap.gmail.com"]["fail_append"] = True
        for _ in range(engine.MAX_FAILS):
            r = self.run_sync()
        self.assertIn("건너뛰었습니다", r.errors[0])
        srv["imap.gmail.com"]["fail_append"] = False
        srv["imap.naver.com"]["msgs"][4] = msg(4)
        r = self.run_sync()
        self.assertEqual(r.copied, 1)
        self.assertEqual(self.gmail[-1][2], msg(4))

    def fail_many(self, reason, times):
        """새 메일(UID 3)이 온 상태에서 Gmail이 같은 이유로 여러 번 거절한다."""
        self.run_sync()
        srv = FakeServerMailbox.servers
        srv["imap.naver.com"]["msgs"][3] = msg(3)
        srv["imap.gmail.com"].update(fail_append=True, reason=reason)
        for _ in range(times):
            r = self.run_sync()
        srv["imap.gmail.com"]["fail_append"] = False
        return r

    def test_full_gmail_never_skips_mail(self):
        r = self.fail_many(b"[OVERQUOTA] Account is over quota", engine.MAX_TEMP_FAILS + 1)
        self.assertIn("저장 공간", r.errors[0])
        self.assertEqual(self.run_sync().copied, 1)

    def test_temporary_error_waits_long_before_skip(self):
        self.fail_many(b"[UNAVAILABLE] Temporary System Error", engine.MAX_TEMP_FAILS - 1)
        self.assertEqual(self.run_sync().copied, 1)

    def test_temporary_error_does_not_block_forever(self):
        r = self.fail_many(b"[UNAVAILABLE] Temporary System Error", engine.MAX_TEMP_FAILS)
        self.assertIn("건너뛰었습니다", r.errors[0])

    def test_wrong_gmail_password_never_skips_mail(self):
        self.run_sync()
        FakeServerMailbox.servers["imap.naver.com"]["msgs"][3] = msg(3)
        SECRETS["dst:g1"] = "revoked"
        for _ in range(engine.MAX_FAILS + 1):
            self.assertIn("로그인 실패", self.run_sync().errors[0])
        SECRETS["dst:g1"] = "gmailapppw"
        self.assertEqual(self.run_sync().copied, 1)

    def test_lost_reply_does_not_duplicate(self):
        self.run_sync()
        self.gmail.clear()
        srv = FakeServerMailbox.servers
        srv["imap.naver.com"]["msgs"][3] = dated(3, time.time())
        srv["imap.gmail.com"]["drop_after"] = True
        self.assertTrue(self.run_sync().errors)
        r = self.run_sync()
        self.assertEqual((r.errors, r.copied, len(self.gmail)), ([], 0, 1))
        self.assertIn("&yATMtLz0rQDVaA-", srv["imap.gmail.com"]["selected"])  # 전체보관함에서 찾는다

    def test_dropped_before_delivery_is_sent_again(self):
        self.run_sync()
        self.gmail.clear()
        srv = FakeServerMailbox.servers
        srv["imap.naver.com"]["msgs"][3] = dated(3, time.time())
        srv["imap.gmail.com"]["drop_before"] = True
        self.assertTrue(self.run_sync().errors)
        self.assertEqual(self.run_sync().copied, 1)

    def renumber(self, **extra):
        """옛 메일과 이미 넣은 메일이 있는 상태에서 새 메일이 오고 번호 체계가 바뀐다."""
        now = time.time()
        srv = FakeServerMailbox.servers["imap.naver.com"]
        old, done, new = dated(1, now - 30 * 86400), dated(2, now), dated(3, now)
        srv.update(msgs={1: old}, dates={1: now - 30 * 86400})
        self.run_sync()
        srv["msgs"][2], srv["dates"][2] = done, now
        self.assertEqual(self.run_sync().copied, 1)
        self.gmail.clear()
        srv.update(uidvalidity=8, msgs={11: old, 12: done, 13: new},
                   dates={11: now - 30 * 86400, 12: now, 13: now})
        srv.update(extra)
        return new

    def test_uidvalidity_change_recovers_only_missed_mail(self):
        new = self.renumber()
        self.assertEqual(self.run_sync().copied, 1)
        self.assertEqual([m for _, _, m in self.gmail], [new])
        self.assertEqual(self.run_sync().copied, 0)

    def test_uidvalidity_change_with_reset_dates(self):
        now = time.time()  # 서버를 옮기며 받은 시각이 모두 지금으로 바뀐 경우
        new = self.renumber(dates={11: now, 12: now, 13: now})
        self.run_sync()
        self.assertEqual([m for _, _, m in self.gmail], [new])

    def test_uidvalidity_recovery_continues_after_error(self):
        new = self.renumber()
        FakeServerMailbox.servers["imap.gmail.com"].update(fail_append=True, reason=b"[OVERQUOTA]")
        self.assertTrue(self.run_sync().errors)
        FakeServerMailbox.servers["imap.gmail.com"]["fail_append"] = False
        self.run_sync()
        self.assertEqual([m for _, _, m in self.gmail], [new])

    def test_uidvalidity_change_without_date_search(self):
        self.renumber(no_since=True)
        r = self.run_sync()
        self.assertEqual((r.errors, r.copied), ([], 0))

    def test_uidvalidity_change_ignores_old_mail(self):
        self.run_sync()
        srv = FakeServerMailbox.servers["imap.daum.net"]
        srv["uidvalidity"] = 10
        srv["msgs"] = {1: msg(1), 2: msg(2)}
        srv["dates"] = {1: time.time() - 30 * 86400, 2: time.time() - 20 * 86400}
        self.gmail.clear()
        r = self.run_sync()
        self.assertEqual(r.copied, 0)  # 번호가 바뀌어도 옛 메일을 중복으로 넣지 않는다

    def test_disabled_source_skipped(self):
        self.cfg["sources"][1]["enabled"] = False
        r = self.run_sync()
        self.assertEqual(len(r.results), 1)

    def test_gmail_app_password_spaces_removed(self):
        self.run_sync()
        self.assertEqual(len(self.gmail), 1)  # "gmai lapp pw" → 공백 제거 후 로그인 성공


class ApiErrorTest(unittest.TestCase):
    """Gmail API(Google 로그인 방식) 오류를 IMAP과 같은 기준으로 나누는지."""

    def deliver(self, status):
        import httplib2
        from googleapiclient.errors import HttpError
        d = mail.GmailApiDeliverer("g1")
        d.service = mock.MagicMock()
        call = d.service.users.return_value.messages.return_value.import_.return_value
        call.execute.side_effect = (HttpError(httplib2.Response({"status": status}), b"{}")
                                    if status else httplib2.ServerNotFoundError("dns"))
        d.deliver(msg(1), None)

    def test_kinds(self):
        for status, kind in ((401, mail.NeedLogin), (403, mail.DeliveryBlocked),
                             (429, mail.DeliveryBlocked), (503, mail.DeliveryTemporary),
                             (None, OSError)):
            with self.subTest(status), self.assertRaises(kind):
                self.deliver(status)
        with self.assertRaises(mail.MailError) as cm:
            self.deliver(400)
        self.assertIs(type(cm.exception), mail.MailError)  # 메일 탓


class Utf7Test(unittest.TestCase):
    def test_korean_folder(self):
        self.assertEqual(mail.imap_utf7("INBOX"), "INBOX")
        self.assertEqual(mail.imap_utf7("받은편지함"), "&vBvHQNO4ycDVaA-")
        self.assertEqual(mail.imap_utf7("A&B"), "A&-B")


class ConnectRetryTest(unittest.TestCase):
    def setUp(self):
        self.calls = 0

    def flaky(self, fail_times, exc):
        def factory(*a, **k):
            self.calls += 1
            if self.calls <= fail_times:
                raise exc
            return "conn"
        return factory

    def test_retries_when_server_drops_connection(self):
        with mock.patch.object(imaplib, "IMAP4_SSL", self.flaky(2, imaplib.IMAP4.abort("socket error: EOF"))), \
                mock.patch.object(mail, "RETRY_DELAY", 0):
            self.assertEqual(mail.open_imap("imap.nate.com", 993, 5), "conn")
        self.assertEqual(self.calls, 3)

    def test_gives_up_after_three_tries(self):
        with mock.patch.object(imaplib, "IMAP4_SSL", self.flaky(9, imaplib.IMAP4.abort("socket error: EOF"))), \
                mock.patch.object(mail, "RETRY_DELAY", 0):
            with self.assertRaises(imaplib.IMAP4.abort):
                mail.open_imap("imap.nate.com", 993, 5)
        self.assertEqual(self.calls, mail.CONNECT_TRIES)

    def test_certificate_error_not_retried(self):
        import ssl
        with mock.patch.object(imaplib, "IMAP4_SSL", self.flaky(9, ssl.SSLCertVerificationError("bad cert"))):
            with self.assertRaises(ssl.SSLCertVerificationError):
                mail.open_imap("imap.nate.com", 993, 5)
        self.assertEqual(self.calls, 1)

    def test_nate_in_provider_list(self):
        self.assertEqual(storage.PROVIDERS["nate"]["host"], "imap.nate.com")


class AutostartRefreshTest(unittest.TestCase):
    """이름·위치가 바뀐 뒤 실행하면 자동 실행 경로를 새 실행 파일로 고치는지 (레지스트리는 흉내만 낸다)."""

    def run_refresh(self, stored):
        from mailfetcher import app
        reg = {} if stored is None else {"MailFetcher": stored}

        class Key:
            def __enter__(self): return self
            def __exit__(self, *a): pass

        def query(k, name):
            if name not in reg:
                raise FileNotFoundError
            return reg[name], 1

        def setval(k, name, _r, _t, value):
            reg[name] = value

        with mock.patch.object(app.winreg, "OpenKey", lambda *a: Key()), \
                mock.patch.object(app.winreg, "QueryValueEx", query), \
                mock.patch.object(app.winreg, "SetValueEx", setval), \
                mock.patch.object(app, "_autostart_command", lambda: '"D:\\x\\MoaMail.exe"'):
            changed = app.refresh_autostart()
        return changed, reg

    def test_old_path_updated(self):
        changed, reg = self.run_refresh('"D:\\x\\MailFetcher.exe"')
        self.assertTrue(changed)
        self.assertEqual(reg["MailFetcher"], '"D:\\x\\MoaMail.exe"')

    def test_same_path_untouched(self):
        changed, _ = self.run_refresh('"D:\\x\\MoaMail.exe"')
        self.assertFalse(changed)

    def test_disabled_stays_disabled(self):
        changed, reg = self.run_refresh(None)
        self.assertFalse(changed)
        self.assertEqual(reg, {})


class MigrationTest(unittest.TestCase):
    """예전 버전(실행 파일 옆 data 폴더)의 설정을 새 위치로 옮기는지."""

    def setUp(self):
        for f in os.listdir(TMP):
            os.remove(os.path.join(TMP, f))
        self.old = tempfile.mkdtemp(prefix="old-data-")
        for name, text in (("config.json", '{"sources": [1]}'), ("state.json", '{"a": 1}'),
                           ("mailfetcher.log", "log")):
            with open(os.path.join(self.old, name), "w", encoding="utf-8") as f:
                f.write(text)

    def tearDown(self):
        shutil.rmtree(self.old, ignore_errors=True)
        shutil.rmtree(self.old + "_옮김완료", ignore_errors=True)

    def test_moves_when_new_location_empty(self):
        moved = storage.migrate_legacy_data([None, "", self.old])
        self.assertEqual(moved, self.old)
        self.assertEqual(sorted(os.listdir(TMP)), ["config.json", "mailfetcher.log", "state.json"])
        self.assertEqual(storage.load_state(), {"a": 1})
        self.assertFalse(os.path.exists(self.old))
        self.assertTrue(os.path.isdir(self.old + "_옮김완료"))

    def test_keeps_existing_new_settings(self):
        with open(os.path.join(TMP, "config.json"), "w", encoding="utf-8") as f:
            f.write('{"sources": []}')
        self.assertIsNone(storage.migrate_legacy_data([self.old]))
        self.assertEqual(storage.load_config()["sources"], [])
        self.assertTrue(os.path.isdir(self.old))


class AppPasswordTest(unittest.TestCase):
    """복사할 때 섞이는 공백·보이지 않는 문자 정리와 Gmail 앱 비밀번호 형식 검사."""

    def test_cleaning(self):
        for raw in ("abcd efgh ijkl mnop", "abcd\u00a0efgh\u00a0ijkl\u00a0mnop",
                    "\u200babcdefghijklmnop\n", " abcdefghijklmnop\ufeff"):
            self.assertEqual(mail.clean_app_password(raw), "abcdefghijklmnop", repr(raw))
            self.assertIsNone(mail.check_gmail_app_password(raw), repr(raw))

    def test_wrong_length(self):
        self.assertIn("17자", mail.check_gmail_app_password("abcdefghijklmnopq"))
        self.assertIn("15자", mail.check_gmail_app_password("abcd efgh ijkl mno"))

    def test_digits_or_symbols(self):
        self.assertIn("영문자만", mail.check_gmail_app_password("abcd efgh ijkl mno1"))

    def test_empty_is_not_error(self):
        self.assertIsNone(mail.check_gmail_app_password(""))

    def test_source_password_keeps_inner_spaces(self):
        self.assertEqual(mail.clean_secret(" \u200bpw word\ufeff "), "pw word")


def tearDownModule():
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
