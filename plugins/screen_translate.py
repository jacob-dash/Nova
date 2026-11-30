"""Keep PEPSI's Page Up translator available while Nova runs.

Shares desktop-tools.json's keepRunning flag with NewsMap. No model calls or
screen capture: only checks the helper's mutex and starts it when missing.
"""
import asyncio
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys

from app import toolkit

MUTEX = 'Local\\PepsiScreenTranslate'
INTERVAL = 30


def folder(cfg):
    if cfg.get('desktop_tools_dir'):
        return Path(cfg['desktop_tools_dir']).expanduser()
    candidates = [Path.home() / 'OneDrive/Documents/ChatGPT/Pepsi',
                  Path.home() / 'Documents/ChatGPT/Pepsi']
    return next((path for path in candidates if (path / 'desktop-tools.json').is_file()), candidates[0])


def running():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenMutexW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    kernel.OpenMutexW.restype = ctypes.c_void_p
    kernel.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel.OpenMutexW(0x00100000, False, MUTEX)
    if handle:
        kernel.CloseHandle(handle)
    return bool(handle)


def ensure(cfg):
    root = folder(cfg).resolve()
    manifest = root / 'desktop-tools.json'
    if not manifest.is_file():
        return False
    tools = json.loads(manifest.read_text(encoding='utf-8-sig')).get('tools', [])
    tool = next((tool for tool in tools if tool.get('id') == 'screen-translate'), {})
    if tool.get('keepRunning') is not True or tool.get('once') or running():
        return False
    script = (root / tool.get('script', '')).resolve()
    if not script.is_relative_to(root) or not script.is_file() or script.suffix != '.py':
        raise ValueError('Screen Translate script must be a Python file inside the desktop tools folder')
    python = cfg.get('desktop_tools_python') or str(Path(sys.executable).with_name('pythonw.exe'))
    allowed = {'PATH', 'PATHEXT', 'SYSTEMROOT', 'WINDIR', 'COMSPEC', 'TEMP', 'TMP',
               'USERPROFILE', 'USERNAME', 'APPDATA', 'LOCALAPPDATA', 'HOME',
               'PROGRAMFILES', 'PROGRAMFILES(X86)', 'PROGRAMDATA'}
    env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
    env['PYTHONIOENCODING'] = 'utf-8'
    subprocess.Popen([python, str(script)], cwd=root, creationflags=subprocess.CREATE_NO_WINDOW,
                     env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


@toolkit.background
async def keep_screen_translate(ctx):
    while True:
        try:
            if await asyncio.to_thread(ensure, ctx.cfg):
                print('[screen-translate] Started background helper')
        except Exception as error:
            print(f'[screen-translate] Keepalive: {type(error).__name__}: {error}')
        await asyncio.sleep(INTERVAL)
