"""T-709 own-window proof on macOS, driving the installed Takeoff Pal as an estimator would: real mouse clicks and key
presses (Quartz events) on what the window's accessibility tree shows (WKWebView exposes the page's DOM as AX elements).
Usage: python3 mac.py <proof folder>; the app is already in /Applications; TAKEOFFPAL_BETA_KEY unlocks it."""
import re
import subprocess
import tempfile
import time
from pathlib import Path

import ApplicationServices as AX
import Quartz
from CoreFoundation import CFGetTypeID

from proofkit import (KEY, OUT, BrowserWatch, check, consent_first, finish, job_state, library, locked_before_key, log, page_errors,
                      plan_pdf, processes, readers, record_shot, redact, remember, remembered, session, sha256, shot_name,
                      uninstall, unlocked, wait)

APP = Path('/Applications/Takeoff Pal.app')
DATA = Path.home() / 'Library/Application Support/Estimator'
PRIVATE = Path(tempfile.mkdtemp(prefix='takeoffpal-session-'))  # the session files: never in the proof folder
BROWSER = re.compile(r'/(Google Chrome|Safari|Microsoft Edge|Firefox|Chromium|Brave Browser|Arc)\.app/Contents/MacOS/[^/]+$')
ATTRS = ['AXRole', 'AXSubrole', 'AXTitle', 'AXDescription', 'AXValue', 'AXEnabled', 'AXExpanded', 'AXPosition', 'AXSize',
         'AXChildren']
RETURN, ESCAPE = 36, 53


# --- processes and windows -------------------------------------------------------------------------------------------

def app_pids():
    return [pid for pid, comm in processes().items() if comm.startswith(str(APP) + '/')]



def windows():
    rows = []
    names = processes()
    for w in Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly
                                               | Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID):
        b = w.get('kCGWindowBounds', {})
        if w.get('kCGWindowLayer', 0) == 0 and b.get('Width', 0) >= 600:
            pid = int(w['kCGWindowOwnerPID'])
            rows.append({'pid': pid, 'owner': w.get('kCGWindowOwnerName', ''), 'name': w.get('kCGWindowName') or '',
                         'exe': names.get(pid, ''), 'size': f"{int(b['Width'])}x{int(b['Height'])}"})
    return rows


def describe(rows):
    return '; '.join(f"{r['owner']} pid {r['pid']} '{r['name']}' {r['size']} ({r['exe']})" for r in rows) or 'none'


# --- accessibility ---------------------------------------------------------------------------------------------------
def plain(value):
    if value is not None and CFGetTypeID(value) == AX.AXValueGetTypeID():
        kind = AX.AXValueGetType(value)
        if kind in (AX.kAXValueCGPointType, AX.kAXValueCGSizeType):
            return AX.AXValueGetValue(value, kind, None)[1]
        return None  # an AXError: the element has no such attribute
    return value


def read(el):
    try:
        err, values = AX.AXUIElementCopyMultipleAttributeValues(el, ATTRS, 0, None)
    except Exception:
        err, values = 1, None
    if err or values is None:
        values = [AX.AXUIElementCopyAttributeValue(el, name, None) for name in ATTRS]
        values = [v[1] if v[0] == 0 else None for v in values]
    node = {name: plain(v) for name, v in zip(ATTRS, values)}
    node['el'] = el
    return node


def text_of(n, name):
    return n[name].strip() if isinstance(n.get(name), str) else ''


def label(n):
    """A control's name: never a drop-down's shown value (WebKit may give it as the title too)."""
    title, description = text_of(n, 'AXTitle'), text_of(n, 'AXDescription')
    if n['AXRole'] == 'AXPopUpButton' and (description or title == text_of(n, 'AXValue')):
        return description
    return title or description


def center(n):
    """Where a click lands: the middle; a check box's box, at its left (its frame spans its label and links)."""
    p, s = n.get('AXPosition'), n.get('AXSize')
    if p is None or s is None or s.width < 2 or s.height < 2:
        return None
    if n.get('AXRole') in ('AXCheckBox', 'AXRadioButton'):
        return p.x + min(8, s.width / 2), p.y + s.height / 2
    return p.x + s.width / 2, p.y + s.height / 2


def walk(root, skip_web=False, limit=40000):
    out, stack = [], [(root, 0)]
    while stack and len(out) < limit:
        el, depth = stack.pop()
        n = read(el)
        n['depth'] = depth
        out.append(n)
        if skip_web and n['AXRole'] == 'AXWebArea':
            continue
        stack.extend((child, depth + 1) for child in reversed(n['AXChildren'] or []))
    return out


def dump(nodes, name):
    lines = []
    for n in nodes:
        value = n['AXValue'] if isinstance(n['AXValue'], (str, int, float)) else ''
        lines.append('  ' * min(n['depth'], 40) + f"{n['AXRole']}/{n['AXSubrole'] or ''} title={n['AXTitle']!r} "
                     f"desc={n['AXDescription']!r} value={str(value)[:80]!r} enabled={n['AXEnabled']} "
                     f"expanded={n['AXExpanded']} at={center(n)}")
    file = 'ax-' + re.sub(r'[^A-Za-z0-9]+', '-', name).strip('-')[:80] + '.txt'  # artifact names take no colons
    (OUT / file).write_text(redact('\n'.join(lines)) + '\n', encoding='utf-8')
    log(f'AX dump {file} ({len(nodes)} elements)')


class Window:
    """The app's window: its process, its AX element and its page (AXWebArea)."""
    def __init__(self, pid):
        self.pid = pid
        self.app = AX.AXUIElementCreateApplication(pid)
        AX.AXUIElementSetMessagingTimeout(self.app, 10.0)

    def front(self):
        AX.AXUIElementSetAttributeValue(self.app, 'AXFrontmost', True)
        time.sleep(0.3)

    def main(self):
        for w in read(self.app)['AXChildren'] or []:
            n = read(w)
            if n['AXRole'] == 'AXWindow' and 'Takeoff Pal' in (n['AXTitle'] or ''):
                return n
        return None

    def page(self):
        """Every element of the page, in order."""
        main = self.main()
        if main is None:
            return []
        nodes = walk(main['el'])
        webs = [n for n in nodes if n['AXRole'] == 'AXWebArea']
        if not webs:  # T-709: Qt WebEngine's page may show no AXWebArea; then the whole window is the page
            return nodes
        first = nodes.index(webs[0])
        return [n for n in nodes[first:] if n['depth'] > webs[0]['depth'] or n is webs[0]]

    def native(self):
        """Everything of this process outside its page: menus, sheets, the Open panel."""
        return walk(self.app, skip_web=True)

    def open_panel(self):
        titles = {n['AXTitle'] for n in self.native() if n['AXRole'] == 'AXButton'}
        return 'Cancel' in titles and bool(titles & {'Open', 'Choose', 'Upload'})

    def find(self, predicate, seconds=30):
        return wait(lambda: next((n for n in self.page() if predicate(n)), None), seconds, 1.0)

    def text(self):
        return ' '.join(str(n[a]) for n in self.page() for a in ('AXTitle', 'AXDescription', 'AXValue')
                        if isinstance(n[a], str) and n[a])


# --- input: real events --------------------------------------------------------------------------------------------
def click(x, y):
    for kind in (Quartz.kCGEventMouseMoved, Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp):
        event = Quartz.CGEventCreateMouseEvent(None, kind, (x, y), Quartz.kCGMouseButtonLeft)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.08)


def press(code, flags=0):
    for down in (True, False):
        event = Quartz.CGEventCreateKeyboardEvent(None, code, down)
        Quartz.CGEventSetFlags(event, flags)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.05)


def osa(keys):
    """Keys through System Events (the Open panel and the system lists take them from there)."""
    subprocess.run(['osascript', '-e', f'tell application "System Events" to {keys}'], check=False, capture_output=True)


def type_text(text):
    for ch in text:
        for down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, 0, down)
            Quartz.CGEventKeyboardSetUnicodeString(event, len(ch), ch)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)
        time.sleep(0.03)


def shot(name, what):
    file = shot_name(name)
    subprocess.run(['screencapture', '-x', '-t', 'jpg', str(OUT / file)], check=False)
    record_shot(file, what)


def hit(win, n):
    """The element under n's center is n or inside it (not covered, on screen); n scrolled into view first."""
    AX.AXUIElementPerformAction(n['el'], 'AXScrollToVisible')
    time.sleep(0.2)
    n.update(read(n['el']))
    at = center(n)
    if at is None:
        return None
    err, under = AX.AXUIElementCopyElementAtPosition(win.app, at[0], at[1], None)
    same = lambda m: (m['AXRole'], m['AXTitle'], center(m)) == (n['AXRole'], n['AXTitle'], at)  # Qt: a new element each read
    for _ in range(8):
        if err or under is None:
            return None
        if under == n['el'] or same(read(under)):
            return at
        err, under = AX.AXUIElementCopyAttributeValue(under, 'AXParent', None)
    return None


def under_list(win, n):
    """What a list shows when Qt gives it no children: the element (and its parents) under each point down its middle."""
    p, size, found = n['AXPosition'], n['AXSize'], []
    for y in range(int(p.y) + 3, int(p.y + size.height), 6):
        err, el = AX.AXUIElementCopyElementAtPosition(win.app, p.x + size.width / 2, y, None)
        for _ in range(3):
            if err or el is None:
                break
            found.append(read(el))
            err, el = AX.AXUIElementCopyAttributeValue(el, 'AXParent', None)
    return found


def click_node(win, n, what=''):
    at = hit(win, n)
    if at is None and n['AXRole'] == 'AXMenuItem' and center(n):  # Qt's page menus answer no hit test: click the item
        log(f'{what or label(n)!r}: no hit test answer for a menu item; clicking its place')
        at = center(n)
    if at is None:
        log(f'cannot click {what or label(n)!r}: covered or off screen')
        return False
    click(*at)
    return True


def button(win, title, seconds=30, role='AXButton'):
    return win.find(lambda n: n['AXRole'] == role and (label(n) == title or label(n).startswith(title)), seconds)


def finder_item(path):
    """Where the file shows in a Finder window (open -R selects it), the window moved to the screen's lower left so
    the app's window (a normal one, top left) stays uncovered at its upper right."""
    subprocess.run(['open', '-R', str(path)], check=False)
    time.sleep(2.0)
    subprocess.run(['osascript', '-e', 'tell application "Finder" to set bounds of front window to {0, 420, 560, 760}'],
                   check=False, capture_output=True)
    time.sleep(1.5)
    finder = next((pid for pid, comm in processes().items() if comm.endswith('/Finder')), None)
    if finder is None:
        return None
    names = (path.name, path.stem)
    for n in walk(AX.AXUIElementCreateApplication(finder), limit=8000):
        at = center(n)
        if at and at[1] > 420 and any(text_of(n, a) in names for a in ('AXValue', 'AXTitle', 'AXDescription')):
            return at
    dump(walk(AX.AXUIElementCreateApplication(finder), limit=8000), 'finder-' + path.stem)
    return None


def drag(start, end, steps=30):
    """A real mouse drag (Quartz events), as an estimator drags a file from Finder onto the window."""
    def post(kind, at):
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, Quartz.CGEventCreateMouseEvent(None, kind, at, Quartz.kCGMouseButtonLeft))
    post(Quartz.kCGEventMouseMoved, start)
    time.sleep(0.3)
    post(Quartz.kCGEventLeftMouseDown, start)
    time.sleep(0.4)
    for step in range(1, steps + 1):
        post(Quartz.kCGEventLeftMouseDragged, (start[0] + (end[0] - start[0]) * step / steps,
                                               start[1] + (end[1] - start[1]) * step / steps))
        time.sleep(0.05)
    time.sleep(1.0)  # over the window: the page sees the drag (its tint) before the drop
    shot('drop-dragging', 'a file dragged from Finder over the app window (the tint shows)')
    post(Quartz.kCGEventLeftMouseUp, end)


def dropped_job(watch, saved, name, placed):
    """T-709 (partner-001): a saved .sqlite job dropped from Finder on the window's New job screen opens, its count held;
    a file that is neither a plan nor a job says why. A normal window, so Finder and the window show side by side."""
    SETTINGS.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text('{"fullscreen": false}\n')
    win = launch(watch, 3)
    if win is None or not ready(win):
        check('drop: the app page shows in a window', False, describe(windows()))
        SETTINGS.unlink(missing_ok=True)
        return
    check('drop: the New job screen shows', button(win, 'Choose plans', 60) is not None)
    box = win.main()
    target = (box['AXPosition'].x + box['AXSize'].width * 0.8, box['AXPosition'].y + box['AXSize'].height * 0.3)
    note = saved.parent / 'notes.txt'
    note.write_text('neither a plan nor a job\n')
    at = finder_item(note)
    if check('drop: Finder shows notes.txt', at is not None):
        drag(at, target)
        said = wait(lambda: 'Takeoff Pal opens plans' in win.text(), 15, 0.5)
        shot('drop-refused', 'notes.txt dropped on the window: it says what it opens')
        check('drop: a file that is neither a plan nor a job says why (not silence)', bool(said))
    at = finder_item(saved)
    if check(f'drop: Finder shows {saved.name}', at is not None):
        drag(at, target)
        opened = job_button(win, name, 90)
        time.sleep(5)
        shot('drop-job-opened', f'{saved.name} dropped from Finder on the window: the job open, its count on the sheet')
        after = total(win)
        if not check(f'drop: the dropped {saved.name} opens as the job, its count held',
                     opened is not None and after == placed, f'placed {placed}, after the drop {after} ({badges(win)})'):
            dump(win.page(), 'drop-job')
    quit_app(win, 3)
    SETTINGS.unlink(missing_ok=True)


# --- the app's life -------------------------------------------------------------------------------------------------
def launch(watch, attempt, file=None):
    """`open` the app (with a session file: --session-file, for its local API); its own window, no browser."""
    before = set(app_pids())
    subprocess.run(['open', str(APP), *(['--args', '--session-file', str(file)] if file else [])], check=True)
    own = wait(lambda: [w for w in windows() if w['exe'].startswith(str(APP) + '/') and w['pid'] not in before], 150, 1)
    shown = wait(lambda: [w for w in windows() if 'Takeoff Pal' in w['name']], 5 if own else 60, 1)
    log(f'launch {attempt}: windows {describe(windows())}')
    shot(f'launch-{attempt}', f'launch {attempt}: the screen after `open "Takeoff Pal.app"`')
    check(f"launch {attempt}: its own window, owned by the app's process (the bundle's Python)", own,
          describe(own or shown or windows()))
    check(f'launch {attempt}: no browser started', not watch.seen, '; '.join(watch.seen.values()) or 'none')
    target = (own or shown or [None])[0]
    return Window(target['pid']) if target else None


SETTINGS = Path.home() / 'Library/Application Support/Estimator/settings/browser.json'  # Settings > App > Start full screen


def ready(win, seconds=90):
    """The page has drawn one of its first screens."""
    words = ('Agree and start', 'License key', 'Choose plans', 'Open saved job', 'Plan viewer')
    return wait(lambda: any(any(w in str(n[a]) for w in words) for n in win.page()
                            for a in ('AXTitle', 'AXDescription')), seconds, 1.0)


def quit_app(win, attempt):
    win.front()
    osa('keystroke "q" using {command down}')
    gone = wait(lambda: not app_pids(), 60, 1)
    check(f'quit {attempt}: Cmd+Q ends every Takeoff Pal process', gone, 'still running: ' + ', '.join(map(str, app_pids())))
    for pid in app_pids():
        subprocess.run(['kill', str(pid)], check=False)


def go_to(win, path, what):
    """In the Open panel: Cmd+Shift+G, the file's path, Return, then Open (Return)."""
    win.front()
    time.sleep(1.0)
    osa('keystroke "g" using {command down, shift down}')
    time.sleep(1.5)
    osa(f'keystroke "{path}"')
    time.sleep(1.0)
    shot(f'{what}-go-to', f'{what}: the Open panel, Go to folder with the file path typed')
    osa('key code 36')
    time.sleep(2.0)
    shot(f'{what}-picked', f'{what}: the Open panel with the file chosen')
    osa('key code 36')
    return wait(lambda: not win.open_panel(), 20, 1)


def agree_and_unlock(win, s):
    box = win.find(lambda n: n['AXRole'] == 'AXCheckBox', 60)
    if not check('the Beta Agreement shows first, in the window', box is not None):
        dump(win.page(), 'agreement')
        return False
    shot('agreement', 'first launch: the Beta Agreement in the app window')
    click_node(win, box, 'I agree')
    agree = win.find(lambda n: n['AXRole'] == 'AXButton' and label(n) == 'Agree and start' and n['AXEnabled'], 20)
    check('ticking the box enables Agree and start', agree is not None)
    if agree is None or not click_node(win, agree, 'Agree and start'):
        dump(win.page(), 'agreement')
        return False
    field = win.find(lambda n: n['AXSubrole'] == 'AXSecureTextField' or label(n) == 'License key', 60)
    if not check('Agree and start leads to the license key', field is not None):
        dump(win.page(), 'license')
        return False
    locked_before_key(s)
    click_node(win, field, 'License key')
    time.sleep(0.3)
    shot('license-key', 'the license key box in the app window (photographed before the key is typed)')
    type_text(KEY)
    unlock = button(win, 'Unlock', 10)
    if unlock is not None:
        click_node(win, unlock, 'Unlock')
    else:
        press(RETURN)
    welcome = button(win, 'Choose plans', 90)
    shot('welcome', 'unlocked: the New job screen (Choose plans, Open saved job)')
    if not check('the key unlocks Takeoff Pal: the New job screen shows', welcome is not None):
        dump(win.page(), 'unlock')
    unlocked(s, 'The key opens TakeoffPal')
    return welcome is not None


def badges(win):
    """The takeoff's tallies the window shows: each top-bar tab's number and the total."""
    return {label(n): n['AXValue'] for n in win.page() if n['AXRole'] == 'AXButton'
            and (label(n) in ('Review', 'Price', 'Sheets') or label(n).startswith('Total'))}


def total(win):
    """The takeoff's priced total the top bar shows ('Total $87.74'): what a placed count changes. Read on its own: the
    other tabs come and go with the panel's width (Price was missing in the read right after placing)."""
    return next((label(n) for n in win.page() if n['AXRole'] == 'AXButton' and label(n).startswith('Total')), None)


def plan_viewer(win):
    """The open job's plan on screen: the Plan viewer region (None until it shows)."""
    return win.find(lambda n: label(n) == 'Plan viewer', 30)


CRASHES = Path.home() / 'Library/Logs/DiagnosticReports'


def crash_reports():
    """macOS's crash reports of the app's processes (the bundle's Python); `open` gives no exit code to check."""
    return {p.name for p in CRASHES.glob('*') if any(w in p.name.lower() for w in ('python', 'takeoff'))}


def job_button(win, name, seconds=5):
    """The Job menu's button, which shows the open job's name."""
    return win.find(lambda n: n['AXRole'] in ('AXPopUpButton', 'AXMenuButton') and name in (text_of(n, 'AXTitle'), text_of(n, 'AXValue')),
                    seconds)


def main():
    trusted = AX.AXIsProcessTrusted()
    check('this driver may use accessibility (the runner grants it)', trusted)
    if not trusted:
        finish('macOS')
    plan = plan_pdf(Path.home() / 'T709 plans' / 'Proof Plan.pdf')
    crashed_before = crash_reports()
    watch = BrowserWatch(BROWSER.search)
    watch.start()
    log(f'browsers running before launch: {len(watch.before)}')

    win = launch(watch, 1, PRIVATE / 'session-1.json')
    s = session(PRIVATE / 'session-1.json')
    if win is None or not ready(win) or not check("launch 1: the app's local session is ready", s is not None):
        check('the app page shows in a window', False, describe(windows()))
        if win is not None:
            dump(walk(win.app), 'not-ready')
        finish('macOS')
    consent_first(s)
    win.front()
    if not agree_and_unlock(win, s):
        finish('macOS')
    library(s)
    started = win.find(lambda n: n['AXRole'] == 'AXList' and label(n) == 'Get started', 15)
    rows = under_list(win, started) if started else []
    log('Get started shows: ' + '; '.join(dict.fromkeys(f"{n['AXRole']} {label(n)!r} enabled={n['AXEnabled']}" for n in rows)))
    chosen = next((n for n in win.page() + rows if n['AXRole'] == 'AXButton' and label(n).endswith('Library chosen')), None)
    if not check('First run shows Library chosen with no picker', chosen is not None and chosen['AXEnabled'] is False,
                 f"enabled={chosen and chosen['AXEnabled']}"):
        dump(win.page(), 'library-chosen')
    proof = sha256(APP / 'Contents/Info.plist')
    remember(s, proof)

    # A job of made-up plans, from the app's own Choose plans (the page's file input: the system's Open panel).
    win.front()
    choose_plans = button(win, 'Choose plans', 20)
    click_node(win, choose_plans, 'Choose plans')
    panel = wait(win.open_panel, 20, 1)
    shot('choose-plans-panel', 'Choose plans: the macOS Open panel')
    check('Choose plans opens the macOS Open panel', panel)
    if panel:
        check('the Open panel closes on Open', go_to(win, plan, 'choose-plans'))
    name = plan.stem  # Choose plans names the job after the first plan
    opened = job_button(win, name, 120) and plan_viewer(win)
    shot('job-created', 'the new job from Proof Plan.pdf, open in the window')
    if not check('a new job opens from the chosen plan, its plan in the Plan viewer', opened is not None, f'job {name!r}'):
        dump(win.page(), 'job-created')
        finish('macOS')
    time.sleep(5)

    # Job > Open job: the Open panel, cancelled. First, while Qt's tree is fresh: after the Settings pass it no longer
    # gives the menu's items (runs 48586765625, 48588111175), though the menu shows them.
    click_node(win, job_button(win, name, 10), 'the Job menu')
    time.sleep(1.0)
    shot('job-menu-clicked', 'right after clicking the Job menu (is the menu open?)')
    item = win.find(lambda n: n['AXRole'] in ('AXMenuItem', 'AXButton') and label(n).startswith('Open job'), 10)
    check('the Job menu shows Open job', item is not None)
    if item is None:
        dump(win.page(), 'job-menu')
    if item is not None:
        click_node(win, item, 'Open job')
        panel = wait(win.open_panel, 20, 1)
        shot('job-open-job-panel', 'Job > Open job: the macOS Open panel')
        check('Job > Open job opens the macOS Open panel', panel)
        osa('key code 53')
        check('Cancel closes the panel and the job stays open', wait(lambda: not win.open_panel(), 10, 1)
              and job_button(win, name) is not None)

    # The estimator's change: one count of a library part placed on the sheet; it saves; quit; relaunch; reopen; it held.
    press(ESCAPE)
    box = win.main()
    stage = (box['AXPosition'].x + box['AXSize'].width * 0.4, box['AXPosition'].y + box['AXSize'].height * 0.55)
    before = total(win)
    click(*stage)  # the sheet has the keys (the Select tool: a click on empty sheet selects nothing)
    time.sleep(0.5)
    type_text('/')
    time.sleep(1.0)
    type_text('receptacle')
    time.sleep(5)
    shot('parts-search', "the Parts search (/) for 'receptacle'")
    press(RETURN)  # the first row: armed to place
    time.sleep(2)
    shot('part-armed', 'the part armed to place')
    click(*stage)
    time.sleep(4)
    press(ESCAPE)
    placed = total(win)
    shot('count-placed', f'one count placed on the sheet ({before} -> {placed})')
    if not check('placing a count changes the takeoff', placed is not None and placed != before,
                 f'{before} -> {placed} ({badges(win)})'):
        dump(win.page(), 'count-placed')
    readers(s)
    state = job_state(s)
    log(f'the job before quit: {state}')
    files = sorted(Path.home().glob('Estimator Projects/*.sqlite'), key=lambda p: p.stat().st_mtime)
    log('job files: ' + ', '.join(p.name for p in files))
    saved = next((p for p in reversed(files) if p.stem == name), files[-1] if files else None)
    check('the job is saved as a file in Estimator Projects', saved is not None and saved.exists()
          and state[0] == str(saved.resolve()) and len(state[1]) == 1, f'{saved}; {state}')
    quit_app(win, 1)

    win = launch(watch, 2, PRIVATE / 'session-2.json')
    s = session(PRIVATE / 'session-2.json')
    if win is None or not ready(win):
        check('launch 2: the app page shows in a window', False, describe(windows()))
        finish('macOS')
    if not check("launch 2: the app's local session is ready", s is not None):
        finish('macOS')
    unlocked(s, 'The saved key opens TakeoffPal at the next launch')
    win.front()
    opener = button(win, 'Open saved job', 60)
    shot('relaunch-welcome', 'relaunch: the New job screen with Open saved job')
    if check('relaunch: Open saved job is visible', opener is not None) and saved is not None:
        click_node(win, opener, 'Open saved job')
        panel = wait(win.open_panel, 20, 1)
        shot('open-saved-job-panel', 'Open saved job: the macOS Open panel')
        if check('Open saved job opens the macOS Open panel', panel):
            check('the Open panel closes on Open', go_to(win, saved, 'open-saved-job'))
        reopened = job_button(win, name, 90) and plan_viewer(win)
        time.sleep(5)
        shot('job-reopened', f"the saved job '{name}' reopened through the Open panel, its count on the sheet")
        after = total(win)
        check('the chosen job opens, with the placed count held', reopened is not None and after == placed != before,
              f'placed {placed}, reopened {after} ({badges(win)})')
        if reopened is None:
            dump(win.page(), 'reopened')
        reopened = job_state(s)
        check('Saved job and plan reopen after process restart', reopened == state, f'saved {state}, reopened {reopened}')
    remembered(s, proof)
    quit_app(win, 2)
    if saved is not None:
        dropped_job(watch, saved, name, placed)
        kept = sha256(saved)
        page_errors(DATA)
        uninstall(APP, saved, kept, DATA)
    check('no browser started at any point', not watch.seen, '; '.join(watch.seen.values()) or 'none')
    crashed = crash_reports() - crashed_before
    check('the app never crashed (no new crash report; a crash, not a non-zero exit)', not crashed,
          ', '.join(sorted(crashed)) or 'none')
    finish('macOS')


if __name__ == '__main__':
    try:
        main()
    except SystemExit:
        raise
    except Exception as error:  # the run's own failure: say where
        import traceback
        check('the macOS proof ran to its end', False, traceback.format_exc()[-1500:])
        finish('macOS')
