; The installer (sweep_01.md M6.3). Built by packaging\build_installer.py, which
; passes AppVersion, NumericVersion, SourceDir, OutputDir and IconFile.
;
; Switches for the app updater (M7.2) and scripts:
;   /VERYSILENT /SUPPRESSMSGBOXES /NORESTART   install without any window
;   /RELAUNCH=1                                start the app afterwards
; Uninstaller: /VERYSILENT keeps the user's data; add /DELETEDATA=1 to remove it.

#define AppName "Get That Vid"
#define ExeName "GetThatVid.exe"
#define Site "https://github.com/muizzusman/get-that-vid"

[Setup]
; Never change AppId: it is how a new version finds the old one.
AppId={{6B0E2F0C-6E0B-4C57-9C0E-2D1B7C7F5A43}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppName}
AppPublisherURL={#Site}
AppSupportURL={#Site}/issues
AppUpdatesURL={#Site}/releases
VersionInfoVersion={#NumericVersion}
; For this user only, so no administrator is needed: %LOCALAPPDATA%\Programs
PrivilegesRequired=lowest
DefaultDirName={autopf}\{#AppName}
DisableProgramGroupPage=yes
; Qt 6 needs Windows 10 1809 or newer, 64-bit
MinVersion=10.0.17763
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern dynamic
SetupIconFile={#IconFile}
UninstallDisplayIcon={app}\{#ExeName}
UninstallDisplayName={#AppName}
ChangesAssociations=yes
CloseApplications=yes
RestartApplications=no
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
LZMANumBlockThreads=4
OutputDir={#OutputDir}
OutputBaseFilename=GetThatVid-Setup-{#AppVersion}

[Tasks]
Name: desktopicon; Description: "Create a &desktop shortcut"; Flags: unchecked
Name: linkhandler; Description: "Let web pages open videos in {#AppName} (getthatvid:// &links)"; Flags: unchecked

[InstallDelete]
; Files the new version no longer has. Only over an earlier install, never in a
; folder that merely has the same names in it.
Type: filesandordirs; Name: "{app}\_internal"; Check: IsUpgrade
Type: filesandordirs; Name: "{app}\bin"; Check: IsUpgrade
Type: filesandordirs; Name: "{app}\licenses"; Check: IsUpgrade

[Files]
Source: "{#SourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#ExeName}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#ExeName}"; Tasks: desktopicon

[Registry]
Root: HKA; Subkey: "Software\Classes\getthatvid"; Flags: uninsdeletekey; Tasks: linkhandler
Root: HKA; Subkey: "Software\Classes\getthatvid"; ValueType: string; ValueData: "URL:{#AppName}"; Tasks: linkhandler
Root: HKA; Subkey: "Software\Classes\getthatvid"; ValueType: string; ValueName: "URL Protocol"; ValueData: ""; Tasks: linkhandler
Root: HKA; Subkey: "Software\Classes\getthatvid\DefaultIcon"; ValueType: string; ValueData: "{app}\{#ExeName},0"; Tasks: linkhandler
; --open-link must stay first: the app then treats everything after it as the link,
; so a crafted link can't add options.
Root: HKA; Subkey: "Software\Classes\getthatvid\shell\open\command"; ValueType: string; ValueData: """{app}\{#ExeName}"" --open-link ""%1"""; Tasks: linkhandler

[Run]
Filename: "{app}\{#ExeName}"; Description: "Start {#AppName}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\{#ExeName}"; Flags: nowait; Check: ShouldRelaunch

[Code]
var
  DeleteData: Boolean;

function IsUpgrade: Boolean;
begin
  Result := FileExists(ExpandConstant('{app}\{#ExeName}'));
end;

function ShouldRelaunch: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

{ The app hides in the tray when its window is closed, so it is asked to quit.
  Running downloads are paused and can be resumed later. }
function QuitApp: Boolean;
var
  Code: Integer;
  Exe: String;
begin
  Exe := ExpandConstant('{app}\{#ExeName}');
  Result := True;
  if FileExists(Exe) then
    Result := Exec(Exe, '--quit', '', SW_HIDE, ewWaitUntilTerminated, Code) and (Code = 0);
  if not Result then
    Log('The app did not quit');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  { If this fails, Setup itself offers to close the app (CloseApplications). }
  QuitApp;
end;

{ The same folder as paths.py }
function DataDir: String;
begin
  Result := GetEnv('GETTHATVID_HOME');
  if Result = '' then
    Result := ExpandConstant('{localappdata}\GetThatVid');
end;

function InitializeUninstall: Boolean;
begin
  Result := True;
  if UninstallSilent then
    DeleteData := ExpandConstant('{param:DELETEDATA|0}') = '1'
  else if DirExists(DataDir) then
    DeleteData := MsgBox('Also delete your settings, queue and history?' + #13#10#13#10 +
      'Choose No if you may install {#AppName} again. Videos you downloaded are never deleted.',
      mbConfirmation, MB_YESNO or MB_DEFBUTTON2) = IDYES;
end;

{ Only what the app itself writes there: someone may have chosen a folder inside
  it for downloads. }
procedure DeleteUserData;
var
  Dir: String;
begin
  Dir := AddBackslash(DataDir);
  DelTree(Dir + 'settings.json*', False, True, False);
  DelTree(Dir + 'getthatvid.db*', False, True, False);
  DelTree(Dir + 'logs', True, True, True);
  DelTree(Dir + 'runtime', True, True, True);
  RemoveDir(DataDir);
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step = usUninstall then
    QuitApp;
  if (Step = usPostUninstall) and DeleteData then
    DeleteUserData;
end;
