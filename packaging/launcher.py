"""Entry point of the packaged Windows program (see packaging/build.bat).

Double-clicking reddit-miner.exe starts the web UI. With arguments it behaves like the
command line tool, for example: reddit-miner.exe stats r/Bookkeeping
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
