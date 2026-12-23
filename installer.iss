; 모아메일 설치 프로그램 (Inno Setup 6). build.py가 /DAppVersion=x.y.z 를 넘겨 컴파일한다.
#define AppName "모아메일"
#define ExeName "MoaMail.exe"
; 자동 실행 등록 이름: 앱 내부 식별 이름(APP_ID)과 같아야 한다.
#define RunValue "MailFetcher"
; Microsoft Store 판의 패키지 이름 (tools/make_msix.py 의 IDENTITY_NAME 과 같아야 한다)
#define StorePackage "B7A3495E.2909DFDAC041"
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{8F3C2A51-6B7E-4D2B-9C1A-3E5F7A9B0C42}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
VersionInfoVersion={#AppVersion}
VersionInfoDescription={#AppName} 설치
DefaultDirName={autopf}\MoaMail
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
OutputDir=dist\installer
OutputBaseFilename=MoaMail-Setup-{#AppVersion}
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\{#ExeName}
UninstallDisplayName={#AppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=no

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "autostart"; Description: "Windows 시작 시 자동 실행 (권장)"; GroupDescription: "추가 설정:"
Name: "desktopicon"; Description: "바탕화면에 바로가기 만들기"; GroupDescription: "추가 설정:"; Flags: unchecked

[Files]
; 개발 PC의 개인 설정(data 폴더)은 절대 넣지 않는다.
Source: "dist\MoaMail\*"; DestDir: "{app}"; Excludes: "\data,\data\*,\data_*"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "docs\사용설명서.html"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#ExeName}"
Name: "{group}\{#AppName} 사용 설명서"; Filename: "{app}\사용설명서.html"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#ExeName}"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "{#RunValue}"; ValueData: """{app}\{#ExeName}"""; Tasks: autostart

[Run]
Filename: "{app}\{#ExeName}"; Description: "모아메일 실행"; Flags: nowait postinstall skipifsilent
; 자동 업데이트(/UPDATED=1)는 조용히 설치하므로 위 줄이 건너뛰어진다. 설치가 끝나면 앱을 다시 켠다.
Filename: "{app}\{#ExeName}"; Flags: nowait skipifnotsilent; Check: IsSelfUpdate
Filename: "{app}\사용설명서.html"; Description: "사용 설명서 열기"; Flags: nowait postinstall skipifsilent shellexec unchecked

[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';

function IsSelfUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:UPDATED|0}') = '1';
end;

{ 이 사용자에게 Microsoft Store 판 모아메일이 설치되어 있는지 }
function StoreVersionInstalled(): Boolean;
var
  names: TArrayOfString;
  i: Integer;
begin
  Result := False;
  if RegGetSubkeyNames(HKCU, 'Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel\Repository\Packages', names) then
    for i := 0 to GetArrayLength(names) - 1 do
      if Pos('{#StorePackage}_', names[i]) = 1 then
      begin
        Result := True;
        exit;
      end;
end;

{ Store 판과 설정을 따로 쓰므로, 업데이트인 줄 알고 설치하면 설정이 사라진 것처럼 보인다. 먼저 묻는다. }
function InitializeSetup(): Boolean;
begin
  Result := True;
  if IsSelfUpdate() or not StoreVersionInstalled() then exit;
  Result := SuppressibleMsgBox('이 PC에는 Microsoft Store에서 받은 모아메일이 이미 있습니다.' + #13#10 +
      '업데이트는 Microsoft Store 앱의 "다운로드" 화면에서 받으세요.' + #13#10#13#10 +
      '이 파일로 설치하면 모아메일이 하나 더 설치됩니다. 지금 쓰는 계정 설정은 넘어오지 않고, ' +
      '둘 다 쓰면 같은 메일이 두 번 들어올 수 있습니다.' + #13#10#13#10 +
      '그래도 따로 설치할까요?', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES;
end;

procedure StopApp();
var
  rc: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM MoaMail.exe', '', SW_HIDE, ewWaitUntilTerminated, rc);
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM MailFetcher.exe', '', SW_HIDE, ewWaitUntilTerminated, rc);
  Sleep(500);
end;

{ 예전(설치 없이 쓰던) 버전은 실행 파일 옆 data 폴더에 설정을 두었다.
  자동 실행에 등록된 위치에서 찾아 새 위치(%LOCALAPPDATA%\MoaMail)로 복사한다. }
procedure MigrateLegacyData();
var
  value, oldDir, newDir: String;
begin
  newDir := ExpandConstant('{localappdata}\MoaMail');
  if FileExists(newDir + '\config.json') then exit;
  if not RegQueryStringValue(HKCU, RunKey, '{#RunValue}', value) then exit;
  StringChangeEx(value, '"', '', True);
  oldDir := ExtractFileDir(Trim(value)) + '\data';
  if not FileExists(oldDir + '\config.json') then exit;
  ForceDirectories(newDir);
  FileCopy(oldDir + '\config.json', newDir + '\config.json', False);
  if FileExists(oldDir + '\state.json') then
    FileCopy(oldDir + '\state.json', newDir + '\state.json', False);
  if FileExists(oldDir + '\mailfetcher.log') then
    FileCopy(oldDir + '\mailfetcher.log', newDir + '\mailfetcher.log', False);
  RenameFile(oldDir, oldDir + '_옮김완료');
  Log('예전 설정을 옮겼습니다: ' + oldDir);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopApp();
  MigrateLegacyData();
  Result := '';
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  { 업데이트하면서 자동 실행을 끈 경우 예전 등록을 지운다 }
  if (CurStep = ssPostInstall) and (not WizardIsTaskSelected('autostart')) then
    RegDeleteValue(HKCU, RunKey, '{#RunValue}');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  rc: Integer;
begin
  if CurUninstallStep = usUninstall then
  begin
    StopApp();
    RegDeleteValue(HKCU, RunKey, '{#RunValue}');
    if SuppressibleMsgBox('모아메일 설정과 저장된 비밀번호도 지울까요?' + #13#10#13#10 +
        '예: 계정 설정, 기록, 저장된 비밀번호를 모두 지웁니다. (PC 반납, 완전히 그만 쓸 때)' + #13#10 +
        '아니요: 다시 설치하면 설정이 그대로 살아납니다.',
        mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
    begin
      Exec(ExpandConstant('{app}\{#ExeName}'), '--cleanup', '', SW_HIDE, ewWaitUntilTerminated, rc);
      DelTree(ExpandConstant('{localappdata}\MoaMail'), True, True, True);
    end;
  end;
end;
