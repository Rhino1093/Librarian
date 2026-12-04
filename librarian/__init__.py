"""Librarian core: everything that decides and moves files, with no user interface.

The ui/ package and the headless scheduled run (main.py --scheduled) both sit on
top of this package. Nothing in here imports tkinter, so the scheduled run never
pays for, or depends on, a GUI.
"""

APP_NAME = "Librarian"
APP_VERSION = "0.1.0"
