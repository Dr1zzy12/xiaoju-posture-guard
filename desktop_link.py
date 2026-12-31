"""Install the desktop link only on explicit launch from the package."""
import os
from pathlib import Path
import subprocess

BASE = Path(__file__).resolve().parent
SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$base = $env:XIAOJU_APP_DIR
$desktop = [Environment]::GetFolderPath('DesktopDirectory')
if (!$desktop) {throw 'Desktop unavailable'}
$target = Join-Path $base '.venv\Scripts\pythonw.exe'
$entry = Join-Path $base 'launch.py'
$icon = Join-Path $base 'assets\xiaoju.ico'
foreach ($file in @($target,$entry,$icon)) {
    if (!(Test-Path -LiteralPath $file -PathType Leaf)) {throw 'Missing program file'}
}
$shell = New-Object -ComObject WScript.Shell
$stamp = '小橘 · 坐姿提醒 (XiaoJu Desktop)'
foreach ($name in @('小橘.lnk','小橘（桌宠）.lnk')) {
    $path = Join-Path $desktop $name
    $exists = Test-Path -LiteralPath $path
    if ($exists -and ((Get-Item -LiteralPath $path -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {continue}
    $link = $shell.CreateShortcut($path)
    if ($exists -and $link.Description -ne $stamp) {continue}
    $arguments = '"' + $entry + '"'
    if ($exists -and $link.TargetPath -eq $target -and $link.Arguments -eq $arguments -and
        $link.WorkingDirectory -eq $base -and $link.IconLocation.Split(',')[0] -eq $icon) {exit 0}
    $link.TargetPath = $target
    $link.Arguments = $arguments
    $link.WorkingDirectory = $base
    $link.IconLocation = "$icon,0"
    $link.Description = $stamp
    $link.WindowStyle = 1
    $link.Save()
    exit 0
}
throw 'Existing shortcuts are not owned by XiaoJu'
"""

def ensure_shortcut():
    """A locked or redirected desktop must never prevent normal app startup."""
    if os.name != "nt":
        return False
    ps = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    try:
        result = subprocess.run(
            [str(ps), "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", SCRIPT],
            env={**os.environ, "XIAOJU_APP_DIR": str(BASE)},
            creationflags=subprocess.CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=10,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False

