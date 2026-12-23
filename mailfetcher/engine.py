"""한 번의 동기화: 각 메일 계정의 새 메일을 지정된 Gmail로 복사한다."""
import imaplib
import logging
import threading
import time
from dataclasses import dataclass, field

from . import mail, storage

log = logging.getLogger("mailfetcher")

MAX_FAILS = 3  # Gmail이 같은 메일을 이 횟수만큼 거절하면 건너뛴다
MAX_TEMP_FAILS = 144  # Gmail 서버 오류는 훨씬 오래 기다린다(10분 간격이면 하루)
SEEN_LIMIT = 500  # 중복을 거르고 읽음 표시를 맞추려고 기억하는 최근 메일 수
RECOVER_MARGIN = 3600  # 마지막 확인 시각보다 이만큼 앞부터 다시 살핀다(시계 차이 대비)
READ_DAYS = 30  # 읽음 표시를 맞추는 기간. 이보다 오래된 메일은 보지 않는다
LATE_MARGIN = 2 * 86400  # 보낸 시각이 이보다 더 오래되면 옛 메일로 본다


@dataclass
class SourceResult:
    name: str
    copied: int = 0
    marked: int = 0
    id: str = ""
    at: float = 0.0  # 확인을 마친 시각
    error: str = ""


@dataclass
class SyncReport:
    results: list = field(default_factory=list)

    @property
    def copied(self):
        return sum(r.copied for r in self.results)

    @property
    def errors(self):
        return [f"{r.name}: {r.error}" for r in self.results if r.error]


class SyncEngine:
    def __init__(self, source_factory=mail.SourceMailbox, deliverer_factory=mail.make_deliverer):
        self._lock = threading.Lock()
        self.source_factory = source_factory
        self.deliverer_factory = deliverer_factory

    def run_once(self, cfg, stop_event=None):
        with self._lock:
            return self._run(cfg, stop_event)

    def _run(self, cfg, stop_event):
        report = SyncReport()
        dests = {d["id"]: d for d in cfg.get("destinations", [])}
        deliverers = {}
        state = storage.load_state()
        try:
            for src in cfg.get("sources", []):
                if stop_event is not None and stop_event.is_set():
                    break
                if not src.get("enabled", True):
                    continue
                res = SourceResult(src.get("name") or src.get("user", "?"), id=src.get("id", ""))
                report.results.append(res)
                try:
                    self._sync_source(src, dests, deliverers, state, res, stop_event)
                except Exception as exc:  # 한 계정이 실패해도 다음 계정은 계속
                    res.error = mail.friendly_error(exc)
                    log.warning("[%s] 오류: %s", res.name, res.error)
                res.at = time.time()
                if res.copied:
                    log.info("[%s] 새 메일 %d통 복사", res.name, res.copied)
                if res.marked:
                    log.info("[%s] Gmail에서 읽은 메일 %d통에 읽음 표시", res.name, res.marked)
        finally:
            for d in deliverers.values():
                d.close()
        return report

    def _get_deliverer(self, dest, deliverers):
        d = deliverers.get(dest["id"])
        if d is None:
            d = self.deliverer_factory(dest)
            try:
                d.open()
            except Exception:
                d.close()
                raise
            deliverers[dest["id"]] = d
        return d

    def _sync_source(self, src, dests, deliverers, state, res, stop_event):
        dest = dests.get(src.get("dest_id"))
        if dest is None:
            raise mail.MailError("보낼 Gmail 계정이 지정되지 않았습니다.")
        password = storage.get_secret("src", src["id"])
        if not password:
            raise mail.MailError("앱 비밀번호가 없습니다. 설정에서 입력해 주세요.")

        started = time.time()
        with self.source_factory(
            src["host"], src.get("port", 993), src["user"], password, src.get("folder") or "INBOX"
        ) as mb:
            st = state.get(src["id"])
            if st is None:
                last = 0 if src.get("initial") == "all" else mb.max_uid()
                st = {"uidvalidity": mb.uidvalidity, "last_uid": last, "fails": {}}
                state[src["id"]] = st
                storage.save_state(state)
            elif st.get("uidvalidity") != mb.uidvalidity:
                self._renumber(mb, st, res)
                storage.save_state(state)

            for uid in mb.uids_after(st["last_uid"]):
                if stop_event is not None and stop_event.is_set():
                    return
                recovering = uid <= st.get("recover_to", 0)
                if not (recovering and self._is_old(mb, uid, st["recover_from"])):
                    item = mb.fetch(uid)
                    if item is not None and not (
                            recovering and mail.message_key(item[0]) in st.get("seen", [])):
                        self._copy(uid, item, dest, deliverers, state, st, res, src.get("label", ""))
                st["last_uid"] = uid
                storage.save_state(state)

            st["checked_at"] = started
            st.pop("recover_from", None)
            st.pop("recover_to", None)
            storage.save_state(state)

            if src.get("mark_read") and dest.get("type") != "api":
                try:
                    self._mark_read(mb, dest, deliverers, st, res)
                except Exception as exc:  # 메일은 이미 다 가져왔으니 다음에 다시 맞추면 된다
                    broken = deliverers.pop(dest["id"], None)
                    if broken is not None:
                        broken.close()
                    res.error = res.error or f"읽음 표시를 맞추지 못했습니다. {mail.friendly_error(exc)}"
                    log.warning("[%s] 읽음 표시 오류: %s", res.name, mail.friendly_error(exc))

    def _mark_read(self, mb, dest, deliverers, st, res):
        """모아메일이 넣은 최근 메일 가운데 Gmail에서 읽은 것을 원래 메일함에도 읽음으로 표시한다."""
        if not st.get("copied"):
            return
        unread = mb.unread_ids(time.time() - READ_DAYS * 86400, st["copied"])
        if not unread:
            return
        read = self._get_deliverer(dest, deliverers).read_ids(sorted(set(unread.values())))
        uids = [uid for uid, mid in unread.items() if mid in read]
        if uids:
            mb.mark_seen(uids)
            res.marked = len(uids)

    @staticmethod
    def _renumber(mb, st, res):
        """메일함 번호 체계가 바뀌었을 때: 마지막 확인 뒤에 온 메일만 다시 살피도록 위치를 정한다."""
        last = top = mb.max_uid()
        since = st.get("checked_at")
        if since is not None:
            since -= RECOVER_MARGIN
            try:
                first = mb.first_uid_since(since)
            except imaplib.IMAP4.abort:
                raise
            except (mail.MailError, imaplib.IMAP4.error):
                since = None  # 날짜로 찾지 못하는 서버
            else:
                if first is not None:
                    last = first - 1
        st.update(uidvalidity=mb.uidvalidity, last_uid=last, fails={}, copied=[])
        if since is None:
            log.warning("[%s] 메일함 번호 체계가 바뀌어 지금부터 다시 시작합니다.", res.name)
        else:
            st.update(recover_from=since, recover_to=top)
            log.warning("[%s] 메일함 번호 체계가 바뀌어 마지막 확인 뒤에 온 메일을 다시 찾습니다.", res.name)

    @staticmethod
    def _is_old(mb, uid, since):
        """마지막 확인 전에 온 메일인지. 서버가 받은 시각을 새로 매겼을 수 있어 보낸 시각도 본다."""
        head = mb.fetch_head(uid)
        if head is None:
            return True
        raw, when = head
        if when is not None and time.mktime(when) < since:
            return True
        sent = mail.sent_time(raw)
        return sent is not None and sent < since - LATE_MARGIN

    def _copy(self, uid, item, dest, deliverers, state, st, res, label=""):
        """메일 한 통을 넣는다. 나중에 다시 시도해야 하면 예외를 내고, 건너뛸 메일이면 그냥 돌아온다."""
        raw, when = item
        key = mail.message_key(raw)
        # Gmail 연결·로그인 실패는 메일 탓이 아니므로 횟수를 세지 않고 그대로 알린다
        deliverer = self._get_deliverer(dest, deliverers)
        try:
            # 지난번에 넣다가 결과를 듣지 못한 메일이면 이미 들어갔는지 먼저 확인한다
            if st.get("pending") == key and deliverer.contains(raw):
                log.info("[%s] 이미 Gmail에 있는 메일이라 다시 넣지 않습니다.", res.name)
            else:
                st["pending"] = key
                storage.save_state(state)
                problem = deliverer.deliver(raw, when, label)
                res.copied += 1
                if problem:
                    log.warning("[%s] 라벨 '%s'을(를) 붙이지 못했습니다: %s", res.name, label, problem)
                    res.error = f"메일은 가져왔지만 Gmail 라벨 '{label}'을(를) 붙이지 못했습니다."
        except Exception as exc:
            deliverers.pop(dest["id"], None)  # 다음엔 새로 연결
            deliverer.close()
            if isinstance(exc, (OSError, imaplib.IMAP4.abort)):
                raise  # 들어갔는지 알 수 없으니 pending을 남겨 둔다
            if not isinstance(exc, mail.DeliveryTemporary):
                st.pop("pending", None)  # Gmail이 분명히 거절했다
            if isinstance(exc, (mail.NeedLogin, mail.DeliveryBlocked)):
                storage.save_state(state)
                raise
            temporary = isinstance(exc, mail.DeliveryTemporary)
            fails = st.setdefault("fails", {})
            name, limit = (f"t{uid}", MAX_TEMP_FAILS) if temporary else (str(uid), MAX_FAILS)
            n = fails[name] = fails.get(name, 0) + 1
            storage.save_state(state)
            if n < limit:
                raise
            log.error("[%s] 메일(UID %s)을 %d번 넣지 못해 건너뜁니다: %s",
                      res.name, uid, n, mail.friendly_error(exc))
            res.error = "메일 1통을 넣지 못해 건너뛰었습니다. 기록을 확인하세요."
        else:
            st["seen"] = (st.get("seen", []) + [key])[-SEEN_LIMIT:]
            st["copied"] = (st.get("copied", []) + [uid])[-SEEN_LIMIT:]
        st.pop("pending", None)
        for name in (str(uid), f"t{uid}"):
            st.get("fails", {}).pop(name, None)
