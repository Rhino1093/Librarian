# Librarian

Daily file automations for Windows. Each **automation** watches one folder and
copies or moves matching files to another folder, optionally renaming them.
Built for OneDrive + Autodesk Desktop Connector (ACC Docs), but works with any
folders.

Examples:
- Copy the latest `10MW Cedar Rapids.nwd` from the PDI project into the PARIC
  record folder whenever a newer version shows up.
- Copy Teams meeting recordings from OneDrive into each project's ACC folder,
  renamed `2026-12-03_0900_Pendry-RCP-Coordination.mp4`.

## Using it

1. Open **Librarian** (`Librarian.exe`, or `python main.py` from source).
2. **Add Automation** and answer three questions:
   1. **Where are the files?** Pick the source folder (and whether to include subfolders).
   2. **Which files?** Wildcards: `*.nwd`, `*Pendry*.mp4`, several separated by `;`.
      Files under the minimum size (default 100 KB) or changed in the last few
      minutes (default 10) are left for the next run - they may still be saving.
   3. **What should happen?** Copy or Move, the destination folder, an optional
      new name, and what to do if that name already exists there.
3. The **Check** box at the bottom of the form shows what would happen to the
   files in the folder *right now*, before you save.
4. **Preview...** shows the same for any automations, file by file, changing nothing.
5. **Settings** → turn on the daily run (default 12:30).

### New-name tokens

| Token | Becomes |
|---|---|
| `{name}` | original name without extension |
| `{date}` | date in the file name (e.g. Teams' `20261203_140044UTC`, converted to local time), otherwise the modified date - `2026-12-03` |
| `{time}` | same source, `HHMM` - `0900` |
| `{ext}` | extension (added automatically if you leave it out) |
| `{modified}` | last-modified date |
| `{today}` | date of the run |
| `{folder}` | the source file's folder name |

Dates take a format: `{date:%Y%m%d}`. **Tip:** if several files a day can match
(recordings), include `{time}` - otherwise they'd want the same name. Librarian
refuses to let two files in one run take the same name rather than overwrite.

### If the destination already has that name

- **Replace it if the source is newer** - keeps a destination in step with its
  source (the NWD case). ACC keeps the old version in its version history.
- **Always replace it**
- **Leave it alone** - skip that file
- **Keep both** - saves the new one as `name (2).ext`

## How it behaves

- **Daily run:** a Windows scheduled task (your account, no admin) starts
  Librarian at the set time. It first waits until the PC has been idle for a few
  minutes (up to 3 hours, then runs anyway), and copies at low background
  priority. If the PC was off or asleep, it runs at the next sign-in.
- **Safe copies:** files are copied to a staging folder, checked, and then
  renamed into place in one step, so OneDrive / Desktop Connector never upload a
  half-written file. A move deletes the original only after the copy is verified.
- **Remembers what it did:** a file that hasn't changed since it was last
  copied is skipped without being opened (opening an online-only file would
  download it). After copying an online-only file, Librarian frees the space again.
- **Sync clients:** if a rule touches ACC Docs or OneDrive and that app isn't
  running, the rule stops with a message instead of failing halfway.
- **Notifications:** a Windows notification when a daily run has a problem
  (and optionally when it copies files).

## Logs and getting help

Everything lives in `%LOCALAPPDATA%\Librarian`:

| File | What |
|---|---|
| `rules.json` | your automations |
| `settings.json` | schedule, notifications, folders |
| `state.db` | what's been handled, run results |
| `logs\librarian_YYYYMMDD.log` | readable log, one file per day |
| `logs\history_YYYYMM.jsonl` | one line per file action (for tools / Claude) |

**Export Diagnostics...** (Activity panel) zips the last 14 days of logs plus
your automations and settings. Send that zip when asking for help.

## Sharing automations

**Export...** saves automations to a `.json` file; a teammate uses **Import...**.
Folders inside ACC Docs and OneDrive are stored as `{ACCDocs}\...` and
`{OneDrive}\...`, so they resolve on the teammate's PC without editing.

## Command line

```
python main.py               open the window
python main.py --preview     print what a run would do, change nothing
python main.py --run-now     run enabled automations now (no idle wait)
python main.py --scheduled   what the daily task runs
```

## Building the exe

```
./build_exe.ps1     # runs the tests, then builds dist\Librarian.exe
```

No third-party runtime packages - only PyInstaller for the build. Put the exe
somewhere permanent before turning on the daily run; if it moves later,
Librarian re-points the task the next time it's opened.

## Tests

```
python -m unittest discover -s tests -v
```

Tests use a scratch data folder and scratch files; they never touch the real
install, OneDrive or ACC.
