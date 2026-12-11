"""Ending a child process together with everything it started.

Windows does not end a process's children with it: killing cmd.exe leaves the
gradle it started, killing a launcher leaves the browser, and a headless Edge
left that way holds memory until the next restart (70 of them held 28 GB once).
"""
import os
import subprocess

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def kill_tree(process) -> None:
    """Stop a process (anything with .pid and .kill()) and its children. Never raises."""
    pid = getattr(process, "pid", None)
    if os.name == "nt" and pid:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=15,
                           creationflags=NO_WINDOW)
        except (OSError, subprocess.SubprocessError):
            pass
    try:
        process.kill()
    except (OSError, ProcessLookupError):
        pass


def kill_by_command_line(image: str, needle: str) -> None:
    """Stop every process called image whose command line contains needle (a throwaway
    browser profile's folder): what is left when the browser outlived its launcher."""
    if os.name != "nt" or not needle or "'" in needle or "'" in image:
        return
    script = (f"Get-CimInstance Win32_Process -Filter \"Name='{image}'\" | "
              f"Where-Object {{ $_.CommandLine -and $_.CommandLine.Contains('{needle}') }} | "
              "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }")
    try:
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                       timeout=30, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        pass
