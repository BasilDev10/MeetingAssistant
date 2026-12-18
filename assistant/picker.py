"""Native Windows file and folder pickers, so knowledge files can be chosen instead of typed.

Run through PowerShell, which is on every Windows PC: no extra package, and no GUI toolkit inside our
own process (the window is a browser page, and a browser page may not read a path from a file input).
"""
from __future__ import annotations

import base64
import subprocess

TIMEOUT_SECONDS = 180  # the dialog waits for the person; give up after three minutes

_FILES = r"""
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$dlg = New-Object System.Windows.Forms.OpenFileDialog
$dlg.Title = 'Pick reference files for Claude'
$dlg.Filter = 'Notes and documents (*.md;*.txt)|*.md;*.txt|All files (*.*)|*.*'
$dlg.Multiselect = $true
if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
    $dlg.FileNames | ForEach-Object { [Console]::Out.WriteLine($_) }
}
$owner.Dispose()
"""

_FOLDER = r"""
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object System.Windows.Forms.Form
$owner.TopMost = $true
$dlg = New-Object System.Windows.Forms.FolderBrowserDialog
$dlg.Description = 'Pick a folder of .md or .txt files'
$dlg.ShowNewFolderButton = $false
if ($dlg.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) {
    [Console]::Out.WriteLine($dlg.SelectedPath)
}
$owner.Dispose()
"""

SCRIPTS = {"files": _FILES, "folder": _FOLDER}


def pick(kind: str = "files") -> list[str]:
    """Open the picker and return what was chosen ([] when cancelled). Raises RuntimeError on failure."""
    script = SCRIPTS.get(kind)
    if script is None:
        raise ValueError(f"pick(kind) must be one of {sorted(SCRIPTS)}")
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-STA", "-EncodedCommand", encoded],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=TIMEOUT_SECONDS, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as exc:
        raise RuntimeError("PowerShell was not found, so the file picker can't open. "
                           "Type the path into the box instead.") from exc
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("The file picker was left open too long. Try again.") from exc
    if done.returncode != 0:
        detail = (done.stderr or "").strip().splitlines()
        raise RuntimeError("The file picker could not open. "
                           + (detail[-1] if detail else "Type the path into the box instead."))
    return [line.strip() for line in done.stdout.splitlines() if line.strip()]
