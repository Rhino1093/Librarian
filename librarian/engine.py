"""The engine: decide what each rule should do (plan), then do it (execute).

Planning only reads directory listings - never file contents - so Preview is
fast, free and safe even on folders full of online-only cloud placeholders.

Executing a copy:
  1. copy source -> a temp file in the staging folder (same drive as the
     destination), in chunks, so Stop works mid-file and progress can be shown
  2. give the temp file the source's modified time
  3. check the source didn't change during the copy and the sizes match
  4. rename the temp file into place in one step - so Desktop Connector /
     OneDrive only ever see a complete file
  5. a move then deletes the original; a copy of an online-only file hands
     the downloaded space back ("Free up space")
Nothing is left behind in staging, whether the copy works or fails.
"""
from __future__ import annotations

import fnmatch
import logging
import os
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Mapping, Optional, Set

from librarian import naming, paths, system
from librarian.ledger import Ledger
from librarian.logs import History
from librarian.rules import CONFLICT_POLICIES, Rule, validate_rule

log = logging.getLogger("engine")

CHUNK_SIZE = 8 * 1024 * 1024
# Two timestamps within this window count as equal. FAT/exFAT/SMB round to 2 s,
# and some sync clients round to the second.
MTIME_TOLERANCE_NS = 2_000_000_000
# Keep this much disk free after a copy, so a big copy never fills the drive.
DISK_HEADROOM_BYTES = 512 * 1024 * 1024
# Junk every OS and sync client sprinkles into folders; never worth copying.
_JUNK_NAMES = {"desktop.ini", "thumbs.db", ".ds_store"}
_JUNK_PATTERNS = ("~$*", "*.tmp", "*.part", ".librarian-*", "*.partial")

ProgressFn = Callable[[dict], None]


class StopRequested(Exception):
    """The user pressed Stop; abandon the current file cleanly."""


class FileProblem(Exception):
    """A problem with one file, already worded for the user."""


@dataclass
class FileAction:
    """What the plan decided for one source file."""

    source: str
    kind: str                       # 'copy' | 'move' | 'skip' | 'error'
    dest: str = ""
    reason: str = ""
    size: int = 0
    mtime_ns: int = 0
    replace: bool = False           # destination exists and will be replaced
    finish_move: bool = False       # destination already identical: only remove the source
    remember: bool = False          # skip, but record in the ledger (identical copy found)
    routine: bool = False           # unremarkable skip (too small, already done): logged at DEBUG

    def describe(self) -> str:
        """Short verb phrase for preview and logs."""
        if self.kind == "skip":
            return "Skip"
        if self.kind == "error":
            return "Problem"
        if self.finish_move:
            return "Remove original"
        verb = "Move" if self.kind == "move" else "Copy"
        return f"{verb} (replace)" if self.replace else verb


@dataclass
class RulePlan:
    """Everything a rule would do right now."""

    rule: Rule
    actions: List[FileAction] = field(default_factory=list)
    error: Optional[str] = None     # rule-level problem; nothing runs

    def count(self, kind: str) -> int:
        """Number of actions of a kind (skips exclude routine ones)."""
        if kind == "skip":
            return sum(1 for a in self.actions if a.kind == "skip" and not a.routine)
        if kind == "routine":
            return sum(1 for a in self.actions if a.kind == "skip" and a.routine)
        return sum(1 for a in self.actions if a.kind == kind)

    def summary(self) -> str:
        """'2 to copy, 1 to move, 3 skipped, 10 up to date' or the error."""
        if self.error:
            return self.error
        parts = []
        for kind, label in (("copy", "to copy"), ("move", "to move"), ("error", "with problems"),
                            ("skip", "skipped"), ("routine", "unchanged/ignored")):
            n = self.count(kind)
            if n:
                parts.append(f"{n} {label}")
        return ", ".join(parts) or "No matching files"


@dataclass
class RuleResult:
    """Outcome of executing one rule."""

    rule_id: str
    rule_name: str
    status: str = "ok"              # 'ok' | 'warning' | 'error'
    copied: int = 0
    moved: int = 0
    skipped: int = 0
    unchanged: int = 0
    failed: int = 0
    bytes_done: int = 0
    problems: List[str] = field(default_factory=list)
    stopped: bool = False

    @property
    def did_work(self) -> bool:
        """True if any file was copied or moved."""
        return bool(self.copied or self.moved)

    def message(self) -> str:
        """One-line result for the table, logs and notifications."""
        if self.status == "error" and not (self.copied or self.moved or self.failed):
            return self.problems[0] if self.problems else "Failed"
        parts = []
        if self.copied:
            parts.append(f"{self.copied} copied")
        if self.moved:
            parts.append(f"{self.moved} moved")
        if self.failed:
            parts.append(f"{self.failed} failed")
        if self.skipped:
            parts.append(f"{self.skipped} skipped")
        text = ", ".join(parts) or "Nothing new"
        if self.stopped:
            text += " (stopped)"
        elif self.problems and self.status != "ok":
            text += f" - {self.problems[0]}"
        return text


def format_size(n: float) -> str:
    """Human-readable byte count."""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def friendly_error(e: BaseException) -> str:
    """Turn an OS error into a sentence that says what to do about it."""
    if isinstance(e, FileProblem):
        return str(e)
    winerror = getattr(e, "winerror", None)
    if winerror == 362:  # ERROR_CLOUD_FILE_PROVIDER_NOT_RUNNING
        return "The cloud sync app (OneDrive / Desktop Connector) isn't running. Start it and run again."
    if winerror in (112, 39) or getattr(e, "errno", None) == 28:
        return "The disk is full. Free up some space and run again."
    if isinstance(e, PermissionError):
        return ("Access denied - the file may be open in another program, read-only, or locked in ACC. "
                "Close it (or unlock it) and run again.")
    if isinstance(e, FileNotFoundError):
        return "The file or folder disappeared during the run (renamed or moved?). It will be retried next run."
    return f"{type(e).__name__}: {e}"


def _matches(name: str, patterns: List[str]) -> bool:
    """Case-insensitive wildcard match against any pattern."""
    lowered = name.lower()
    return any(fnmatch.fnmatchcase(lowered, p.lower()) for p in patterns)


def _same_drive(a: str, b: str) -> bool:
    """True if two paths are on the same drive (so a rename between them is instant)."""
    return os.path.splitdrive(os.path.abspath(a))[0].lower() == os.path.splitdrive(os.path.abspath(b))[0].lower()


class Engine:
    """Plans and executes rules. One instance per run (or preview)."""

    def __init__(self, roots: Mapping[str, str], ledger: Optional[Ledger] = None,
                 history: Optional[History] = None, staging: Optional[Path] = None,
                 check_sync_clients: bool = True, now: Optional[Callable[[], datetime]] = None):
        """roots: from Settings.roots(). The rest default to the real data folder."""
        self.roots = dict(roots)
        self.ledger = ledger or Ledger()
        self.history = history or History()
        self.staging = Path(staging) if staging else paths.staging_dir()
        self.check_sync_clients = check_sync_clients
        self.now = now or datetime.now
        self._running_processes: Optional[Set[str]] = None

    # ------------------------------------------------------------------ planning

    def _roots_touched(self, *folders: str) -> List[str]:
        """Root tokens (ACCDocs, OneDrive...) whose folders these paths sit in."""
        return [token for token, root in self.roots.items()
                if any(paths.is_under(f, root) for f in folders if f)]

    def _walk(self, top: str, recursive: bool) -> Iterator[os.DirEntry]:
        """Files in a folder (and its subfolders if recursive), without reading them.

        Unreadable subfolders are logged and skipped rather than failing the
        whole rule - one locked folder shouldn't block everything else.
        """
        pending = [top]
        while pending:
            folder = pending.pop()
            try:
                with os.scandir(folder) as entries:
                    for entry in entries:
                        try:
                            if entry.is_dir(follow_symlinks=False):
                                if recursive:
                                    pending.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                yield entry
                        except OSError:
                            continue
            except OSError as e:
                if folder == top:
                    raise
                log.warning("Couldn't read subfolder %s: %s", folder, friendly_error(e))

    def plan(self, rule: Rule) -> RulePlan:
        """Work out what the rule would do right now. Reads listings only."""
        plan = RulePlan(rule=rule)
        problems = validate_rule(rule, self.roots, check_folders=False)
        if problems:
            plan.error = problems[0]
            return plan

        source_dir = paths.expand(rule.source, self.roots)
        dest_dir = paths.expand(rule.destination, self.roots)
        if not os.path.isdir(source_dir):
            plan.error = (f"Source folder not found: {source_dir}. Check it's synced "
                          "(OneDrive / Desktop Connector), or edit the automation and Browse to it again.")
            return plan

        if self.check_sync_clients:
            if self._running_processes is None:
                self._running_processes = system.running_process_names()
            missing = system.missing_sync_clients(self._roots_touched(source_dir, dest_dir),
                                                  self._running_processes)
            if missing:
                plan.error = (f"{' and '.join(missing)} isn't running, so these folders can't be read "
                              "or uploaded. Start it from the Start menu, wait for it to sign in, then run again.")
                return plan

        patterns, excludes = rule.pattern_list(), rule.exclude_list()
        min_bytes = rule.min_size_kb * 1024
        now = self.now()
        claimed: Set[str] = set()     # lower-cased destination paths already used this run

        try:
            entries = sorted(self._walk(source_dir, rule.include_subfolders), key=lambda e: e.path.lower())
        except OSError as e:
            plan.error = f"Couldn't read the source folder: {friendly_error(e)}"
            return plan

        for entry in entries:
            name = entry.name
            if name.lower() in _JUNK_NAMES or _matches(name, list(_JUNK_PATTERNS)):
                continue
            if not _matches(name, patterns) or (excludes and _matches(name, excludes)):
                continue
            try:
                st = entry.stat()
            except OSError as e:
                plan.actions.append(FileAction(entry.path, "error", reason=friendly_error(e)))
                continue
            plan.actions.append(self._plan_file(rule, entry.path, st, source_dir, dest_dir,
                                                min_bytes, now, claimed))
        return plan

    def _plan_file(self, rule: Rule, src: str, st: os.stat_result, source_dir: str, dest_dir: str,
                   min_bytes: int, now: datetime, claimed: Set[str]) -> FileAction:
        """Decide what happens to one matching file."""
        action = FileAction(src, rule.action, size=st.st_size, mtime_ns=st.st_mtime_ns)

        if st.st_size < min_bytes:
            return self._skip(action, f"Smaller than {rule.min_size_kb} KB ({format_size(st.st_size)})",
                              routine=True)

        age_minutes = (now.timestamp() - st.st_mtime) / 60
        if age_minutes < rule.min_age_minutes:
            return self._skip(action, f"Changed {max(0, age_minutes):.0f} min ago - waiting until it has been "
                                      f"unchanged for {rule.min_age_minutes} min (it may still be saving)")

        modified = datetime.fromtimestamp(st.st_mtime)
        new_name = naming.render_name(rule.rename, Path(src), modified, now)
        target_dir = Path(dest_dir)
        if rule.keep_subfolders:
            relative_parent = os.path.relpath(os.path.dirname(src), source_dir)
            if relative_parent != ".":
                target_dir = target_dir / relative_parent
        dest = target_dir / new_name
        action.dest = str(dest)

        if os.path.normcase(os.path.abspath(src)) == os.path.normcase(os.path.abspath(dest)):
            return self._skip(action, "Already in the destination with this name", routine=True)

        # The ledger answers "did we already handle this exact version?" without
        # opening the file (which would download a cloud placeholder).
        record = self.ledger.get_handled(rule.id, src)
        if record and record["size"] == st.st_size and record["mtime_ns"] == st.st_mtime_ns \
                and os.path.exists(record["dest_path"]):
            if rule.action == "copy":
                action.dest = record["dest_path"]
                return self._skip(action, f"Already copied on {record['handled_at'][:10]} (unchanged since)",
                                  routine=True)
            # A move whose original is still here: last run copied it but couldn't
            # delete the source. Finish the job.
            action.dest = record["dest_path"]
            action.finish_move = True
            action.reason = "Copied previously; removing the original"
            return action

        key = str(dest).lower()
        if key in claimed:
            if rule.on_conflict == "keep_both":
                dest = target_dir / naming.unique_name(target_dir, new_name, {Path(c).name for c in claimed})
                action.dest, key = str(dest), str(dest).lower()
            else:
                return self._error(action, f"Another file in this run is also named '{new_name}'. Add {{time}} "
                                           "or {name} to the new name so each file gets its own name.")

        if dest.exists():
            action = self._plan_conflict(rule, action, dest, st, target_dir, new_name, claimed)
            if action.kind in ("skip", "error"):
                return action
            key = action.dest.lower()

        claimed.add(key)
        return action

    def _plan_conflict(self, rule: Rule, action: FileAction, dest: Path, st: os.stat_result,
                       target_dir: Path, new_name: str, claimed: Set[str]) -> FileAction:
        """The destination name is taken. Apply the rule's chosen policy."""
        try:
            dst = dest.stat()
        except OSError as e:
            return self._error(action, f"Couldn't check the existing destination file: {friendly_error(e)}")

        identical = dst.st_size == st.st_size and abs(dst.st_mtime_ns - st.st_mtime_ns) <= MTIME_TOLERANCE_NS
        if identical:
            if rule.action == "move":
                action.finish_move = True
                action.reason = "An identical copy is already there; removing the original"
                return action
            action.remember = True
            return self._skip(action, "An identical copy is already there", routine=True)

        policy = rule.on_conflict
        if policy == "skip":
            return self._skip(action, f"A different '{dest.name}' is already there "
                                      f"(set to: {CONFLICT_POLICIES['skip'].lower()})")
        if policy == "overwrite":
            action.replace = True
            action.reason = "Replacing the existing file"
            return action
        if policy == "overwrite_if_newer":
            if st.st_mtime_ns > dst.st_mtime_ns + MTIME_TOLERANCE_NS:
                action.replace = True
                action.reason = "Source is newer - replacing the existing file"
                return action
            return self._skip(action, "The file already there is the same age or newer")
        # keep_both
        new_dest = target_dir / naming.unique_name(target_dir, new_name, {Path(c).name for c in claimed})
        action.dest = str(new_dest)
        action.reason = f"'{dest.name}' exists - saving as '{new_dest.name}'"
        return action

    @staticmethod
    def _skip(action: FileAction, reason: str, routine: bool = False) -> FileAction:
        """Mark an action as a skip."""
        action.kind, action.reason, action.routine = "skip", reason, routine
        return action

    @staticmethod
    def _error(action: FileAction, reason: str) -> FileAction:
        """Mark an action as a per-file problem."""
        action.kind, action.reason = "error", reason
        return action

    # ----------------------------------------------------------------- executing

    def preview(self, rules: List[Rule]) -> List[RulePlan]:
        """Plans for several rules, changing nothing."""
        return [self.plan(rule) for rule in rules]

    def run(self, rules: List[Rule], trigger: str = "manual", progress: Optional[ProgressFn] = None,
            stop: Optional[threading.Event] = None) -> List[RuleResult]:
        """Plan and execute each rule in turn. One rule failing never stops the others.

        The caller must hold the RunLock.
        """
        run_id = f"{self.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:4]}"
        self._clean_staging()
        log.info("Run %s started (%s) - %d automation(s)", run_id, trigger, len(rules))
        results = []
        for index, rule in enumerate(rules):
            if stop is not None and stop.is_set():
                break
            _emit(progress, type="rule_start", rule=rule.name, index=index, count=len(rules))
            results.append(self.execute(self.plan(rule), run_id, trigger, progress, stop))
        log.info("Run %s finished", run_id)
        return results

    def execute(self, plan: RulePlan, run_id: str, trigger: str,
                progress: Optional[ProgressFn] = None, stop: Optional[threading.Event] = None) -> RuleResult:
        """Carry out a plan and record the result."""
        rule = plan.rule
        started = self.now()
        result = RuleResult(rule.id, rule.name)

        if plan.error:
            result.status = "error"
            result.problems.append(plan.error)
            log.error("'%s': %s", rule.name, plan.error)
            self.history.write(run_id=run_id, rule_id=rule.id, rule=rule.name, event="rule_error",
                               message=plan.error)
            self._record(result, run_id, trigger, started)
            return result

        log.info("'%s': %s", rule.name, plan.summary())
        work = [a for a in plan.actions if a.kind in ("copy", "move")]
        done_count = 0

        for action in plan.actions:
            if stop is not None and stop.is_set():
                result.stopped = True
                break
            if action.kind == "skip":
                self._handle_skip(rule, action, result, run_id)
                continue
            if action.kind == "error":
                result.failed += 1
                result.problems.append(f"{Path(action.source).name}: {action.reason}")
                log.warning("'%s': %s - %s", rule.name, Path(action.source).name, action.reason)
                self.history.write(run_id=run_id, rule_id=rule.id, rule=rule.name, event="file_error",
                                   source=action.source, dest=action.dest, message=action.reason)
                continue

            done_count += 1
            _emit(progress, type="file_start", rule=rule.name, file=Path(action.source).name,
                  index=done_count, count=len(work), size=action.size)
            try:
                self._do_action(rule, action, result, run_id, progress, stop)
            except StopRequested:
                result.stopped = True
                log.warning("'%s': stopped by user during %s", rule.name, Path(action.source).name)
                break
            except Exception as e:
                result.failed += 1
                message = friendly_error(e)
                result.problems.append(f"{Path(action.source).name}: {message}")
                log.error("'%s': failed on %s - %s", rule.name, action.source, message)
                log.debug("Traceback", exc_info=True)
                self.history.write(run_id=run_id, rule_id=rule.id, rule=rule.name, event="file_failed",
                                   source=action.source, dest=action.dest, message=message,
                                   exception=repr(e))

        if result.failed:
            result.status = "error"
        elif result.problems or result.stopped:
            result.status = "warning"
        log.info("'%s' done: %s", rule.name, result.message())
        self._record(result, run_id, trigger, started)
        return result

    def _handle_skip(self, rule: Rule, action: FileAction, result: RuleResult, run_id: str) -> None:
        """Count, log and (when asked) remember a skipped file."""
        if action.remember:
            self.ledger.mark_handled(rule.id, action.source, action.size, action.mtime_ns,
                                     action.dest, "identical")
        if action.routine:
            result.unchanged += 1
            log.debug("'%s': skip %s - %s", rule.name, Path(action.source).name, action.reason)
            return
        result.skipped += 1
        log.info("'%s': skipped %s - %s", rule.name, Path(action.source).name, action.reason)
        self.history.write(run_id=run_id, rule_id=rule.id, rule=rule.name, event="skipped",
                           source=action.source, dest=action.dest, message=action.reason)

    def _do_action(self, rule: Rule, action: FileAction, result: RuleResult, run_id: str,
                   progress: Optional[ProgressFn], stop: Optional[threading.Event]) -> None:
        """Copy or move one file, then update counts, ledger and history."""
        started = time.monotonic()
        was_online_only = False
        if not action.finish_move:
            was_online_only = self._transfer(action, progress, stop)
        self.ledger.mark_handled(rule.id, action.source, action.size, action.mtime_ns, action.dest, rule.action)
        result.bytes_done += 0 if action.finish_move else action.size

        if rule.action == "move":
            try:
                _remove_file(action.source)
                result.moved += 1
                verb = "Removed original (already at destination)" if action.finish_move else "Moved"
            except Exception as e:
                # The copy is safe at the destination; the ledger makes the next
                # run finish the move instead of copying again.
                result.copied += 1
                result.problems.append(f"{Path(action.source).name}: copied, but the original couldn't be "
                                       f"deleted ({friendly_error(e)}). It will be retried next run.")
                verb = "Copied (original not deleted)"
        else:
            result.copied += 1
            verb = "Replaced" if action.replace else "Copied"
            if was_online_only:
                system.free_up_space(action.source)

        seconds = time.monotonic() - started
        log.info("'%s': %s %s -> %s (%s, %.0fs)", rule.name, verb, action.source, action.dest,
                 format_size(action.size), seconds)
        self.history.write(run_id=run_id, rule_id=rule.id, rule=rule.name, event="done", verb=verb,
                           source=action.source, dest=action.dest, bytes=action.size,
                           seconds=round(seconds, 1), replaced=action.replace)

    def _transfer(self, action: FileAction, progress: Optional[ProgressFn],
                  stop: Optional[threading.Event]) -> bool:
        """Copy action.source to action.dest via staging. Returns True if the
        source was an online-only placeholder before we read it."""
        src, dest = action.source, Path(action.dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        was_online_only = system.is_online_only(src)

        # Stage on the destination's drive so the final step is a rename, not a
        # second copy. A destination on another drive (network share, USB) gets
        # a hidden temp name next to the target instead.
        if _same_drive(str(self.staging), str(dest)):
            temp = self.staging / f"{uuid.uuid4().hex}.part"
        else:
            temp = dest.parent / f".librarian-{uuid.uuid4().hex}.part"

        free = shutil.disk_usage(temp.parent).free
        if free < action.size + DISK_HEADROOM_BYTES:
            raise FileProblem(f"Not enough free disk space to copy {format_size(action.size)} "
                              f"(only {format_size(free)} free). Free up space and run again.")

        try:
            self._copy_bytes(src, temp, action, progress, stop)
            src_stat = os.stat(src)
            os.utime(temp, ns=(src_stat.st_atime_ns, action.mtime_ns))

            if src_stat.st_size != action.size or src_stat.st_mtime_ns != action.mtime_ns:
                raise FileProblem("The file changed while it was being copied (still saving?). "
                                  "It will be tried again next run.")
            if temp.stat().st_size != action.size:
                raise FileProblem("The copy came out a different size from the original. "
                                  "It will be tried again next run.")
            if dest.exists() and not action.replace:
                raise FileProblem(f"A file named '{dest.name}' appeared at the destination during the run, "
                                  "so it was left alone.")
            try:
                os.replace(temp, dest)
            except OSError:
                # Renaming over a cloud placeholder can be refused by the sync
                # client; writing the bytes over it in place is accepted.
                log.debug("Rename into place failed, copying instead", exc_info=True)
                shutil.copyfile(temp, dest)
                os.utime(dest, ns=(src_stat.st_atime_ns, action.mtime_ns))

            if os.path.getsize(dest) != action.size:
                raise FileProblem("The file at the destination is not the expected size after copying. "
                                  "Check it, then run again.")
        finally:
            if temp.exists():
                try:
                    temp.unlink()
                except OSError:
                    log.warning("Couldn't remove temp file %s", temp)
        return was_online_only

    @staticmethod
    def _copy_bytes(src: str, temp: Path, action: FileAction, progress: Optional[ProgressFn],
                    stop: Optional[threading.Event]) -> None:
        """Chunked copy with progress events and Stop support."""
        copied = 0
        last_emit = 0.0
        with open(src, "rb") as reader, open(temp, "wb") as writer:
            while True:
                if stop is not None and stop.is_set():
                    raise StopRequested()
                chunk = reader.read(CHUNK_SIZE)
                if not chunk:
                    break
                writer.write(chunk)
                copied += len(chunk)
                now = time.monotonic()
                if now - last_emit > 0.25:
                    last_emit = now
                    _emit(progress, type="file_progress", file=Path(src).name, done=copied, total=action.size)

    def _clean_staging(self) -> None:
        """Remove leftovers from a run that crashed. Safe because the caller
        holds the RunLock, so no other run is using staging."""
        for leftover in self.staging.glob("*.part"):
            try:
                leftover.unlink()
                log.info("Removed leftover temp file %s", leftover.name)
            except OSError:
                pass

    def _record(self, result: RuleResult, run_id: str, trigger: str, started: datetime) -> None:
        """Save the rule's result for the main table. Never raises."""
        try:
            self.ledger.record_run(result.rule_id, run_id, trigger, started, result.status,
                                   result.copied, result.moved, result.skipped, result.failed,
                                   result.bytes_done, result.message())
        except Exception:
            log.warning("Couldn't save the run result", exc_info=True)


def _remove_file(path: str) -> None:
    """Delete the original after a verified move.

    Deliberately does NOT clear a read-only flag to force the delete: a
    read-only original may be read-only on purpose, so that's reported instead.
    """
    os.remove(path)


def _emit(progress: Optional[ProgressFn], **event) -> None:
    """Send a progress event; a broken listener must never break the run."""
    if progress is None:
        return
    try:
        progress(event)
    except Exception:
        pass
