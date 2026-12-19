Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "C:\Users\farex\my-ai"
WshShell.Run """C:\Users\farex\AppData\Local\Programs\Python\Python313\pythonw.exe"" ""C:\Users\farex\my-ai\fiora_v2.py""", 0, False
