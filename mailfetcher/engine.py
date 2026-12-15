"""한 번의 동기화: 각 메일 계정의 새 메일을 지정된 Gmail로 복사한다."""
import imaplib
import logging
import threading
from dataclasses import dataclass, field

from . import mail, storage

log = logging.getLogger("mailfetcher")

MAX_FAILS = 3  # 같은 메일이 이 횟수만큼 연속 실패하면 건너뛴다


@dataclass
class SourceResult:
    name: str
    copied: int = 0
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
                res = SourceResult(src.get("name") or src.get("user", "?"))
                report.results.append(res)
                try:
                    self._sync_source(src, dests, deliverers, state, res, stop_event)
                except Exception as exc:  # 한 계정이 실패해도 다음 계정은 계속
                    res.error = mail.friendly_error(exc)
                    log.warning("[%s] 오류: %s", res.name, res.error)
                if res.copied:
                    log.info("[%s] 새 메일 %d통 복사", res.name, res.copied)
        finally:
            for d in deliverers.values():
                d.close()
        return report

    def _get_deliverer(self, dest, deliverers):
        d = deliverers.get(dest["id"])
        if d is None:
            d = self.deliverer_factory(dest)
            d.open()
            deliverers[dest["id"]] = d
        return d

    def _sync_source(self, src, dests, deliverers, state, res, stop_event):
        dest = dests.get(src.get("dest_id"))
        if dest is None:
            raise mail.MailError("보낼 Gmail 계정이 지정되지 않았습니다.")
        password = storage.get_secret("src", src["id"])
        if not password:
            raise mail.MailError("앱 비밀번호가 없습니다. 설정에서 입력해 주세요.")

        with self.source_factory(
            src["host"], src.get("port", 993), src["user"], password, src.get("folder") or "INBOX"
        ) as mb:
            st = state.get(src["id"])
            if st is None or st.get("uidvalidity") != mb.uidvalidity:
                if st is None and src.get("initial") == "all":
                    last = 0
                else:
                    last = mb.max_uid()
                if st is not None:
                    log.warning("[%s] 메일함 번호 체계가 바뀌어 지금부터 다시 시작합니다.", res.name)
                st = {"uidvalidity": mb.uidvalidity, "last_uid": last, "fails": {}}
                state[src["id"]] = st
                storage.save_state(state)

            for uid in mb.uids_after(st["last_uid"]):
                if stop_event is not None and stop_event.is_set():
                    break
                item = mb.fetch(uid)
                if item is not None:
                    raw, when = item
                    try:
                        self._get_deliverer(dest, deliverers).deliver(raw, when)
                    except Exception as exc:
                        broken = deliverers.pop(dest["id"], None)  # 다음엔 새로 연결
                        if broken is not None:
                            broken.close()
                        if isinstance(exc, (mail.NeedLogin, OSError, imaplib.IMAP4.abort)):
                            raise  # 로그인·네트워크 문제는 메일 탓이 아니니 다음에 다시 시도
                        fails = st.setdefault("fails", {})
                        n = fails.get(str(uid), 0) + 1
                        fails[str(uid)] = n
                        storage.save_state(state)
                        if n < MAX_FAILS:
                            raise
                        log.error("[%s] 메일(UID %s)을 %d번 넣지 못해 건너뜁니다: %s",
                                  res.name, uid, n, mail.friendly_error(exc))
                        res.error = "메일 1통을 넣지 못해 건너뛰었습니다. 기록을 확인하세요."
                    else:
                        res.copied += 1
                st["last_uid"] = uid
                st.get("fails", {}).pop(str(uid), None)
                storage.save_state(state)
