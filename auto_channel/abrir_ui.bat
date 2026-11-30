@echo off
REM Atalho para abrir a UI principal do auto_channel.
REM Roda do diretorio PAI porque o Python precisa importar como pacote.
REM pythonw = sem janela de console (silencioso).
cd /d "%~dp0.."
start "" pythonw -m auto_channel.ui
