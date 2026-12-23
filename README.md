<p align="center"><img src="docs/images/icon.png" alt="모아메일 아이콘" width="128"></p>

# 모아메일 (MoaMail)

**네이버·다음(한메일)·네이트 메일을 Gmail 받은편지함으로 자동 복사해 주는 Windows 프로그램**입니다.

Gmail의 "다른 계정에서 메일 확인하기(POP3)" 기능이 2027년 1월에 완전히 없어집니다(2026년 하반기부터는 새로 설정하기도 막힐 수 있습니다).
네이버·다음·네이트 메일에는 자동 전달 기능이 없거나 제한적이라, 그 대신 쓰려고 만들었습니다.

> 🔒 **입력한 계정 정보와 비밀번호는 이 PC에만 저장됩니다.** 개발자는 어떤 정보도 수집하지 않으며, 받아 볼 수 있는 서버도 없습니다.

### [🛍️ Microsoft Store에서 받기](https://apps.microsoft.com/detail/9P6XSV1SQCQZ)
### [🎬 설치와 사용법 영상](https://youtu.be/FmCzVN5PZr8)
### [📖 사용 설명서](docs/사용설명서.md)
### [▶️ 1분 30초 소개 영상](https://youtu.be/VCTT42c-CUg)

<p align="center"><a href="https://youtu.be/VCTT42c-CUg"><img src="https://img.youtube.com/vi/VCTT42c-CUg/maxresdefault.jpg" alt="모아메일 소개 영상 보기 (YouTube)" width="620"></a></p>

<p align="center"><img src="docs/images/settings.png" alt="모아메일 설정 창" width="620"></p>

---

## 이런 일을 합니다

- PC를 켜면 자동으로 실행되어 화면 오른쪽 아래 알림 영역에 머뭅니다.
- **10분마다** 새 메일을 확인해 Gmail 받은편지함에 넣습니다. PC가 꺼져 있던 동안 온 메일은 켤 때 가져옵니다.
- 원본 메일은 네이버·다음·네이트에 **그대로 남습니다**. 원하면 Gmail에서 읽은 메일을 원래 메일함에도 읽음으로 표시할 수 있습니다(기본은 꺼짐).
- 가져온 메일에 "네이버", "다음" 같은 **Gmail 라벨**을 자동으로 붙일 수 있습니다.
- 메일 계정마다 보낼 Gmail을 고를 수 있습니다. 예: 네이버 → 개인 Gmail, 다음 → 업무 Gmail
- 관리자 권한 없이 설치되고, 설정 화면은 한국어입니다.

<img src="docs/images/tray-menu.png" alt="알림 영역 아이콘을 오른쪽 클릭하면 나오는 메뉴" width="360">

## 시작하기

> ▶️ **영상으로 보기:** [설치와 사용법 (8분 27초)](https://youtu.be/FmCzVN5PZr8) · [네이버 메일 설정 (1분 42초)](https://youtu.be/j5gWp2Dw9rU) · [다음(한메일) 메일 설정 (1분 34초)](https://youtu.be/7ukprtV09Xs)

1. **Microsoft Store**에서 [모아메일](https://apps.microsoft.com/detail/9P6XSV1SQCQZ)을 받아 설치합니다. 경고 창 없이 설치되고, 업데이트도 스토어가 알아서 해 줍니다.
   - 스토어를 쓸 수 없다면 [Releases](https://github.com/dreamworker0/moamail/releases/latest)의 **Assets**에서 `MoaMail-Setup-1.5.0.exe`처럼 `MoaMail-Setup`으로 시작하는 파일을 내려받아 실행해도 됩니다.
     뒤의 숫자는 버전입니다. `Source code`는 개발자용이니 내려받지 않아도 됩니다.
     "Windows의 PC 보호" 경고가 나오면 **추가 정보 → 실행**을 누릅니다. 코드 서명 인증서가 없는 무료 프로그램이라 나오는 경고입니다.
2. Gmail **앱 비밀번호**를 만듭니다: <https://myaccount.google.com/apppasswords>
3. 네이버·다음·네이트 메일 환경설정에서 **IMAP 사용**을 켭니다.
4. 설치 후 열리는 설정 창에서 받을 Gmail과 가져올 메일 계정을 추가합니다.

| 받을 Gmail 계정 | 가져올 메일 계정 |
|---|---|
| <img src="docs/images/gmail.png" alt="받을 Gmail 계정 창" width="400"> | <img src="docs/images/source.png" alt="가져올 메일 계정 창" width="400"> |

자세한 순서는 [**사용 설명서**](docs/사용설명서.md)에 있습니다. 설치 후에는 프로그램의 **사용 설명서** 버튼으로도 볼 수 있습니다.

- 업무 Gmail(Google Workspace)에서 앱 비밀번호가 막혀 있다면: [업무 Gmail 연결하기](docs/업무계정_Google로그인.md)

## 보안과 개인정보

- **개발자는 어떤 정보도 수집하지 않습니다.** 메일 주소, 아이디, 비밀번호, 메일 내용, 사용 기록 모두 이 PC 밖으로 나가지 않습니다. 모아메일에는 사용 통계나 정보를 보내는 기능이 아예 없고, 개발자가 운영하는 서버도 없습니다.
- 비밀번호는 Windows **자격 증명 관리자**에 암호화되어 저장되며, 파일로 남지 않습니다.
- 모든 연결은 암호화(TLS 1.2 이상)되고, 서버 인증서를 확인해 가짜 서버로의 연결을 막습니다.
- 메일 내용을 PC에 저장하지 않으며, 메일 서버(네이버·다음·네이트·Google)에만 연결합니다. 설치 파일(`MoaMail-Setup`)로 설치했다면 새 버전을 확인하고 내려받을 때 GitHub에도 연결하며, 설정에서 끌 수 있습니다. 소스 코드가 공개되어 있어 누구나 확인할 수 있습니다.
- 앱 비밀번호 방식으로 넣은 메일은 Gmail 스팸 검사를 거치지 않습니다. 가져온 메일 속 링크와 첨부파일에 주의하세요.
- 업무 메일과 개인 메일을 서로 옮기기 전에는 소속 기관의 보안·개인정보 규정을 확인하세요.
- 자세한 내용은 [개인정보처리방침](PRIVACY.md)에 있습니다.

## 알아둘 점

- PC가 켜져 있을 때만 가져옵니다. 한 사람당 PC 한 대에만 설치하세요. 두 대에서 돌리면 같은 메일이 두 번 들어옵니다.
- IMAP을 지원하는 다른 메일도 설정 창의 "직접 입력"으로 연결할 수 있습니다.
- 네이버·다음·카카오·네이트·Google과 관계없는 개인 프로젝트입니다.

## 문의

- 버그 제보·기능 제안: [GitHub Issues](https://github.com/dreamworker0/moamail/issues)
- 이메일: ehsheh@gmail.com

## 개발자

빌드 방법, 동작 방식, 파일 구성은 [개발자 안내](docs/개발자_안내.md)를 보세요.

## 라이선스

[MIT 라이선스](LICENSE). 자유롭게 쓰고 고치고 나눠도 되지만, 프로그램 사용으로 생긴 문제에 대해 만든 사람은 책임지지 않습니다.
