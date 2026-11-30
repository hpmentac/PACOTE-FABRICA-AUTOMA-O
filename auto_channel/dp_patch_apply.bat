@echo off
REM Aplica patches no Dark Planner Desktop (token dump + ingredient hook em imagens).
REM Feche o DP completamente (tray tambem) antes de rodar.
cd /d "%~dp0\.."
python -m auto_channel.dp_patch apply
echo.
pause
