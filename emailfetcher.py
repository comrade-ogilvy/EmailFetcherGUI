#!/usr/bin/env python3
"""Launcher kept so `python emailfetcher.py ...` keeps working.

The code now lives in the emailfetcher/ package, one module per component; see
emailfetcher/__init__.py for the map. Note that when both exist side by side
Python imports the PACKAGE, not this file -- so `import emailfetcher` anywhere
else gets the package's public API, and this file is only ever run as a script.

Equivalent:  python -m emailfetcher
"""

from emailfetcher.cli import main

if __name__ == "__main__":
    main()
