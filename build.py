"""실행 파일(dist\\MoaMail\\MoaMail.exe)과 설치 파일(dist\\installer\\MoaMail-Setup-버전.exe)을 만든다.
저장된 설정(data 폴더)은 보존한다.

사용: .venv\\Scripts\\python build.py   (또는 build.bat 더블클릭)
"""
import os
import re
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)
from mailfetcher import APP_NAME, EXE_NAME, VERSION  # noqa: E402

DIST = os.path.join(ROOT, "dist", EXE_NAME)
DATA = os.path.join(DIST, "data")
BACKUP = os.path.join(ROOT, "data-backup")
# 예전 이름으로 만든 실행 파일 폴더. 설정을 새 폴더로 옮긴 뒤 지운다.
OLD_NAMES = ["MailFetcher"]


def run(*args):
    print(">", " ".join(args), flush=True)
    subprocess.run(args, cwd=ROOT, check=True)


DOCS_WITH_VERSION = ["README.md", os.path.join("docs", "사용설명서.md"), os.path.join("docs", "개발자_안내.md")]


def sync_doc_versions(version=None):
    """문서 속 설치 파일 예시 이름(MoaMail-Setup-x.y.z.exe)을 지금 버전으로 맞춘다. 바뀐 파일 목록을 돌려준다."""
    version = version or VERSION
    changed = []
    for rel in DOCS_WITH_VERSION:
        path = os.path.join(ROOT, rel)
        with open(path, encoding="utf-8", newline="") as f:
            text = f.read()
        new = re.sub(r"MoaMail-Setup-\d+\.\d+\.\d+\.exe", f"MoaMail-Setup-{version}.exe", text)
        if new != text:
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(new)
            changed.append(rel)
    return changed


def find_iscc():
    """Inno Setup 컴파일러(ISCC.exe) 위치."""
    for base in (os.environ.get("LOCALAPPDATA", ""), os.environ.get("ProgramFiles(x86)", ""),
                 os.environ.get("ProgramFiles", "")):
        for sub in ("Programs\\Inno Setup 6", "Inno Setup 6"):
            p = os.path.join(base, sub, "ISCC.exe")
            if base and os.path.exists(p):
                return p
    return shutil.which("ISCC")


def app_running():
    """이 폴더의 dist에서 실행 중인 앱이 있는지. 설치된 앱(다른 폴더)은 빌드와 상관없다."""
    names = ",".join([EXE_NAME] + OLD_NAMES)
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command",
         f"[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
         f"Get-Process {names} -ErrorAction SilentlyContinue | ForEach-Object {{ $_.Path }}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    dist = os.path.normcase(os.path.join(ROOT, "dist"))
    return any(os.path.normcase(line.strip()).startswith(dist) for line in out.splitlines() if line.strip())


def main():
    py = sys.executable
    if app_running():
        sys.exit(f"{APP_NAME} 앱이 실행 중입니다. 알림 영역 아이콘에서 종료한 뒤 다시 실행하세요.")
    if os.path.isdir(BACKUP):
        sys.exit(f"이전 빌드에서 남은 설정 백업이 있습니다: {BACKUP}\n"
                 f"내용을 확인해 {DATA}로 옮기거나 지운 뒤 다시 실행하세요.")

    run(py, "-m", "pip", "install", "-q", "-r", "requirements.txt", "pyinstaller", "markdown")
    run(py, "-m", "unittest", "discover", "-s", "tests")

    changed = sync_doc_versions()
    if changed:
        print("문서 버전 숫자 갱신:", ", ".join(changed), "(커밋을 잊지 마세요)")

    from tools.make_guide import build as make_guide
    print("설명서:", make_guide())

    from mailfetcher.icon import make_icon, save_ico
    save_ico(os.path.join(ROOT, "icon.ico"))
    make_icon("ok", 256).save(os.path.join(ROOT, "docs", "images", "icon.png"), optimize=True)

    # 저장된 설정을 잠시 옮겨 둔다 (PyInstaller가 dist 폴더를 통째로 지우기 때문).
    # 지금 이름의 설정이 없으면 예전 이름 폴더의 설정을 가져온다.
    old_dirs = [os.path.join(ROOT, "dist", n) for n in OLD_NAMES]
    source = DATA if os.path.isdir(DATA) else next(
        (os.path.join(d, "data") for d in old_dirs if os.path.isdir(os.path.join(d, "data"))), None)
    if source:
        print(f"설정 보관: {source} → {BACKUP}")
        shutil.move(source, BACKUP)
    try:
        run(py, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--onedir",
            "--name", EXE_NAME, "--icon", "icon.ico",
            "--hidden-import", "keyring.backends.Windows", "--hidden-import", "pystray._win32",
            "--collect-submodules", "googleapiclient", "--collect-data", "googleapiclient",
            "--collect-submodules", "google_auth_oauthlib",
            "main.pyw")
        # Gmail 외 Google 서비스 설명 파일은 필요 없으니 지운다(약 110MB 절약)
        docs = os.path.join(DIST, "_internal", "googleapiclient", "discovery_cache", "documents")
        for name in os.listdir(docs):
            if name != "gmail.v1.json":
                os.remove(os.path.join(docs, name))
    finally:
        if os.path.isdir(BACKUP):
            os.makedirs(DIST, exist_ok=True)
            if os.path.isdir(DATA):
                print(f"주의: 새 data 폴더가 이미 있어 설정 백업을 {BACKUP}에 남겨 둡니다.")
            else:
                shutil.move(BACKUP, DATA)
                print(f"설정 복원: {DATA}")

    # 설정을 옮겼으니 예전 이름의 실행 파일 폴더는 지운다 (data가 남아 있으면 건드리지 않음)
    for d in old_dirs:
        if os.path.isdir(d) and not os.path.isdir(os.path.join(d, "data")):
            shutil.rmtree(d)
            print(f"예전 실행 파일 폴더 삭제: {d}")

    shutil.rmtree(os.path.join(ROOT, "build"), ignore_errors=True)
    spec = os.path.join(ROOT, f"{EXE_NAME}.spec")
    if os.path.exists(spec):
        os.remove(spec)
    print("\n실행 파일:", os.path.join(DIST, f"{EXE_NAME}.exe"))

    from tools.make_msix import build as make_msix
    make_msix()

    iscc = find_iscc()
    if not iscc:
        print("Inno Setup(ISCC.exe)이 없어 설치 파일은 만들지 않았습니다.")
        return
    run(iscc, "/Q", f"/DAppVersion={VERSION}", "installer.iss")
    print("설치 파일:", os.path.join(ROOT, "dist", "installer", f"MoaMail-Setup-{VERSION}.exe"))


if __name__ == "__main__":
    main()
