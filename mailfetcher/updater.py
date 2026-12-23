"""설치 파일판 자동 업데이트: GitHub 릴리스에서 새 버전을 찾아 받고, 해시를 확인한 뒤 설치한다.

Microsoft Store 판은 Store가 업데이트하므로 쓰지 않는다(app.py가 막는다).
보내는 정보는 없다. 공개된 릴리스 정보와 설치 파일을 내려받기만 한다.
"""
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.request
from dataclasses import dataclass

from . import EXE_NAME, VERSION, mail, storage

REPO = "dreamworker0/moamail"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
DOWNLOAD_PREFIX = f"https://github.com/{REPO}/releases/download/"
MAX_SIZE = 200 * 1024 * 1024
RETRY_AFTER = 86400  # 설치에 실패한 버전을 자동으로 다시 시도하기까지 기다리는 시간(초)


class UpdateError(mail.MailError):
    """사용자에게 그대로 보여 줄 수 있는 한국어 오류."""


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str


def parse_version(text):
    """'v1.4.0' → (1, 4, 0). 정식 버전 모양이 아니면 None."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(map(int, m.groups())) if m else None


def _open(url, timeout):
    req = urllib.request.Request(url, headers={"User-Agent": EXE_NAME})
    r = urllib.request.urlopen(req, timeout=timeout, context=mail.secure_context())
    if not r.geturl().startswith("https://"):
        r.close()
        raise UpdateError("안전하지 않은 주소로 연결되어 업데이트를 멈췄습니다.")
    return r


def check(current=VERSION):
    """지금보다 새 버전이 있으면 Release, 없으면 None."""
    with _open(API_URL, 20) as r:
        info = json.loads(r.read(2_000_000))
    new = parse_version(info.get("tag_name"))
    if info.get("draft") or info.get("prerelease") or not new or new <= parse_version(current):
        return None
    version = ".".join(map(str, new))
    name = f"{EXE_NAME}-Setup-{version}.exe"
    asset = next((a for a in info.get("assets", []) if a.get("name") == name), None)
    if asset is None:
        return None  # 릴리스를 만드는 중이라 설치 파일이 아직 없다
    m = re.fullmatch(r"sha256:([0-9a-f]{64})", asset.get("digest") or "")
    url, size = asset.get("browser_download_url") or "", asset.get("size") or 0
    if not m or not url.startswith(DOWNLOAD_PREFIX) or not 0 < size <= MAX_SIZE:
        raise UpdateError("새 버전의 설치 파일 정보를 확인할 수 없습니다.")
    return Release(version, url, size, m.group(1))


def download(rel, stop_event=None):
    """설치 파일을 새 임시 폴더에 받아 크기와 해시를 확인하고 경로를 돌려준다. 다르면 지우고 오류."""
    path = os.path.join(tempfile.mkdtemp(prefix="moamail-update-"), f"{EXE_NAME}-Setup-{rel.version}.exe")
    digest, got = hashlib.sha256(), 0
    try:
        with _open(rel.url, 60) as r, open(path, "wb") as f:
            while chunk := r.read(256 * 1024):
                if stop_event is not None and stop_event.is_set():
                    raise UpdateError("업데이트를 멈췄습니다.")
                got += len(chunk)
                if got > rel.size:
                    break
                digest.update(chunk)
                f.write(chunk)
        if got != rel.size or digest.hexdigest() != rel.sha256:
            raise UpdateError("내려받은 설치 파일이 원본과 달라 설치하지 않았습니다.")
    except BaseException:
        remove(path)
        raise
    return path


def remove(path):
    """받은 설치 파일과 그 임시 폴더를 지운다."""
    try:
        os.remove(path)
    except OSError:
        pass
    try:
        os.rmdir(os.path.dirname(path))
    except OSError:
        pass


def install(path, rel, autostart):
    """설치 프로그램을 띄운다. 설치 프로그램이 이 앱을 끄고, 설치가 끝나면 새 버전을 다시 켠다."""
    _save({"version": rel.version, "from": VERSION, "at": time.time(), "file": path})
    env = {k: v for k, v in os.environ.items() if not k.startswith("_PYI")}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(
        [path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/UPDATED=1",
         # 메뉴에서 자동 실행을 바꿨을 수 있으니 처음 설치할 때의 선택 대신 지금 상태를 따른다
         "/MERGETASKS=" + ("autostart" if autostart else "!autostart")],
        env=env, close_fds=True)


# ---- 마지막 시도 기록 (update.json)

def _path():
    return os.path.join(storage.data_dir(), "update.json")


def _save(data):
    storage._write_json(_path(), data)


def _load():
    try:
        return storage._read_json(_path(), {})
    except (OSError, ValueError):
        return {}


def recently_tried(rel):
    """이 버전을 하루 안에 설치하려 했는데 아직 그대로면 True (설치 실패가 끝없이 되풀이되는 것을 막는다)."""
    last = _load()
    return last.get("version") == rel.version and 0 <= time.time() - last.get("at", 0) < RETRY_AFTER


def finish():
    """앱을 시작할 때 부른다. 방금 업데이트됐으면 그 버전을 돌려주고 받은 파일과 기록을 치운다."""
    last = _load()
    if not last:
        return None
    file = last.get("file") or ""
    if os.path.basename(os.path.dirname(file)).startswith("moamail-update-"):
        remove(file)
    if parse_version(last.get("version")) != parse_version(VERSION):
        return None
    try:
        os.remove(_path())
    except OSError:
        pass
    return VERSION
