"""Commit completed local files without exposing partial writes."""
import os
from pathlib import Path
from time import sleep


def replace_settings(temp: Path, path: Path) -> None:
    retry_locked(os.replace, temp, path)


def retry_locked(action, *args) -> None:
    # Windows readers may briefly keep the previous version open.
    for delay in (.015, .030, .060):
        try:
            action(*args)
            return
        except PermissionError:
            if os.name != "nt":
                raise
            sleep(delay)
    action(*args)
