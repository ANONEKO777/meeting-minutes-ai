; Tauri's "delete application data" tick box, which TradChinese.nsh words, also deletes the data
; folder with the meetings and the models. It is unticked by default, and an update never asks.
!include LogicLib.nsh

; Set when a link under the folder to delete could not be removed.
Var MmaLinkKept

; Removes every junction and folder link at or under the folder on the stack, and nothing they
; point at. `RMDir /r` goes through them (NSIS never looks for the reparse attribute while it
; deletes), so a models folder the person had linked elsewhere would be emptied there.
Function un.MmaRemoveFolderLinks
  Exch $0 ; the folder
  Push $1 ; the search handle
  Push $2 ; a name in the folder
  Push $3 ; the attributes
  System::Call 'kernel32::GetFileAttributes(t r0) i .r3'
  ${If} $3 <> -1
    IntOp $2 $3 & 0x400 ; FILE_ATTRIBUTE_REPARSE_POINT
    IntOp $3 $3 & 0x10 ; FILE_ATTRIBUTE_DIRECTORY
    ${If} $3 <> 0
      ${If} $2 <> 0
        ClearErrors
        RMDir "$0" ; without /r: the link itself
        ${If} ${Errors}
          StrCpy $MmaLinkKept 1
        ${EndIf}
      ${Else}
        FindFirst $1 $2 "$0\*.*"
        ${DoWhile} $2 != ""
          ${If} $2 != "."
          ${AndIf} $2 != ".."
            Push "$0\$2"
            Call un.MmaRemoveFolderLinks
          ${EndIf}
          FindNext $1 $2
        ${Loop}
        FindClose $1
      ${EndIf}
    ${EndIf}
  ${EndIf}
  Pop $3
  Pop $2
  Pop $1
  Pop $0
FunctionEnd

!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $DeleteAppDataCheckboxState = 1
  ${AndIf} $UpdateMode <> 1
    StrCpy $MmaLinkKept 0
    Push "$LOCALAPPDATA\meeting-minutes-ai"
    Call un.MmaRemoveFolderLinks
    ; With a link still in it, the whole folder stays.
    ${If} $MmaLinkKept = 0
      RMDir /r "$LOCALAPPDATA\meeting-minutes-ai"
    ${EndIf}
  ${EndIf}
!macroend
