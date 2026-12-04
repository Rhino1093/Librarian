"""Where Librarian keeps its own files, and how rule paths stay portable.

Rule paths are stored with a root token in front, e.g.

    {ACCDocs}\\PARIC LLC\\26011 - Oppidan\\Project Files

instead of C:\\Users\\<name>\\DC\\ACCDocs\\... . The token is resolved on each
machine at run time, which is what lets one person export a rule and a teammate
import it without editing a single path.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Dict, Mapping, Optional

from librarian import APP_NAME

# Token names, in the order they are tried when shortening a path. More specific
# roots come first: ACCDocs and OneDrive both live under Home, and a path under
# them should be stored as {ACCDocs}\..., not {Home}\DC\ACCDocs\...
ROOT_TOKENS = ("ACCDocs", "OneDrive", "Home")


class PathTokenError(ValueError):
    """A rule path starts with a root token this computer cannot resolve."""


def data_dir() -> Path:
    """Folder holding rules, settings, state and logs for the current user.

    LIBRARIAN_HOME overrides it, which is how the tests run against a scratch
    folder instead of the real install.
    """
    override = os.environ.get("LIBRARIAN_HOME")
    base = Path(override) if override else Path(
        os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")
    ) / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def logs_dir() -> Path:
    """Folder for the daily text logs and the JSONL action history."""
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def staging_dir() -> Path:
    """Scratch folder files are copied into before being placed at the destination.

    Why staging exists: Desktop Connector and OneDrive start uploading a file
    the moment it appears in a synced folder. Copying straight into the
    destination would upload a half-written file (and, for a large NWD, upload
    it several times). Copying here first and then renaming into place makes
    the file appear complete, in one step.
    """
    path = data_dir() / "staging"
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_frozen() -> bool:
    """True when running as the packaged PyInstaller exe."""
    return bool(getattr(sys, "frozen", False))


def resource_path(relative: str) -> Optional[str]:
    """Locate a file that ships with the app (e.g. the icon), from source or frozen.

    Returns None when the file is missing so callers can treat a missing asset
    as "skip it" rather than a crash.
    """
    bases = []
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        bases.append(Path(sys._MEIPASS))
    bases.append(Path(__file__).resolve().parent.parent)
    for base in bases:
        candidate = base / relative
        if candidate.exists():
            return str(candidate)
    return None


def detect_roots(overrides: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """Find this computer's ACCDocs, OneDrive and home folders.

    overrides come from Settings, for people whose Desktop Connector or
    OneDrive lives somewhere non-standard. A blank override means "auto-detect".
    Roots that can't be found are left out entirely, so a rule that needs one
    fails with a clear message instead of resolving to a wrong path.
    """
    overrides = overrides or {}
    home = os.environ.get("USERPROFILE") or str(Path.home())

    detected: Dict[str, Optional[str]] = {
        "ACCDocs": str(Path(home) / "DC" / "ACCDocs"),
        # OneDriveCommercial is the work/school account; plain OneDrive can be
        # either. Prefer the work one since that's where Teams saves recordings.
        "OneDrive": os.environ.get("OneDriveCommercial") or os.environ.get("OneDrive"),
        "Home": home,
    }

    roots: Dict[str, str] = {}
    for token in ROOT_TOKENS:
        value = (overrides.get(token) or "").strip() or detected.get(token)
        if value and Path(value).is_dir():
            roots[token] = str(Path(value))
    return roots


def _norm(path: str) -> str:
    """Normalise a Windows path for prefix comparison (case and slashes)."""
    return os.path.normcase(os.path.normpath(path))


def tokenize(path: str, roots: Mapping[str, str]) -> str:
    """Turn an absolute path into its portable {Token}\\rest form when possible.

    Paths outside every known root (a network share, another drive) are
    returned unchanged - they simply aren't portable, and that's fine.
    """
    if not path or path.startswith("{"):
        return path
    target = _norm(path)
    for token in ROOT_TOKENS:
        root = roots.get(token)
        if not root:
            continue
        root_norm = _norm(root)
        if target == root_norm:
            return "{%s}" % token
        if target.startswith(root_norm + os.sep):
            rest = os.path.normpath(path)[len(os.path.normpath(root)) + 1:]
            return "{%s}\\%s" % (token, rest)
    return os.path.normpath(path)


def expand(path: str, roots: Mapping[str, str]) -> str:
    """Turn a stored rule path back into a real path on this computer.

    Also expands %ENVVARS% so hand-written paths like %USERPROFILE%\\Desktop
    work. Raises PathTokenError with a fix-it message when the token's root
    isn't on this machine.
    """
    path = (path or "").strip()
    if path.startswith("{"):
        end = path.find("}")
        if end == -1:
            raise PathTokenError(f"The path '{path}' has an unclosed {{ - edit the rule and browse to the folder again.")
        token = path[1:end]
        if token not in roots:
            raise PathTokenError(
                f"This computer has no {token} folder (needed for '{path}'). "
                f"Set it in Settings > Folders, or edit the rule and browse to the folder."
            )
        rest = path[end + 1:].lstrip("\\/")
        path = str(Path(roots[token]) / rest) if rest else roots[token]
    return os.path.normpath(os.path.expandvars(path)) if path else path


def is_under(path: str, root: Optional[str]) -> bool:
    """True if path is root itself or anything inside it."""
    if not path or not root:
        return False
    p, r = _norm(path), _norm(root)
    return p == r or p.startswith(r + os.sep)
