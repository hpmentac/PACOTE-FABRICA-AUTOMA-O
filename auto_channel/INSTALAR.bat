@echo off
title Fabrica de Videos - Instalador
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup-maquina-nova.ps1"
