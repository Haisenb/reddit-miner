@echo off
rem Double-click this file to open reddit-miner in your browser.
rem Keep this window open while you work; closing it stops the program.
title reddit-miner
cd /d "%~dp0"
if not exist ".venv\Scripts\reddit-miner.exe" (
  echo reddit-miner is not installed yet.
  echo Open README.md and follow the Install section, then try again.
  pause
  exit /b 1
)
".venv\Scripts\reddit-miner.exe" ui
if errorlevel 1 pause
