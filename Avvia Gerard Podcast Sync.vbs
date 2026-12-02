Set sh = CreateObject("WScript.Shell")
d = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
sh.Run """" & d & "\.venv\Scripts\pythonw.exe"" """ & d & "\app.pyw""", 1, False
