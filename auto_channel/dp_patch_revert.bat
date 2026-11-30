@echo off
REM Restaura o app.asar original do Dark Planner (desfaz o patch).
REM Feche o DP antes de rodar.
cd /d "%~dp0\.."
python -m auto_channel.dp_patch revert
echo.
pause
