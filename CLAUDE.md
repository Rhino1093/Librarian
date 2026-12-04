# Librarian - notes for Claude

Windows-only Python 3.13 / Tkinter app. Daily copy/move/rename automations
between folders (OneDrive, Autodesk Desktop Connector "ACCDocs", anything).
No third-party runtime deps; PyInstaller for the exe (`build_exe.ps1`).

## Layout

- `librarian/` - core, no tkinter. `engine.py` (plan + execute), `rules.py`
  (Rule dataclass, rules.json), `naming.py` ({tokens}, date-from-filename),
  `paths.py` ({ACCDocs}/{OneDrive}/{Home} tokens, data dir), `ledger.py`
  (state.db: handled files + run results), `system.py` (ctypes: idle, background
  priority, run lock, toasts, cloud placeholder attrs), `scheduler.py`
  (schtasks XML), `runner.py` (headless `--scheduled` run), `logs.py`.
- `ui/` - window. `app.py` is the controller; panels/dialogs only call it.
  `theme.py` is shared with ../ACC-Smartsheet-Sync - keep them in step.
- `main.py` - entry: GUI, `--scheduled`, `--run-now`, `--preview`.

## Debugging a user's problem

Ask for the **Export Diagnostics** zip. `summary.txt` has task status, detected
roots and whether Desktop Connector / OneDrive were running. `logs/history_*.jsonl`
has one JSON object per file action (`event`: done / skipped / file_failed /
file_error / rule_error). Lines in the daily log are tagged `[ui]`, `[scheduled]`
or `[cli]`.

## Invariants - don't break these

- Planning reads directory listings only. Never open/hash a source to decide
  anything: OneDrive/DC files are often online-only and reading downloads them.
- Copies go source -> staging (same drive) -> `os.replace` into place, so sync
  clients never see a partial file. Never write directly at the final path.
- Two files in one run must never get the same destination name (the old
  Teams Recording Librarian overwrote same-day recordings this way).
- A move deletes the source only after the copy is verified; never clear a
  read-only flag to force a delete.
- No file-type-specific behaviour. Every decision is a per-rule user setting.
- Only the UI writes rules.json; run results go to state.db (two processes).
- Tests (`python -m unittest discover -s tests`) must use LIBRARIAN_HOME and
  scratch folders - never real OneDrive/ACC paths. Real paths: Preview only;
  a real copy into ACCDocs uploads to ACC.

## User preferences

Docstring on every class/function/method; inline comments explain *why*.
User-caused errors are shown in plain language with how to fix them.
