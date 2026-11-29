"""Persistent companion workspace. No model calls or actions happen on reads."""
import ctypes
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class Companion:
    def __init__(self, data_dir):
        self.path = Path(data_dir) / 'companion.db'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS items(kind TEXT, id TEXT, updated REAL, body TEXT,
                                                 PRIMARY KEY(kind,id));
                CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
            ''')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def put(self, kind, item):
        item = dict(item, id=item.get('id') or uuid.uuid4().hex, updated=time.time())
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO items VALUES(?,?,?,?)',
                       (kind, item['id'], item['updated'], json.dumps(item)))
        return item

    def get(self, kind, key):
        with self.connect() as db:
            row = db.execute('SELECT body FROM items WHERE kind=? AND id=?', (kind, key)).fetchone()
        if row is None:
            raise ValueError('Item not found')
        return json.loads(row[0])

    def list(self, kind, limit=100):
        with self.connect() as db:
            return [json.loads(r[0]) for r in db.execute(
                'SELECT body FROM items WHERE kind=? ORDER BY updated DESC LIMIT ?', (kind, limit))]

    def delete(self, kind, key):
        with self.connect() as db:
            return db.execute('DELETE FROM items WHERE kind=? AND id=?', (kind, key)).rowcount > 0

    def setting(self, key, default=None):
        with self.connect() as db:
            row = db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set_setting(self, key, value):
        with self.connect() as db:
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key, json.dumps(value)))

    def recover(self):
        for item in self.list('activity', 500):
            if item['state'] in {'running', 'waiting'}:
                self.put('activity', dict(item, state='interrupted', result='Nova restarted before this finished.'))

    def routine(self, name, steps, validate):
        name = str(name).strip()
        if not name or len(name) > 100:
            raise ValueError('Give the routine a name of 1–100 characters')
        if not isinstance(steps, list) or not 1 <= len(steps) <= 12:
            raise ValueError('A routine needs 1–12 exact tool steps')
        for step in steps:
            if not isinstance(step, dict) or set(step) != {'tool', 'args'}:
                raise ValueError('Each step needs tool and args')
            if step['tool'] in {'run_routine', 'save_routine', 'background_task'}:
                raise ValueError('Routines cannot nest or enqueue background plans')
            problem = validate(step['tool'], step['args'])
            if problem:
                raise ValueError(problem)
        key = name.casefold()
        return self.put('routine', dict(id=key, title=name, steps=steps))


def active_call_app(cfg):
    """Best-effort Windows microphone-use signal; excludes Nova's Python listener."""
    try:
        import winreg
        names = {name.lower() for name in cfg.get('quiet_call_apps', [
            'discord.exe', 'zoom.exe', 'teams.exe', 'ms-teams.exe', 'slack.exe',
            'webexhost.exe', 'signal.exe', 'chrome.exe', 'msedge.exe', 'firefox.exe', 'librewolf.exe'])}
        base = r'Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone'
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, base + r'\NonPackaged') as apps:
            for index in range(winreg.QueryInfoKey(apps)[0]):
                name = winreg.EnumKey(apps, index)
                if name.split('#')[-1].lower() not in names:
                    continue
                with winreg.OpenKey(apps, name) as app:
                    try:
                        start = winreg.QueryValueEx(app, 'LastUsedTimeStart')[0]
                        stop = winreg.QueryValueEx(app, 'LastUsedTimeStop')[0]
                        if start and (not stop or start > stop):
                            return name.split('#')[-1]
                    except FileNotFoundError:
                        pass
    except (ImportError, OSError):
        pass
    return ''


def quiet_status(store, cfg):
    manual = store.setting('quiet', False)
    automatic = store.setting('auto_quiet', True)
    reason = 'Quiet company is on' if manual else ''
    if automatic and not reason:
        try:
            state = ctypes.c_int()
            # Windows reports busy, fullscreen games, presentation mode and quiet time.
            if ctypes.windll.shell32.SHQueryUserNotificationState(ctypes.byref(state)) == 0:
                if state.value in {1, 2, 3, 4, 6, 7}:
                    reason = 'Windows is busy, presenting, or running fullscreen'
        except (AttributeError, OSError):
            pass
        if not reason:
            call = active_call_app(cfg)
            if call:
                reason = call + ' is using the microphone'
    return dict(active=bool(reason), manual=manual, automatic=automatic, reason=reason)


def recap(memory, store):
    """Source-backed recap; the UI never asks a model to invent unfinished work."""
    history = memory.history_for_ui(8)
    ongoing = [x for x in store.list('activity') if x['state'] in {'running', 'waiting', 'interrupted'}]
    return dict(summary=memory.summary(), recent=history, unfinished=ongoing,
                threads=[x for x in store.list('thread') if x['state'] != 'done'],
                watches=[x for x in store.list('watch') if x['state'] == 'watching'])
