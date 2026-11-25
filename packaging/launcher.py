"""Entry point of reddit-miner-cli.exe, the command line tool of the packaged Windows program
(see packaging/reddit-miner.spec). The desktop program without a console is tray_app.py.

With arguments it is the command line tool, for example: reddit-miner-cli.exe stats r/Bookkeeping
Without arguments it starts the web UI in this console window.
"""

import sys

from reddit_miner.cli import main

if __name__ == "__main__":
    if len(sys.argv) == 1:
        sys.argv.append("ui")
    try:
        main()
    except SystemExit as stop:
        if stop.code not in (0, None) and sys.argv[1:] == ["ui"]:
            input("\nPress Enter to close this window.")   # keep the message readable
        raise
