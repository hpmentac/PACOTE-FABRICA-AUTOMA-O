@echo off
REM ============================================================================
REM  IMPORTANTE: 1 WORKER, NAO 4.
REM
REM  O gargalo e o Dark Planner Desktop (16 slots compartilhados, 2 contas).
REM  UM video ja satura o DP. Varios workers em paralelo NAO aceleram nada
REM  (todos disputam os mesmos 16 slots) e AINDA AFOGAM a fila do DP:
REM  N videos x ~160 imagens estouram o timeout e as imagens FALHAM em massa.
REM
REM  1 worker = 1 video por vez = fila saudavel = mesma velocidade real, zero falha.
REM
REM  Pra ESCALAR de verdade: adicione mais contas Google no DP (mais slots),
REM  e SO entao suba mais workers (1 worker por ~2 contas, aprox.).
REM ============================================================================
cd /d "%~dp0.."
echo Iniciando 1 worker (serial, sem afogar o DP)...
start "auto_channel worker w1" cmd /k python -m auto_channel.worker --id w1
echo.
echo 1 worker rodando. Feche a janela para parar.
echo (NAO suba mais workers com 1 so DP/2 contas — afoga a fila e quebra os videos.)
echo.
pause
