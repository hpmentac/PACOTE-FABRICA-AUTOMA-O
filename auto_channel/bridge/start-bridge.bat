@echo off
REM Sobe a bridge do auto_channel (Fabrica de Videos) na porta 5582.
REM A bridge auto-descobre os canais (channels/*.json) e sobe o worker sozinha.
cd /d "D:\Nova pasta (2)\Nova pasta (2)\auto_channel"
"C:\Program Files\nodejs\node.exe" bridge\webhook-bridge.js
