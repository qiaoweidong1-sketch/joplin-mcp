; The build script provides VERSION and stages an explicit set of runtime files.
Unicode true
RequestExecutionLevel user
ManifestDPIAware true
SetCompressor /SOLID lzma
Name "Joplin MCP ${VERSION}"
OutFile "dist\Joplin-MCP-${VERSION}-Setup.exe"
InstallDir "$LOCALAPPDATA\JoplinMCP\versions\${VERSION}"
ShowInstDetails show
AutoCloseWindow true
Page instfiles

Section
  SetShellVarContext current
  IfFileExists "$INSTDIR\START.cmd" exists
  SetOutPath "$INSTDIR"
  File /r "dist\stage\*.*"
  CreateShortcut "$SMPROGRAMS\Joplin MCP ${VERSION}.lnk" "$INSTDIR\START.cmd"
  CreateShortcut "$SMPROGRAMS\Joplin MCP ${VERSION} Manager.lnk" "$INSTDIR\START.cmd" "--manager"
  DetailPrint "Configuring Joplin MCP (read-only by default, preserving an explicit write mode)..."
  setup:
  ClearErrors
  ExecWait '"$SYSDIR\cmd.exe" /D /C .\START.cmd --install' $0
  IfErrors failed
  IntCmp $0 0 done failed failed
  exists:
    MessageBox MB_YESNO|MB_DEFBUTTON2 "This version already exists. Retry dependency setup and Codex configuration? Existing source files will be kept." /SD IDNO IDNO done
    SetOutPath "$INSTDIR"
    Goto setup
  failed:
    SetErrorLevel 1
    MessageBox MB_OK|MB_ICONEXCLAMATION "Setup is incomplete. Check Python 3.10+, open Joplin Web Clipper and retry using $INSTDIR\START.cmd." /SD IDOK
  done:
SectionEnd
