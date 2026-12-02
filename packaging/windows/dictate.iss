; Inno Setup script for Dictate (Windows, per user, no admin rights).
;
;   ISCC.exe /DAppVersion=1.2.3 packaging\windows\dictate.iss
;   ISCC.exe /DAppVersion=1.2.3 /DTestBuild packaging\windows\dictate.iss   (test variant)
;
; Built by packaging\windows\build.ps1, which first runs PyInstaller into
; packaging\dist\Dictate. Installs into %LOCALAPPDATA%\Programs\Dictate.
; Settings (%APPDATA%\Dictate) and models (%LOCALAPPDATA%\Dictate) stay where
; the script install keeps them, so an existing user keeps everything; the
; Start Menu and Startup shortcuts are called "Brepper Dictate"; the older
; "Dictate" shortcuts (install.ps1, installers up to 0.9.6) are removed.
;
; The test variant (/DTestBuild) has its own AppId and name "Dictate Test",
; creates no shortcuts, no autostart, never starts the app and leaves running
; programs alone, so it can be installed and removed next to a real Dictate.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#ifndef NumVersion
  #define NumVersion AppVersion
#endif
#ifndef SourceDir
  #define SourceDir "..\dist\Dictate"
#endif
#ifndef BuildDir
  #define BuildDir "..\build"
#endif
#ifndef OutputDir
  #define OutputDir "..\dist"
#endif

#ifdef TestBuild
  #define AppName "Brepper Dictate Test"
  #define AppIdGuid "{{B9FA682C-3A17-4010-8EAD-22E617391AA6}"
  #define DirName "DictateTest"
  #define SetupBase "Dictate-Test-Setup-" + AppVersion
#else
  #define AppName "Brepper Dictate"
  #define AppIdGuid "{{D52AE457-7034-4FFD-B471-6D9F9665DEE4}"
  #define DirName "Dictate"
  #define SetupBase "Dictate-Setup-" + AppVersion
#endif

[Setup]
AppId={#AppIdGuid}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=winidi
AppPublisherURL=https://github.com/winidi/dictate
AppSupportURL=https://github.com/winidi/dictate/issues
AppUpdatesURL=https://github.com/winidi/dictate/releases
VersionInfoVersion={#NumVersion}
VersionInfoProductName=Brepper Dictate
VersionInfoDescription=Brepper Dictate Setup
; Per user: no UAC prompt, files under %LOCALAPPDATA%\Programs, uninstall
; entry under HKCU. Nothing asks for a folder or a Start Menu group.
PrivilegesRequired=lowest
DefaultDirName={localappdata}\Programs\{#DirName}
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableWelcomePage=yes
UsePreviousAppDir=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
SetupIconFile={#BuildDir}\dictate.ico
UninstallDisplayIcon={app}\Dictate.exe
UninstallDisplayName={#AppName}
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
OutputDir={#OutputDir}
OutputBaseFilename={#SetupBase}
#ifdef TestBuild
CloseApplications=no
#else
; An upgrade closes a running Dictate (Restart Manager) before replacing files.
; In a silent run (the in-app updater: /VERYSILENT /SUPPRESSMSGBOXES) Setup
; closes it without asking; PrepareToInstall below first waits for Dictate to
; quit by itself and then ends a leftover one, since a tray app may not answer
; the Restart Manager. Not restarted by the Restart Manager: [Run] starts it.
CloseApplications=yes
RestartApplications=no
#endif
ShowLanguageDialog=auto
LanguageDetectionMethod=uilanguage

[Languages]
Name: "de"; MessagesFile: "compiler:Languages\German.isl"
Name: "en"; MessagesFile: "compiler:Default.isl"

[CustomMessages]
de.AutostartTask=Brepper Dictate beim Anmelden automatisch starten
en.AutostartTask=Start Brepper Dictate automatically when I sign in
de.StartGroup=Zusätzliche Optionen:
en.StartGroup=Additional options:
de.LaunchApp=Brepper Dictate jetzt starten
en.LaunchApp=Start Brepper Dictate now
de.ShortcutComment=Sprache diktieren, Text erscheint an der Schreibmarke
en.ShortcutComment=Voice dictation, the text appears at the cursor
de.DeleteData=Sollen auch die Einstellungen und die heruntergeladenen Sprachmodelle von Brepper Dictate gelöscht werden?%n%n%1%n%2%n%nMit „Nein“ bleiben sie für eine spätere Installation erhalten.
en.DeleteData=Also delete Brepper Dictate's settings and the downloaded speech models?%n%n%1%n%2%n%nChoose "No" to keep them for a later installation.

#ifndef TestBuild
[Tasks]
Name: "autostart"; Description: "{cm:AutostartTask}"; GroupDescription: "{cm:StartGroup}"
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:StartGroup}"; Flags: unchecked
#endif

[InstallDelete]
; An upgrade replaces the whole bundle: files a newer build no longer has
; must not linger next to the new ones.
Type: filesandordirs; Name: "{app}\_internal"
#ifndef TestBuild
; Autostart left unticked: an older Startup shortcut must not keep starting it.
Type: files; Name: "{userstartup}\Brepper Dictate.lnk"; Tasks: not autostart
; The shortcuts were called "Dictate" up to 0.9.6 (and with install.ps1).
; Without this an update leaves them next to the new "Brepper Dictate" ones,
; and an old Startup shortcut would start it a second time.
Type: files; Name: "{autoprograms}\Dictate.lnk"
Type: files; Name: "{autodesktop}\Dictate.lnk"
Type: files; Name: "{userstartup}\Dictate.lnk"
#endif

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

#ifndef TestBuild
[Icons]
Name: "{autoprograms}\Brepper Dictate"; Filename: "{app}\Dictate.exe"; WorkingDir: "{app}"; Comment: "{cm:ShortcutComment}"; AppUserModelID: "winidi.Dictate"
Name: "{autodesktop}\Brepper Dictate"; Filename: "{app}\Dictate.exe"; WorkingDir: "{app}"; Comment: "{cm:ShortcutComment}"; AppUserModelID: "winidi.Dictate"; Tasks: desktopicon
Name: "{userstartup}\Brepper Dictate"; Filename: "{app}\Dictate.exe"; WorkingDir: "{app}"; Comment: "{cm:ShortcutComment}"; Tasks: autostart

[Run]
Filename: "{app}\Dictate.exe"; Description: "{cm:LaunchApp}"; Flags: nowait postinstall skipifsilent
; A silent run is an update from inside Dictate, which quit for it: start it again.
Filename: "{app}\Dictate.exe"; WorkingDir: "{app}"; Flags: nowait; Check: WizardSilent

[UninstallRun]
; The uninstaller cannot remove a running Dictate.exe; end the one from this folder only.
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -Command ""Get-Process Dictate -ErrorAction SilentlyContinue | Where-Object {{ $_.Path -like '{app}\*' } | Stop-Process -Force"""; Flags: runhidden; RunOnceId: "StopDictate"
#endif

#ifndef TestBuild
[Code]
// Silent run (the in-app updater): Dictate quits by itself before it starts
// Setup. Wait up to 15 s for a Dictate.exe from this folder to end, then end
// what is left, so no file is in use. An interactive run keeps the usual
// "close applications" page.
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  App, Cmd: String;
  ResultCode: Integer;
begin
  Result := '';
  if not WizardSilent then
    Exit;
  App := ExpandConstant('{app}');
  StringChangeEx(App, '''', '''''', True);
  Cmd := '-NoProfile -NonInteractive -Command "$p = Get-Process Dictate -ErrorAction SilentlyContinue | ' +
    'Where-Object { $_.Path -like ''' + App + '\*'' }; ' +
    'if ($p) { $p | Wait-Process -Timeout 15 -ErrorAction SilentlyContinue; ' +
    '$p | Stop-Process -Force -ErrorAction SilentlyContinue; Start-Sleep -Milliseconds 500 }"';
  Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'), Cmd, '', SW_HIDE,
    ewWaitUntilTerminated, ResultCode);
end;

// After uninstalling, offer to remove settings and models too (default: keep).
// Never asked in a silent uninstall, so an upgrade or a script keeps them.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Cfg, Data: String;
begin
  if (CurUninstallStep = usPostUninstall) and not UninstallSilent then
  begin
    Cfg := ExpandConstant('{userappdata}\Dictate');
    Data := ExpandConstant('{localappdata}\Dictate');
    if (DirExists(Cfg) or DirExists(Data)) and
       (MsgBox(FmtMessage(CustomMessage('DeleteData'), [Cfg, Data]), mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES) then
    begin
      DelTree(Cfg, True, True, True);
      DelTree(Data, True, True, True);
    end;
  end;
end;
#endif
