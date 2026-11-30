@echo off
title ADBLY Command Deck
where python >nul 2>nul
if errorlevel 1 (
  echo Python was not found on PATH. Install Python 3.9+ then run this again.
  pause
  exit /b 1
)
python "%~dp0adbly.py" %*
if errorlevel 1 pause
