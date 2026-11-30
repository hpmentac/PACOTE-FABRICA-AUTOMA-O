@echo off
REM Acompanha AO VIVO o log do ultimo run E2E direto (auto_channel\_e2e_logs\*.log).
REM Ctrl+C para sair (NAO afeta o pipeline rodando).
cd /d "%~dp0\_e2e_logs"
for /f "delims=" %%f in ('dir /b /o-d *.log 2^>nul') do (
    set "ULTIMO=%%f"
    goto :achou
)
echo Nenhum log E2E encontrado em %CD%
pause
exit /b 1
:achou
echo Acompanhando: %CD%\%ULTIMO%
echo (Ctrl+C para sair — nao afeta o pipeline)
echo.
powershell -NoProfile -Command "Get-Content -LiteralPath '%CD%\%ULTIMO%' -Wait -Tail 30"
