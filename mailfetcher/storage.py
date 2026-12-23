"""설정(config.json)과 진행 상황(state.json) 저장, 비밀번호 보관(Windows 자격 증명 관리자)."""
import copy
import json
import os
import shutil
import sys
import threading
import uuid

import keyring
import keyring.errors

from . import APP_ID

PROVIDERS = {
    "naver": {"label": "네이버 메일", "tag": "네이버", "host": "imap.naver.com", "port": 993},
    "daum": {"label": "다음(한메일)", "tag": "다음", "host": "imap.daum.net", "port": 993},
    "nate": {"label": "네이트 메일", "tag": "네이트", "host": "imap.nate.com", "port": 993},
    "custom": {"label": "직접 입력", "tag": "", "host": "", "port": 993},
}

DEFAULT_CONFIG = {
    "interval_minutes": 10,
    "notify": True,
    "auto_update": True,
    "destinations": [],
    "sources": [],
}

_lock = threading.RLock()


def app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def data_dir():
    """설정·진행 상황·기록 폴더: %LOCALAPPDATA%\\MoaMail (사용자마다 따로)."""
    d = os.environ.get("MAILFETCHER_DATA") or os.path.join(
        os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "MoaMail")
    os.makedirs(d, exist_ok=True)
    return d


def migrate_legacy_data(candidates):
    """예전 버전은 실행 파일 옆 data 폴더에 저장했다. 새 위치에 설정이 없으면 옮겨 온다.
    옮긴 예전 폴더는 이름을 'data_옮김완료'로 바꿔 둔다. 옮긴 폴더 경로(없으면 None)를 돌려준다."""
    with _lock:
        target = data_dir()
        if os.path.exists(os.path.join(target, "config.json")):
            return None
        for src in candidates:
            if not src or os.path.normcase(os.path.abspath(src)) == os.path.normcase(target):
                continue
            if os.path.isfile(os.path.join(src, "config.json")):
                for name in os.listdir(src):
                    p = os.path.join(src, name)
                    if os.path.isfile(p):
                        shutil.copy2(p, os.path.join(target, name))
                try:
                    os.replace(src, src + "_옮김완료")
                except OSError:
                    pass
                return src
        return None


def guide_path():
    """사용 설명서(HTML) 위치. 설치판은 프로그램 폴더, 개발 중에는 docs 폴더."""
    name = "사용설명서.html"
    for p in (os.path.join(app_dir(), name), os.path.join(app_dir(), "docs", name)):
        if os.path.exists(p):
            return p
    return None


def open_guide():
    p = guide_path()
    if p:
        os.startfile(p)
    return p is not None


def new_id():
    return uuid.uuid4().hex[:10]


def _read_json(path, default):
    if not os.path.exists(path):
        return copy.deepcopy(default)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def config_path():
    return os.path.join(data_dir(), "config.json")


def config_exists():
    return os.path.exists(config_path())


def load_config():
    with _lock:
        cfg = _read_json(config_path(), DEFAULT_CONFIG)
        for k, v in DEFAULT_CONFIG.items():
            cfg.setdefault(k, copy.deepcopy(v))
        return cfg


def save_config(cfg):
    with _lock:
        _write_json(config_path(), cfg)


def load_state():
    with _lock:
        return _read_json(os.path.join(data_dir(), "state.json"), {})


def save_state(state):
    with _lock:
        _write_json(os.path.join(data_dir(), "state.json"), state)


def reset_source_state(source_id):
    with _lock:
        state = load_state()
        if state.pop(source_id, None) is not None:
            save_state(state)


# ---- 비밀번호: Windows 자격 증명 관리자 ----
# kind: "src"(가져올 메일), "dst"(Gmail 앱 비밀번호), "token"(Gmail API 로그인 토큰)

def set_secret(kind, item_id, value):
    keyring.set_password(APP_ID, f"{kind}:{item_id}", value)


def get_secret(kind, item_id):
    return keyring.get_password(APP_ID, f"{kind}:{item_id}")


def delete_secret(kind, item_id):
    try:
        keyring.delete_password(APP_ID, f"{kind}:{item_id}")
    except keyring.errors.PasswordDeleteError:
        pass
