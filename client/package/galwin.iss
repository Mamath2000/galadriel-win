; Installeur de GalWin (homelab#511), appelé par build.py : ISCC /DVersion=X.Y.Z /DApp=build\GalWin galwin.iss
; Par utilisateur, sans droits d'administrateur. Réglages (%LOCALAPPDATA%\GalWin) et photos ne sont jamais touchés, ni à
; la mise à jour ni à la désinstallation.
#ifndef Version
  #error Version manquante : passer par client/package/build.py --installer
#endif

[Setup]
AppId={{6E0B5B0E-5B0F-4C1C-9C57-2C9E3B7D1F42}
AppName=GalWin
AppVersion={#Version}
AppPublisher=Mamath2000
AppPublisherURL=https://github.com/Mamath2000/galadriel-win
VersionInfoVersion={#Version}
DefaultDirName={localappdata}\Programs\GalWin
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.17763
OutputBaseFilename=GalWin-Setup-{#Version}
SetupIconFile={#App}\GalWin.ico
UninstallDisplayIcon={app}\GalWin.ico
LicenseFile={#App}\LICENSE.txt
WizardStyle=modern
Compression=lzma2/max
SolidCompression=yes
CloseApplications=force
RestartApplications=no

[Languages]
Name: "fr"; MessagesFile: "compiler:Languages\French.isl"

[Tasks]
Name: "desktop"; Description: "Créer un raccourci sur le Bureau"

; Rien ne doit rester de la version précédente : un module Python supprimé serait encore importé.
[InstallDelete]
Type: filesandordirs; Name: "{app}\python"
Type: filesandordirs; Name: "{app}\site-packages"
Type: filesandordirs; Name: "{app}\server"
Type: filesandordirs; Name: "{app}\client"
Type: filesandordirs; Name: "{app}\frontend"
Type: filesandordirs; Name: "{app}\tools"

[Files]
Source: "{#App}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{autoprograms}\GalWin"; Filename: "{app}\python\GalWin.exe"; Parameters: """{app}\client\galwin\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\GalWin.ico"; AppUserModelID: "GalWin.App"
Name: "{autodesktop}\GalWin"; Filename: "{app}\python\GalWin.exe"; Parameters: """{app}\client\galwin\launcher.py"""; WorkingDir: "{app}"; IconFilename: "{app}\GalWin.ico"; AppUserModelID: "GalWin.App"; Tasks: desktop

[Run]
Filename: "{app}\python\GalWin.exe"; Parameters: """{app}\client\galwin\launcher.py"""; WorkingDir: "{app}"; Description: "Ouvrir GalWin"; Flags: nowait postinstall skipifsilent
Filename: "{app}\python\GalWin.exe"; Parameters: """{app}\client\galwin\launcher.py"""; WorkingDir: "{app}"; Flags: nowait; Check: Relaunch

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
const
  AppMutex = 'Local\GalWin-App'; { client/galwin/windowed.py }

{ Mise à jour lancée par GalWin : le rouvrir à la fin }
function Relaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;

{ GalWin lance l'installeur en se fermant : lui laisser le temps de finir. Ouvert à la main, il faut le fermer. }
function Closed(Seconds: Integer): Boolean;
var
  I: Integer;
begin
  for I := 1 to Seconds * 4 do
  begin
    if not CheckForMutexes(AppMutex) then
      break;
    Sleep(250);
  end;
  Result := not CheckForMutexes(AppMutex);
end;

function AskToClose: Boolean;
begin
  Result := Closed(1);
  while not Result do
  begin
    if SuppressibleMsgBox('GalWin est ouvert. Fermez-le, puis continuez.', mbError, MB_RETRYCANCEL, IDCANCEL) <> IDRETRY then
      exit;
    Result := Closed(2);
  end;
end;

function InitializeSetup: Boolean;
begin
  if WizardSilent then
    Result := Closed(30) or AskToClose
  else
    Result := AskToClose;
end;

function InitializeUninstall: Boolean;
begin
  Result := AskToClose;
end;
