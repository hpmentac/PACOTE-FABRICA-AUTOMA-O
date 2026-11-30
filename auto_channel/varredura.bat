@echo off
REM ============================================================================
REM  VARREDURA (watchdog one-shot) — Frente 1 do plano de escala.
REM
REM  Recupera orfaos (worker morto) + re-enfileira jobs que morreram por falha
REM  de AMBIENTE (Windows dormiu/deslogou no meio do run: exit 0xC000026B /
REM  0x40010004). O requeue vira resume --from-spec quando o run ja tem
REM  spec.json — NAO re-gasta TTS nem roteiro, so re-gera os beats faltantes.
REM
REM  O worker JA faz isso sozinho no boot e periodicamente quando idle; este
REM  .bat e pra rodar manual ou agendar no Task Scheduler (ex.: fim do dia):
REM    schtasks /create /tn auto_channel_sweep /tr "%~dp0varredura.bat" ^
REM      /sc daily /st 23:00
REM
REM  So varre falhas dos ultimos 3 dias. Pra varrer TUDO (falhas antigas),
REM  rode na mao:  python -m auto_channel.worker --id sweep --sweep-all
REM ============================================================================
cd /d "%~dp0.."
python -m auto_channel.worker --id sweep --sweep
pause
