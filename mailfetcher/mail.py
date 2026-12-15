"""IMAP으로 메일 읽기(네이버·다음)와 Gmail에 넣기(IMAP 앱 비밀번호 / Gmail API)."""
import base64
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


class MailError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 한국어 오류."""


class NeedLogin(MailError):
    pass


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

    def fetch(self, uid):
        """(원본 바이트, 받은 시각) 또는 메일이 사라졌으면 None."""
        typ, data = self.conn.uid("FETCH", str(uid), "(INTERNALDATE BODY.PEEK[])")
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

class GmailImapDeliverer:
    """Gmail 앱 비밀번호로 IMAP 접속해 받은편지함에 넣는다(읽지 않음 상태)."""

    def __init__(self, email, password, timeout=120):
        self.email = email
        self.password = clean_app_password(password)
        self.timeout = timeout
        self.conn = None

    def open(self):
        self.conn = open_imap(GMAIL_IMAP_HOST, 993, self.timeout)
        self.conn.login(self.email, self.password)

    def deliver(self, raw, when):
        typ, data = self.conn.append("INBOX", None, when, raw)
        if typ != "OK":
            raise MailError(f"Gmail에 넣지 못했습니다: {data}")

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

    def deliver(self, raw, when):
        from googleapiclient.http import MediaIoBaseUpload

        media = MediaIoBaseUpload(
            io.BytesIO(raw), mimetype="message/rfc822", resumable=len(raw) > 5 * 1024 * 1024
        )
        self.service.users().messages().import_(
            userId="me",
            body={"labelIds": ["INBOX", "UNREAD"]},
            media_body=media,
            internalDateSource="dateHeader",
            neverMarkSpam=False,
            processForCalendar=False,
        ).execute()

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

