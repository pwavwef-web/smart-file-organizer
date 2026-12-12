#define AppName "Smart File Organizer"
#ifndef AppVersion
  #define AppVersion "2.4.0"
#endif

[Setup]
AppId={{D7874C78-866F-4E65-A04D-21351FF07770}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher=Francis Pwavwe
AppPublisherURL=https://github.com/pwavwef-web/smart-file-organizer
AppSupportURL=https://github.com/pwavwef-web/smart-file-organizer/issues
AppUpdatesURL=https://github.com/pwavwef-web/smart-file-organizer/releases
AppCopyright=MIT License
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}
VersionInfoDescription={#AppName} Setup
MinVersion=10.0
; Setup writes a log to %TEMP% (Setup Log *.txt) so failed installs can be diagnosed.
SetupLogging=yes
DefaultDirName={localappdata}\Programs\Smart File Organizer
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\release
OutputBaseFilename=SmartFileOrganizer-Setup-{#AppVersion}
SetupIconFile=..\smart_sorter\assets\organizer.ico
UninstallDisplayIcon={app}\SmartFileOrganizer.exe
UninstallDisplayName={#AppName}
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
LicenseFile=..\LICENSE
CloseApplications=yes
RestartApplications=no
ChangesAssociations=no

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; GroupDescription: "Easy access:"
Name: "contextmenu"; Description: "Add Smart File Organizer to the right-click menu for files and folders"; GroupDescription: "Easy access:"

[Files]
Source: "..\dist\SmartFileOrganizer\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\LICENSE"; DestDir: "{app}"; Flags: ignoreversion

[InstallDelete]
; Clear the previous build's bundled files so stale modules never linger.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\SmartFileOrganizer.exe"; AppUserModelID: "SmartFileOrganizer.Desktop"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\SmartFileOrganizer.exe"; Tasks: desktopicon; AppUserModelID: "SmartFileOrganizer.Desktop"

[Registry]
; The app writes its Explorer menus itself (SmartFileOrganizer.exe --register-shell, run below), so
; Setup and Settings › App always agree. These lines only make sure uninstalling removes every key,
; even if the app can no longer run by then.
Root: HKA; Subkey: "Software\Classes\*\shell\SmartFileOrganizer"; ValueType: none; Flags: uninsdeletekey dontcreatekey
Root: HKA; Subkey: "Software\Classes\SmartFileOrganizer.FilesMenu"; ValueType: none; Flags: uninsdeletekey dontcreatekey
Root: HKA; Subkey: "Software\Classes\CLSID\{{98863A73-E6DE-4E3A-ACD2-897E15502236}"; ValueType: none; Flags: uninsdeletekey dontcreatekey
Root: HKA; Subkey: "Software\Classes\CLSID\{{59E63D57-9012-40E1-A6D5-DF8E07A082D0}"; ValueType: none; Flags: uninsdeletekey dontcreatekey
Root: HKA; Subkey: "Software\Classes\Directory\shell\SmartFileOrganizer"; ValueType: none; Flags: uninsdeletekey dontcreatekey
Root: HKA; Subkey: "Software\Classes\Directory\Background\shell\SmartFileOrganizer"; ValueType: none; Flags: uninsdeletekey dontcreatekey
; The app may add an "open at sign-in" entry from Settings; remove it on uninstall.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "SmartFileOrganizer"; Flags: uninsdeletevalue dontcreatekey

[Run]
; Right-click menus: "Smart File Organizer > Sort now / Preview" on files, "Tidy with..." on folders.
Filename: "{app}\SmartFileOrganizer.exe"; Parameters: "--register-shell"; StatusMsg: "Adding Smart File Organizer to Explorer's right-click menu..."; Tasks: contextmenu; Flags: runhidden waituntilterminated
Filename: "{app}\SmartFileOrganizer.exe"; Parameters: "--unregister-shell"; Tasks: not contextmenu; Flags: runhidden waituntilterminated
Filename: "{app}\SmartFileOrganizer.exe"; Description: "Open {#AppName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{app}\SmartFileOrganizer.exe"; Parameters: "--unregister-shell"; RunOnceId: "RemoveExplorerMenu"; Flags: runhidden waituntilterminated
