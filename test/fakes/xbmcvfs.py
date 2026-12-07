"""Minimal stand-in for Kodi's xbmcvfs module."""
import os


SPECIAL = {}     # "special://profile/" -> a folder; tests set it


def translatePath(path):
    for prefix, folder in SPECIAL.items():
        if path.startswith(prefix):
            return os.path.join(folder, path[len(prefix):])
    return path


def exists(path):
    return os.path.exists(path)


def mkdirs(path):
    os.makedirs(path, exist_ok=True)
    return True


class File:
    def __init__(self, path, mode="r"):
        self._f = open(path, "rb")

    def read(self, size=-1):
        return self._f.read(size).decode("utf-8", "replace")

    def close(self):
        self._f.close()
