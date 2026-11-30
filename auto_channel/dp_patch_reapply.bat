@echo off
REM Use depois de um update automatico do Dark Planner — restaura backup e re-aplica.
REM Feche o DP antes de rodar.
cd /d "%~dp0\.."
python -m auto_channel.dp_patch reapply
echo.
pause
