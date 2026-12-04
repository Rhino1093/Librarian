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

# A date (optionally with time) stamped into a file name:
#   Teams   "...-20261201_195908UTC-Meeting Recording"
#   phones  "IMG_20261201_195908"
#   Zoom    "GMT20261201-195908_Recording"   (GMT prefix = UTC)
# Guards that came out of review:
#   - (?<!\d) / (?!\d) stop it matching inside a longer number (project IDs).
#   - UTC/Z must sit directly after the digits and not start a word, so
#     "... 195908 Zoom.mp4" isn't read as UTC.
#   - "-" before a time needs the full HHMMSS, so "Invoice 20261201-0042"
#     isn't read as 00:42.
_STAMP_RE = re.compile(
    r"(?<!\d)(?P<gmt>GMT)?(?P<date>\d{8})"
    r"(?:(?P<sep>[_T ])(?P<hm>\d{4})(?P<s>\d{2})?|-(?P<dhms>\d{6}))?"
    r"(?!\d)(?:(?P<utc>UTC|Z)(?![A-Za-z]))?",
    re.IGNORECASE,
)
# A plain date in the name, e.g. "Report 2026-12-01.pdf".
_DATE_RE = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
# Years outside this range are almost certainly some other 8-digit number.
_YEARS = range(1990, 2100)

# Characters Windows refuses in a file name.
_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _stamp_from_match(match: re.Match) -> Optional[Tuple[datetime, bool]]:
    """(local datetime, has_time) for one regex match, or None if it isn't a real date."""
    raw = match.group("date")
    try:
        year, month, day = int(raw[:4]), int(raw[4:6]), int(raw[6:8])
        if year not in _YEARS:
            return None
        hms = match.group("dhms") or ((match.group("hm") or "") + (match.group("s") or ""))
        has_time = bool(hms)
        hour, minute = (int(hms[:2]), int(hms[2:4])) if has_time else (0, 0)
        second = int(hms[4:6]) if len(hms) == 6 else 0
        stamp = datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None
    if has_time and (match.group("utc") or match.group("gmt")):
        stamp = stamp.replace(tzinfo=timezone.utc).astimezone().replace(tzinfo=None)
    return stamp, has_time


def file_date(file_name: str, modified: datetime) -> Tuple[datetime, str]:
    """Return (datetime, where-it-came-from) for the {date}/{time} tokens.

    Order of preference:
      1. A date-time stamp in the file name. UTC/Z/GMT stamps are converted to
         local time - Teams stamps recordings in UTC, so a 7 PM Eastern meeting
         would otherwise be named after the next day.
      2. A date-only stamp (YYYYMMDD or YYYY-MM-DD); time from modified.
      3. The file's last-modified time.
    Every candidate in the name is tried, so a project number that merely
    looks like a stamp doesn't hide the real one after it.

    Why the name first: copying or syncing a file often resets its modified
    time, but the stamp in the name is when the thing actually happened.
    """
    date_only = None
    for match in _STAMP_RE.finditer(file_name):
        parsed = _stamp_from_match(match)
        if parsed is None:
            continue
        stamp, has_time = parsed
        if has_time:
            converted = match.group("utc") or match.group("gmt")
            return stamp, "name (UTC→local)" if converted else "name"
        date_only = date_only or stamp

    if date_only is None:
        for match in _DATE_RE.finditer(file_name):
            try:
                candidate = datetime(int(match.group(1)), int(match.group(2)), int(match.group(3)))
            except ValueError:
                continue
            if candidate.year in _YEARS:
                date_only = candidate
                break

    if date_only is not None:
        return date_only.replace(hour=modified.hour, minute=modified.minute), "name (date only)"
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
