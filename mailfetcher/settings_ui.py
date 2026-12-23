"""설정 창(tkinter): 받을 Gmail 계정, 가져올 메일 계정, 확인 간격."""
import logging
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import APP_NAME, mail, storage

PAD = {"padx": 6, "pady": 4}
log = logging.getLogger("mailfetcher")


def _run_bg(widget, work, done):
    """work()를 백그라운드에서 실행하고, 끝나면 화면 스레드에서 done(결과, 오류)."""
    def target():
        try:
            result, err = work(), None
        except Exception as exc:
            result, err = None, exc
            log.warning("연결 테스트/로그인 실패: %s", exc)
        widget.after(0, lambda: done(result, err))
    threading.Thread(target=target, daemon=True).start()


class _Dialog(tk.Toplevel):
    def __init__(self, parent, title):
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.transient(parent)
        self.result = None
        self.body = ttk.Frame(self, padding=12)
        self.body.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self.destroy)

    def show(self):
        self.grab_set()
        self.focus_force()
        self.wait_window()
        return self.result

    def row(self, r, label, widget, hint=None):
        ttk.Label(self.body, text=label).grid(row=r, column=0, sticky="w", **PAD)
        widget.grid(row=r, column=1, sticky="we", **PAD)
        if hint:
            ttk.Label(self.body, text=hint, foreground="#666").grid(
                row=r + 1, column=1, sticky="w", padx=6)


class DestinationDialog(_Dialog):
    """받을 Gmail 계정 추가·수정."""

    def __init__(self, parent, dest=None):
        super().__init__(parent, "받을 Gmail 계정")
        self.is_new = dest is None
        self.dest = dict(dest or {"id": storage.new_id(), "type": "imap", "name": "개인 Gmail"})
        b = self.body
        self.v_name = tk.StringVar(value=self.dest.get("name", ""))
        self.v_email = tk.StringVar(value=self.dest.get("email", ""))
        self.v_type = tk.StringVar(value=self.dest.get("type", "imap"))
        self.v_pw = tk.StringVar()
        self.v_client = tk.StringVar(value=self.dest.get("client_file", ""))

        self.row(0, "이름", ttk.Entry(b, textvariable=self.v_name, width=40))
        self.row(1, "Gmail 주소", ttk.Entry(b, textvariable=self.v_email, width=40))

        tf = ttk.Frame(b)
        ttk.Radiobutton(tf, text="앱 비밀번호 (개인 Gmail 권장)", value="imap",
                        variable=self.v_type, command=self._switch).pack(anchor="w")
        ttk.Radiobutton(tf, text="Google 로그인 (업무 계정에서 앱 비밀번호가 막힌 경우)",
                        value="api", variable=self.v_type, command=self._switch).pack(anchor="w")
        self.row(2, "연결 방식", tf)

        self.f_imap = ttk.Frame(b)
        has_pw = not self.is_new and storage.get_secret("dst", self.dest["id"])
        ttk.Entry(self.f_imap, textvariable=self.v_pw, show="•", width=40).pack(anchor="w")
        self.pw_hint = ("저장된 비밀번호가 있습니다. 바꿀 때만 입력하세요.\n"
                        "칸을 비워 두고 연결 테스트를 누르면 저장된 비밀번호로 시험합니다." if has_pw else
                        "myaccount.google.com/apppasswords 에서 만든 영문 16자리")
        self.l_pwcheck = ttk.Label(self.f_imap, foreground="#666", text=self.pw_hint, justify="left")
        self.l_pwcheck.pack(anchor="w")
        self.v_pw.trace_add("write", lambda *_: self._check_pw())

        self.f_api = ttk.Frame(b)
        cf = ttk.Frame(self.f_api)
        ttk.Entry(cf, textvariable=self.v_client, width=31).pack(side="left")
        ttk.Button(cf, text="찾아보기", command=self._pick_client).pack(side="left", padx=4)
        cf.pack(anchor="w")
        ttk.Label(self.f_api, foreground="#666",
                  text="Google Cloud에서 받은 OAuth 클라이언트 파일(.json)").pack(anchor="w")
        lf = ttk.Frame(self.f_api)
        ttk.Button(lf, text="Google 로그인", command=self._login).pack(side="left")
        self.l_login = ttk.Label(lf, text="")
        self.l_login.pack(side="left", padx=6)
        lf.pack(anchor="w", pady=4)

        self.l_pwrow = ttk.Label(b, text="앱 비밀번호")
        self.l_apirow = ttk.Label(b, text="Google 로그인")

        bf = ttk.Frame(b)
        ttk.Button(bf, text="연결 테스트", command=self._test).pack(side="left")
        if storage.guide_path():
            ttk.Button(bf, text="도움말", command=storage.open_guide).pack(side="left", padx=4)
        ttk.Button(bf, text="취소", command=self.destroy).pack(side="right")
        ttk.Button(bf, text="확인", command=self._ok).pack(side="right", padx=4)
        bf.grid(row=10, column=0, columnspan=2, sticky="we", pady=(12, 0))
        self.l_status = ttk.Label(b, text="", wraplength=520, justify="left")
        self.l_status.grid(row=11, column=0, columnspan=2, sticky="w", pady=(6, 0))
        self._switch()
        self._refresh_login_label()

    def _switch(self):
        api = self.v_type.get() == "api"
        for w in (self.l_pwrow, self.f_imap, self.l_apirow, self.f_api):
            w.grid_forget()
        if api:
            self.l_apirow.grid(row=3, column=0, sticky="nw", **PAD)
            self.f_api.grid(row=3, column=1, sticky="we", **PAD)
        else:
            self.l_pwrow.grid(row=3, column=0, sticky="nw", **PAD)
            self.f_imap.grid(row=3, column=1, sticky="we", **PAD)

    def _check_pw(self):
        """앱 비밀번호를 입력하는 즉시 형식을 검사해 칸 아래에 보여 준다. 문제가 있으면 안내 문장."""
        raw = self.v_pw.get()
        if not raw.strip():
            self.l_pwcheck.config(text=self.pw_hint, foreground="#666")
            return None
        problem = mail.check_gmail_app_password(raw)
        if problem:
            self.l_pwcheck.config(text=problem, foreground="#b00020")
        else:
            self.l_pwcheck.config(text="✓ 영문 16자리 형식이 맞습니다.", foreground="#1a7f37")
        return problem

    def _refresh_login_label(self):
        ok = storage.get_secret("token", self.dest["id"])
        self.l_login.config(text="로그인됨" if ok else "로그인 안 됨",
                            foreground="#1a7f37" if ok else "#b00020")

    def _pick_client(self):
        p = filedialog.askopenfilename(parent=self, title="OAuth 클라이언트 파일",
                                       filetypes=[("JSON", "*.json")])
        if p:
            self.v_client.set(p)

    def _login(self):
        client = self.v_client.get().strip()
        if not client:
            messagebox.showwarning(APP_NAME, "OAuth 클라이언트 파일을 먼저 고르세요.", parent=self)
            return
        self.l_status.config(text="브라우저에서 Google 로그인을 마쳐 주세요…")

        def done(email, err):
            self._refresh_login_label()
            if err:
                self.l_status.config(text=f"로그인 실패: {err}")
                return
            want = self.v_email.get().strip().lower()
            if email and want and email.lower() != want:
                self.l_status.config(
                    text=f"주의: {email} 계정으로 로그인되었습니다. 입력한 주소({want})와 다릅니다.")
            else:
                if email and not want:
                    self.v_email.set(email)
                self.l_status.config(text=f"로그인되었습니다. ({email or '주소 확인 불가'})")
        _run_bg(self, lambda: mail.google_login(self.dest["id"], client), done)

    def _collect(self):
        d = dict(self.dest)
        d["name"] = self.v_name.get().strip() or "Gmail"
        d["email"] = self.v_email.get().strip()
        d["type"] = self.v_type.get()
        d["client_file"] = self.v_client.get().strip()
        return d

    def _test(self):
        d = self._collect()
        if not d["email"]:
            self.l_status.config(text="Gmail 주소를 입력하세요.")
            return
        pw = mail.clean_app_password(self.v_pw.get()) or None
        if d["type"] == "imap" and pw and self._check_pw():
            self.l_status.config(text="앱 비밀번호 형식이 맞지 않습니다. 칸 아래 안내를 확인하세요.")
            return
        self.l_status.config(text="연결하는 중…" if pw or d["type"] != "imap" else "저장된 비밀번호로 연결하는 중…")
        _run_bg(self, lambda: mail.test_destination(d, pw),
                lambda _r, err: self.l_status.config(
                    text=f"실패: {mail.friendly_error(err)}" if err else "성공: Gmail에 연결되었습니다."))

    def _ok(self):
        d = self._collect()
        if not d["email"] or "@" not in d["email"]:
            messagebox.showwarning(APP_NAME, "Gmail 주소를 정확히 입력하세요.", parent=self)
            return
        pw = mail.clean_app_password(self.v_pw.get())
        if d["type"] == "imap":
            if pw and self._check_pw():
                messagebox.showwarning(APP_NAME, self._check_pw(), parent=self)
                return
            if pw:
                storage.set_secret("dst", d["id"], pw)
            elif not storage.get_secret("dst", d["id"]):
                messagebox.showwarning(APP_NAME, "앱 비밀번호를 입력하세요.", parent=self)
                return
        self.result = d
        self.destroy()


class SourceDialog(_Dialog):
    """가져올 메일 계정(네이버·다음 등) 추가·수정."""

    def __init__(self, parent, src, destinations):
        super().__init__(parent, "가져올 메일 계정")
        self.is_new = src is None
        self.src = dict(src or {"id": storage.new_id(), "provider": "naver", "folder": "INBOX",
                                "initial": "new", "enabled": True,
                                **{k: v for k, v in storage.PROVIDERS["naver"].items() if k in ("host", "port")},
                                "name": "네이버 메일", "label": storage.PROVIDERS["naver"]["tag"]})
        self.destinations = destinations
        b = self.body
        self.v_name = tk.StringVar(value=self.src.get("name", ""))
        self.v_provider = tk.StringVar(value=storage.PROVIDERS[self.src.get("provider", "custom")]["label"])
        self.v_host = tk.StringVar(value=self.src.get("host", ""))
        self.v_port = tk.StringVar(value=str(self.src.get("port", 993)))
        self.v_user = tk.StringVar(value=self.src.get("user", ""))
        self.v_pw = tk.StringVar()
        self.v_folder = tk.StringVar(value=self.src.get("folder", "INBOX"))
        self.v_label = tk.StringVar(value=self.src.get("label", ""))
        dest_names = [d["name"] + f"  ({d['email']})" for d in destinations]
        self.v_dest = tk.StringVar()
        for i, d in enumerate(destinations):
            if d["id"] == self.src.get("dest_id"):
                self.v_dest.set(dest_names[i])
        if not self.v_dest.get() and dest_names:
            self.v_dest.set(dest_names[0])
        self.v_initial = tk.StringVar(value=self.src.get("initial", "new"))
        self.v_enabled = tk.BooleanVar(value=self.src.get("enabled", True))
        self.v_mark = tk.BooleanVar(value=self.src.get("mark_read", False))

        cb = ttk.Combobox(b, textvariable=self.v_provider, state="readonly", width=37,
                          values=[p["label"] for p in storage.PROVIDERS.values()])
        cb.bind("<<ComboboxSelected>>", self._provider_changed)
        self.row(0, "메일 서비스", cb)
        self.row(1, "이름", ttk.Entry(b, textvariable=self.v_name, width=40))
        hf = ttk.Frame(b)
        ttk.Entry(hf, textvariable=self.v_host, width=28).pack(side="left")
        ttk.Label(hf, text=" 포트").pack(side="left")
        ttk.Entry(hf, textvariable=self.v_port, width=6).pack(side="left")
        self.row(2, "IMAP 서버", hf)
        self.row(3, "아이디", ttk.Entry(b, textvariable=self.v_user, width=40),
                 hint="네이버: @ 앞 아이디 / 다음·네이트: 아이디 또는 전체 주소")
        has_pw = not self.is_new and storage.get_secret("src", self.src["id"])
        self.row(5, "앱 비밀번호", ttk.Entry(b, textvariable=self.v_pw, show="•", width=40),
                 hint="저장된 비밀번호가 있습니다. 바꿀 때만 입력하세요." if has_pw
                 else "2단계 인증을 쓰면 앱 비밀번호, 아니면 로그인 비밀번호")
        self.row(7, "가져올 폴더", ttk.Entry(b, textvariable=self.v_folder, width=40),
                 hint="받은편지함은 INBOX")
        self.row(9, "보낼 Gmail", ttk.Combobox(b, textvariable=self.v_dest, values=dest_names,
                                                state="readonly", width=37))
        self.row(10, "Gmail 라벨", ttk.Entry(b, textvariable=self.v_label, width=40),
                 hint="비워 두면 붙이지 않음 · 앱 비밀번호로 연결한 Gmail만")
        if self.is_new:
            inf = ttk.Frame(b)
            ttk.Radiobutton(inf, text="지금 이후에 오는 메일만 (권장)", value="new",
                            variable=self.v_initial).pack(anchor="w")
            ttk.Radiobutton(inf, text="받은편지함에 있는 기존 메일도 모두",
                            value="all", variable=self.v_initial).pack(anchor="w")
            self.row(12, "처음 가져올 때", inf)
        ttk.Checkbutton(b, text="이 계정 사용", variable=self.v_enabled).grid(
            row=13, column=1, sticky="w", **PAD)
        ttk.Checkbutton(b, text="Gmail에서 읽으면 이 메일함에도 읽음 표시", variable=self.v_mark).grid(
            row=14, column=1, sticky="w", **PAD)

        bf = ttk.Frame(b)
        ttk.Button(bf, text="연결 테스트", command=self._test).pack(side="left")
        if storage.guide_path():
            ttk.Button(bf, text="도움말", command=storage.open_guide).pack(side="left", padx=4)
        ttk.Button(bf, text="취소", command=self.destroy).pack(side="right")
        ttk.Button(bf, text="확인", command=self._ok).pack(side="right", padx=4)
        bf.grid(row=15, column=0, columnspan=2, sticky="we", pady=(12, 0))
        self.l_status = ttk.Label(b, text="", wraplength=520, justify="left")
        self.l_status.grid(row=16, column=0, columnspan=2, sticky="w", pady=(6, 0))

    def _provider_key(self):
        for k, p in storage.PROVIDERS.items():
            if p["label"] == self.v_provider.get():
                return k
        return "custom"

    def _provider_changed(self, _e=None):
        k = self._provider_key()
        p = storage.PROVIDERS[k]
        if k != "custom":
            self.v_host.set(p["host"])
            self.v_port.set(str(p["port"]))
            if not self.v_name.get().strip() or self.v_name.get() in [
                    x["label"] for x in storage.PROVIDERS.values()]:
                self.v_name.set(p["label"])
        # 라벨을 직접 고쳐 쓰지 않았을 때만 고른 서비스 이름으로 바꾼다 (이미 쓰던 계정의 빈칸은 그대로 둔다)
        if self.v_label.get().strip() in [x["tag"] for x in storage.PROVIDERS.values()] and (
                self.is_new or self.v_label.get().strip()):
            self.v_label.set(p["tag"])

    def _collect(self):
        s = dict(self.src)
        s["provider"] = self._provider_key()
        s["name"] = self.v_name.get().strip() or s["provider"]
        s["host"] = self.v_host.get().strip()
        try:
            s["port"] = int(self.v_port.get())
        except ValueError:
            s["port"] = 993
        s["user"] = self.v_user.get().strip()
        s["folder"] = self.v_folder.get().strip() or "INBOX"
        s["initial"] = self.v_initial.get()
        s["enabled"] = bool(self.v_enabled.get())
        s["mark_read"] = bool(self.v_mark.get())
        s["label"] = mail.clean_label(self.v_label.get())
        names = [d["name"] + f"  ({d['email']})" for d in self.destinations]
        if self.v_dest.get() in names:
            s["dest_id"] = self.destinations[names.index(self.v_dest.get())]["id"]
        return s

    def _test(self):
        s = self._collect()
        pw = mail.clean_secret(self.v_pw.get()) or storage.get_secret("src", s["id"]) or ""
        if not (s["host"] and s["user"] and pw):
            self.l_status.config(text="서버, 아이디, 비밀번호를 입력하세요.")
            return
        self.l_status.config(text="연결하는 중…")

        def done(n, err):
            if err:
                self.l_status.config(text=f"실패: {mail.friendly_error(err)}")
            else:
                self.l_status.config(text=f"성공: '{s['folder']}' 폴더에 메일 {n}통이 있습니다.")
        _run_bg(self, lambda: mail.test_source(s["host"], s["port"], s["user"], pw, s["folder"]), done)

    def _ok(self):
        s = self._collect()
        if not (s["host"] and s["user"]):
            messagebox.showwarning(APP_NAME, "서버와 아이디를 입력하세요.", parent=self)
            return
        if not s.get("dest_id"):
            messagebox.showwarning(APP_NAME, "보낼 Gmail 계정을 고르세요.", parent=self)
            return
        if s["mark_read"] and any(d["id"] == s["dest_id"] and d.get("type") == "api" for d in self.destinations):
            messagebox.showwarning(APP_NAME, "읽음 표시는 앱 비밀번호로 연결한 Gmail에서만 됩니다.\n"
                                   "Google 로그인 방식은 메일을 넣기만 하는 권한이라 읽었는지 알 수 없습니다.",
                                   parent=self)
            return
        pw = mail.clean_secret(self.v_pw.get())
        if pw:
            storage.set_secret("src", s["id"], pw)
        elif not storage.get_secret("src", s["id"]):
            messagebox.showwarning(APP_NAME, "비밀번호를 입력하세요.", parent=self)
            return
        # 다른 메일함을 가리키게 되면 진행 상황을 처음부터 다시 잡는다
        if not self.is_new and any(self.src.get(k) != s.get(k) for k in ("host", "user", "folder")):
            storage.reset_source_state(s["id"])
        self.result = s
        self.destroy()


def status_text(src, res):
    """계정 목록의 '상태' 칸 글자."""
    if not src.get("enabled", True):
        return "사용 안 함"
    if res is None or not res.at:
        return "아직 확인 전"
    when = time.strftime("%H:%M", time.localtime(res.at))
    if res.error:
        return f"{when} 오류"
    return f"{when} 새 메일 {res.copied}통" if res.copied else f"{when} 정상"


class SettingsWindow(tk.Toplevel):
    def __init__(self, root, on_saved, self_update=False, results=None):
        super().__init__(root)
        self.results = results if results is not None else {}  # 계정 id → 마지막 SourceResult (앱이 갱신)
        self.on_saved = on_saved
        self.title(f"{APP_NAME} 설정")
        self.minsize(640, 520)
        self.cfg = storage.load_config()
        self.protocol("WM_DELETE_WINDOW", self._close)
        main = ttk.Frame(self, padding=12)
        main.pack(fill="both", expand=True)

        f1 = ttk.LabelFrame(main, text=" 1. 받을 Gmail 계정 ", padding=8)
        f1.pack(fill="both", expand=True)
        self.t_dest = self._tree(f1, ("name", "email", "type"), ("이름", "Gmail 주소", "연결 방식"),
                                 (140, 260, 140))
        self._buttons(f1, self._add_dest, self._edit_dest, self._del_dest)
        self.t_dest.bind("<Double-1>", lambda e: self._edit_dest())

        f2 = ttk.LabelFrame(main, text=" 2. 가져올 메일 계정 ", padding=8)
        f2.pack(fill="both", expand=True, pady=(10, 0))
        self.t_src = self._tree(f2, ("name", "user", "dest", "status"),
                                ("이름", "아이디", "보낼 Gmail", "상태"), (125, 185, 110, 150))
        self._buttons(f2, self._add_src, self._edit_src, self._del_src)
        self.l_error = ttk.Label(main, foreground="#b00020", wraplength=760, justify="left")
        self.t_src.bind("<Double-1>", lambda e: self._edit_src())

        f3 = self.f_bottom = ttk.Frame(main)
        f3.pack(fill="x", pady=(10, 0))
        ttk.Label(f3, text="확인 간격(분)").pack(side="left")
        self.v_interval = tk.StringVar(value=str(self.cfg.get("interval_minutes", 10)))
        ttk.Spinbox(f3, from_=1, to=240, textvariable=self.v_interval, width=5).pack(side="left", padx=6)
        self.v_notify = tk.BooleanVar(value=self.cfg.get("notify", True))
        ttk.Checkbutton(f3, text="새 메일을 가져오면 알림 표시", variable=self.v_notify).pack(
            side="left", padx=16)
        ttk.Button(f3, text="저장하고 닫기", command=self._close).pack(side="right")
        if storage.guide_path():
            ttk.Button(f3, text="사용 설명서", command=storage.open_guide).pack(side="right", padx=(0, 6))
        self.v_update = tk.BooleanVar(value=self.cfg.get("auto_update", True))
        if self_update:  # 스토어 판은 스토어가 업데이트하므로 보여 주지 않는다
            ttk.Checkbutton(main, text="새 버전이 나오면 자동으로 업데이트", variable=self.v_update).pack(
                anchor="w", pady=(8, 0))
        self._refresh()
        self._watch_status()
        self.lift()
        self.focus_force()

    def _tree(self, parent, cols, heads, widths):
        t = ttk.Treeview(parent, columns=cols, show="headings", height=4, selectmode="browse")
        for c, h, w in zip(cols, heads, widths):
            t.heading(c, text=h)
            t.column(c, width=w, anchor="w")
        t.pack(side="left", fill="both", expand=True)
        return t

    def _buttons(self, parent, add, edit, delete):
        f = ttk.Frame(parent)
        f.pack(side="left", fill="y", padx=(8, 0))
        ttk.Button(f, text="추가", command=add).pack(fill="x")
        ttk.Button(f, text="수정", command=edit).pack(fill="x", pady=4)
        ttk.Button(f, text="삭제", command=delete).pack(fill="x")

    def _refresh(self):
        dests = {d["id"]: d for d in self.cfg["destinations"]}
        self.t_dest.delete(*self.t_dest.get_children())
        for d in self.cfg["destinations"]:
            kind = "Google 로그인" if d.get("type") == "api" else "앱 비밀번호"
            self.t_dest.insert("", "end", iid=d["id"], values=(d["name"], d["email"], kind))
        self.t_src.delete(*self.t_src.get_children())
        for s in self.cfg["sources"]:
            dn = dests.get(s.get("dest_id"), {}).get("name", "(없음)")
            self.t_src.insert("", "end", iid=s["id"],
                              values=(s["name"], s["user"], dn, status_text(s, self.results.get(s["id"]))))
        self._show_errors()

    def _watch_status(self):
        """창이 열려 있는 동안 상태 칸을 새로 고친다(고른 줄은 그대로 둔다)."""
        for s in self.cfg["sources"]:
            if self.t_src.exists(s["id"]):
                self.t_src.set(s["id"], "status", status_text(s, self.results.get(s["id"])))
        self._show_errors()
        self._watch_id = self.after(1000, self._watch_status)

    def destroy(self):
        self.after_cancel(self._watch_id)
        super().destroy()

    def _show_errors(self):
        lines = [f"{s['name']}: {r.error}" for s in self.cfg["sources"]
                 if s.get("enabled", True) and (r := self.results.get(s["id"])) and r.error]
        if self.l_error.cget("text") == "\n".join(lines):
            return
        self.l_error.config(text="\n".join(lines))
        if lines:
            self.l_error.pack(anchor="w", pady=(6, 0), before=self.f_bottom)
        else:
            self.l_error.pack_forget()

    def _save(self):
        storage.save_config(self.cfg)
        self.on_saved()

    def _sel(self, tree, items):
        sel = tree.selection()
        if not sel:
            return None
        return next((x for x in items if x["id"] == sel[0]), None)

    def _add_dest(self):
        d = DestinationDialog(self).show()
        if d:
            self.cfg["destinations"].append(d)
            self._save()
            self._refresh()

    def _edit_dest(self):
        cur = self._sel(self.t_dest, self.cfg["destinations"])
        if not cur:
            return
        d = DestinationDialog(self, cur).show()
        if d:
            self.cfg["destinations"] = [d if x["id"] == d["id"] else x for x in self.cfg["destinations"]]
            self._save()
            self._refresh()

    def _del_dest(self):
        cur = self._sel(self.t_dest, self.cfg["destinations"])
        if not cur:
            return
        if any(s.get("dest_id") == cur["id"] for s in self.cfg["sources"]):
            messagebox.showwarning(APP_NAME, "이 Gmail로 보내는 메일 계정이 있습니다. "
                                   "그 계정의 보낼 곳을 먼저 바꾸거나 삭제하세요.", parent=self)
            return
        if messagebox.askyesno(APP_NAME, f"'{cur['name']}'을(를) 삭제할까요?", parent=self):
            self.cfg["destinations"].remove(cur)
            storage.delete_secret("dst", cur["id"])
            storage.delete_secret("token", cur["id"])
            self._save()
            self._refresh()

    def _add_src(self):
        if not self.cfg["destinations"]:
            messagebox.showinfo(APP_NAME, "먼저 '1. 받을 Gmail 계정'을 추가하세요.", parent=self)
            return
        s = SourceDialog(self, None, self.cfg["destinations"]).show()
        if s:
            self.cfg["sources"].append(s)
            self._save()
            self._refresh()

    def _edit_src(self):
        cur = self._sel(self.t_src, self.cfg["sources"])
        if not cur:
            return
        s = SourceDialog(self, cur, self.cfg["destinations"]).show()
        if s:
            self.cfg["sources"] = [s if x["id"] == s["id"] else x for x in self.cfg["sources"]]
            self._save()
            self._refresh()

    def _del_src(self):
        cur = self._sel(self.t_src, self.cfg["sources"])
        if not cur:
            return
        if messagebox.askyesno(APP_NAME, f"'{cur['name']}'을(를) 삭제할까요?\n"
                               "(이미 Gmail로 가져온 메일은 그대로 남습니다.)", parent=self):
            self.cfg["sources"].remove(cur)
            storage.delete_secret("src", cur["id"])
            storage.reset_source_state(cur["id"])
            self._save()
            self._refresh()

    def _close(self):
        try:
            self.cfg["interval_minutes"] = max(1, min(240, int(self.v_interval.get())))
        except ValueError:
            pass
        self.cfg["notify"] = bool(self.v_notify.get())
        self.cfg["auto_update"] = bool(self.v_update.get())
        self._save()
        self.destroy()
