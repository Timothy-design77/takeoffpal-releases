"""T-709 own-window proof on Windows, driving the installed Takeoff Pal as an estimator would: real mouse clicks and
key presses on what UI Automation shows of its window (WebView2 exposes the page). Usage: python windows.py <proof folder>;
Setup has already installed it; TAKEOFFPAL_BETA_KEY unlocks it."""
import os
import re
import subprocess
import threading
import time
from pathlib import Path

import psutil
from PIL import ImageGrab
from pywinauto import Desktop, keyboard, mouse
from pywinauto.controls.uiawrapper import UIAWrapper
from pywinauto.uia_defines import IUIA
from pywinauto.uia_element_info import UIAElementInfo

from proofkit import KEY, OUT, check, finish, log, plan_pdf, record_shot, redact, shot_name, wait

ROOT = Path(os.environ['LOCALAPPDATA']) / 'Programs' / 'Estimator' / 'versions'
LINK = Path(os.environ['APPDATA']) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' / 'Takeoff Pal.lnk'
BROWSERS = {'msedge.exe', 'chrome.exe', 'firefox.exe', 'brave.exe', 'iexplore.exe', 'opera.exe'}
uia = IUIA()


def shot(name, what):
    file = shot_name(name)
    ImageGrab.grab(all_screens=True).convert('RGB').save(OUT / file, quality=80)
    record_shot(file, what)


class BrowserWatch(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.before = {p.pid for p in psutil.process_iter(['name']) if (p.info['name'] or '').lower() in BROWSERS}
        self.seen = {}

    def run(self):
        while True:
            for p in psutil.process_iter(['name']):
                if (p.info['name'] or '').lower() in BROWSERS and p.pid not in self.before:
                    self.seen.setdefault(p.pid, p.info['name'])
            time.sleep(0.5)


def exe(pid):
    try:
        return psutil.Process(pid).exe()
    except psutil.Error:
        return ''


def app_pids():
    return [p.pid for p in psutil.process_iter(['exe']) if (p.info['exe'] or '').lower().startswith(str(ROOT).lower())]


def top_windows():
    rows = []
    for w in Desktop(backend='uia').windows():
        try:
            rows.append((w, w.window_text(), w.process_id(), exe(w.process_id())))
        except Exception:
            pass
    return rows


def describe(rows):
    return '; '.join(f"'{title}' pid {pid} ({path})" for _, title, pid, path in rows) or 'none'


def find_all(root, condition):
    found = root.element_info.element.FindAll(uia.tree_scope['descendants'], condition)
    return [UIAWrapper(UIAElementInfo(found.GetElement(i))) for i in range(found.Length)]


def prop(name, value):
    return uia.iuia.CreatePropertyCondition(getattr(uia.UIA_dll, name), value)


def name_of(e):
    try:
        return e.window_text().strip()
    except Exception:
        return ''


def kind(e):
    try:
        return e.element_info.control_type
    except Exception:
        return ''


def value(e):
    try:
        return e.iface_value.CurrentValue
    except Exception:
        try:
            return e.legacy_properties().get('Value', '')
        except Exception:
            return ''


def expanded(e):
    try:
        return e.iface_expand_collapse.CurrentExpandCollapseState == 1
    except Exception:
        return None


def enabled(e):
    try:
        return e.is_enabled()
    except Exception:
        return False


class Window:
    def __init__(self, wrapper):
        self.w = wrapper

    def front(self):
        try:
            self.w.set_focus()
        except Exception:
            pass

    def find(self, predicate, seconds=30):
        def look():
            try:
                return next((e for e in self.w.descendants() if predicate(e)), None)
            except Exception:
                return None
        return wait(look, seconds, 1.0)

    def button(self, title, seconds=30):
        return self.find(lambda e: kind(e) in ('Button', 'MenuItem') and name_of(e).startswith(title), seconds)

    def toggles(self):
        """Every drop-down (<select>: a ComboBox) and menu button (aria-expanded) of the page."""
        return [e for e in find_all(self.w, prop('UIA_IsExpandCollapsePatternAvailablePropertyId', True))
                if kind(e) in ('ComboBox', 'Button', 'MenuItem', 'SplitButton')]


def click(e, what):
    """A real left click in the middle of e: move there, press, hold a moment, release (as a hand does)."""
    try:
        r = e.rectangle()
        at = ((r.left + r.right) // 2, (r.top + r.bottom) // 2)
        mouse.move(coords=at)
        time.sleep(0.1)
        mouse.press(coords=at)
        time.sleep(0.08)
        mouse.release(coords=at)
        return True
    except Exception as error:
        log(f'cannot click {what}: {error}')
        return False


def keyed(elements):
    seen, out = {}, []
    for e in elements:
        k = (kind(e), name_of(e))
        seen[k] = seen.get(k, 0) + 1
        out.append(((*k, seen[k]), e))
    return out


def exercise(win, phase, done):
    for _ in range(200):
        todo = [(k, e) for k, e in keyed(win.toggles()) if k not in done and expanded(e) is False]
        if not todo:
            return
        k, e = todo[0]
        done.add(k)
        name = f"{'drop-down' if k[0] == 'ComboBox' else 'menu button'} '{k[1] or '(no name)'}'"
        if not enabled(e) or not e.is_visible():
            log(f'{phase}: {name} is disabled or hidden here; skipped')
            continue
        old = value(e)
        if not click(e, name):
            continue
        time.sleep(1.0)
        now = dict(keyed(win.toggles())).get(k)
        is_open = now is not None and expanded(now) is True
        if not is_open:  # say whether a second click or UIA's own Expand opens it (diagnosis only; the check fails)
            time.sleep(1.5)
            now = dict(keyed(win.toggles())).get(k)
            late = now is not None and expanded(now) is True
            log(f'{phase}: {name} not open 1 s after the click; 2.5 s after: {late}')
        items = [i for i in (now.descendants() if now is not None else []) if kind(i) in ('ListItem', 'MenuItem')] \
            if k[0] == 'ComboBox' else []
        shot(f'{phase}-{k[1] or "menu"}-open', f'{phase}: {name} clicked, open')
        check(f'{phase}: {name} opens on a click', is_open, f'expanded={is_open}, {len(items)} items')
        other = next((i for i in items if name_of(i) and name_of(i) != old), None)
        if k[0] == 'ComboBox' and other is not None:
            chosen = name_of(other)
            click(other, chosen)
            time.sleep(1.0)
            now = dict(keyed(win.toggles())).get(k)
            shot(f'{phase}-{k[1] or "select"}-chosen', f"{phase}: {name} after choosing '{chosen}'")
            if check(f"{phase}: {name} shows the chosen option '{chosen}'", now is not None and value(now) == chosen,
                     f'was {old!r}, now {now and value(now)!r}') and old:
                click(now, name)
                time.sleep(1.0)
                first = next((i for i in now.descendants() if kind(i) in ('ListItem', 'MenuItem') and name_of(i) == old),
                             None)
                if first is not None:
                    click(first, old)
                    time.sleep(1.0)
            continue
        keyboard.send_keys('{ESC}')
        time.sleep(0.5)
        now = dict(keyed(win.toggles())).get(k)
        if now is not None and expanded(now) is True:
            click(now, name)
            time.sleep(0.5)


def picker(seconds=20):
    """The system's Open dialog (a #32770 window), from any process."""
    def look():  # win32 lists owned top-level windows too (a page's file dialog is owned by its window)
        for w in Desktop(backend='win32').windows(class_name='#32770', visible_only=True):
            return Desktop(backend='uia').window(handle=w.handle)
        return None
    return wait(look, seconds, 1.0)


def pick(dialog, path, what):
    """The File name box has the focus when the dialog opens: type the path there, then Enter (Open)."""
    dialog.set_focus()
    keyboard.send_keys(escape_keys(str(path)), with_spaces=True, pause=0.01)
    shot(f'{what}-picker-path', f'{what}: the Windows Open dialog with the file path typed')
    keyboard.send_keys('{ENTER}')
    return wait(lambda: picker(1) is None, 20, 1)


def launch(watch):
    before = set(app_pids())
    os.startfile(str(LINK))
    own = wait(lambda: [r for r in top_windows() if 'Takeoff Pal' in r[1] and 'Setup' not in r[1]
                        and r[3].lower().startswith(str(ROOT).lower()) and r[2] not in before], 150, 1)
    shown = wait(lambda: [r for r in top_windows() if 'Takeoff Pal' in r[1] and 'Setup' not in r[1]], 5 if own else 60, 1)
    time.sleep(3)
    log(f'windows: {describe(top_windows())}')
    helpers = sorted({p.info['name'] for p in psutil.process_iter(['name']) if 'webview2' in (p.info['name'] or '').lower()})
    log(f'WebView2 processes: {helpers}')
    shot('launch', 'launch from the Start menu shortcut: the screen')
    check("its own window, owned by the app's process (pythonw under Programs\\Estimator)", own,
          describe(own or shown or top_windows()))
    check('no browser started (msedgewebview2.exe is the window engine, expected)', not watch.seen,
          '; '.join(watch.seen.values()) or 'none')
    target = (own or shown or [None])[0]
    return Window(target[0]) if target else None


def escape_keys(text):
    return ''.join('{%s}' % ch if ch in '+^%~(){}[]' else ch for ch in text)


def main():
    plan = plan_pdf(Path.home() / 'T709 plans' / 'Proof Plan.pdf')
    watch = BrowserWatch()
    watch.start()
    win = launch(watch)
    if win is None:
        finish('Windows')
    win.front()
    box = win.find(lambda e: kind(e) == 'CheckBox', 90)
    shot('agreement', 'first launch: the Beta Agreement in the app window')
    if check('the Beta Agreement shows first, in the window', box is not None):
        click(box, 'I agree')
        agree = win.find(lambda e: kind(e) == 'Button' and name_of(e) == 'Agree and start' and enabled(e), 20)
        click(agree, 'Agree and start') if agree else None
        field = win.find(lambda e: kind(e) == 'Edit' and name_of(e) == 'License key', 60)
        if check('Agree and start leads to the license key', field is not None):
            click(field, 'License key')
            keyboard.send_keys(escape_keys(KEY), with_spaces=True, pause=0.01)
            shot('license-key', 'the license key typed (shown as dots) in the app window')
            keyboard.send_keys('{ENTER}')
    welcome = win.button('Choose plans', 90)
    shot('welcome', 'unlocked: the New job screen (Choose plans, Open saved job)')
    if not check('the key unlocks Takeoff Pal: the New job screen shows', welcome is not None):
        finish('Windows')

    exercise(win, 'no job', set())

    click(win.button('Choose plans', 10), 'Choose plans')
    dialog = picker()
    shot('choose-plans-picker', 'Choose plans: the Windows Open dialog')
    if check('Choose plans opens the Windows Open dialog', dialog is not None):
        pick(dialog, plan, 'choose-plans')
    name = plan.stem
    job = win.find(lambda e: kind(e) in ('Button', 'MenuItem') and name_of(e).startswith(name), 120)
    shot('job-created', 'the new job from Proof Plan.pdf, open in the window')
    if not check('a new job opens from the chosen plan', job is not None, name):
        finish('Windows')
    time.sleep(5)
    exercise(win, 'job open', set())

    # Close the job, then Open saved job: the Windows picker, the job file, the job opens.
    click(win.find(lambda e: kind(e) in ('Button', 'MenuItem') and name_of(e).startswith(name), 10), 'the Job menu')
    close = win.find(lambda e: kind(e) == 'MenuItem' and name_of(e).startswith('Close job'), 10)
    click(close, 'Close job') if close else None
    opener = win.button('Open saved job', 60)
    shot('job-closed', 'Job > Close job: back on the New job screen, Open saved job visible')
    files = sorted((Path.home() / 'Estimator Projects').glob('*.sqlite'), key=lambda p: p.stat().st_mtime)
    if check('Open saved job is visible after closing the job', opener is not None) and files:
        click(opener, 'Open saved job')
        dialog = picker()
        shot('open-saved-job-picker', 'Open saved job: the Windows Open dialog')
        if check('Open saved job opens the Windows Open dialog', dialog is not None):
            pick(dialog, files[-1], 'open-saved-job')
        job = win.find(lambda e: kind(e) in ('Button', 'MenuItem') and name_of(e).startswith(name), 90)
        shot('job-reopened', f"the saved job '{name}' opened through the Windows Open dialog")
        check('the chosen job opens', job is not None, str(files[-1].name))
    check('no browser started at any point', not watch.seen, '; '.join(watch.seen.values()) or 'none')
    for pid in app_pids():
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(pid)], capture_output=True)
    finish('Windows')


if __name__ == '__main__':
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        import traceback
        check('the Windows proof ran to its end', False, redact(traceback.format_exc()[-1500:]))
        finish('Windows')
