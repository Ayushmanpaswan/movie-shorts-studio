Set fso = CreateObject("Scripting.FileSystemObject")
appDir = fso.GetParentFolderName(WScript.ScriptFullName)
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = appDir
pyw = appDir & "\.venv\Scripts\pythonw.exe"
If Not fso.FileExists(pyw) Then
  shell.Run """" & appDir & "\Install.bat""", 1, False
Else
  shell.Run """" & pyw & """ """ & appDir & "\run_app.py""", 0, False
End If
