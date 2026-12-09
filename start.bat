@echo off
rem Double-click to start Lead Desk. All the setup logic is in start.py.
cd /d "%~dp0"
title Lead Desk
set "PY="
where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo Lead Desk needs Python 3.10 or newer.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  pause
  exit /b 1
)
%PY% start.py %*
pause
