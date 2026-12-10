"""T-709 own-window proof on Windows, driving the installed Takeoff Pal as an estimator would: real mouse clicks and
key presses on what UI Automation shows of its window (Qt WebEngine exposes the page). Usage: python windows.py <proof
folder>; Setup has already installed it; TAKEOFFPAL_BETA_KEY unlocks it. The estimator's round trip: agree, unlock, a job
from a made-up plan, one count placed, quit, relaunch, Open saved job, the count held; no browser or WebView2 ever."""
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
BROWSERS = {'msedge.exe', 'msedgewebview2.exe', 'chrome.exe', 'firefox.exe', 'brave.exe', 'iexplore.exe', 'opera.exe'}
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
            for p in psutil.process_iter(['name', 'ppid']):
                if (p.info['name'] or '').lower() in BROWSERS and p.pid not in self.before and p.pid not in self.seen:
                    try:
                        parent = psutil.Process(p.info['ppid']).name()
                    except psutil.Error:
                        parent = '?'
                    self.seen[p.pid] = f"{p.info['name']} (pid {p.pid}, parent {parent})"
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


def launch(watch, attempt):
    before = set(app_pids())
    os.startfile(str(LINK))
    own = wait(lambda: [r for r in top_windows() if 'Takeoff Pal' in r[1] and 'Setup' not in r[1]
                        and r[3].lower().startswith(str(ROOT).lower()) and r[2] not in before], 150, 1)
    shown = wait(lambda: [r for r in top_windows() if 'Takeoff Pal' in r[1] and 'Setup' not in r[1]], 5 if own else 60, 1)
    time.sleep(3)
    log(f'windows: {describe(top_windows())}')
    helpers = sorted({p.info['name'] for p in psutil.process_iter(['name']) if 'webview2' in (p.info['name'] or '').lower()})
    log(f'WebView2 processes: {helpers}')
    shot(f'launch-{attempt}', f'launch {attempt} from the Start menu shortcut: the screen')
    check(f"launch {attempt}: its own window, owned by the app's process (pythonw under Programs\\Estimator)", own,
          describe(own or shown or top_windows()))
    check(f'launch {attempt}: no browser or WebView2 started', not watch.seen and not helpers,
          '; '.join(watch.seen.values()) or 'none')
    target = (own or shown or [None])[0]
    return Window(target[0]) if target else None


def escape_keys(text):
    return ''.join('{%s}' % ch if ch in '+^%~(){}[]' else ch for ch in text)


def dump(win, name):
    lines = []
    for e in win.w.descendants():
        lines.append(f'{kind(e)} name={name_of(e)!r} value={str(value(e))[:80]!r}')
    file = 'uia-' + re.sub(r'[^A-Za-z0-9]+', '-', name).strip('-')[:80] + '.txt'
    (OUT / file).write_text(redact('\n'.join(lines)) + '\n', encoding='utf-8')
    log(f'UIA dump {file} ({len(lines)} elements)')


def badges(win):
    """The takeoff's tallies the window shows: each top-bar tab's number and the total."""
    return {name_of(e): value(e) for e in win.w.descendants() if kind(e) == 'Button'
            and re.split(r'[ ,]', name_of(e))[0] in ('Review', 'Price', 'Sheets', 'Total')}


def job_button(win, name, seconds=5):
    """The Job menu's button, which shows the open job's name."""
    return win.find(lambda e: kind(e) in ('Button', 'MenuItem', 'SplitButton', 'ComboBox')
                    and (name_of(e).startswith(name) or value(e) == name), seconds)


def session_choice():
    """The app's own close choice (a task dialog; Windows only, since Oct 2026): its 'Shut down Takeoff Pal' button."""
    for w in Desktop(backend='win32').windows(class_name='#32770', visible_only=True):
        for e in Desktop(backend='uia').window(handle=w.handle).descendants():
            if name_of(e) == 'Shut down Takeoff Pal' and kind(e) == 'Button':
                return e
    return None


def quit_app(win, attempt):
    """Close the window (Alt+F4), as an estimator quits on Windows. The session then asks what to do (Shut down, Keep
    running in background, Reopen); Shut down Takeoff Pal ends every Takeoff Pal process."""
    win.front()
    keyboard.send_keys('%{F4}')
    button = wait(session_choice, 30, 1.0)
    shot(f'quit-{attempt}-choice', f'quit {attempt}: after Alt+F4, the session close choice')
    if check(f'quit {attempt}: closing the window asks what to do with the session', button is not None,
             describe(top_windows())):
        # The dialog can open behind other windows (its taskbar button flashes), so press it by UI Automation.
        log(f'pressing {kind(button)} {name_of(button)!r} of window {button.top_level_parent().window_text()!r}')
        try:
            button.invoke()
        except Exception as error:
            log(f'cannot press Shut down Takeoff Pal: {error}')
        time.sleep(10)
        shot(f'quit-{attempt}-after-shut-down', f'quit {attempt}: 10 s after Shut down Takeoff Pal')
        log(f'10 s after Shut down: dialog still there: {session_choice() is not None}; windows: {describe(top_windows())}')
    gone = wait(lambda: not app_pids(), 60, 1)
    check(f'quit {attempt}: closing the window ends every Takeoff Pal process', gone,
          'still running: ' + '; '.join(leftover(pid) for pid in app_pids()))


def leftover(pid):
    """T-709 open issue: name the process that outlives the window (its exe, parent and arguments)."""
    try:
        p = psutil.Process(pid)
        return f'{pid} {p.exe()} parent {p.ppid()} ({psutil.Process(p.ppid()).name() if psutil.pid_exists(p.ppid()) else "gone"}) args {p.cmdline()[1:6]}'
    except Exception as exc:
        return f'{pid} ({exc.__class__.__name__})'
    for pid in app_pids():
        subprocess.run(['taskkill', '/T', '/F', '/PID', str(pid)], capture_output=True)


def main():
    plan = plan_pdf(Path.home() / 'T709 plans' / 'Proof Plan.pdf')
    watch = BrowserWatch()
    watch.start()
    log(f'browsers running before launch: {len(watch.before)}')
    win = launch(watch, 1)
    if win is None:
        finish('Windows')
    win.front()
    box = win.find(lambda e: kind(e) == 'CheckBox', 90)
    shot('agreement', 'first launch: the Beta Agreement in the app window')
    if check('the Beta Agreement shows first, in the window', box is not None):
        click(box, 'I agree')
        agree = win.find(lambda e: kind(e) == 'Button' and name_of(e) == 'Agree and start' and enabled(e), 20)
        click(agree, 'Agree and start') if agree else None
        unlock = win.button('Unlock', 60)  # Qt names the key box by its label only: it is the Edit beside Unlock
        field = unlock and win.find(lambda e: kind(e) == 'Edit' and name_of(e) in ('', 'License key'), 5)
        if check('Agree and start leads to the license key', field is not None):
            click(field, 'License key')
            keyboard.send_keys(escape_keys(KEY), with_spaces=True, pause=0.01)
            shot('license-key', 'the license key typed (shown as dots) in the app window')
            click(unlock, 'Unlock')
    else:
        dump(win, 'agreement')
    welcome = win.button('Choose plans', 90)
    shot('welcome', 'unlocked: the New job screen (Choose plans, Open saved job)')
    if not check('the key unlocks Takeoff Pal: the New job screen shows', welcome is not None):
        dump(win, 'unlock')
        finish('Windows')

    exercise(win, 'no job', set())

    click(win.button('Choose plans', 10), 'Choose plans')
    dialog = picker()
    shot('choose-plans-picker', 'Choose plans: the Windows Open dialog')
    if check('Choose plans opens the Windows Open dialog', dialog is not None):
        pick(dialog, plan, 'choose-plans')
    name = plan.stem  # Choose plans names the job after the first plan
    job = job_button(win, name, 120)
    shot('job-created', 'the new job from Proof Plan.pdf, open in the window')
    if not check('a new job opens from the chosen plan', job is not None, name):
        dump(win, 'job-created')
        finish('Windows')
    time.sleep(5)
    exercise(win, 'job open', set())

    # The estimator's change: one count of a library part placed on the sheet; it saves; quit; relaunch; reopen; it held.
    keyboard.send_keys('{ESC}')
    r = win.w.rectangle()
    stage = (r.left + int(r.width() * 0.4), r.top + int(r.height() * 0.55))
    before = badges(win)
    mouse.click(coords=stage)  # the sheet has the keys (the Select tool: a click on empty sheet selects nothing)
    time.sleep(0.5)
    keyboard.send_keys('/')
    time.sleep(1.0)
    keyboard.send_keys('receptacle')
    time.sleep(5)
    shot('parts-search', "the Parts search (/) for 'receptacle'")
    keyboard.send_keys('{ENTER}')  # the first row: armed to place
    time.sleep(2)
    shot('part-armed', 'the part armed to place')
    mouse.click(coords=stage)
    time.sleep(4)
    keyboard.send_keys('{ESC}')
    placed = badges(win)
    shot('count-placed', f'one count placed on the sheet (badges {before} -> {placed})')
    has_total = lambda b: any(k.startswith('Total') for k in b)
    if not check('placing a count changes the takeoff', has_total(placed) and placed != before, f'{before} -> {placed}'):
        dump(win, 'count-placed')
    files = sorted((Path.home() / 'Estimator Projects').glob('*.sqlite'), key=lambda p: p.stat().st_mtime)
    log('job files: ' + ', '.join(p.name for p in files))
    saved = next((p for p in reversed(files) if p.stem == name), files[-1] if files else None)
    check('the job is saved as a file in Estimator Projects', saved is not None and saved.exists(), str(saved))
    quit_app(win, 1)

    win = launch(watch, 2)
    if win is None:
        finish('Windows')
    win.front()
    opener = win.button('Open saved job', 60)
    shot('relaunch-welcome', 'relaunch: the New job screen with Open saved job')
    if check('relaunch: Open saved job is visible', opener is not None) and saved is not None:
        click(opener, 'Open saved job')
        dialog = picker()
        shot('open-saved-job-picker', 'Open saved job: the Windows Open dialog')
        if check('Open saved job opens the Windows Open dialog', dialog is not None):
            check('the Open dialog closes on Open', pick(dialog, saved, 'open-saved-job'))
        reopened = job_button(win, name, 90)
        time.sleep(5)
        after = badges(win)
        shot('job-reopened', f"the saved job '{name}' reopened through the Open dialog, its count on the sheet")
        check('the chosen job opens, with the placed count held', reopened is not None and after == placed != before,
              f'placed {placed}, reopened {after}')
        if reopened is None:
            dump(win, 'reopened')
    check('no browser started at any point', not watch.seen, '; '.join(watch.seen.values()) or 'none')
    quit_app(win, 2)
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
