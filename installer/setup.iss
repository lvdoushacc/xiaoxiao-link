; 小小互联的安装包。先打包出 dist\小小互联，再用 Inno Setup 编译（build.ps1 会一起做好）
#define Name "小小互联"
#define Version "1.0.0"

[Setup]
AppId={{B7C2E0D4-6A35-4F1B-9C58-2F0E61A7D913}
AppName={#Name}
AppVersion={#Version}
AppPublisher={#Name}
VersionInfoVersion={#Version}
VersionInfoDescription={#Name}安装包
; 装在哪里由用户选；再次安装时默认还是上次的位置
DefaultDirName={autopf}\{#Name}
DisableDirPage=no
UsePreviousAppDir=yes
DisableProgramGroupPage=yes
; 要管理员权限：装“发现服务”和防火墙放行，手机才找得到电脑。/CURRENTUSER 只用来测试，会跳过这两样
PrivilegesRequired=admin
PrivilegesRequiredOverridesAllowed=commandline
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0
SetupIconFile=..\icon.ico
UninstallDisplayIcon={app}\{#Name}.exe
UninstallDisplayName={#Name}
WizardStyle=modern
CloseApplications=no
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
OutputDir=..\dist
OutputBaseFilename={#Name}安装包

[Languages]
Name: "zh"; MessagesFile: "compiler:Default.isl,chinese.isl"

[Tasks]
Name: "desktop"; Description: "在桌面放一个图标"

[Files]
Source: "..\dist\{#Name}\*"; DestDir: "{app}"; Excludes: "mDNSResponder.exe"; Flags: ignoreversion recursesubdirs createallsubdirs
; 发现服务可能正在运行，已经有了就不覆盖
Source: "..\dist\{#Name}\uxplay\mDNSResponder.exe"; DestDir: "{app}\uxplay"; Flags: onlyifdoesntexist

[Icons]
Name: "{autoprograms}\{#Name}"; Filename: "{app}\{#Name}.exe"; AppUserModelID: "XiaoXiaoHuLian"
Name: "{autodesktop}\{#Name}"; Filename: "{app}\{#Name}.exe"; AppUserModelID: "XiaoXiaoHuLian"; Tasks: desktop

[Run]
Filename: "{app}\{#Name}.exe"; Description: "现在打开{#Name}"; Flags: nowait postinstall skipifsilent

[Code]
const
  Service = 'SYSTEM\CurrentControlSet\Services\Bonjour Service';
  Rule = '小小互联（安装版）';

procedure Quiet(const Exe, Params: String);
var Code: Integer;
begin
  if not Exec(Exe, Params, '', SW_HIDE, ewWaitUntilTerminated, Code) then
    Log('没能运行：' + Exe)
  else
    Log(Exe + ' ' + Params + ' -> ' + IntToStr(Code));
end;

{ 只关掉装在这个文件夹里的小小互联，别处的不碰 }
procedure CloseOurs;
var Dir: String;
begin
  Dir := ExpandConstant('{app}\');
  StringChangeEx(Dir, '''', '''''', True);
  Quiet(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
    '-NoProfile -Command "Get-Process 小小互联,小小互联投屏,uxplay-windows -ErrorAction SilentlyContinue | ' +
    'Where-Object { $_.Path -and $_.Path.StartsWith(''' + Dir + ''', ''OrdinalIgnoreCase'') } | Stop-Process -Force; Start-Sleep -Milliseconds 500"');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  if FileExists(ExpandConstant('{app}\{#Name}.exe')) then CloseOurs;
  Result := '';
end;

{ 电脑上的发现服务是不是我们装的那一个 }
function ServiceIsOurs: Boolean;
var Path: String;
begin
  Result := RegQueryStringValue(HKLM, Service, 'ImagePath', Path) and
    (Pos(Lowercase(ExpandConstant('{app}\')), Lowercase(Path)) > 0);
end;

procedure Allow(const Exe: String);
begin
  Quiet(ExpandConstant('{sys}\netsh.exe'), 'advfirewall firewall add rule name="' + Rule + '" dir=in action=allow profile=private program="' + ExpandConstant('{app}\') + Exe + '"');
end;

procedure CurStepChanged(Step: TSetupStep);
begin
  if (Step <> ssPostInstall) or not IsAdminInstallMode then Exit;
  if not RegKeyExists(HKLM, Service) then  { 别的软件装过就直接用，不重复装 }
    Quiet(ExpandConstant('{app}\uxplay\mDNSResponder.exe'), '-install');
  Quiet(ExpandConstant('{sys}\netsh.exe'), 'advfirewall firewall delete rule name="' + Rule + '"');
  Allow('{#Name}.exe');
  Allow('uxplay\小小互联投屏.exe');
  Allow('uxplay\uxplay-windows.exe');
  if ServiceIsOurs then Allow('uxplay\mDNSResponder.exe');
end;

procedure CurUninstallStepChanged(Step: TUninstallStep);
begin
  if Step <> usUninstall then Exit;
  CloseOurs;
  if not IsAdminInstallMode then Exit;
  if ServiceIsOurs then Quiet(ExpandConstant('{app}\uxplay\mDNSResponder.exe'), '-remove');
  Quiet(ExpandConstant('{sys}\netsh.exe'), 'advfirewall firewall delete rule name="' + Rule + '"');
end;
