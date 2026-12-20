"""Microsoft Store용 MSIX 패키지(dist\\msix\\MoaMail-버전.msix)를 만든다.

build.py 가 만든 dist\\MoaMail 폴더를 그대로 담고, 스토어용 로고와 AppxManifest.xml 을 붙인다.
스토어에 올리는 파일은 서명하지 않는다(스토어가 서명한다). 내 PC에서 시험하려면 --test 로
시험용 인증서 서명본을 따로 만든다.

사용: .venv\\Scripts\\python -m tools.make_msix          (스토어 제출용)
      .venv\\Scripts\\python -m tools.make_msix --test   (내 PC 시험용 서명본도 함께)
필요: Windows SDK의 makeappx.exe (시험용 서명에는 signtool.exe)
      winget install Microsoft.WindowsSDK.10.0.26100
"""
import glob
import os
import shutil
import subprocess
import sys
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from mailfetcher import APP_NAME, EXE_NAME, VERSION  # noqa: E402

# 파트너 센터 → 모아메일 → 제품 관리 → 제품 ID 에 나오는 값. 스토어가 정한 값이라 바꾸면 제출이 거부된다.
IDENTITY_NAME = "B7A3495E.2909DFDAC041"
PUBLISHER = "CN=F97C5CEA-3CA2-4941-A835-EEFBE65BC70D"
PUBLISHER_DISPLAY = "소셜프리즘"
DESCRIPTION = "네이버·다음·네이트 메일을 Gmail 받은편지함으로 자동으로 모아 주는 프로그램"

SRC = os.path.join(ROOT, "dist", EXE_NAME)
OUT_DIR = os.path.join(ROOT, "dist", "msix")
STAGE = os.path.join(OUT_DIR, "stage")

# 스토어가 요구하는 로고 크기(픽셀): 파일 이름 → 크기
LOGOS = {
    "StoreLogo.png": 50,
    "Square44x44Logo.png": 44,
    "Square44x44Logo.targetsize-24_altform-unplated.png": 24,
    "Square44x44Logo.targetsize-48_altform-unplated.png": 48,
    "Square150x150Logo.png": 150,
    "Square310x310Logo.png": 310,
    "Wide310x150Logo.png": (310, 150),   # 넓은 타일: 아이콘을 가운데 두고 양옆은 투명
}


def msix_version(v=VERSION):
    """MSIX 버전은 숫자 네 칸(a.b.c.d)이어야 하고, 스토어는 마지막 칸을 0으로 둔다."""
    parts = [p for p in v.split(".") if p][:3]
    return ".".join(parts + ["0"] * (3 - len(parts)) + ["0"])


def manifest():
    v = msix_version()
    name, desc = escape(APP_NAME), escape(DESCRIPTION)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
         xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10"
         xmlns:desktop="http://schemas.microsoft.com/appx/manifest/desktop/windows10"
         xmlns:rescap="http://schemas.microsoft.com/appx/manifest/foundation/windows10/restrictedcapabilities"
         IgnorableNamespaces="uap desktop rescap">
  <Identity Name="{IDENTITY_NAME}" Publisher="{PUBLISHER}" Version="{v}" ProcessorArchitecture="x64" />
  <Properties>
    <DisplayName>{name}</DisplayName>
    <PublisherDisplayName>{escape(PUBLISHER_DISPLAY)}</PublisherDisplayName>
    <Logo>Assets\\StoreLogo.png</Logo>
  </Properties>
  <Dependencies>
    <TargetDeviceFamily Name="Windows.Desktop" MinVersion="10.0.17763.0" MaxVersionTested="10.0.26100.0" />
  </Dependencies>
  <Resources>
    <Resource Language="ko-KR" />
  </Resources>
  <Applications>
    <Application Id="MoaMail" Executable="{EXE_NAME}.exe" EntryPoint="Windows.FullTrustApplication">
      <uap:VisualElements DisplayName="{name}" Description="{desc}" BackgroundColor="transparent"
                          Square150x150Logo="Assets\\Square150x150Logo.png" Square44x44Logo="Assets\\Square44x44Logo.png">
        <uap:DefaultTile Wide310x150Logo="Assets\\Wide310x150Logo.png" Square310x310Logo="Assets\\Square310x310Logo.png" />
      </uap:VisualElements>
      <Extensions>
        <!-- Windows 시작 시 자동 실행: 설정 → 앱 → 시작 프로그램 에서 켜고 끈다 -->
        <desktop:Extension Category="windows.startupTask" Executable="{EXE_NAME}.exe" EntryPoint="Windows.FullTrustApplication">
          <desktop:StartupTask TaskId="MoaMailStartup" Enabled="true" DisplayName="{name}" />
        </desktop:Extension>
      </Extensions>
    </Application>
  </Applications>
  <Capabilities>
    <Capability Name="internetClient" />
    <rescap:Capability Name="runFullTrust" />
  </Capabilities>
</Package>
"""


def find_sdk_tool(name):
    """Windows SDK 도구(makeappx.exe, signtool.exe)의 가장 새 x64 판."""
    hits = []
    for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", "")):
        if base:
            hits += glob.glob(os.path.join(base, "Windows Kits", "10", "bin", "*", "x64", name))
    return sorted(hits)[-1] if hits else shutil.which(name)


def stage():
    if not os.path.exists(os.path.join(SRC, f"{EXE_NAME}.exe")):
        sys.exit(f"{SRC} 에 실행 파일이 없습니다. 먼저 build.py 를 실행하세요.")
    shutil.rmtree(STAGE, ignore_errors=True)
    # 개발 PC의 설정(data 폴더)은 절대 담지 않는다
    shutil.copytree(SRC, STAGE, ignore=shutil.ignore_patterns("data", "data_*", "*.log"))
    # 사용 설명서: 설치 파일판은 installer.iss 가 프로그램 폴더에 넣는다. 스토어 판도 같은 자리에 넣어야
    # 아이콘 메뉴에 '사용 설명서'가 나온다(storage.guide_path).
    guide = os.path.join(ROOT, "docs", "사용설명서.html")
    if not os.path.exists(guide):
        sys.exit(f"{guide} 가 없습니다. 먼저 build.py 를 실행하세요.")
    shutil.copy2(guide, STAGE)
    assets = os.path.join(STAGE, "Assets")
    os.makedirs(assets, exist_ok=True)
    from mailfetcher.icon import make_icon
    from PIL import Image
    for fname, size in LOGOS.items():
        if isinstance(size, tuple):
            w, h = size
            img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
            img.alpha_composite(make_icon("ok", h).convert("RGBA"), ((w - h) // 2, 0))
            img.save(os.path.join(assets, fname))
        else:
            make_icon("ok", size).save(os.path.join(assets, fname))
    with open(os.path.join(STAGE, "AppxManifest.xml"), "w", encoding="utf-8") as f:
        f.write(manifest())


def pack(makeappx, out):
    if os.path.exists(out):
        os.remove(out)
    subprocess.run([makeappx, "pack", "/o", "/d", STAGE, "/p", out], check=True)


def test_build(makeappx):
    """내 PC 시험용: 같은 내용을 시험용 인증서로 서명한다(스토어 제출에는 쓰지 않는다)."""
    signtool = find_sdk_tool("signtool.exe")
    if not signtool:
        sys.exit("signtool.exe 가 없습니다. Windows SDK를 설치하세요.")
    pfx = os.path.join(OUT_DIR, "test-cert.pfx")
    cer = os.path.join(OUT_DIR, "test-cert.cer")
    if not os.path.exists(pfx):
        ps = (f"$c = New-SelfSignedCertificate -Type Custom -Subject '{PUBLISHER}' -KeyUsage DigitalSignature "
              f"-FriendlyName 'MoaMail MSIX test' -CertStoreLocation Cert:\\CurrentUser\\My "
              f"-TextExtension @('2.5.29.37={{text}}1.3.6.1.5.5.7.3.3', '2.5.29.19={{text}}'); "
              f"$p = ConvertTo-SecureString -String 'moamail-test' -Force -AsPlainText; "
              f"Export-PfxCertificate -Cert $c -FilePath '{pfx}' -Password $p | Out-Null; "
              f"Export-Certificate -Cert $c -FilePath '{cer}' | Out-Null")
        subprocess.run(["powershell", "-NoProfile", "-Command", ps], check=True)
    out = os.path.join(OUT_DIR, f"{EXE_NAME}-{msix_version()}-test.msix")
    pack(makeappx, out)
    subprocess.run([signtool, "sign", "/fd", "SHA256", "/f", pfx, "/p", "moamail-test", out], check=True)
    return out, cer


def build(test=False):
    makeappx = find_sdk_tool("makeappx.exe")
    if not makeappx:
        print("Windows SDK(makeappx.exe)가 없어 MSIX는 만들지 않았습니다.\n"
              "  설치: winget install Microsoft.WindowsSDK.10.0.26100")
        return None
    stage()
    out = os.path.join(OUT_DIR, f"{EXE_NAME}-{msix_version()}.msix")
    pack(makeappx, out)
    print("MSIX(스토어 제출용):", out)
    if test:
        t, cer = test_build(makeappx)
        print("MSIX(내 PC 시험용):", t)
        print("  시험용 인증서:", cer, "— '신뢰할 수 있는 사용자'에 넣어야 설치됩니다.")
    return out


if __name__ == "__main__":
    build(test="--test" in sys.argv)
