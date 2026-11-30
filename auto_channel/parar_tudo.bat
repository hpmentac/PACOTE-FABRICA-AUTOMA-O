@echo off
REM ============================================================================
REM  BOTAO DE PANICO: mata TUDO do auto_channel de uma vez.
REM  Use quando: workers travaram, FFmpeg/node comendo memoria, flood do DP,
REM  ou voce so quer parar toda geracao AGORA.
REM
REM  Mata: python.exe E pythonw.exe rodando auto_channel (worker/run) +
REM        ffmpeg/ffprobe (montagem) + node do Remotion (overlays).
REM  NAO mexe no Dark Planner nem no resto do PC.
REM ============================================================================
echo Parando TUDO do auto_channel...
echo.

REM --- python e pythonw do auto_channel (worker + run.py) ---
powershell -NoProfile -Command "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'python.exe' -or $_.Name -eq 'pythonw.exe') -and $_.CommandLine -like '*auto_channel*' } | ForEach-Object { Write-Host ('  kill ' + $_.Name + ' PID ' + $_.ProcessId); Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

REM --- ffmpeg / ffprobe orfaos (montagem) ---
taskkill /F /IM ffmpeg.exe  >nul 2>&1
taskkill /F /IM ffprobe.exe >nul 2>&1

REM --- node do Remotion (render de overlays) ---
powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | Where-Object { $_.CommandLine -like '*remotion*' -or $_.CommandLine -like '*Nova pasta*auto_channel*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

echo.
echo === verificacao ===
powershell -NoProfile -Command "$p=(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*auto_channel*' } | Measure-Object).Count; $f=(Get-Process -Name ffmpeg,ffprobe -ErrorAction SilentlyContinue | Measure-Object).Count; Write-Host ('  python auto_channel: ' + $p + ' | ffmpeg: ' + $f)"
echo.
echo Pronto. Tudo parado.
pause
