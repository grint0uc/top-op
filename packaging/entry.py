# PyInstaller entry point of the desktop bundle (packaging/topop.spec).
import sys

from topop.desktop import cli

if __name__ == "__main__":
    sys.exit(cli())
