#define AppName "Smart File Organizer"
#ifndef AppVersion
  #define AppVersion "2.2.0"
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
Name: "contextmenu"; Description: "Add ""Tidy with Smart File Organizer"" to the folder right-click menu"; GroupDescription: "Easy access:"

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
; Right-click a folder (or the empty space inside one) -> preview it straight away.
Root: HKA; Subkey: "Software\Classes\Directory\shell\SmartFileOrganizer"; ValueType: string; ValueName: ""; ValueData: "Tidy with Smart File Organizer"; Tasks: contextmenu; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\Directory\shell\SmartFileOrganizer"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\SmartFileOrganizer.exe"",0"; Tasks: contextmenu
Root: HKA; Subkey: "Software\Classes\Directory\shell\SmartFileOrganizer\command"; ValueType: string; ValueName: ""; ValueData: """{app}\SmartFileOrganizer.exe"" --folder ""%1"""; Tasks: contextmenu
Root: HKA; Subkey: "Software\Classes\Directory\Background\shell\SmartFileOrganizer"; ValueType: string; ValueName: ""; ValueData: "Tidy this folder with Smart File Organizer"; Tasks: contextmenu; Flags: uninsdeletekey
Root: HKA; Subkey: "Software\Classes\Directory\Background\shell\SmartFileOrganizer"; ValueType: string; ValueName: "Icon"; ValueData: """{app}\SmartFileOrganizer.exe"",0"; Tasks: contextmenu
Root: HKA; Subkey: "Software\Classes\Directory\Background\shell\SmartFileOrganizer\command"; ValueType: string; ValueName: ""; ValueData: """{app}\SmartFileOrganizer.exe"" --folder ""%V"""; Tasks: contextmenu
; The app may add an "open at sign-in" entry from Settings; remove it on uninstall.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: none; ValueName: "SmartFileOrganizer"; Flags: uninsdeletevalue dontcreatekey

[Run]
Filename: "{app}\SmartFileOrganizer.exe"; Description: "Open {#AppName}"; Flags: nowait postinstall skipifsilent
