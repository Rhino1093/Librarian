# Builds a standalone Librarian.exe so teammates can run it without Python.
#   ./build_exe.ps1
# Output: dist\Librarian.exe
#
# Librarian has no third-party runtime dependencies (tkinter, sqlite3 and
# ctypes all ship with Python), so the venv only needs PyInstaller.

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$venvPython = Join-Path $root "venv\Scripts\python.exe"

if (-not (Test-Path $venvPython)) {
    Write-Host "Creating virtual environment..."
    python -m venv (Join-Path $root "venv")
}

Write-Host "Installing PyInstaller..."
& $venvPython -m pip install --upgrade pip | Out-Null
& $venvPython -m pip install -r (Join-Path $root "requirements-dev.txt") | Out-Null

Write-Host "Running tests..."
# Tests use a scratch data folder (LIBRARIAN_HOME), never the real one.
& $venvPython -m unittest discover -s (Join-Path $root "tests")
if ($LASTEXITCODE -ne 0) {
    Write-Host "TESTS FAILED - not building." -ForegroundColor Red
    exit $LASTEXITCODE
}

$iconPath = Join-Path $root "assets\icon.ico"
$pyiArgs = @(
    "--noconfirm"
    "--onefile"
    # --windowed: no console window, which matters most for the daily run -
    # a console flashing up at 12:30 every day would be its own bug report.
    "--windowed"
    "--name"; "Librarian"
    "--icon"; $iconPath                         # stamped into the exe (Explorer, taskbar pin)
    "--add-data"; "$iconPath;assets"            # shipped inside, for the window title bars
    "--distpath"; (Join-Path $root "dist")
    "--workpath"; (Join-Path $root "build")
    "--specpath"; (Join-Path $root "build")
    (Join-Path $root "main.py")
)

Write-Host "Building..."
& $venvPython -m PyInstaller @pyiArgs

# $ErrorActionPreference doesn't catch a failing native exe, so check by hand -
# otherwise a failed build would print "Done" next to the PREVIOUS exe.
if ($LASTEXITCODE -ne 0) {
    Write-Host ""
    Write-Host "BUILD FAILED (exit code $LASTEXITCODE) - see above." -ForegroundColor Red
    Write-Host "If it says 'Access is denied' on Librarian.exe, close the app and run this again." -ForegroundColor Red
    exit $LASTEXITCODE
}

Write-Host ""
Write-Host "Done: $(Join-Path $root 'dist\Librarian.exe')"
Write-Host "Put it somewhere permanent (e.g. a Tools folder) BEFORE turning on the daily run -"
Write-Host "the scheduled task points at wherever the exe is when you save Settings."
Write-Host "(If it moves later, Librarian re-points the task the next time it's opened.)"
