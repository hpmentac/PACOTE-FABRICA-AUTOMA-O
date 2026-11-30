@echo off
REM Mostra estado atual do patch no app.asar do Dark Planner.
cd /d "%~dp0\.."
python -m auto_channel.dp_patch status
echo.
pause
