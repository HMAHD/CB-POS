; ============================================================================
; CB POS - Inno Setup Installer Script
; ============================================================================
; Builds a professional Windows installer for CB POS.
;
; Prerequisites:
;   1. Build with PyInstaller:  pyinstaller cbpos.spec
;   2. Output directory:        dist/cbpos/  (one-dir mode)
;   3. Run Inno Setup Compiler on this file to produce the installer.
;
; Data safety:
;   - User data (database, settings, logs) lives in %LOCALAPPDATA%\CB POS
;   - This installer only writes application files to Program Files; the
;     one exception is creating the (empty) %LOCALAPPDATA%\CB POS folder
;     on first install if it doesn't exist yet -- it never reads, deletes,
;     or overwrites anything already inside it
;   - Updates install cleanly over the previous version
; ============================================================================

#define MyAppName "CB POS"
; Version can be overridden at build time via:
;   iscc /DMyAppVersion=1.2.0 cbpos.iss
#ifndef MyAppVersion
  #define MyAppVersion "1.5.0"
#endif
#define MyAppPublisher "Ceylon Byte"
#define MyAppURL "https://ceybyte.com"
#define MyAppExeName "cbpos.exe"
#define MyAppDescription "Free Point of Sale System for Sri Lankan Retail"

[Setup]
; Unique App ID — NEVER change this after first release (used for upgrades)
AppId={{B7E3F2A1-4D5C-6E8F-9A0B-1C2D3E4F5A6B}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}
AppUpdatesURL={#MyAppURL}
; 64-bit installer mode for Windows 10/11 64-bit (x64 and ARM64 with emulation)
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DefaultDirName={code:GetInstallDir}
DefaultGroupName={#MyAppName}
LicenseFile=..\LICENSE
DisableDirPage=yes
DisableProgramGroupPage=yes
; Installer output settings
OutputDir=..\dist\installer
OutputBaseFilename=CBPOSSetup-{#MyAppVersion}
SetupIconFile=..\cbpos\assets\ico\cbpos_multi.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/ultra64
SolidCompression=yes
; Modern installer look
WizardStyle=modern
; Corporate Navy + Cyan wizard artwork (534x1022 sidebar, 159x159 header icon — crisp up to 250% DPI)
WizardImageFile=wizard_large.png
WizardSmallImageFile=wizard_small.png
WizardImageStretch=yes
; Require admin for Program Files install
PrivilegesRequired=admin
; Allow upgrading over existing installation
UsePreviousAppDir=yes
; Minimum Windows 10
MinVersion=10.0
; Version info embedded in installer exe
VersionInfoVersion={#MyAppVersion}
VersionInfoCompany={#MyAppPublisher}
VersionInfoDescription={#MyAppDescription}
VersionInfoProductName={#MyAppName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"
Name: "startupicon"; Description: "Start {#MyAppName} when Windows starts"; GroupDescription: "Additional shortcuts:"

[Files]
; One-dir mode: copy entire PyInstaller output folder to Program Files
Source: "..\dist\cbpos\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
; Bundled User Guide PDF
Source: "..\docs\UserGuide.pdf"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
; Start Menu
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{group}\{#MyAppName} User Guide"; Filename: "{app}\UserGuide.pdf"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"

; Desktop shortcut (optional)
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon; IconFilename: "{app}\{#MyAppExeName}"

; Startup (optional)
Name: "{userstartup}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: startupicon

[Run]
; Launch after install
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; Clean up any files created at runtime in the install directory
Type: filesandordirs; Name: "{app}\__pycache__"

[Code]
// -------------------------------------------------------------------------
// Custom Pascal Script — pre-install and post-install hooks
// -------------------------------------------------------------------------

function GetInstallDir(Param: String): String;
var
  PrevDir: String;
begin
  // If upgrading an existing 32-bit install on 64-bit Windows, honor the legacy path
  if RegQueryStringValue(HKLM32, 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#SetupSetting("AppId")}_is1', 'Inno Setup: App Path', PrevDir) and (PrevDir <> '') then
    Result := PrevDir
  else
    Result := ExpandConstant('{autopf}\{#MyAppName}');
end;

function InitializeSetup(): Boolean;
begin
  // Check if the app is currently running and ask user to close it
  Result := True;
  if CheckForMutexes('CBPOSAppMutex') then
  begin
    MsgBox('{#MyAppName} is currently running.' + #13#10 +
           'Please close it before continuing the installation.',
           mbError, MB_OK);
    Result := False;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  DataDir: String;
  LegacyKey: String;
begin
  if CurStep = ssPostInstall then
  begin
    // Ensure user data directory exists
    DataDir := ExpandConstant('{localappdata}\{#MyAppName}');
    if not DirExists(DataDir) then
      ForceDirectories(DataDir);

    // Clean up legacy 32-bit uninstaller registry entry if migrating from 32-bit install
    LegacyKey := 'Software\Microsoft\Windows\CurrentVersion\Uninstall\{#SetupSetting("AppId")}_is1';
    if RegKeyExists(HKLM32, LegacyKey) then
      RegDeleteKeyIncludingSubkeys(HKLM32, LegacyKey);
  end;
end;
