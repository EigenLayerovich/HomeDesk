; Builds HomeDesk-Setup.exe with Inno Setup 6:  iscc /DVersion=1.1.0 packaging\windows\HomeDesk.iss
; A wizard around scripts\install-windows.ps1, plus an entry in "Installed apps" for removal.
#ifndef Version
  #define Version "0.0.0"
#endif

[Setup]
AppId={{6D2F0B0E-6B1B-4C2B-9A55-3B7C1F0E7A41}
AppName=HomeDesk
AppVersion={#Version}
AppPublisher=HomeDesk
AppPublisherURL=https://github.com/EigenLayerovich/HomeDesk
DefaultDirName={commonpf64}\HomeDesk
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
PrivilegesRequired=admin
MinVersion=10.0
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
SetupIconFile=packaging\windows\homedesk.ico
UninstallDisplayIcon={app}\setup\homedesk.ico
CloseApplications=no
SourceDir=..\..
OutputDir=dist
OutputBaseFilename=HomeDesk-Setup

[InstallDelete]
Type: filesandordirs; Name: "{app}\setup"

[Files]
Source: "agent\*"; DestDir: "{app}\setup\agent"; Excludes: "__pycache__"; Flags: recursesubdirs ignoreversion
Source: "hub\*"; DestDir: "{app}\setup\hub"; Excludes: "__pycache__"; Flags: recursesubdirs ignoreversion
Source: "web\*"; DestDir: "{app}\setup\web"; Flags: recursesubdirs ignoreversion
Source: "constraints.txt"; DestDir: "{app}\setup"; Flags: ignoreversion
Source: "scripts\install-windows.ps1"; DestDir: "{app}\setup\scripts"; Flags: ignoreversion
Source: "packaging\windows\homedesk.ico"; DestDir: "{app}\setup"; Flags: ignoreversion

[Icons]
Name: "{autoprograms}\HomeDesk"; Filename: "http://localhost:8765"; IconFilename: "{app}\setup\homedesk.ico"; Check: IsHub

[Run]
Filename: "http://localhost:8765"; Description: "Open HomeDesk"; Flags: postinstall shellexec skipifsilent nowait; Check: ReadyHub

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -File ""{app}\setup\scripts\install-windows.ps1"" -Uninstall"; Flags: runhidden waituntilterminated; RunOnceId: "RemoveHomeDesk"

[UninstallDelete]
Type: filesandordirs; Name: "{app}"

[Code]
var
  RolePage: TInputOptionWizardPage;
  HubPage, CodePage: TInputQueryWizardPage;
  HadHub, HadAgent, Failed: Boolean;

function SettingsFile(Name: String): String;
begin
  Result := GetEnv('USERPROFILE') + '\.homedesk\' + Name;
end;

function HasPassword: Boolean;
var Content: AnsiString;
begin
  Result := LoadStringFromFile(SettingsFile('hub.json'), Content) and (Pos('password_hash', String(Content)) > 0);
end;

{ An update keeps everything as it is and asks nothing. }
function IsUpdate: Boolean;
begin
  Result := HadHub or HadAgent;
end;

function IsHub: Boolean;
begin
  Result := HadHub or ((not HadAgent) and (RolePage.SelectedValueIndex = 0));
end;

function ReadyHub: Boolean;
begin
  Result := IsHub and not Failed;
end;

procedure InitializeWizard;
begin
  HadHub := HasPassword;
  HadAgent := FileExists(SettingsFile('agent.json'));
  RolePage := CreateInputOptionPage(wpWelcome, 'What is this computer?',
    'HomeDesk needs one computer that is always on. Your phone and your other computers connect to it.', '', True, False);
  RolePage.Add('My always-on computer (set this one up first)');
  RolePage.Add('Another computer (I have a connection code)');
  RolePage.SelectedValueIndex := 0;
  HubPage := CreateInputQueryPage(RolePage.ID, 'Your password',
    'You sign in to HomeDesk with this password, from your phone or any browser.',
    'Anyone who knows it can control your computers, so choose a long one that you use nowhere else.');
  HubPage.Add('Name of this computer:', False);
  HubPage.Add('Password (at least 10 characters):', True);
  HubPage.Add('Repeat the password:', True);
  HubPage.Values[0] := GetEnv('COMPUTERNAME');
  CodePage := CreateInputQueryPage(HubPage.ID, 'Connection code', 'This connects the computer to your HomeDesk.',
    'Open HomeDesk on your phone or in a browser on this computer, choose "Add or remove a computer", create a code and paste it here.');
  CodePage.Add('Connection code:', False);
end;

function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := False;
  if PageID = RolePage.ID then Result := IsUpdate
  else if PageID = HubPage.ID then Result := IsUpdate or (RolePage.SelectedValueIndex <> 0)
  else if PageID = CodePage.ID then Result := IsUpdate or (RolePage.SelectedValueIndex <> 1);
end;

function NextButtonClick(CurPageID: Integer): Boolean;
var Code: String;
begin
  Result := True;
  if WizardSilent then Exit;
  if CurPageID = HubPage.ID then begin
    if Length(HubPage.Values[1]) < 10 then begin
      MsgBox('Please use at least 10 characters.', mbError, MB_OK);
      Result := False;
    end else if HubPage.Values[1] <> HubPage.Values[2] then begin
      MsgBox('The two passwords are not the same.', mbError, MB_OK);
      Result := False;
    end;
  end else if CurPageID = CodePage.ID then begin
    Code := Trim(CodePage.Values[0]);
    if (Pos('http', Code) <> 1) or (Pos('#', Code) = 0) or (Length(Code) < 50) then begin
      MsgBox('That is not a complete connection code. It looks like https://...#1a2b3c4d.xxxxxxxx', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Answers, Log, Script, Arguments: String;
  Lines: TArrayOfString;
  Content: AnsiString;
  Code: Integer;
begin
  if CurStep <> ssPostInstall then Exit;
  WizardForm.StatusLabel.Caption := 'Downloading Python and components, then starting HomeDesk. This takes a few minutes...';
  WizardForm.FilenameLabel.Caption := '';
  WizardForm.ProgressGauge.Style := npbstMarquee;
  Answers := ExpandConstant('{param:ANSWERS}');            { for unattended installation }
  if (Answers = '') and not IsUpdate then begin
    Answers := ExpandConstant('{tmp}\answers.txt');
    SetArrayLength(Lines, 4);
    if IsHub then Lines[0] := 'both' else Lines[0] := 'agent';
    Lines[1] := Trim(HubPage.Values[0]);
    Lines[2] := HubPage.Values[1];
    Lines[3] := Trim(CodePage.Values[0]);
    SaveStringsToUTF8File(Answers, Lines, False);
  end;
  Log := ExpandConstant('{localappdata}\HomeDesk\logs\setup.log');
  ForceDirectories(ExtractFileDir(Log));
  Script := ExpandConstant('{app}\setup\scripts\install-windows.ps1');
  Arguments := '/D /C ""' + ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe') +
    '" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + Script + '"';
  if Answers <> '' then Arguments := Arguments + ' -AnswersFile "' + Answers + '"';
  Arguments := Arguments + ' > "' + Log + '" 2>&1"';
  Failed := not Exec(ExpandConstant('{cmd}'), Arguments, '', SW_HIDE, ewWaitUntilTerminated, Code) or (Code <> 0);
  WizardForm.ProgressGauge.Style := npbstNormal;
  if Failed then begin
    LoadStringFromFile(Log, Content);
    SuppressibleMsgBox('HomeDesk could not be set up completely:' + #13#10#13#10 +
      Copy(String(Content), Length(String(Content)) - 600, 601) + #13#10#13#10 +
      'Please check your internet connection and run the installer again. Details: ' + Log, mbCriticalError, MB_OK, IDOK);
  end;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID <> wpFinished then Exit;
  if Failed then
    WizardForm.FinishedLabel.Caption := 'HomeDesk could not be set up completely. Please run the installer again.'
  else if IsHub then
    WizardForm.FinishedLabel.Caption := 'HomeDesk is running and starts whenever you sign in. The page that opens next explains how to connect your phone.' + #13#10#13#10 +
      'Tip: keep this computer awake (Settings > System > Power > Sleep: Never).'
  else
    WizardForm.FinishedLabel.Caption := 'HomeDesk is running and starts whenever you sign in. This computer now appears in HomeDesk on your phone.';
end;

function GetCustomSetupExitCode: Integer;
begin
  if Failed then Result := 1 else Result := 0;
end;
