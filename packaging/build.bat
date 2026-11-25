@echo off
rem Builds the Windows program and its installer:
rem   dist\reddit-miner\                         the program folder (Reddit Miner.exe, reddit-miner-cli.exe)
rem   dist\RedditMiner-Setup-<version>.exe       the installation wizard to give to other people
rem Needs the project's .venv with the packaging tools:
rem   uv pip install --python .venv\Scripts\python.exe -e ".[package]"
rem and Inno Setup 6 (winget install JRSoftware.InnoSetup) for the Setup.exe step.
cd /d "%~dp0.."
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean ^
  --distpath dist --workpath build\pyinstaller packaging\reddit-miner.spec
if errorlevel 1 (
  echo Build failed.
  exit /b 1
)
echo Built dist\reddit-miner\

for /f "usebackq" %%v in (`.venv\Scripts\python.exe -c "import reddit_miner; print(reddit_miner.__version__)"`) do set VERSION=%%v
set ISCC=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" (
  echo Inno Setup 6 not found, so no Setup.exe was made. Install it with:
  echo   winget install JRSoftware.InnoSetup
  exit /b 1
)
"%ISCC%" /Q /DAppVersion=%VERSION% packaging\installer.iss
if errorlevel 1 (
  echo Installer build failed.
  exit /b 1
)
echo Built dist\RedditMiner-Setup-%VERSION%.exe
