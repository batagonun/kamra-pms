; KAMRA for Windows: one-file installer (Inno Setup 6.5+)
;
;   ISCC /DAppVersion=2.8.2 /DSourceDir=<folder with the files below> KAMRA.iss
;
; SourceDir must hold: KAMRA.exe, kamra.ico, kamra-rootfs.tar.gz,
; prepare-windows.ps1 and, optionally, wsl.msi (Microsoft's WSL package,
; for PCs without internet that have no WSL yet).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef SourceDir
  #define SourceDir "."
#endif

[Setup]
AppId={{371985F1-9B2B-424F-A9FC-18CA2ED34A75}
AppName=KAMRA
AppVerName=KAMRA {#AppVersion}
AppVersion={#AppVersion}
AppPublisher=KAMRA
VersionInfoVersion=1.0.0.0
DefaultDirName={autopf}\KAMRA
DefaultGroupName=KAMRA
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.19041
OutputBaseFilename=KAMRA-Setup
OutputDir=output
SetupIconFile={#SourceDir}\kamra.ico
UninstallDisplayIcon={app}\KAMRA.exe
UninstallDisplayName=KAMRA
Compression=lzma2/fast
SolidCompression=no
WizardStyle=modern
ShowLanguageDialog=no
CloseApplications=no
RestartIfNeededByRun=no

[Languages]
Name: "arabic"; MessagesFile: "Arabic.isl"

[CustomMessages]
arabic.LaunchNow=شغّل KAMRA دلوقتي
arabic.Preparing=جاري تجهيز ويندوز لتشغيل KAMRA…
arabic.RebootNote=ويندوز محتاج يعيد التشغيل مرة واحدة. بعد ما الجهاز يفتح، دوس على أيقونة KAMRA على سطح المكتب وهيكمل التجهيز لوحده.
arabic.RemoveDataAsk=تحب تمسح بيانات الفندق كلها من الجهاز ده كمان؟%n%nلو اخترت "نعم" هتتمسح الحجوزات والنزلاء والحسابات نهائيًا. اعمل نسخة احتياطية الأول لو محتاجها.%n%nلو اخترت "لا" البيانات هتفضل محفوظة، ولو سطبت KAMRA تاني هتلاقيها زي ما هي.
arabic.IconBackup=نسخة احتياطية من KAMRA
arabic.IconRestore=استرجاع نسخة احتياطية
arabic.IconStop=إيقاف KAMRA
arabic.IconGuide=دليل التسطيب والاستخدام

[Files]
Source: "{#SourceDir}\KAMRA.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\kamra.ico"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#SourceDir}\kamra-rootfs.tar.gz"; DestDir: "{app}"; Flags: ignoreversion nocompression
Source: "{#SourceDir}\prepare-windows.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion
#ifexist SourceDir + "\guide.pdf"
Source: "{#SourceDir}\guide.pdf"; DestDir: "{app}"; DestName: "KAMRA-guide.pdf"; Flags: ignoreversion
#endif
#ifexist SourceDir + "\wsl.msi"
Source: "{#SourceDir}\wsl.msi"; DestDir: "{tmp}"; Flags: deleteafterinstall nocompression
#endif

[Icons]
Name: "{commondesktop}\KAMRA"; Filename: "{app}\KAMRA.exe"; IconFilename: "{app}\kamra.ico"
Name: "{group}\KAMRA"; Filename: "{app}\KAMRA.exe"; IconFilename: "{app}\kamra.ico"
Name: "{group}\{cm:IconBackup}"; Filename: "{app}\KAMRA.exe"; Parameters: "--backup"; IconFilename: "{app}\kamra.ico"
Name: "{group}\{cm:IconRestore}"; Filename: "{app}\KAMRA.exe"; Parameters: "--restore"; IconFilename: "{app}\kamra.ico"
Name: "{group}\{cm:IconStop}"; Filename: "{app}\KAMRA.exe"; Parameters: "--stop"; IconFilename: "{app}\kamra.ico"
#ifexist SourceDir + "\guide.pdf"
Name: "{group}\{cm:IconGuide}"; Filename: "{app}\KAMRA-guide.pdf"
#endif
; Start the server in the background when anyone signs in to Windows
; (it does nothing for a Windows user who never set KAMRA up).
Name: "{commonstartup}\KAMRA server"; Filename: "{app}\KAMRA.exe"; Parameters: "--server"; IconFilename: "{app}\kamra.ico"

[Run]
Filename: "{app}\KAMRA.exe"; Description: "{cm:LaunchNow}"; Flags: postinstall nowait skipifsilent runasoriginaluser; Check: not NeedsReboot

[Code]
var
  RebootNeeded: Boolean;

function NeedsReboot: Boolean;
begin
  Result := RebootNeeded;
end;

procedure PrepareWindows;
var
  ResultCode: Integer;
  ResultFile, Msi, Line: String;
  Lines: TArrayOfString;
begin
  ResultFile := ExpandConstant('{tmp}\kamra-prepare.txt');
  Msi := ExpandConstant('{tmp}\wsl.msi');
  WizardForm.StatusLabel.Caption := CustomMessage('Preparing');
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\tools\prepare-windows.ps1') +
    '" -WslMsi "' + Msi + '" -ResultFile "' + ResultFile + '"',
    '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  RebootNeeded := False;
  if LoadStringsFromFile(ResultFile, Lines) and (GetArrayLength(Lines) > 0) then
  begin
    Line := Trim(Lines[0]);
    RebootNeeded := (Line = 'reboot');
  end
  else
    Log('prepare-windows.ps1 wrote no result (exit ' + IntToStr(ResultCode) + ')');
  Log('prepare-windows result: reboot=' + IntToStr(Ord(RebootNeeded)));
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
    PrepareWindows;
end;

function NeedRestart(): Boolean;
begin
  Result := RebootNeeded;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and RebootNeeded then
    WizardForm.FinishedLabel.Caption := CustomMessage('RebootNote');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
  RemoveData: Boolean;
begin
  if CurUninstallStep = usUninstall then
  begin
    Exec(ExpandConstant('{app}\KAMRA.exe'), '--stop --quiet', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    if UninstallSilent then
      RemoveData := ExpandConstant('{param:REMOVEDATA|0}') = '1'
    else
      RemoveData := MsgBox(CustomMessage('RemoveDataAsk'), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
    if RemoveData then
      Exec(ExpandConstant('{app}\KAMRA.exe'), '--remove-data --quiet', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;
end;
