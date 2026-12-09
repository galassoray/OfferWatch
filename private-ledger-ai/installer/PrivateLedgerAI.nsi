; Private Ledger AI - Windows installer (NSIS 3). Build with:  python installer/build.py
;
; Data safety: this installer and its uninstaller never open, read, move, change or delete anything in
; the data folder (%LOCALAPPDATA%\PrivateLedgerAI, or the folder in PLA_DATA_DIR). They only compare its
; path as text, to refuse an installation folder inside it (or around it). The program folder is
; separate (%LOCALAPPDATA%\Programs\PrivateLedgerAI by default), and the uninstaller removes only the
; items listed in "Uninstall" below, after checking that the folder really holds this program.
;
; Command line:
;   /S                 silent install (per user, desktop shortcut as last time, default on first install)
;   /NODESKTOP         no desktop shortcut            /DESKTOP   with a desktop shortcut
;   /ALLUSERS          install for all users in Program Files (needs "Run as administrator")
;   /D=<folder>        installation folder (must be last, no quotes)
;   uninstall.exe /S   silent uninstall

Unicode true
ManifestDPIAware true
ManifestSupportedOS Win10
SetCompressor /SOLID lzma
SetCompressorDictSize 64

!ifndef VERSION
  !error "Pass -DVERSION=x.y.z (build.py does this)"
!endif
!ifndef PAYLOAD
  !error "Pass -DPAYLOAD=<staging folder> (build.py does this)"
!endif
!ifndef OUTFILE
  !define OUTFILE "PrivateLedgerAI-Setup-${VERSION}.exe"
!endif
!ifndef PUBLISHER
  !define PUBLISHER "Private Ledger AI"
!endif

!define APPNAME "Private Ledger AI"
!define APPKEY "PrivateLedgerAI"
!define APPEXE "PrivateLedgerAI.exe"
!define APPICO "PrivateLedgerAI.ico"
!define UNINSTEXE "uninstall.exe"
!define UNINSTKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\${APPKEY}"
!define SETTINGSKEY "Software\${APPKEY}\Installer"
!define RUNNING_MUTEX "Local\PrivateLedgerAI.Running"
!define SMDIR "$SMPROGRAMS\${APPNAME}"

!include MUI2.nsh
!include LogicLib.nsh
!include FileFunc.nsh
!include x64.nsh
!include WinVer.nsh
!include Sections.nsh

Name "${APPNAME}"
Caption "${APPNAME} ${VERSION} Setup"
UninstallCaption "Uninstall ${APPNAME}"
OutFile "${OUTFILE}"
BrandingText "${APPNAME} ${VERSION}"
RequestExecutionLevel user            ; per-user by default: no administrator rights, no UAC prompt
InstallDir "$LOCALAPPDATA\Programs\${APPKEY}"
ShowInstDetails nevershow
ShowUninstDetails nevershow

VIProductVersion "${VERSION}.0"
VIFileVersion "${VERSION}.0"
VIAddVersionKey /LANG=1033 "ProductName" "${APPNAME}"
VIAddVersionKey /LANG=1033 "ProductVersion" "${VERSION}"
VIAddVersionKey /LANG=1033 "FileVersion" "${VERSION}"
VIAddVersionKey /LANG=1033 "FileDescription" "${APPNAME} Setup"
VIAddVersionKey /LANG=1033 "CompanyName" "${PUBLISHER}"
VIAddVersionKey /LANG=1033 "LegalCopyright" "${PUBLISHER}"
VIAddVersionKey /LANG=1033 "Comments" "Runs entirely on this computer. Client data never leaves it."

Var AllUsers        ; 1 = all users (Program Files, HKLM)
Var DataDir         ; the data folder, as text only (never opened)
Var Upgrade         ; 1 = an earlier installation of this program is in $INSTDIR
Var OldVersion
Var DefaultDir      ; the per-user default folder (computed before any context switch)
Var Child
Var Parent
Var Inside

; ------------------------------------------------------------------ pages
!define MUI_ICON "${PAYLOAD}\${APPICO}"
!define MUI_UNICON "${PAYLOAD}\${APPICO}"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "Install ${APPNAME} ${VERSION}"
!define MUI_WELCOMEPAGE_TEXT "This installs ${APPNAME}, a private bookkeeping assistant that runs entirely on this computer.$\r$\n$\r$\nNo administrator rights are needed. Your client data is kept separately and is never changed by this installer.$\r$\n$\r$\nIf ${APPNAME} is open, close it before you continue."
!insertmacro MUI_PAGE_WELCOME

!define MUI_LICENSEPAGE_TEXT_TOP "Please read this short note about how ${APPNAME} works."
!define MUI_LICENSEPAGE_BUTTON "&Next >"
!define MUI_LICENSEPAGE_TEXT_BOTTOM "Click Next to continue."
!insertmacro MUI_PAGE_LICENSE "${PAYLOAD}\ABOUT.txt"

!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipDirOnUpgrade
!define MUI_DIRECTORYPAGE_TEXT_TOP "${APPNAME} will be installed in this folder. The default needs no administrator rights.$\r$\n$\r$\nYour client data is not stored here; it stays in its own data folder and is never touched by the installer."
!insertmacro MUI_PAGE_DIRECTORY

!define MUI_COMPONENTSPAGE_NODESC
!insertmacro MUI_PAGE_COMPONENTS
!insertmacro MUI_PAGE_INSTFILES

!define MUI_FINISHPAGE_TITLE "${APPNAME} is installed"
!define MUI_FINISHPAGE_TEXT "Start it from the Start menu (${APPNAME}).$\r$\n$\r$\nYour data folder: $DataDir$\r$\nIt is created on first start if it does not exist, and is never changed by installing, upgrading or uninstalling."
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "Launch ${APPNAME}"
!define MUI_FINISHPAGE_RUN_FUNCTION LaunchApp
!insertmacro MUI_PAGE_FINISH

!define MUI_UNCONFIRMPAGE_TEXT_TOP "${APPNAME} will be removed from this computer: the program files, its Start menu and desktop shortcuts, and its entry in Installed apps.$\r$\n$\r$\nYour data folder is NOT removed: $DataDir$\r$\nEvery client, archived client, backup and log in it stays exactly as it is."
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "${APPNAME} was uninstalled"
!define MUI_FINISHPAGE_TEXT "Your data folder was preserved, unchanged:$\r$\n$DataDir$\r$\n$\r$\nIt holds every client, archived client, backup and log. Installing ${APPNAME} again finds it automatically.$\r$\n$\r$\nOnly if you are sure you will never need that data again (export client backups first): close all programs and delete that folder yourself in File Explorer."
!insertmacro MUI_UNPAGE_FINISH

!insertmacro MUI_LANGUAGE "English"

; ------------------------------------------------------------------ helpers
; IsInside CHILD PARENT -> $Inside = 1 when CHILD is PARENT or a folder inside it
; (case-insensitive, whole folder names: C:\Data2 is not inside C:\Data).
!macro IsInside CHILD PARENT
  StrCpy $Child "${CHILD}"
  StrCpy $Parent "${PARENT}"
  !ifdef __UNINSTALL__
    Call un.IsInsideFn
  !else
    Call IsInsideFn
  !endif
!macroend
!macro IsInsideFnBody
  StrCpy $Inside 0
  ; drop one trailing backslash from each
  StrCpy $R6 $Child "" -1
  ${If} $R6 == "\"
    StrCpy $Child $Child -1
  ${EndIf}
  StrCpy $R6 $Parent "" -1
  ${If} $R6 == "\"
    StrCpy $Parent $Parent -1
  ${EndIf}
  StrLen $R6 $Parent
  ${If} $R6 > 0
    StrCpy $R7 $Child $R6                 ; the first len(parent) characters of child
    ${If} $R7 == $Parent                  ; StrCmp/== is case-insensitive
      StrCpy $R7 $Child 1 $R6             ; the character after them
      ${If} $R7 == ""
      ${OrIf} $R7 == "\"
        StrCpy $Inside 1
      ${EndIf}
    ${EndIf}
  ${EndIf}
!macroend
Function IsInsideFn
  !insertmacro IsInsideFnBody
FunctionEnd
Function un.IsInsideFn
  !insertmacro IsInsideFnBody
FunctionEnd

; The data folder as text: PLA_DATA_DIR if set, else %LOCALAPPDATA%\PrivateLedgerAI. Never opened.
!macro FindDataDir
  ReadEnvStr $DataDir "PLA_DATA_DIR"
  ${If} $DataDir == ""
    StrCpy $DataDir "$LOCALAPPDATA\PrivateLedgerAI"
  ${EndIf}
!macroend

; Stop while the app is open (its files would be in use). Silent: exit code 5.
!macro WaitUntilClosed
  ${Do}
    System::Call 'kernel32::OpenMutexW(i 0x00100000, i 0, w "${RUNNING_MUTEX}") p .r0'
    ${If} $0 == 0
      ${Break}
    ${EndIf}
    System::Call 'kernel32::CloseHandle(p r0)'
    ${IfNot} ${Cmd} `MessageBox MB_RETRYCANCEL|MB_ICONEXCLAMATION "${APPNAME} is open. Close its window, then click Retry." /SD IDCANCEL IDRETRY`
      SetErrorLevel 5
      Quit
    ${EndIf}
  ${Loop}
!macroend

!macro WriteKeys ROOT
  WriteRegStr ${ROOT} "${UNINSTKEY}" "DisplayName" "${APPNAME}"
  WriteRegStr ${ROOT} "${UNINSTKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr ${ROOT} "${UNINSTKEY}" "Publisher" "${PUBLISHER}"
  WriteRegStr ${ROOT} "${UNINSTKEY}" "DisplayIcon" "$INSTDIR\${APPICO}"
  WriteRegStr ${ROOT} "${UNINSTKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr ${ROOT} "${UNINSTKEY}" "UninstallString" '"$INSTDIR\${UNINSTEXE}"'
  WriteRegStr ${ROOT} "${UNINSTKEY}" "QuietUninstallString" '"$INSTDIR\${UNINSTEXE}" /S'
  WriteRegStr ${ROOT} "${UNINSTKEY}" "Comments" "Runs entirely on this computer. Uninstalling keeps your data folder."
  WriteRegDWORD ${ROOT} "${UNINSTKEY}" "NoModify" 1
  WriteRegDWORD ${ROOT} "${UNINSTKEY}" "NoRepair" 1
  ${GetSize} "$INSTDIR" "/S=0K" $0 $1 $2
  IntFmt $0 "0x%08X" $0
  WriteRegDWORD ${ROOT} "${UNINSTKEY}" "EstimatedSize" $0
  WriteRegStr ${ROOT} "${SETTINGSKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr ${ROOT} "${SETTINGSKEY}" "Version" "${VERSION}"
!macroend

; ------------------------------------------------------------------ checks
Function SkipDirOnUpgrade
  ${If} ${FileExists} "$INSTDIR\app\installed.json"
    Abort        ; upgrading in place: the folder is already chosen
  ${EndIf}
FunctionEnd

; The folder must be ours or empty, and must not be (or contain, or sit inside) the data folder.
Function .onVerifyInstDir
  !insertmacro IsInside "$INSTDIR" "$DataDir"
  ${If} $Inside = 1
    Abort
  ${EndIf}
  !insertmacro IsInside "$DataDir" "$INSTDIR"
  ${If} $Inside = 1
    Abort
  ${EndIf}
FunctionEnd

Function CheckFolder
  !insertmacro IsInside "$INSTDIR" "$DataDir"
  StrCpy $R8 $Inside
  !insertmacro IsInside "$DataDir" "$INSTDIR"
  ${If} $R8 = 1
  ${OrIf} $Inside = 1
    MessageBox MB_ICONSTOP "This folder is (or contains) your data folder:$\r$\n$DataDir$\r$\n$\r$\nChoose a different installation folder. The default is $DefaultDir." /SD IDOK
    SetErrorLevel 7
    Quit
  ${EndIf}
  StrLen $R1 $INSTDIR
  ${If} $R1 <= 3          ; a drive root, for example C: with a backslash
    MessageBox MB_ICONSTOP "Choose a folder, not a whole drive." /SD IDOK
    SetErrorLevel 7
    Quit
  ${EndIf}
  ${If} ${FileExists} "$INSTDIR\app\installed.json"
  ${AndIf} ${FileExists} "$INSTDIR\${APPEXE}"
    StrCpy $Upgrade 1
  ${ElseIf} ${FileExists} "$INSTDIR\*.*"
    ; Exists: it must be empty (only "." and "..").
    FindFirst $R2 $R3 "$INSTDIR\*.*"
    StrCpy $R4 0
    ${DoWhile} $R3 != ""
      ${If} $R3 != "."
      ${AndIf} $R3 != ".."
        StrCpy $R4 1
      ${EndIf}
      FindNext $R2 $R3
    ${Loop}
    FindClose $R2
    ${If} $R4 = 1
      MessageBox MB_ICONSTOP "This folder already contains other files:$\r$\n$INSTDIR$\r$\n$\r$\nChoose an empty folder, or the folder of an existing ${APPNAME} installation." /SD IDOK
      SetErrorLevel 7
      Quit
    ${EndIf}
  ${EndIf}
FunctionEnd

; ------------------------------------------------------------------ install
Section "${APPNAME} (required)" SecApp
  SectionIn RO
  SetRegView 64
  Call CheckFolder
  !insertmacro WaitUntilClosed
  SetOutPath "$INSTDIR"

  ${If} $Upgrade = 1
    DetailPrint "Replacing version $OldVersion with ${VERSION} (your data folder is not touched)"
    ; Only this program's own items, in this program's own folder (checked by CheckFolder).
    RMDir /r "$INSTDIR\app"
    RMDir /r "$INSTDIR\runtime"
  ${EndIf}

  File "${PAYLOAD}\${APPEXE}"
  File "${PAYLOAD}\${APPICO}"
  File "${PAYLOAD}\ABOUT.txt"
  File "${PAYLOAD}\THIRD-PARTY-NOTICES.txt"
  File /r "${PAYLOAD}\app"
  File /r "${PAYLOAD}\runtime"

  ; How this copy was installed (read by private_ledger/install.py).
  FileOpen $0 "$INSTDIR\app\installed.json" w
  ${If} $AllUsers = 1
    FileWrite $0 '{"version": "${VERSION}", "mode": "all-users", "installer": "nsis"}'
  ${Else}
    FileWrite $0 '{"version": "${VERSION}", "mode": "per-user", "installer": "nsis"}'
  ${EndIf}
  FileClose $0

  WriteUninstaller "$INSTDIR\${UNINSTEXE}"

  ; Start menu (created or updated in place; same paths on every version)
  CreateDirectory "${SMDIR}"
  CreateShortCut "${SMDIR}\${APPNAME}.lnk" "$INSTDIR\${APPEXE}" "" "$INSTDIR\${APPICO}" 0 SW_SHOWNORMAL "" "${APPNAME}: runs entirely on this computer"
  ExecWait '"$INSTDIR\${APPEXE}" --set-shortcut-id "${SMDIR}\${APPNAME}.lnk"'
  CreateShortCut "${SMDIR}\Check the installation.lnk" "$INSTDIR\${APPEXE}" "--check" "$INSTDIR\${APPICO}" 0 SW_SHOWNORMAL "" "Read-only check of ${APPNAME} and its data folder"

  ${If} $AllUsers = 1
    !insertmacro WriteKeys HKLM
  ${Else}
    !insertmacro WriteKeys HKCU
  ${EndIf}
SectionEnd

Section "Desktop shortcut" SecDesktop
  CreateShortCut "$DESKTOP\${APPNAME}.lnk" "$INSTDIR\${APPEXE}" "" "$INSTDIR\${APPICO}" 0 SW_SHOWNORMAL "" "${APPNAME}: runs entirely on this computer"
  ExecWait '"$INSTDIR\${APPEXE}" --set-shortcut-id "$DESKTOP\${APPNAME}.lnk"'
SectionEnd

; ------------------------------------------------------------------ init (after the sections: it uses their indexes)
Function .onInit
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_ICONSTOP "${APPNAME} needs 64-bit Windows 10 or Windows 11." /SD IDOK
    SetErrorLevel 3
    Quit
  ${EndIf}
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "PrivateLedgerAI.Setup") p .r1 ?e'
  Pop $0
  ${If} $0 = 183      ; ERROR_ALREADY_EXISTS
    MessageBox MB_ICONEXCLAMATION "The ${APPNAME} installer is already running." /SD IDOK
    SetErrorLevel 4
    Quit
  ${EndIf}
  SetRegView 64
  !insertmacro FindDataDir                       ; per-user paths: before any context switch
  StrCpy $DefaultDir "$LOCALAPPDATA\Programs\${APPKEY}"

  ${GetParameters} $R0
  StrCpy $AllUsers 0
  ClearErrors
  ${GetOptions} $R0 "/ALLUSERS" $R1
  ${IfNot} ${Errors}
    UserInfo::GetAccountType
    Pop $R1
    ${If} $R1 != "Admin"
      MessageBox MB_ICONSTOP "Installing for all users needs administrator rights.$\r$\n$\r$\nRight-click the installer and choose Run as administrator, or install without /ALLUSERS (just for you, no administrator rights needed)." /SD IDOK
      SetErrorLevel 6
      Quit
    ${EndIf}
    StrCpy $AllUsers 1
    SetShellVarContext all
  ${EndIf}

  ; An earlier installation decides the folder (upgrade in place), unless /D= chose one.
  StrCpy $Upgrade 0
  ${If} $AllUsers = 1
    ReadRegStr $R2 HKLM "${SETTINGSKEY}" "InstallLocation"
    ReadRegStr $OldVersion HKLM "${SETTINGSKEY}" "Version"
    ${If} $INSTDIR == $DefaultDir
      StrCpy $INSTDIR "$PROGRAMFILES64\${APPKEY}"
    ${EndIf}
  ${Else}
    ReadRegStr $R2 HKCU "${SETTINGSKEY}" "InstallLocation"
    ReadRegStr $OldVersion HKCU "${SETTINGSKEY}" "Version"
  ${EndIf}
  ${If} $R2 != ""
  ${AndIf} ${FileExists} "$R2\app\installed.json"
    ${If} $INSTDIR == $DefaultDir
    ${OrIf} $INSTDIR == "$PROGRAMFILES64\${APPKEY}"
      StrCpy $INSTDIR $R2
    ${EndIf}
  ${EndIf}

  ; Desktop shortcut: the choice made last time; /DESKTOP or /NODESKTOP override it.
  ${If} $AllUsers = 1
    ReadRegStr $R3 HKLM "${SETTINGSKEY}" "DesktopShortcut"
  ${Else}
    ReadRegStr $R3 HKCU "${SETTINGSKEY}" "DesktopShortcut"
  ${EndIf}
  ClearErrors
  ${GetOptions} $R0 "/NODESKTOP" $R1
  ${IfNot} ${Errors}
    StrCpy $R3 0
  ${EndIf}
  ClearErrors
  ${GetOptions} $R0 "/DESKTOP" $R1
  ${IfNot} ${Errors}
    StrCpy $R3 1
  ${EndIf}
  ${If} $R3 == "0"
    !insertmacro UnselectSection ${SecDesktop}
  ${EndIf}
FunctionEnd

Function .onInstSuccess
  ${If} ${SectionIsSelected} ${SecDesktop}
    StrCpy $0 1
  ${Else}
    StrCpy $0 0
    ; Unticked on an upgrade: remove the shortcut an earlier version created (a shortcut, not data).
    Delete "$DESKTOP\${APPNAME}.lnk"
  ${EndIf}
  ${If} $AllUsers = 1
    WriteRegStr HKLM "${SETTINGSKEY}" "DesktopShortcut" $0
  ${Else}
    WriteRegStr HKCU "${SETTINGSKEY}" "DesktopShortcut" $0
  ${EndIf}
  System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)'    ; refresh icons
FunctionEnd

Function LaunchApp
  ${If} $AllUsers = 1
    ; Started from an elevated installer it would run as administrator: ask the person to use the Start menu.
    MessageBox MB_ICONINFORMATION "Start ${APPNAME} from the Start menu." /SD IDOK
  ${Else}
    Exec '"$INSTDIR\${APPEXE}"'
  ${EndIf}
FunctionEnd

; ------------------------------------------------------------------ uninstall
Function un.onInit
  SetRegView 64
  !insertmacro FindDataDir
  StrCpy $AllUsers 0
  ReadRegStr $R0 HKLM "${SETTINGSKEY}" "InstallLocation"
  ${If} $R0 == $INSTDIR
    StrCpy $AllUsers 1
    UserInfo::GetAccountType
    Pop $R1
    ${If} $R1 != "Admin"
      MessageBox MB_ICONSTOP "${APPNAME} was installed for all users. Uninstall it as an administrator (Settings → Apps, or right-click → Run as administrator)." /SD IDOK
      SetErrorLevel 6
      Quit
    ${EndIf}
    SetShellVarContext all
  ${EndIf}
FunctionEnd

Section "Uninstall"
  SetRegView 64
  !insertmacro WaitUntilClosed

  ; Refuse anything that is not this program's own folder, or that holds the data folder.
  !insertmacro IsInside "$DataDir" "$INSTDIR"
  StrCpy $R8 $Inside
  !insertmacro IsInside "$INSTDIR" "$DataDir"
  ${If} $R8 = 1
  ${OrIf} $Inside = 1
  ${OrIfNot} ${FileExists} "$INSTDIR\app\installed.json"
    MessageBox MB_ICONSTOP "This does not look like a ${APPNAME} program folder, so nothing was removed:$\r$\n$INSTDIR" /SD IDOK
    SetErrorLevel 7
    Quit
  ${EndIf}

  ; Shortcuts
  Delete "${SMDIR}\${APPNAME}.lnk"
  Delete "${SMDIR}\Check the installation.lnk"
  RMDir "${SMDIR}"                       ; only if empty
  Delete "$DESKTOP\${APPNAME}.lnk"

  ; Program files: exactly what the installer put here. Never the whole folder, never the data folder.
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\runtime"
  Delete "$INSTDIR\${APPEXE}"
  Delete "$INSTDIR\${APPICO}"
  Delete "$INSTDIR\ABOUT.txt"
  Delete "$INSTDIR\THIRD-PARTY-NOTICES.txt"
  Delete "$INSTDIR\${UNINSTEXE}"
  RMDir "$INSTDIR"                       ; only if empty

  ; Installer registry keys only
  ${If} $AllUsers = 1
    DeleteRegKey HKLM "${UNINSTKEY}"
    DeleteRegKey HKLM "${SETTINGSKEY}"
    DeleteRegKey /ifempty HKLM "Software\${APPKEY}"
  ${Else}
    DeleteRegKey HKCU "${UNINSTKEY}"
    DeleteRegKey HKCU "${SETTINGSKEY}"
    DeleteRegKey /ifempty HKCU "Software\${APPKEY}"
  ${EndIf}
  System::Call 'shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)'
SectionEnd
