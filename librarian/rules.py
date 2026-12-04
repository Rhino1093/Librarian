"""Automations ("rules"): what they contain, how they're validated and stored.

One rule = one source folder -> one destination folder. Everything a rule does
is the user's choice: copy or move, which files, the new name, and what to do
when the destination already has that name. Nothing here special-cases a file
type.

Storage is rules.json in the data folder. Only the UI writes it; run results
live in the state database (ledger.py) instead, so a scheduled run finishing in
the background can never overwrite an edit made in the window at the same time.
"""
from __future__ import annotations

import json
import os
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Dict, List, Mapping, Optional

from librarian import naming, paths

ACTIONS = {
    "copy": "Copy",
    "move": "Move",
}

# What to do when the destination already has a file with the new name.
CONFLICT_POLICIES = {
    "overwrite_if_newer": "Replace it if the source is newer",
    "overwrite": "Always replace it",
    "skip": "Leave it alone (skip this file)",
    "keep_both": "Keep both - add (2), (3)... to the new file",
}

RULES_FILENAME = "rules.json"
RULES_FORMAT_VERSION = 1


def _new_id() -> str:
    """Short random ID. Rules are keyed by ID, not name, so renaming is safe."""
    return uuid.uuid4().hex[:12]


@dataclass
class Rule:
    """A single automation: which files to pick up, and where they go."""

    name: str = "New automation"
    enabled: bool = True
    source: str = ""
    include_subfolders: bool = False
    keep_subfolders: bool = False      # recreate the source's subfolders at the destination
    patterns: str = "*"                # ;-separated wildcards, e.g. "*.nwd" or "*Pendry*.mp4"
    exclude: str = ""                  # ;-separated wildcards to leave out
    min_size_kb: int = 100             # ignore anything smaller (empty stubs, placeholders)
    min_age_minutes: int = 10          # ignore files changed this recently - may still be writing
    action: str = "copy"
    destination: str = ""
    rename: str = ""                   # blank = keep the original name
    on_conflict: str = "skip"
    notes: str = ""
    id: str = field(default_factory=_new_id)

    @classmethod
    def from_dict(cls, data: Mapping) -> "Rule":
        """Build a rule from stored JSON, ignoring unknown keys and filling defaults.

        Tolerant on purpose: a rules.json written by a newer or older version of
        the app should still load rather than lose every automation.
        """
        known = {f.name for f in fields(cls)}
        rule = cls(**{k: v for k, v in dict(data).items() if k in known})
        rule.min_size_kb = int(rule.min_size_kb or 0)
        rule.min_age_minutes = int(rule.min_age_minutes or 0)
        if rule.action not in ACTIONS:
            rule.action = "copy"
        if rule.on_conflict not in CONFLICT_POLICIES:
            rule.on_conflict = "skip"
        return rule

    def to_dict(self) -> Dict:
        """Plain dict for JSON."""
        return asdict(self)

    def pattern_list(self) -> List[str]:
        """The include wildcards as a list. Blank means everything."""
        return split_patterns(self.patterns) or ["*"]

    def exclude_list(self) -> List[str]:
        """The exclude wildcards as a list."""
        return split_patterns(self.exclude)

    def summary(self) -> str:
        """One-line description for the table and the logs."""
        return f"{ACTIONS[self.action]} {', '.join(self.pattern_list())}"


def split_patterns(text: str) -> List[str]:
    """Split 'a;b, c' into ['a', 'b', 'c']."""
    return [p.strip() for p in (text or "").replace(",", ";").split(";") if p.strip()]


def validate_rule(rule: Rule, roots: Mapping[str, str], check_folders: bool = True) -> List[str]:
    """Everything wrong with a rule, as sentences that tell the user how to fix it.

    check_folders=False skips the "does it exist on disk" checks, for rules
    being shown on a machine where the folder isn't synced yet.
    """
    problems: List[str] = []
    if not rule.name.strip():
        problems.append("Give the automation a name.")

    source = destination = None
    for label, value in (("Source", rule.source), ("Destination", rule.destination)):
        if not value.strip():
            problems.append(f"{label} folder is empty - click Browse next to it and pick a folder.")
            continue
        try:
            resolved = paths.expand(value, roots)
        except paths.PathTokenError as e:
            problems.append(str(e))
            continue
        if label == "Source":
            source = resolved
            if check_folders and not os.path.isdir(resolved):
                problems.append(
                    f"Source folder not found: {resolved}\n"
                    "Check that it is synced (OneDrive / Desktop Connector), or Browse to it again."
                )
        else:
            destination = resolved

    if source and destination:
        if os.path.normcase(source) == os.path.normcase(destination) and not rule.rename.strip():
            problems.append("Source and destination are the same folder and there's no new name - this would do nothing.")
        elif rule.include_subfolders and paths.is_under(destination, source):
            problems.append(
                "The destination is inside the source folder and 'Include subfolders' is on, "
                "so the automation would pick up its own copies. Choose a destination outside the source, "
                "or turn off 'Include subfolders'."
            )

    problems.extend(naming.template_problems(rule.rename))
    if rule.min_size_kb < 0 or rule.min_age_minutes < 0:
        problems.append("Minimum size and wait time can't be negative.")
    return problems


class RuleStore:
    """Loads and saves the list of rules (rules.json)."""

    def __init__(self, path: Optional[Path] = None):
        """Open the store at 'path', defaulting to the data folder."""
        self.path = Path(path) if path else paths.data_dir() / RULES_FILENAME

    def load(self) -> List[Rule]:
        """All rules, in the user's order. A missing file means no rules yet.

        A corrupt file is moved aside (not deleted) and raises, so the user is
        told rather than silently handed an empty list they might save over.
        """
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            backup = self.path.with_suffix(".corrupt.json")
            self.path.replace(backup)
            raise ValueError(
                f"rules.json was damaged and couldn't be read ({e}). It was saved as {backup.name} "
                "so nothing is lost - send it to whoever supports Librarian."
            ) from e
        return [Rule.from_dict(item) for item in data.get("rules", [])]

    def save(self, rules: List[Rule]) -> None:
        """Write all rules atomically (temp file + rename), so a crash mid-save
        can't leave a half-written rules.json behind."""
        payload = {"version": RULES_FORMAT_VERSION, "rules": [r.to_dict() for r in rules]}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def upsert(self, rule: Rule) -> List[Rule]:
        """Add a new rule, or replace the one with the same ID. Returns the new list."""
        rules = self.load()
        for i, existing in enumerate(rules):
            if existing.id == rule.id:
                rules[i] = rule
                break
        else:
            rules.append(rule)
        self.save(rules)
        return rules

    def delete(self, rule_id: str) -> List[Rule]:
        """Remove a rule by ID. Returns the new list."""
        rules = [r for r in self.load() if r.id != rule_id]
        self.save(rules)
        return rules

    def get(self, rule_id: str) -> Optional[Rule]:
        """One rule by ID, or None."""
        return next((r for r in self.load() if r.id == rule_id), None)

    def export_rules(self, rules: List[Rule], dest: Path) -> None:
        """Write rules to a shareable file. Paths are already tokenised, so they
        resolve on the recipient's machine."""
        payload = {"version": RULES_FORMAT_VERSION, "exported_by": "Librarian",
                   "rules": [r.to_dict() for r in rules]}
        Path(dest).write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def import_rules(self, src: Path) -> List[Rule]:
        """Add the rules from an export file. Each gets a fresh ID so importing
        the same file twice gives two copies rather than clobbering edits."""
        try:
            data = json.loads(Path(src).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            raise ValueError(f"That file couldn't be read as a Librarian export: {e}") from e
        incoming = data.get("rules") if isinstance(data, dict) else None
        if not isinstance(incoming, list):
            raise ValueError("That file isn't a Librarian export (no 'rules' list found).")

        imported = []
        for item in incoming:
            rule = Rule.from_dict(item)
            rule.id = _new_id()
            imported.append(rule)
        self.save(self.load() + imported)
        return imported


def duplicate(rule: Rule) -> Rule:
    """A copy of a rule with a new ID and ' (copy)' on the name."""
    clone = Rule.from_dict(rule.to_dict())
    clone.id = _new_id()
    clone.name = f"{rule.name} (copy)"
    return clone
