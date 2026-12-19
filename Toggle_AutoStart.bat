@echo off
if exist "C:\Users\farex\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\Fiora_AutoStart.vbs" (
    del "C:\Users\farex\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\Fiora_AutoStart.vbs"
    echo Fiora Windows Auto-Start DISABLED.
) else (
    copy /Y "C:\Users\farex\my-ai\Start_Fiora_Silent.vbs" "C:\Users\farex\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\Fiora_AutoStart.vbs" >nul
    echo Fiora Windows Auto-Start ENABLED ^(she will boot silently in standby^).
)
pause
