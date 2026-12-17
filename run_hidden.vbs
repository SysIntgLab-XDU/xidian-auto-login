' Hidden launcher for auto_login.py. No console window.
' Usage: wscript.exe run_hidden.vbs [--once|--watch|--fix-ipv6]
Option Explicit
Dim sh, fso, here, script, args, py, log, ts, exitCode

Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
here = fso.GetParentFolderName(WScript.ScriptFullName)
script = here & "\auto_login.py"
log = here & "\run_hidden.err.txt"

Sub Note(msg)
  Dim t
  Set t = fso.OpenTextFile(log, 8, True)
  t.WriteLine Now & " " & msg
  t.Close
End Sub

If Not fso.FileExists(script) Then
  Note "missing script: " & script
  WScript.Quit 1
End If

args = "--once"
If WScript.Arguments.Count > 0 Then args = WScript.Arguments(0)

' Find pythonw/python: local dir -> conda/official -> PATH (skip WindowsApps stub)
py = ""
If fso.FileExists(here & "\pythonw.exe") Then py = here & "\pythonw.exe"

If py = "" Then
  Dim home, base
  home = sh.ExpandEnvironmentStrings("%USERPROFILE%")
  For Each base In Array( _
      sh.ExpandEnvironmentStrings("%CONDA_PREFIX%"), _
      "C:\Anaconda", "C:\Miniconda3", _
      home & "\miniconda3", home & "\anaconda3", home & "\Miniconda3", _
      "C:\Python313", "C:\Python312", "C:\Python311", "C:\Python310")
    If Len(base) > 0 And fso.FileExists(base & "\pythonw.exe") Then
      py = base & "\pythonw.exe"
      Exit For
    End If
  Next
End If

If py = "" Then
  Dim envPath, p, parts, i, parent
  envPath = sh.ExpandEnvironmentStrings("%PATH%")
  parts = Split(envPath, ";")
  For i = 0 To UBound(parts)
    p = Trim(parts(i))
    If Len(p) > 0 And InStr(1, p, "WindowsApps", 1) = 0 Then
      If fso.FileExists(p & "\pythonw.exe") Then
        py = p & "\pythonw.exe"
        Exit For
      End If
      ' PATH often has ...\Anaconda\Scripts — pythonw lives one level up
      If LCase(fso.GetBaseName(p)) = "scripts" Then
        parent = fso.GetParentFolderName(p)
        If fso.FileExists(parent & "\pythonw.exe") Then
          py = parent & "\pythonw.exe"
          Exit For
        End If
      End If
      If py = "" And fso.FileExists(p & "\python.exe") Then
        py = p & "\python.exe"
      End If
    End If
  Next
End If

If py = "" Then
  Note "python not found; PATH=" & envPath
  WScript.Quit 2
End If

On Error Resume Next
exitCode = sh.Run("""" & py & """ """ & script & """ " & args, 0, True)
If Err.Number <> 0 Then
  Note "run failed: " & Err.Description & " cmd=" & py & " " & script
  WScript.Quit 3
End If
On Error GoTo 0
WScript.Quit exitCode
