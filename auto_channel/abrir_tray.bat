@echo off
REM Atalho para abrir o Tray Icon do auto_channel (ficona perto do relogio).
REM O tray tem botao "Abrir UI completa" no menu.
cd /d "%~dp0.."
start "" pythonw -m auto_channel.tray_app
