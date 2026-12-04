"""Registering the daily run with Windows Task Scheduler.

The task runs as the signed-in user, only while they're signed in (that's when
OneDrive and Desktop Connector are running), with no admin rights and no stored
password. It starts the app with --scheduled; waiting for the PC to go idle is
done by the app itself (see system.wait_for_idle for why).

"Run as soon as possible after a missed start" is on, so a laptop that was
asleep or off at 12:30 catches up when it next wakes.
"""
from __future__ import annotations

import csv
import io
import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple
from xml.sax.saxutils import escape

from librarian import paths, system

log = logging.getLogger("scheduler")

TASK_NAME = "Librarian Daily Run"
SCHEDULED_FLAG = "--scheduled"


@dataclass
class TaskStatus:
    """What Windows reports about our task."""

    exists: bool
    next_run: str = ""
    last_run: str = ""
    last_result: str = ""
    command: str = ""
    points_here: bool = True   # False when the task launches an older copy of the app

    def describe(self) -> str:
        """One line for the main window."""
        if not self.exists:
            return "Not scheduled"
        text = f"Next run: {self.next_run or 'unknown'}"
        if not self.points_here:
            text += "  (points at an old copy of the app - re-save Settings to fix)"
        return text


def launch_command() -> Tuple[str, str, str]:
    """(program, arguments, working folder) that start a scheduled run.

    Packaged: the exe itself. From source: pythonw.exe (no console window)
    running main.py.
    """
    if paths.is_frozen():
        exe = sys.executable
        return exe, SCHEDULED_FLAG, str(Path(exe).parent)
    python = Path(sys.executable)
    pythonw = python.with_name("pythonw.exe")
    program = str(pythonw if pythonw.exists() else python)
    main_py = Path(__file__).resolve().parent.parent / "main.py"
    return program, f'"{main_py}" {SCHEDULED_FLAG}', str(main_py.parent)


def build_task_xml(hour: int, minute: int, program: str, arguments: str, workdir: str,
                   user: Optional[str] = None) -> str:
    """The Task Scheduler definition, as XML."""
    user = user or f"{os.environ.get('USERDOMAIN', '')}\\{os.environ.get('USERNAME', '')}".lstrip("\\")
    start = datetime.now().replace(hour=hour, minute=minute, second=0, microsecond=0)
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Author>Librarian</Author>
    <Description>Runs your Librarian file automations once a day. Manage it from the Librarian app (Settings).</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>{start:%Y-%m-%dT%H:%M:%S}</StartBoundary>
      <Enabled>true</Enabled>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{escape(user)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT12H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{escape(program)}</Command>
      <Arguments>{escape(arguments)}</Arguments>
      <WorkingDirectory>{escape(workdir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def _schtasks(*args: str) -> subprocess.CompletedProcess:
    """Run schtasks.exe without a console window."""
    return subprocess.run(["schtasks", *args], capture_output=True, text=True, timeout=60,
                          creationflags=system.CREATE_NO_WINDOW)


def register(hour: int, minute: int) -> Tuple[bool, str]:
    """Create or replace the daily task. Returns (ok, message for the user)."""
    program, arguments, workdir = launch_command()
    xml = build_task_xml(hour, minute, program, arguments, workdir)
    # schtasks only reads the XML from a file, and expects UTF-16.
    fd, xml_path = tempfile.mkstemp(suffix=".xml", prefix="librarian_task_")
    os.close(fd)
    try:
        Path(xml_path).write_text(xml, encoding="utf-16")
        result = _schtasks("/Create", "/TN", TASK_NAME, "/XML", xml_path, "/F")
    finally:
        os.unlink(xml_path)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        log.error("Couldn't create scheduled task: %s", detail)
        return False, (f"Windows refused to create the daily task: {detail}\n\n"
                       "If your PC is managed by IT, Task Scheduler may be locked down - ask IT to allow it.")
    log.info("Scheduled task set: daily at %02d:%02d -> %s %s", hour, minute, program, arguments)
    return True, f"Librarian will run every day at {hour:02d}:{minute:02d} (once the PC is idle)."


def unregister() -> Tuple[bool, str]:
    """Remove the daily task. Removing one that doesn't exist counts as success."""
    if not status().exists:
        return True, "Daily run is off."
    result = _schtasks("/Delete", "/TN", TASK_NAME, "/F")
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        log.error("Couldn't delete scheduled task: %s", detail)
        return False, f"Windows refused to remove the daily task: {detail}"
    log.info("Scheduled task removed")
    return True, "Daily run is off."


def status() -> TaskStatus:
    """Ask Windows about the task. Never raises."""
    try:
        result = _schtasks("/Query", "/TN", TASK_NAME, "/FO", "CSV", "/V")
    except Exception:
        log.debug("schtasks query failed", exc_info=True)
        return TaskStatus(exists=False)
    if result.returncode != 0:
        return TaskStatus(exists=False)

    rows = list(csv.DictReader(io.StringIO(result.stdout)))
    if not rows:
        return TaskStatus(exists=False)
    row = rows[0]
    command = row.get("Task To Run", "")
    program, _, _ = launch_command()
    return TaskStatus(
        exists=True,
        next_run=row.get("Next Run Time", ""),
        last_run=row.get("Last Run Time", ""),
        last_result=row.get("Last Result", ""),
        command=command,
        points_here=os.path.normcase(program) in os.path.normcase(command) if command else True,
    )
