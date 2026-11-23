@echo off
rem Builds dist\reddit-miner\reddit-miner.exe (a folder you can copy to a PC without Python).
rem Run from anywhere; needs the project's .venv with PyInstaller installed:
rem   uv pip install --python .venv\Scripts\python.exe pyinstaller
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --name reddit-miner ^
  --paths src --collect-data reddit_miner --collect-submodules uvicorn ^
  --collect-submodules keyring --copy-metadata keyring ^
  --distpath dist --workpath build\pyinstaller --specpath build ^
  packaging\launcher.py
if errorlevel 1 (
  echo Build failed.
  exit /b 1
)
echo.
echo Built dist\reddit-miner\reddit-miner.exe
