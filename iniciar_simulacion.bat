@echo off
chcp 65001 >nul
title Simulacion Cloud UTP - AWS
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo No se encontro Python. Instalalo desde https://www.python.org/downloads/ y marca "Add python.exe to PATH".
  pause
  exit /b 1
)
echo Iniciando la simulacion... se abrira el navegador en http://localhost:8765
python app.py
pause
