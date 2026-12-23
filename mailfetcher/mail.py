"""IMAP으로 메일 읽기(네이버·다음)와 Gmail에 넣기(IMAP 앱 비밀번호 / Gmail API)."""
import base64
import email.parser
import email.utils
import hashlib
import imaplib
import io
import json
import re
import ssl
import time

from . import storage

GMAIL_IMAP_HOST = "imap.gmail.com"
GMAIL_API_SCOPES = [
    "https://www.googleapis.com/auth/gmail.insert",
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
]


def secure_context():
    """서버 인증서와 주소를 Windows 인증서 저장소로 확인하는 연결 설정.
    (imaplib 기본값은 인증서를 확인하지 않으므로 반드시 이것을 넘긴다.)"""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


CONNECT_TRIES = 3
RETRY_DELAY = 2  # 초


def open_imap(host, port, timeout):
    """IMAP 서버에 접속한다. 서버가 인사도 없이 끊으면(네이트에서 종종 발생) 잠시 뒤 다시 시도한다.
    인증서 오류는 다시 시도하지 않는다."""
    for attempt in range(1, CONNECT_TRIES + 1):
        try:
            return imaplib.IMAP4_SSL(host, int(port), ssl_context=secure_context(), timeout=timeout)
        except ssl.SSLCertVerificationError:
            raise
        except (imaplib.IMAP4.abort, ConnectionResetError, ssl.SSLEOFError):
            if attempt == CONNECT_TRIES:
                raise
            time.sleep(RETRY_DELAY)


# 복사할 때 섞여 들어오는 보이지 않는 문자(폭 없는 공백, BOM 등)
_INVISIBLE = "\u200b\u200c\u200d\u2060\ufeff"


def clean_secret(pw):
    """비밀번호 앞뒤의 공백과 보이지 않는 문자를 지운다 (네이버·다음 등)."""
    return (pw or "").strip().strip(_INVISIBLE).strip()


def clean_app_password(pw):
    """Gmail 앱 비밀번호: 띄어쓰기(특수 공백 포함)와 보이지 않는 문자를 모두 지운다."""
    return re.sub(r"\s+", "", (pw or "").translate({ord(c): None for c in _INVISIBLE}))


def check_gmail_app_password(pw):
    """Gmail 앱 비밀번호 형식 검사. 문제가 없으면 None, 있으면 한국어 안내 문장."""
    p = clean_app_password(pw)
    if not p:
        return None
    if not re.fullmatch(r"[A-Za-z]+", p):
        return "앱 비밀번호는 영문자만 들어갑니다. 숫자나 기호가 섞였는지 확인하세요."
    if len(p) != 16:
        return f"앱 비밀번호는 영문 16자리입니다. 지금 {len(p)}자입니다."
    return None


def clean_label(name):
    """Gmail 라벨 이름을 다듬는다. '업무/네이버'처럼 쓰면 하위 라벨이 된다."""
    name = re.sub(r"\s+", " ", (name or "").translate({ord(c): None for c in _INVISIBLE + "\\"}))
    return "/".join(p for p in (x.strip() for x in name.split("/")) if p)[:200].rstrip("/ ")


class MailError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 한국어 오류."""


class NeedLogin(MailError):
    pass


class DeliveryBlocked(MailError):
    """용량 초과·사용량 제한처럼 Gmail 계정 쪽 문제. 메일 탓이 아니므로 절대 건너뛰지 않는다."""


class DeliveryTemporary(MailError):
    """Gmail 서버의 일시적인 오류. 오래 기다린 뒤에도 같은 메일만 실패하면 건너뛴다."""


QUOTA_MESSAGE = ("Gmail 저장 공간이 가득 찼습니다. 공간을 비우면 이어서 가져옵니다. "
                 "그동안 온 메일은 원래 메일함에 그대로 있습니다.")


def append_error(data):
    """Gmail이 APPEND를 거절한 응답을 오류 종류로 나눈다."""
    text = " ".join(d.decode("utf-8", "replace") if isinstance(d, bytes) else str(d) for d in data or [])
    low = text.lower()
    if "quota" in low:
        return DeliveryBlocked(QUOTA_MESSAGE)
    if any(w in low for w in ("throttled", "bandwidth", "too many")):
        return DeliveryBlocked(f"Gmail 사용량 제한에 걸렸습니다. 잠시 뒤 다시 시도합니다. ({text})")
    if any(w in low for w in ("unavailable", "temporary", "try again", "system error",
                              "server error", "internal error")):
        return DeliveryTemporary(f"Gmail 서버에 일시적인 문제가 있습니다. 다시 시도합니다. ({text})")
    return MailError(f"Gmail에 넣지 못했습니다: {text}")


def api_error(status, text):
    """Gmail API 오류(HTTP 상태 코드)를 오류 종류로 나눈다."""
    if status == 401:
        return NeedLogin("Google 로그인이 만료되었습니다. 설정에서 다시 로그인해 주세요.")
    if status in (403, 429):
        if "storage" in text.lower():
            return DeliveryBlocked(QUOTA_MESSAGE)
        return DeliveryBlocked(f"Gmail이 요청을 막았습니다. 잠시 뒤 다시 시도합니다. ({text})")
    if status >= 500:
        return DeliveryTemporary(f"Gmail 서버에 일시적인 문제가 있습니다. 다시 시도합니다. ({text})")
    return MailError(f"Gmail에 넣지 못했습니다: {text}")


# ---------------------------------------------------------------- 메일 머리글

def _headers(raw):
    m = re.search(rb"\r?\n\r?\n", raw)
    return email.parser.BytesHeaderParser().parsebytes(raw[:m.end()] if m else raw)


def message_id(raw):
    return str(_headers(raw).get("Message-ID") or "").strip()


def message_key(raw):
    """같은 메일인지 알아보는 짧은 값(해시). 메일 내용은 이 값에서 되살릴 수 없다."""
    mid = message_id(raw)
    return hashlib.sha256(mid.encode("utf-8", "replace") if mid else raw).hexdigest()[:16]


def sent_time(raw):
    """머리글의 보낸 시각(epoch 초). 없거나 읽을 수 없으면 None."""
    try:
        return email.utils.parsedate_to_datetime(str(_headers(raw)["Date"])).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def friendly_error(exc):
    """IMAP/네트워크 예외를 한국어 설명으로 바꾼다."""
    if isinstance(exc, MailError):
        return str(exc)
    text = str(exc)
    low = text.lower()
    if isinstance(exc, ssl.SSLCertVerificationError):
        return ("서버 인증서를 확인할 수 없어 연결을 막았습니다. 서버 주소가 맞는지 확인하고, "
                "공용 와이파이라면 다른 네트워크에서 시도하세요. "
                f"({getattr(exc, 'verify_message', '') or text})")
    if "application-specific password required" in low:
        return ("Google 로그인 비밀번호가 아니라 '앱 비밀번호'(16자리)를 입력해야 합니다. "
                "myaccount.google.com/apppasswords 에서 만들 수 있습니다.")
    if isinstance(exc, imaplib.IMAP4.error) and (
        "auth" in low or "login" in low or "password" in low or "credentials" in low
    ):
        return f"로그인 실패: 아이디나 앱 비밀번호를 확인하세요. ({text})"
    if isinstance(exc, (TimeoutError,)) or "timed out" in low:
        return "서버 응답이 없습니다. 인터넷 연결을 확인하세요."
    if isinstance(exc, OSError):
        return f"서버에 연결할 수 없습니다. ({text})"
    return text or exc.__class__.__name__


def imap_utf7(name):
    """IMAP 폴더 이름 인코딩(수정 UTF-7). 한글 폴더 이름용."""
    out, buf = [], []

    def flush():
        if buf:
            b64 = base64.b64encode("".join(buf).encode("utf-16-be")).decode("ascii")
            out.append("&" + b64.rstrip("=").replace("/", ",") + "-")
            buf.clear()

    for ch in name:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return "".join(out)


def _quote_mailbox(name):
    enc = imap_utf7(name or "INBOX")
    return '"' + enc.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _batches(items, size):
    items = list(items)
    return [items[i:i + size] for i in range(0, len(items), size)]


def _fetch_many(conn, uids):
    """여러 메일의 (UID, 읽었는지, Message-ID 머리글)을 한 번에 읽는다. 읽음 상태는 바뀌지 않는다."""
    typ, data = conn.uid("FETCH", ",".join(u.decode() if isinstance(u, bytes) else str(u) for u in uids),
                         "(UID FLAGS BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
    if typ != "OK":
        raise MailError("메일 상태를 읽지 못했습니다.")
    out = []
    data = data or []
    for i, part in enumerate(data):
        if isinstance(part, tuple):
            # 서버에 따라 UID와 FLAGS가 머리글 뒤에 온다
            tail = data[i + 1] if i + 1 < len(data) and isinstance(data[i + 1], bytes) else b""
            meta = part[0] + b" " + tail
            m = re.search(rb"\bUID (\d+)", meta)
            if m:
                out.append((int(m.group(1)), b"\\seen" in meta.lower(), part[1]))
    return out


# ---------------------------------------------------------------- 가져올 메일함

class SourceMailbox:
    """네이버·다음 등 IMAP 메일함을 읽기 전용으로 연다. 원본 메일은 바꾸지 않는다."""

    def __init__(self, host, port, user, password, folder="INBOX", timeout=60):
        self.host, self.port = host, int(port or 993)
        self.user, self.password = user, password
        self.folder = folder or "INBOX"
        self.timeout = timeout
        self.conn = None
        self.uidvalidity = 0
        self.exists = 0

    def __enter__(self):
        self.open()
        return self

    def __exit__(self, *exc):
        self.close()

    def open(self):
        self.conn = open_imap(self.host, self.port, self.timeout)
        self.conn.login(self.user, self.password)
        typ, data = self.conn.select(_quote_mailbox(self.folder), readonly=True)
        if typ != "OK":
            raise MailError(f"'{self.folder}' 폴더를 열 수 없습니다.")
        try:
            self.exists = int(data[0])
        except (TypeError, ValueError, IndexError):
            self.exists = 0
        _, uv = self.conn.response("UIDVALIDITY")
        try:
            self.uidvalidity = int(uv[0])
        except (TypeError, ValueError, IndexError):
            self.uidvalidity = 0

    def close(self):
        if self.conn is not None:
            try:
                self.conn.logout()
            except Exception:
                pass
            self.conn = None

    def _search(self, criteria):
        typ, data = self.conn.uid("SEARCH", None, criteria)
        if typ != "OK":
            raise MailError("메일 목록을 읽지 못했습니다.")
        return sorted(int(x) for x in (data[0] or b"").split())

    def max_uid(self):
        if self.exists == 0:
            return 0
        uids = self._search("ALL")
        return uids[-1] if uids else 0

    def uids_after(self, last_uid):
        # "n:*"는 메일이 없으면 마지막 메일을 돌려주므로 한 번 더 거른다.
        return [u for u in self._search(f"UID {int(last_uid) + 1}:*") if u > last_uid]

    def first_uid_since(self, when):
        """그 시각(epoch 초)이 든 날의 전날부터 받은 메일 중 가장 작은 UID. 없으면 None."""
        uids = self._search(self._since(when))
        return uids[0] if uids else None

    @staticmethod
    def _since(when):
        t = time.gmtime(when - 86400)  # SINCE는 날짜 단위이고 시간대가 달라 하루 넉넉히 잡는다
        month = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
                 "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")[t.tm_mon - 1]
        return f"SINCE {t.tm_mday}-{month}-{t.tm_year}"

    def unread_ids(self, since, uids):
        """uids 가운데 그 시각 이후에 받은 안 읽은 메일의 {UID: Message-ID}. 번호가 없는 메일은 뺀다."""
        found, uids = {}, set(uids)
        unread = [u for u in self._search("UNSEEN " + self._since(since)) if u in uids]
        for part in _batches(unread, 100):
            for uid, _, head in _fetch_many(self.conn, part):
                mid = message_id(head)
                if mid:
                    found[uid] = mid
        return found

    def mark_seen(self, uids):
        """메일에 읽음 표시를 한다. 원본 메일함을 바꾸는 유일한 동작이며, 사용자가 켰을 때만 부른다."""
        typ, _ = self.conn.select(_quote_mailbox(self.folder), readonly=False)
        if typ != "OK":
            raise MailError(f"'{self.folder}' 폴더에 읽음 표시를 할 수 없습니다.")
        _, uv = self.conn.response("UIDVALIDITY")
        if self.uidvalidity and uv and uv[0] and int(uv[0]) != self.uidvalidity:
            return  # 그사이 번호 체계가 바뀌었으면 엉뚱한 메일을 건드리지 않는다
        for part in _batches(uids, 100):
            typ, _ = self.conn.uid("STORE", ",".join(map(str, part)), "+FLAGS.SILENT", "(\\Seen)")
            if typ != "OK":
                raise MailError("원래 메일함에 읽음 표시를 하지 못했습니다.")

    def fetch(self, uid):
        """(원본 바이트, 받은 시각) 또는 메일이 사라졌으면 None."""
        return self._fetch(uid, "BODY.PEEK[]")

    def fetch_head(self, uid):
        """본문 없이 (날짜 머리글, 받은 시각)만. 메일이 사라졌으면 None."""
        return self._fetch(uid, "BODY.PEEK[HEADER.FIELDS (DATE)]")

    def _fetch(self, uid, what):
        typ, data = self.conn.uid("FETCH", str(uid), f"(INTERNALDATE {what})")
        if typ != "OK":
            raise MailError(f"메일(UID {uid})을 읽지 못했습니다.")
        raw, when = None, None
        for part in data or []:
            meta = part[0] if isinstance(part, tuple) else part
            if isinstance(part, tuple) and raw is None:
                raw = part[1]
            if when is None and isinstance(meta, bytes) and b"INTERNALDATE" in meta:
                when = imaplib.Internaldate2tuple(meta)
        if raw is None:
            return None
        return raw, when


# ---------------------------------------------------------------- Gmail에 넣기

def _searchable(mid):
    """Gmail 검색식에 그대로 넣어도 안전한 Message-ID인지."""
    return bool(re.fullmatch(r"[!-~]+", mid)) and not re.search(r'["\\{}()]', mid)


class GmailImapDeliverer:
    """Gmail 앱 비밀번호로 IMAP 접속해 받은편지함에 넣는다(읽지 않음 상태)."""

    def __init__(self, email, password, timeout=120):
        self.email = email
        self.password = clean_app_password(password)
        self.timeout = timeout
        self.conn = None
        self._inbox_open = False  # 라벨을 붙이려고 받은편지함을 열어 두었는지

    def open(self):
        self.conn = open_imap(GMAIL_IMAP_HOST, 993, self.timeout)
        self.conn.login(self.email, self.password)

    def deliver(self, raw, when, label=""):
        """받은편지함에 넣는다. 메일은 들어갔는데 라벨만 못 붙였으면 예외 대신 그 이유를 돌려준다."""
        typ, data = self.conn.append("INBOX", None, when, raw)
        if typ != "OK":
            raise append_error(data)
        if not label:
            return None
        try:
            return self._add_label(data, label)
        except (imaplib.IMAP4.error, OSError) as exc:
            return str(exc)  # 여기서 예외를 내면 이미 들어간 메일을 다시 넣게 된다

    def _add_label(self, append_data, label):
        m = re.search(rb"APPENDUID \d+ (\d+)", b" ".join(x for x in append_data or [] if isinstance(x, bytes)))
        if not m:
            return "Gmail이 메일 번호를 알려 주지 않았습니다."
        if not self._inbox_open:
            if self.conn.select("INBOX")[0] != "OK":
                return "받은편지함을 열지 못했습니다."
            self._inbox_open = True
        for _ in range(2):
            # 없는 라벨은 Gmail이 만들어 준다. 읽지 않음 상태는 바뀌지 않는다
            typ, data = self.conn.uid("STORE", m.group(1).decode(), "+X-GM-LABELS", f"({_quote_mailbox(label)})")
            if typ != "OK":
                return " ".join(x.decode("utf-8", "replace") for x in data or [] if isinstance(x, bytes)) or typ
            if data and data[0]:
                return None
            self.conn.noop()  # 방금 넣은 메일이 아직 안 보이면 목록을 새로 받고 한 번 더
        return "방금 넣은 메일을 찾지 못했습니다."

    def contains(self, raw):
        """이 메일이 Gmail 전체보관함(못 찾으면 받은편지함)에 이미 있으면 True."""
        mid = message_id(raw)
        if not _searchable(mid) or not self._select_all():
            return False  # 번호가 없거나 검색할 수 없는 모양
        return bool(self._gmail_search(f"rfc822msgid:{mid}"))

    def read_ids(self, mids):
        """Message-ID 가운데 Gmail에서 읽은 것만 돌려준다."""
        mids = [m for m in mids if _searchable(m)]
        if not mids or not self._select_all():
            return set()
        read = set()
        for part in _batches(mids, 15):
            hits = self._states(part, "is:read ")
            if hits:
                # 내가 Gmail에서 보낸 메일이면 보낸 메일(늘 읽음)도 함께 찾아지므로, 모두 읽었을 때만 인정한다
                states = self._states(sorted({m for m, _ in hits}), "")
                read |= {m for m, _ in states} - {m for m, seen in states if not seen}
        return read & set(mids)

    def _states(self, mids, prefix):
        # Gmail 웹에서 되는 {a b} 식은 IMAP에서 두 개 이상이면 아무것도 찾지 못한다. OR로 써야 한다
        uids = self._gmail_search(prefix + "(" + " OR ".join("rfc822msgid:" + m for m in mids) + ")")
        return [(message_id(head), seen) for part in _batches(uids, 100)
                for _, seen, head in _fetch_many(self.conn, part)]

    def _gmail_search(self, query):
        typ, data = self.conn.uid("SEARCH", None, "X-GM-RAW", f'"{query}"')
        return (data[0] or b"").split() if typ == "OK" and data else []

    def _select_all(self):
        """전체보관함(못 찾으면 받은편지함)을 읽기 전용으로 연다."""
        self._inbox_open = False
        box = '"INBOX"'
        typ, data = self.conn.list()
        for line in (data or []) if typ == "OK" else []:
            m = re.match(rb'\(([^)]*)\) (?:"[^"]*"|NIL) (.+)$', line) if isinstance(line, bytes) else None
            if m and b"\\all" in m.group(1).lower().split():
                box = m.group(2).decode("ascii", "replace")
        return self.conn.select(box, readonly=True)[0] == "OK"

    def close(self):
        if self.conn is not None:
            try:
                self.conn.logout()
            except Exception:
                pass
            self.conn = None


def _load_api_creds(dest_id):
    from google.oauth2.credentials import Credentials
    from google.auth.transport.requests import Request

    token = storage.get_secret("token", dest_id)
    if not token:
        raise NeedLogin("Google 로그인이 필요합니다. 설정에서 'Google 로그인'을 눌러 주세요.")
    creds = Credentials.from_authorized_user_info(json.loads(token), GMAIL_API_SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as exc:
                raise NeedLogin(f"Google 로그인이 만료되었습니다. 설정에서 다시 로그인해 주세요. ({exc})")
            storage.set_secret("token", dest_id, creds.to_json())
        else:
            raise NeedLogin("Google 로그인이 만료되었습니다. 설정에서 다시 로그인해 주세요.")
    return creds


def _email_from_id_token(id_token):
    try:
        payload = id_token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload)).get("email", "")
    except Exception:
        return ""


def google_login(dest_id, client_file):
    """브라우저로 Google 로그인. 로그인한 Gmail 주소를 돌려준다."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(client_file, GMAIL_API_SCOPES)
    creds = flow.run_local_server(
        port=0,
        open_browser=True,
        authorization_prompt_message="",
        success_message="로그인되었습니다. 이 창을 닫고 '모아메일'로 돌아가세요.",
    )
    storage.set_secret("token", dest_id, creds.to_json())
    return _email_from_id_token(getattr(creds, "id_token", "") or "")


class GmailApiDeliverer:
    """Gmail API(messages.import)로 받은편지함에 넣는다. Gmail 스팸 검사를 거친다."""

    def __init__(self, dest_id):
        self.dest_id = dest_id
        self.service = None

    def open(self):
        from googleapiclient.discovery import build

        creds = _load_api_creds(self.dest_id)
        self.service = build("gmail", "v1", credentials=creds, cache_discovery=False)

    def deliver(self, raw, when, label=""):
        """받은편지함에 넣는다. 메일을 넣기만 하는 권한이라 라벨은 붙이지 않는다."""
        import httplib2
        from google.auth.exceptions import GoogleAuthError, RefreshError
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaIoBaseUpload

        media = MediaIoBaseUpload(
            io.BytesIO(raw), mimetype="message/rfc822", resumable=len(raw) > 5 * 1024 * 1024
        )
        try:
            self.service.users().messages().import_(
                userId="me",
                body={"labelIds": ["INBOX", "UNREAD"]},
                media_body=media,
                internalDateSource="dateHeader",
                neverMarkSpam=False,
                processForCalendar=False,
            ).execute()
        except HttpError as exc:
            raise api_error(int(exc.resp.status), str(exc)) from exc
        except RefreshError as exc:
            raise NeedLogin("Google 로그인이 만료되었습니다. 설정에서 다시 로그인해 주세요.") from exc
        except (GoogleAuthError, httplib2.HttpLib2Error) as exc:
            raise ConnectionError(str(exc)) from exc

    def contains(self, raw):
        return False  # 메일을 넣기만 하는 권한이라 Gmail을 검색할 수 없다

    def close(self):
        self.service = None


def make_deliverer(dest):
    if dest.get("type") == "api":
        return GmailApiDeliverer(dest["id"])
    pw = storage.get_secret("dst", dest["id"])
    if not pw:
        raise MailError(f"'{dest.get('name')}'의 앱 비밀번호가 없습니다. 설정에서 입력해 주세요.")
    return GmailImapDeliverer(dest["email"], pw)


def test_source(host, port, user, password, folder):
    with SourceMailbox(host, port, user, password, folder, timeout=30) as mb:
        return mb.exists


def test_destination(dest, password=None):
    if dest.get("type") == "api":
        d = GmailApiDeliverer(dest["id"])
    else:
        d = GmailImapDeliverer(dest["email"], password or storage.get_secret("dst", dest["id"]) or "")
    d.open()
    d.close()

