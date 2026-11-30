@echo off
title Fabrica - Listar modelos do DP
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0listar-modelos.ps1"
