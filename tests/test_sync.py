"""가짜 IMAP 서버로 동기화 동작을 점검한다. 실행: python -m unittest discover tests"""
import calendar
import email.utils
import imaplib
import hashlib
import io
import json
import os
import re
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

TMP = tempfile.mkdtemp(prefix="mailfetcher-test-")
os.environ["MAILFETCHER_DATA"] = TMP

from mailfetcher import engine, mail, storage, updater  # noqa: E402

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
        if "appended" in self.srv:  # Gmail
            assert readonly or mailbox == "INBOX", "Gmail은 라벨을 붙일 때 받은편지함만 쓰기로 연다"
            self.srv["selected"] = mailbox
            return "OK", [b"1"]
        if not readonly:
            assert self.srv.get("writable"), "원본 메일함은 읽기 전용으로 열어야 한다"
        self.readonly = readonly
        self.untagged["UIDVALIDITY"] = [str(self.srv["uidvalidity"]).encode()]
        return "OK", [str(len(self.srv["msgs"])).encode()]

    def response(self, code):
        return code, self.untagged.pop(code, [None])

    def list(self):
        return "OK", [b'(\\HasNoChildren) "/" "INBOX"',
                      b'(\\All \\HasNoChildren) "/" "[Gmail]/&yATMtLz0rQDVaA-"']

    def uid(self, cmd, *args):
        if "appended" in self.srv:
            box, read = self.srv["appended"], self.srv.setdefault("read", set())
            if cmd == "STORE":
                assert args[1] == "+X-GM-LABELS" and self.srv["selected"] == "INBOX"
                if self.srv.get("fail_label"):
                    raise self.srv["fail_label"]
                if self.srv.pop("late", False):
                    return "OK", [None]
                self.srv.setdefault("labels", {}).setdefault(int(args[0]), []).append(args[2])
                return "OK", [b"1 (X-GM-LABELS (x))"]
            if cmd == "FETCH":
                return "OK", self._heads({int(u): box[int(u) - 1][2] for u in args[0].split(",")}, read)
            assert args[1] == "X-GM-RAW"
            mids = re.findall(r"rfc822msgid:([^ })\"]+)", args[2])
            if len(mids) > 1 and args[2].count(" OR ") != len(mids) - 1:
                return "OK", [b""]  # 실제 Gmail은 {a b} 식을 IMAP에서 찾지 못한다
            hits = [i for i, (_, _, m) in enumerate(box, 1) if any(x.encode() in m for x in mids)
                    and ("is:read" not in args[2] or i in read)]
            return "OK", [" ".join(map(str, hits)).encode()]
        msgs = self.srv["msgs"]
        seen = self.srv.setdefault("seen", set())
        if cmd == "STORE":
            assert not self.readonly and args[1:] == ("+FLAGS.SILENT", "(\\Seen)")
            seen.update(map(int, args[0].split(",")))
            return "OK", [None]
        if cmd == "FETCH" and "MESSAGE-ID" in args[1]:
            return "OK", self._heads({int(u): msgs[int(u)] for u in args[0].split(",")}, seen)
        dates = self.srv.get("dates", {})
        if cmd == "SEARCH":
            crit = args[1]
            uids = sorted(msgs)
            if crit.startswith("UNSEEN "):
                uids, crit = [u for u in uids if u not in seen], crit[7:]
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

    @staticmethod
    def _heads(msgs, seen):
        out = []
        for u, raw in msgs.items():
            flags = "\\Seen" if u in seen else ""
            head = b"".join(x + b"\r\n" for x in raw.split(b"\r\n") if x.startswith(b"Message-ID")) + b"\r\n"
            # 짝수 번호는 어떤 서버처럼 FLAGS를 머리글 뒤에 붙인다
            pre, post = (f" FLAGS ({flags})", ")") if u % 2 else ("", f" FLAGS ({flags}))")
            out += [(f"{u} (UID {u}{pre} BODY[HEADER.FIELDS (MESSAGE-ID)] {{{len(head)}}}".encode(), head), post.encode()]
        return out

    def append(self, mailbox, flags, date_time, message):
        if self.srv.get("fail_append"):
            return "NO", [self.srv.get("reason", b"too big")]
        if self.srv.pop("drop_before", False):
            raise ConnectionResetError("reset")
        self.srv["appended"].append((mailbox, date_time, message))
        if self.srv.pop("drop_after", False):  # 받아 놓고 대답 전에 끊김
            raise TimeoutError("timed out")
        return "OK", [b"[APPENDUID 9 %d] (Success)" % len(self.srv["appended"])]

    def noop(self):
        return "OK", [None]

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

    def label_run(self, label="업무/네이버", **gmail):
        self.cfg["sources"] = [dict(self.cfg["sources"][0], label=label)]
        self.run_sync()
        srv = FakeServerMailbox.servers
        for n in (3, 4):
            srv["imap.naver.com"]["msgs"][n] = msg(n)
        srv["imap.gmail.com"].update(gmail)
        return self.run_sync(), srv["imap.gmail.com"].get("labels", {})

    def test_label_added_to_each_mail(self):
        r, labels = self.label_run()
        want = ["(" + mail._quote_mailbox("업무/네이버") + ")"]
        self.assertEqual((r.errors, r.copied, labels), ([], 2, {1: want, 2: want}))

    def test_no_label_by_default(self):
        self.assertEqual(self.label_run(label="")[1], {})

    def test_label_retried_when_mail_not_visible_yet(self):
        r, labels = self.label_run(late=True)
        self.assertEqual((r.errors, len(labels)), ([], 2))

    def test_label_failure_does_not_lose_or_repeat_mail(self):
        for exc in (imaplib.IMAP4.error("bad label"), imaplib.IMAP4.abort("closed"), OSError("x")):
            with self.subTest(exc):
                self.setUp_again()
                r, _ = self.label_run(fail_label=exc)
                self.assertEqual((r.copied, len(self.gmail)), (2, 2))
                self.assertIn("라벨", r.errors[0])
                self.assertEqual(self.run_sync().copied, 0)

    def setUp_again(self):
        self.tearDown()
        self.setUp()

    def test_result_has_id_and_time(self):
        SECRETS["src:nv"] = "wrong"
        r = {x.id: x for x in self.run_sync().results}
        self.assertTrue(r["nv"].error and r["nv"].at and r["dm"].at)

    def read_setup(self, mark=True):
        """네이버의 안 읽은 메일: 1은 모아메일이 넣지 않은 옛 메일, 3·4는 모아메일이 Gmail에 넣은 메일."""
        now = time.time()
        self.srv = FakeServerMailbox.servers["imap.naver.com"]
        self.srv.update(msgs={1: dated(1, now)}, dates={1: now})
        self.cfg["sources"] = [dict(self.cfg["sources"][0], mark_read=mark)]
        self.run_sync()
        for n in (3, 4):
            self.srv["msgs"][n], self.srv["dates"][n] = dated(n, now), now
        self.assertEqual(self.run_sync().copied, 2)
        self.google = FakeServerMailbox.servers["imap.gmail.com"]
        self.srv["writable"] = mark

    def test_mark_read_only_what_was_read_in_gmail(self):
        self.read_setup()
        self.assertEqual(self.srv["seen"], set())
        self.google["read"] = {1}  # 메일 3만 읽음
        r = self.run_sync()
        self.assertEqual((r.errors, r.results[0].marked, self.srv["seen"]), ([], 1, {3}))
        self.google["read"] = {1, 2}
        self.run_sync()
        self.assertEqual(self.srv["seen"], {3, 4})
        self.assertEqual(self.run_sync().results[0].marked, 0)

    def test_mark_read_off_by_default(self):
        self.read_setup(mark=False)  # 쓰기로 열면 가짜 서버가 막는다
        self.google["read"] = {1, 2}
        self.assertEqual(self.run_sync().errors, [])
        self.assertEqual(self.srv.get("seen", set()), set())

    def test_mark_read_ignores_sent_copy(self):
        self.read_setup()
        self.gmail.append(("Sent", None, dated(3, time.time())))  # 내가 Gmail에서 보낸 사본은 늘 읽음
        self.google["read"] = {3}
        self.run_sync()
        self.assertEqual(self.srv["seen"], set())

    def test_mark_read_never_touches_mail_we_did_not_copy(self):
        self.read_setup()
        self.gmail.append(("INBOX", None, dated(1, time.time())))
        self.google["read"] = {3}
        self.run_sync()
        self.assertEqual(self.srv["seen"], set())

    def test_mark_read_failure_does_not_lose_mail(self):
        self.read_setup()
        self.srv["msgs"][5], self.srv["dates"][5] = dated(5, time.time()), time.time()
        with mock.patch.object(mail.GmailImapDeliverer, "read_ids", side_effect=OSError("x")):
            r = self.run_sync()
        self.assertEqual(r.copied, 1)
        self.assertIn("읽음 표시", r.errors[0])
        self.assertEqual(self.run_sync().errors, [])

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


class UpdaterTest(unittest.TestCase):
    DATA = b"installer" * 1000

    def setUp(self):
        for f in os.listdir(TMP):
            os.remove(os.path.join(TMP, f))
        self.asset = {"name": "MoaMail-Setup-9.0.1.exe", "size": len(self.DATA),
                      "digest": "sha256:" + hashlib.sha256(self.DATA).hexdigest(),
                      "browser_download_url": updater.DOWNLOAD_PREFIX + "v9.0.1/MoaMail-Setup-9.0.1.exe"}
        self.info = {"tag_name": "v9.0.1", "assets": [self.asset]}
        self.data = self.DATA

        def fake_open(url, timeout):
            return io.BytesIO(json.dumps(self.info).encode() if url == updater.API_URL else self.data)
        p = mock.patch.object(updater, "_open", fake_open)
        p.start()
        self.addCleanup(p.stop)

    def test_newer_only(self):
        self.assertEqual(updater.check("1.10.0").version, "9.0.1")
        self.assertIsNone(updater.check("9.0.1"))
        self.assertIsNone(updater.check("10.0.0"))
        self.info["tag_name"] = "v9.0.1-beta"
        self.assertIsNone(updater.check("1.0.0"))
        self.info.update(tag_name="v9.0.1", assets=[])
        self.assertIsNone(updater.check("1.0.0"))

    def test_refuses_unverifiable_file(self):
        for bad in ({"digest": None}, {"size": 10 ** 10},
                    {"browser_download_url": "https://github.com/someone/else/releases/download/x.exe"}):
            with self.subTest(bad), self.assertRaises(updater.UpdateError):
                self.info["assets"] = [{**self.asset, **bad}]
                updater.check("1.0.0")

    def test_download_checks_hash(self):
        rel = updater.check("1.0.0")
        path = updater.download(rel)
        with open(path, "rb") as f:
            self.assertEqual(f.read(), self.DATA)
        updater.remove(path)
        self.assertFalse(os.path.exists(os.path.dirname(path)))
        for bad in (self.DATA[:-1] + b"X", self.DATA[:-1], self.DATA + b"X"):
            self.data = bad
            folder = tempfile.mkdtemp(dir=TMP)
            with mock.patch.object(tempfile, "mkdtemp", return_value=folder), \
                    self.assertRaises(updater.UpdateError):
                updater.download(rel)
            self.assertFalse(os.path.exists(folder))

    def test_install_command_and_retry_guard(self):
        rel = updater.check("1.0.0")
        self.assertFalse(updater.recently_tried(rel))
        with mock.patch.object(updater.subprocess, "Popen") as run:
            updater.install(updater.download(rel), rel, autostart=False)
        args = run.call_args.args[0]
        self.assertTrue(args[0].endswith("MoaMail-Setup-9.0.1.exe"))
        self.assertIn("/UPDATED=1", args)
        self.assertIn("/MERGETASKS=!autostart", args)
        # 설치가 안 된 채 다시 켜지면: 받은 파일은 지우고, 하루 동안 자동으로 다시 시도하지 않는다
        self.assertIsNone(updater.finish())
        self.assertFalse(os.path.exists(args[0]))
        self.assertTrue(updater.recently_tried(rel))
        # 새 버전으로 켜지면: 알릴 버전을 한 번만 돌려준다
        with mock.patch.object(updater, "VERSION", "9.0.1"):
            self.assertEqual(updater.finish(), "9.0.1")
            self.assertIsNone(updater.finish())


class AppUpdateTest(unittest.TestCase):
    """언제 업데이트를 확인하고 설치하는지."""

    def setUp(self):
        import queue
        from mailfetcher import app
        for f in os.listdir(TMP):
            os.remove(os.path.join(TMP, f))
        self.rel = updater.Release("9.0.1", "u", 1, "h")
        self.app_mod, t = app, app.TrayApp.__new__(app.TrayApp)
        t.icon, t.stop, t.ui_queue = mock.MagicMock(), threading.Event(), queue.Queue()
        t.settings_win, t.release, t.next_update_check, t.want_update = None, None, 0.0, False
        self.t = t
        self.m = {}
        for obj, name, val in ((app, "can_self_update", True), (app, "autostart_enabled", True),
                               (updater, "check", self.rel), (updater, "download", "path"), (updater, "install", None)):
            p = mock.patch.object(obj, name, return_value=val)
            self.m[name] = p.start()
            self.addCleanup(p.stop)

    def installed(self):
        return self.m["install"].called and self.t.stop.is_set() and self.t.ui_queue.get_nowait() == "quit"

    def test_auto_install_then_quit(self):
        self.t._update()
        self.assertTrue(self.installed())

    def test_store_version_never_checks(self):
        self.m["can_self_update"].return_value = False
        self.t._update(asked=True)
        self.m["check"].assert_not_called()

    def test_turned_off_only_when_asked(self):
        storage.save_config({**storage.DEFAULT_CONFIG, "auto_update": False})
        self.t._update()
        self.m["check"].assert_not_called()
        self.t._update(asked=True)
        self.assertTrue(self.installed())

    def test_once_a_day(self):
        self.m["check"].return_value = None
        self.t._update()
        self.t._update()
        self.assertEqual(self.m["check"].call_count, 1)

    def test_waits_while_settings_open(self):
        self.t.settings_win = object()
        self.t._update()
        self.m["install"].assert_not_called()
        self.t.settings_win = None
        self.t._update()
        self.assertTrue(self.installed())

    def test_failure_keeps_running(self):
        self.m["download"].side_effect = updater.UpdateError("해시가 다름")
        self.t._update()
        self.m["install"].assert_not_called()
        self.assertFalse(self.t.stop.is_set())


class LabelAndStatusTest(unittest.TestCase):
    def test_clean_label(self):
        for raw, want in (("  네이버 ", "네이버"), ("업무 / 네이버/", "업무/네이버"), ("\\Inbox", "Inbox"),
                          ("a\u200bb\n c", "ab c"), (" / ", ""), (None, "")):
            self.assertEqual(mail.clean_label(raw), want)

    def test_status_text(self):
        from mailfetcher.settings_ui import status_text
        at = time.mktime((2026, 12, 23, 20, 33, 0, 0, 0, -1))
        res = engine.SourceResult
        self.assertEqual(status_text({"enabled": False}, None), "사용 안 함")
        self.assertEqual(status_text({}, None), "아직 확인 전")
        self.assertEqual(status_text({}, res("a", at=at)), "20:33 정상")
        self.assertEqual(status_text({}, res("a", copied=2, at=at)), "20:33 새 메일 2통")
        self.assertEqual(status_text({}, res("a", copied=2, error="x", at=at)), "20:33 오류")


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
