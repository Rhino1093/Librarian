"""Renaming files with {tokens}, and finding the date a file is "about".

Tokens available in a rule's "New name" pattern:

    {name}      original file name without extension
    {ext}       original extension, including the dot (".mp4")
    {date}      file date, YYYY-MM-DD   - see file_date() for where it comes from
    {time}      file time, HHMM (24h)
    {modified}  last-modified date, YYYY-MM-DD
    {today}     date of the run, YYYY-MM-DD
    {folder}    name of the folder the file is in

Date/time tokens take an optional strftime format: {date:%Y%m%d}, {time:%H-%M}.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import List, Optional, Tuple

TOKENS = ("name", "ext", "date", "time", "modified", "today", "folder")

# Default rendering for each date-like token.
_DATE_FORMATS = {
    "date": "%Y-%m-%d",
    "time": "%H%M",
    "modified": "%Y-%m-%d",
    "today": "%Y-%m-%d",
}

_TOKEN_RE = re.compile(r"\{(\w+)(?::([^{}]*))?\}")

# A date-time stamp inside a file name, e.g. Teams' "...-20261201_195908UTC-..."
# or a phone's "IMG_20261201_195908". The (?<!\d) / (?!\d) guards stop it from
# matching inside a longer number such as a project or ticket ID.
_STAMP_RE = re.compile(
    r"(?<!\d)(\d{4})(\d{2})(\d{2})[_T\- ]?(\d{2})(\d{2})(\d{2})?(?!\d)\s*(UTC|Z)?",
    re.IGNORECASE,
)
# A plain date in the name, e.g. "Report 2026-12-01.pdf".
_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")

# Characters Windows refuses in a file name.
_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def file_date(file_name: str, modified: datetime) -> Tuple[datetime, str]:
    """Return (datetime, where-it-came-from) for the {date}/{time} tokens.

    Order of preference:
      1. A date-time stamp in the file name. A trailing UTC/Z is converted to
         local time - Teams stamps recordings in UTC, so a 7 PM Eastern meeting
         would otherwise be named after the next day.
      2. A plain YYYY-MM-DD date in the name (time taken from modified).
      3. The file's last-modified time.

    Why the name first: copying or syncing a file often resets its modified
    time, but the stamp in the name is when the thing actually happened.
    """
    match = _STAMP_RE.search(file_name)
    if match:
        year, month, day, hour, minute, second, utc = match.groups()
        try:
            stamp = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second or 0))
            if utc:
                stamp = stamp.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
            return stamp, "name (UTC→local)" if utc else "name"
        except ValueError:
            pass  # Looked like a stamp but isn't a real date - fall through.

    match = _DATE_RE.search(file_name)
    if match:
        try:
            day = datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            return day.replace(hour=modified.hour, minute=modified.minute), "name (date only)"
        except ValueError:
            pass

    return modified, "modified time"


def template_problems(template: str) -> List[str]:
    """Problems with a rename pattern, as user-facing sentences. Empty = fine."""
    problems = []
    if not template:
        return problems
    for match in _TOKEN_RE.finditer(template):
        token, fmt = match.group(1), match.group(2)
        if token not in TOKENS:
            problems.append(
                f"'{{{token}}}' isn't a known token. Use one of: "
                + ", ".join("{%s}" % t for t in TOKENS)
            )
        elif fmt is not None and token not in _DATE_FORMATS:
            problems.append(f"'{{{token}}}' doesn't take a format - remove ':{fmt}'.")
    stray = _TOKEN_RE.sub("", template)
    if "{" in stray or "}" in stray:
        problems.append("The new name has an unmatched { or } - check the brackets.")
    if "\\" in stray or "/" in stray:
        problems.append("The new name can't contain \\ or / - it names a file, not a folder.")
    return problems


def render_name(template: str, source: Path, modified: datetime,
                today: Optional[datetime] = None) -> str:
    """Build the destination file name for one source file.

    A blank template keeps the original name. If the pattern doesn't include
    {ext}, the original extension is added on the end - a file that loses its
    extension is never what anyone wants, and it's an easy token to forget.
    """
    if not template or not template.strip():
        return source.name

    today = today or datetime.now()
    when, _ = file_date(source.name, modified)
    values = {
        "name": source.stem,
        "ext": source.suffix,
        "date": when,
        "time": when,
        "modified": modified,
        "today": today,
        "folder": source.parent.name,
    }

    def replace(match: re.Match) -> str:
        token, fmt = match.group(1), match.group(2)
        value = values.get(token)
        if value is None:
            return match.group(0)  # Unknown token: leave visible so it gets noticed.
        if isinstance(value, datetime):
            return value.strftime(fmt or _DATE_FORMATS[token])
        return str(value)

    name = _TOKEN_RE.sub(replace, template.strip())
    name = _ILLEGAL_RE.sub("-", name).strip().rstrip(".")
    if "{ext}" not in template and source.suffix and not name.lower().endswith(source.suffix.lower()):
        name += source.suffix
    return name or source.name


def unique_name(folder: Path, name: str, taken: set) -> str:
    """'name (2).ext', 'name (3).ext', ... - the first one free on disk and in 'taken'.

    'taken' holds lower-cased names already claimed earlier in this run, so two
    sources that render to the same name can't both pick "(2)".
    """
    stem, suffix = Path(name).stem, Path(name).suffix
    counter = 2
    while True:
        candidate = f"{stem} ({counter}){suffix}"
        if candidate.lower() not in taken and not (folder / candidate).exists():
            return candidate
        counter += 1
