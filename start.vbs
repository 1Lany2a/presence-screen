' Silent launcher: starts the tray app with pythonw (no console window).
Set fso = CreateObject("Scripting.FileSystemObject")
base = fso.GetParentFolderName(WScript.ScriptFullName)
py = base & "\.venv\Scripts\pythonw.exe"
script = base & "\src\main.py"

Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = base
shell.Run """" & py & """ """ & script & """", 0, False
