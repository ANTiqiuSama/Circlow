"""Commit a completed local settings file without exposing a partial write."""
import os
from pathlib import Path
from time import sleep


def replace_settings(temp: Path, path: Path) -> None:
    # Windows readers may briefly keep the previous version open.
    for delay in (.015, .030, .060):
        try:
            os.replace(temp, path)
            return
        except PermissionError:
            if os.name != "nt":
                raise
            sleep(delay)
    os.replace(temp, path)
