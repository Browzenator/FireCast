"""Local, opt-in video folders. Only the PC controller should see these paths."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat
from tempfile import NamedTemporaryFile
import threading


def _local_drive(anchor: str) -> bool:
    if os.name != "nt":
        return True
    import ctypes
    # Check mapped network drives before attempting any filesystem access.
    return ctypes.windll.kernel32.GetDriveTypeW(anchor) in (2, 3, 5, 6)


def _folder(value: str | Path) -> Path:
    """Validate the spelling without resolving links or contacting a remote share."""
    raw = os.fspath(value)
    if not raw or "\0" in raw or raw.replace("\\", "/").startswith("//"):
        raise ValueError("Choose a local folder on this PC.")
    path = Path(raw)
    if not path.is_absolute() or not path.name or ".." in path.parts:
        raise ValueError("Choose a video folder inside a local drive.")
    if os.name == "nt" and any(not name.strip(". ") or name.endswith((" ", "."))
                              or ":" in name for name in path.parts[1:]):
        raise ValueError("Choose a local folder on this PC.")
    return path


def _available(path: Path) -> bool:
    # Recheck at scan time in case a saved folder has since been replaced by
    # a junction or symlink, or its drive letter has been reassigned.
    try:
        if not _local_drive(path.anchor):
            return False
        current = Path(path.anchor)
        for part in path.parts[1:]:
            current /= part
            info = current.lstat()
            if (not stat.S_ISDIR(info.st_mode) or
                    getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                return False
        return True
    except (OSError, ValueError):
        return False


def _id(path: Path) -> str:
    return hashlib.blake2s(os.fsencode(os.path.normcase(str(path))), digest_size=16).hexdigest()


def _row(path: Path) -> dict:
    return {"id": _id(path), "name": path.name, "path": str(path)}


class FolderStore:
    """Version-independent local preferences. Removing an entry only unlists it."""

    def __init__(self, path: Path):
        self._path = Path(path)
        self._lock = threading.Lock()
        self._folders: dict[str, Path] = {}
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict) or not isinstance(data.get("folders"), list):
            return
        for item in data["folders"]:
            if isinstance(item, str):
                try:
                    folder = _folder(item)
                except ValueError:
                    continue
                self._folders[_id(folder)] = folder

    def _save(self, folders: dict[str, Path]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        data = {"folders": [str(p) for p in folders.values()]}
        temp = None
        try:
            with NamedTemporaryFile("w", encoding="utf-8", dir=self._path.parent,
                                    prefix=".folders-", delete=False) as handle:
                temp = Path(handle.name)
                json.dump(data, handle, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            temp.replace(self._path)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
        self._folders = folders

    def paths(self) -> list[Path]:
        with self._lock:
            saved = tuple(self._folders.values())
        return [p for p in saved if _available(p)]

    def list(self) -> list[dict]:
        with self._lock:
            return [_row(p) for p in self._folders.values()]

    def add(self, path: Path) -> dict:
        folder = _folder(path)
        if not _available(folder):
            raise ValueError("Choose an available local folder without links or junctions.")
        key = _id(folder)
        with self._lock:
            if key not in self._folders:
                self._save({**self._folders, key: folder})
            return _row(self._folders[key])

    def remove(self, id: str) -> None:
        with self._lock:
            if not isinstance(id, str) or id not in self._folders:
                raise ValueError("This folder is no longer listed.")
            self._save({key: p for key, p in self._folders.items() if key != id})
