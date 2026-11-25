# PyInstaller build of the Windows program; run through packaging\build.bat.
# One folder, dist\reddit-miner\, holding two programs that share _internal\:
#   Reddit Miner.exe      the desktop program: no console, notification-area icon (tray_app.py)
#   reddit-miner-cli.exe  the command line tool; with no arguments it starts the UI in a console
# packaging\installer.iss turns that folder into the Setup.exe installation wizard.
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

ROOT = Path(SPECPATH).parent
PKG = ROOT / "packaging"
ICON = str(PKG / "reddit-miner.ico")

datas = collect_data_files("reddit_miner") + copy_metadata("keyring") + [(ICON, ".")]
hidden = collect_submodules("uvicorn") + collect_submodules("keyring") + ["pystray._win32"]


def analysis(script):
    return Analysis([str(PKG / script)], pathex=[str(ROOT / "src")], datas=datas,
                    hiddenimports=hidden, excludes=["tkinter"], noarchive=False)


def program(a, name, console):
    return EXE(PYZ(a.pure), a.scripts, [], exclude_binaries=True, name=name, icon=ICON,
               console=console, upx=False)


desktop = analysis("tray_app.py")
cli = analysis("launcher.py")
coll = COLLECT(program(desktop, "Reddit Miner", console=False), desktop.binaries, desktop.datas,
               program(cli, "reddit-miner-cli", console=True), cli.binaries, cli.datas,
               upx=False, name="reddit-miner")
