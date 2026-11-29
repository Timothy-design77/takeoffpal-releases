"""Customer-text guard: the banned list (rules.py) over every string a customer can see, in every repository.

What counts as customer text, by file (SURFACE_MAP): the app's screens (frontend string literals and JSX text, Python
strings that reach the UI), the installer and launcher (NSIS strings, PowerShell and shell messages), the site (each
page's visible text, attributes and script strings) and the emails (strings in the site handlers that send mail),
plus the legal documents. Comments, docstrings and code identifiers are not customer text.

Two modes:
  --diff BASE   only strings on lines this change adds (a pull request): new text must be clean today, while older
                text that is still being replaced (the trial wording) is reported by --full, not blocked.
  --full        every customer string in the tree (the release gate and the nightly report).

    python3 -I tools/guard/customer_text.py --repo <checkout> --diff <base sha> [--head <sha>]
    python3 -I tools/guard/customer_text.py --repo <checkout> --full [--json out.json]

The checkout is read as data: nothing in it is imported or run (the trusted workflow points --repo at the PR).
Exit 1 on any hit. Stdlib only.
"""
from __future__ import annotations

import argparse
import ast
from dataclasses import dataclass
import fnmatch
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import rules  # noqa: E402

HERE = Path(__file__).resolve().parent
ALLOWLIST = HERE / 'allowlist.json'

# (glob, surface). First match wins; a path that matches none is not customer text. Tests, proofs and tooling are
# never customer text. Globs are matched against the repository-relative path.
NOT_CUSTOMER = (
    'tests/*', '*/tests/*', '*/test_*.py', '*.test.ts', '*.test.tsx', '.proof*', '.proof*/*', 'benchmarks/*',
    'journeys/*', 'tools/*', 'docs/*', 'typings/*', '*/node_modules/*', 'site/source/*', 'site/check*.py',
    'site/test_*.py', 'site/stripe_setup.py', '.github/workflows/*', 'scripts/*', 'legal/internal/*',
    'legal/archive/*', 'site/legal/archive/*', '.github/install-test*', '.github/check_*',
)
SURFACE_MAP = (
    ('legal/set/*', 'legal'), ('legal/on-request/*', 'legal'), ('src/estimator/legal/*', 'legal'),
    ('frontend/src/legal/*', 'legal'), ('site/api/_microcopy.json', 'legal'),
    ('site/api/admin/*.py', 'email'), ('site/api/register.py', 'email'), ('site/api/*email*', 'email'),
    ('site/*.html', 'site'), ('site/*/index.html', 'site'), ('site/api/*.py', 'site'), ('site/*.js', 'site'),
    ('site/vercel.json', 'site'),
    ('frontend/index.html', 'app'), ('frontend/public/*.webmanifest', 'app'), ('frontend/src/*.ts', 'app'),
    ('frontend/src/*.tsx', 'app'), ('src/estimator/*.py', 'app'), ('src/estimator/*.csv', 'app'),
    ('src/estimator/*.json', 'app'),
    ('ship/windows/*.nsi', 'installer'), ('ship/unix/*', 'installer'), ('ship/mac/*', 'installer'),
    ('.github/windows/*.nsi', 'installer'), ('.github/windows/*.ps1', 'installer'), ('.github/*.ps1', 'installer'),
    ('.github/*.sh', 'installer'),
)
# The public releases repository: its download page and the guide testers read are customer text too.
RELEASES_MAP = (('index.html', 'site'), ('README.md', 'installer'), *SURFACE_MAP)
# Rendered output: a {{FIELD}} left in it is a placeholder. Templates and sources may hold fields.
RENDERED = ('site/*.html', 'site/*/index.html', 'index.html')


def surface_of(path: str, surfaces=SURFACE_MAP) -> str | None:
    if any(fnmatch.fnmatchcase(path, pattern) for pattern in NOT_CUSTOMER):
        return None
    return next((surface for pattern, surface in surfaces if fnmatch.fnmatchcase(path, pattern)), None)


def surfaces_for(repo: Path):
    """The Estimator repository holds src/estimator; anything else is the releases repository."""
    return SURFACE_MAP if (repo / 'src' / 'estimator').is_dir() else RELEASES_MAP


# --- extracting what a customer sees, as (line, text) ---------------------------------------------------------------
def python_strings(text: str) -> list[tuple[int, int, str]]:
    """String constants that are not docstrings, with their first and last line. f-strings give their literal parts."""
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [(n, n, line) for n, line in enumerate(text.splitlines(), 1)]
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                docstrings.add(id(first.value))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            found.append((node.lineno, node.end_lineno or node.lineno, node.value))
    return found


_TS_STRING = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'|`(?:[^`\\]|\\.)*`', re.S)
_TS_COMMENT = re.compile(r'/\*.*?\*/|(?<![:"\'`\\])//[^\n]*', re.S)
# Text between a tag's ">" (not "=>" or "->") and the next "<": JSX text holds no code punctuation.
_JSX_TEXT = re.compile(r'(?<![=\-])>([^<>{}`=;()\[\]]*[A-Za-z][^<>{}`=;()\[\]]*)<')
_JSX_INLINE = re.compile(r'</?(?:b|i|em|strong|small|u|mark|code|span|abbr|sub|sup)(?:\s[^<>{}]*)?>')
_IMPORT = re.compile(r'^\s*(?:import|export)\b[^\n]*\bfrom\s+[\'"][^\'"]+[\'"];?\s*$|^\s*import\s+[\'"][^\'"]+[\'"]', re.M)


def ts_strings(text: str) -> list[tuple[int, int, str]]:
    """String literals and JSX text of a .ts/.tsx file, comments and import paths left out."""
    def blank(match: re.Match) -> str:  # keep line numbers: replace with the same number of newlines
        return re.sub(r'[^\n]', ' ', match.group(0))

    code = _IMPORT.sub(blank, text)
    # Strings first, so a "//" inside a string is not a comment; then comments outside strings.
    spans = [(m.start(), m.end()) for m in _TS_STRING.finditer(code)]

    def outside(match: re.Match) -> str:
        inside = any(start <= match.start() < end for start, end in spans)
        return match.group(0) if inside else blank(match)

    code = _TS_COMMENT.sub(outside, code)
    # JSX reads as rendered too: inline elements join their text ("Be<b>ta</b>" is "Beta"). Only tag-shaped inline
    # elements are removed (a letter right after "<" and a closing ">"), outside string literals.
    spans = [(m.start(), m.end()) for m in _TS_STRING.finditer(code)]
    code = _JSX_INLINE.sub(lambda m: m.group(0) if any(a <= m.start() < b for a, b in spans) else '', code)
    found = []
    for pattern, group in ((_TS_STRING, 0), (_JSX_TEXT, 1)):
        for match in pattern.finditer(code):
            value = match.group(group)
            if group == 0:
                value = re.sub(r'\$\{[^}]*\}', ' ', value[1:-1])  # template holes are code
            if value.strip():
                first = code.count('\n', 0, match.start(group)) + 1
                found.append((first, first + value.count('\n'), value))
    return found


class _Shown(HTMLParser):
    """What a customer reads on a page, as rendered: text runs joined across inline markup ("Be<b>ta</b>" is one word,
    as in site/check.py's Shown), then displayed attributes, link targets and script strings, with line numbers."""
    INLINE = {'a', 'abbr', 'b', 'bdi', 'bdo', 'cite', 'code', 'data', 'dfn', 'em', 'i', 'kbd', 'mark', 'q', 's', 'samp',
              'small', 'span', 'strong', 'sub', 'sup', 'time', 'u', 'var', 'wbr', 'label', 'font'}
    SHOWN = {'alt', 'title', 'placeholder', 'value', 'label', 'data-done', 'content', 'aria-label', 'aria-description',
             'aria-placeholder', 'aria-roledescription', 'aria-valuetext', 'href', 'src', 'action'}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[int, int, str]] = []
        self.stack: list[str] = []
        self.block, self.block_line = [], 0

    def flush(self):
        text = ''.join(self.block)
        if text.strip():
            self.found.append((self.block_line, self.getpos()[0], text))
        self.block = []

    def handle_starttag(self, tag, attrs):
        if tag not in self.INLINE:
            self.flush()
        if tag not in ('br', 'img', 'input', 'meta', 'link', 'hr', 'wbr', 'source'):
            self.stack.append(tag)
        line = self.getpos()[0]
        for name, value in attrs:
            if value and (name in self.SHOWN or name.startswith('data-') and ' ' in value):
                self.found.append((line, line, value))
            elif value and name.startswith('on'):
                self.found += [(line, line, s) for _, _, s in ts_strings(value)]

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if self.stack and self.stack[-1] == tag:
            self.stack.pop()

    def handle_endtag(self, tag):
        if tag not in self.INLINE:
            self.flush()
        if tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass

    def handle_data(self, data):
        current = self.stack[-1] if self.stack else ''
        line = self.getpos()[0]
        if current == 'script':
            self.found += [(line + a - 1, line + b - 1, s) for a, b, s in ts_strings(data)]
        elif current != 'style':
            if not self.block:
                self.block_line = line
            self.block.append(data)


def html_strings(text: str) -> list[tuple[int, int, str]]:
    parser = _Shown()
    parser.feed(re.sub(r'<!--.*?-->', lambda m: '\n' * m.group(0).count('\n'), text, flags=re.S))
    parser.close()
    parser.flush()
    return parser.found


def json_strings(text: str) -> list[tuple[int, int, str]]:
    """String values (not keys) of a JSON file, by line."""
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        for match in re.finditer(r'"((?:[^"\\]|\\.)*)"', line):
            if not re.match(r'\s*:', line[match.end():]):  # a key, not a value
                try:
                    found.append((n, n, json.loads(match.group(0))))
                except ValueError:
                    found.append((n, n, match.group(1)))
    return found


def nsi_strings(text: str) -> list[tuple[int, int, str]]:
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith((';', '#', '!include', '!define', '!searchparse')):
            continue
        # NSIS variables ($0, $R1, $INSTDIR, ${VERSION}) are code inside the string.
        found += [(n, n, re.sub(r'\$(?:\{[^}]*\}|R?\d|[A-Z_]{2,}\b)', ' ', value)) for value in re.findall(r'"([^"]*)"', line)]
    return found


def shell_strings(text: str) -> list[tuple[int, int, str]]:
    """Messages a script prints: quoted strings on lines that write output."""
    found = []
    for n, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith('#'):
            continue
        if re.search(r'\b(?:Write-Host|Write-Output|Write-Error|throw|echo|printf|MessageBox|::error::|::warning::)', line):
            for double, single in re.findall(r'"([^"]*)"|\'([^\']*)\'', line):
                if double or single:  # shell and PowerShell variables are code inside the string
                    found.append((n, n, re.sub(r'\$(?:\{[^}]*\}|\(?[\w:]+\)?)', ' ', double or single)))
    return found


def markdown_strings(text: str) -> list[tuple[int, int, str]]:
    body = re.sub(r'<!--.*?-->', lambda m: '\n' * m.group(0).count('\n'), text, flags=re.S)
    return [(n, n, line) for n, line in enumerate(body.splitlines(), 1) if line.strip()]


def strings_of(path: str, text: str) -> list[tuple[int, int, str]]:
    suffix = Path(path).suffix.lower()
    if suffix == '.py':
        return python_strings(text)
    if suffix in ('.ts', '.tsx', '.js', '.mjs'):
        return ts_strings(text)
    if suffix in ('.html', '.htm'):
        return html_strings(text)
    if suffix in ('.json', '.webmanifest'):
        return json_strings(text)
    if suffix == '.nsi':
        return nsi_strings(text)
    if suffix in ('.ps1', '.sh'):
        return shell_strings(text)
    return markdown_strings(text)


# --- the allowlist: internal identifiers no person sees --------------------------------------------------------------
def load_allowlist() -> list[tuple[re.Pattern, re.Pattern]]:
    """(path glob as regex, text regex) pairs. A text match is taken out of the string before the rules run."""
    entries = json.loads(ALLOWLIST.read_text(encoding='utf-8'))['allow']
    return [(re.compile(fnmatch.translate(entry.get('path', '*'))), re.compile(entry['text'], re.I)) for entry in entries]


def allowed(path: str, text: str, allow) -> str:
    for path_pattern, text_pattern in allow:
        if path_pattern.match(path):
            text = text_pattern.sub(' ', text)
    return text


# --- the scan -------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    found: str

    def __str__(self) -> str:
        return f'{self.path}:{self.line}: {self.rule}: {self.found!r}'


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, text=True).stdout


def changes(repo: Path, base: str, target: str) -> tuple[dict[str, set[int]], set[str]]:
    """Each changed file's added line numbers in `target` (a commit or the computed merge tree), and the files that
    were renamed or copied into place (scanned whole: a rename adds no lines but can move text onto a customer path)."""
    out = _git(repo, 'diff', '--no-color', '--no-ext-diff', '--unified=0', '--diff-filter=ACMR', '-M', '-C', base, target)
    added: dict[str, set[int]] = {}
    path = None
    for line in out.splitlines():
        if line.startswith('+++ '):
            path = line[6:] if line.startswith('+++ b/') else None
        elif line.startswith('@@') and path:
            match = re.match(r'@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@', line)
            start, count = int(match.group(1)), int(match.group(2) or 1)
            added.setdefault(path, set()).update(range(start, start + count))
    moved = set()
    for row in _git(repo, 'diff', '--name-status', '-M', '-C', '--diff-filter=RC', base, target).splitlines():
        parts = row.split('\t')
        if len(parts) == 3:
            moved.add(parts[2])
    return added, moved


CODE = ('.py', '.ts', '.tsx', '.js', '.mjs', '.cjs', '.json', '.html', '.htm', '.nsi', '.ps1', '.sh', '.webmanifest',
        '.xml', '.plist', '.yml', '.yaml', '.toml', '.txt', '.csv')


def classify(path: str, surfaces) -> str | None:
    """The surface whose rules apply to `path`: a customer surface, 'internal' legal material, 'k14' for any other
    file that could carry customer copy, or None (tests, tooling, docs and history)."""
    if fnmatch.fnmatchcase(path, 'legal/internal/*'):
        return 'internal'
    surface = surface_of(path, surfaces)
    if surface or any(fnmatch.fnmatchcase(path, pattern) for pattern in NOT_CUSTOMER):
        return surface
    return 'k14' if path.lower().endswith(CODE) else None


# Fixtures and evidence logs hold fake secret shapes on purpose; --full leaves them to history-aware push protection.
FIXTURES = ('tests/', '.proof', 'journeys/fixtures/', 'tools/guard/tests/', 'tools/qualify/tests/')


def scan_file(path: str, text: str, lines: set[int] | None, allow, surfaces=SURFACE_MAP, full: bool = False) -> list[Finding]:
    surface = classify(path, surfaces)
    if full and surface == 'k14':
        surface = None  # K14 is about what a change adds; --full reads the customer surfaces themselves
    if full and path.startswith(FIXTURES):
        return []
    findings = []
    if surface:
        rendered = any(fnmatch.fnmatchcase(path, pattern) for pattern in RENDERED)
        for first, last, value in strings_of(path, text):
            if lines is not None and not lines & set(range(first, last + 1)):
                continue
            for hit in rules.check_text(allowed(path, value, allow), surface, rendered):
                if not hit.rule.startswith('K10'):
                    findings.append(Finding(path, first, hit.rule, hit.found))
    # K10 runs on every line (added lines in a PR) of every text file, customer text or not, fully redacted.
    for n, line in enumerate(text.splitlines(), 1):
        if lines is None or n in lines:
            if rules.SECRET.search(line):
                findings.append(Finding(path, n, 'K10 secret', '(redacted)'))
            elif surface and surface not in ('k14',) and any(rules.luhn(m.group(0)) for m in rules.CARD.finditer(line)):
                findings.append(Finding(path, n, 'K10 card number', '(redacted)'))
    return findings


def scan(repo: Path, base: str | None, head: str | None, tree=None) -> list[Finding]:
    """With `base`: what `head` (or the merge `tree`) adds over `base`. Without: every tracked text file."""
    allow, surfaces = load_allowlist(), surfaces_for(repo)
    findings: list[Finding] = []
    if base:
        target = tree.treeish if tree is not None else (head or 'HEAD')
        added, moved = changes(repo, base, target)
        for path in sorted(set(added) | moved):
            text = read(repo, target, path, tree)
            if text is not None:
                findings += scan_file(path, text, None if path in moved else added.get(path, set()), allow, surfaces)
    else:
        for path in _git(repo, 'ls-files').splitlines():
            if (text := read(repo, None, path)) is not None:
                findings += scan_file(path, text, None, allow, surfaces, full=True)
    return findings


def read(repo: Path, head: str | None, path: str, tree=None) -> str | None:
    try:
        if tree is not None:
            data = tree.read(path).decode('utf-8')
        elif head:
            data = _git(repo, 'show', f'{head}:{path}')
        else:
            full = repo / path
            if full.is_symlink() or not full.is_file():
                return None
            data = full.read_text(encoding='utf-8')
    except (subprocess.CalledProcessError, UnicodeDecodeError, OSError):
        return None
    except Exception as error:  # gittree.Unsafe: a symlink or submodule on a changed path
        return f'\x00unsafe {type(error).__name__}'
    return data if '\x00' not in data else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--repo', type=Path, default=Path.cwd())
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--diff', metavar='BASE')
    group.add_argument('--full', action='store_true')
    parser.add_argument('--head', default=None)
    parser.add_argument('--merge', action='store_true',
                        help='with --diff and --head: check the merge of head into the base, computed here')
    parser.add_argument('--json', type=Path)
    args = parser.parse_args(argv)
    repo = args.repo.resolve()
    tree = None
    if args.merge:
        from gittree import Tree, Unsafe
        try:
            tree = Tree.merge(repo, args.diff, args.head or 'HEAD')
        except Unsafe as error:
            print(f'::error::{rules.clean(str(error), 120)}')
            return 1
    findings = scan(repo, args.diff, args.head, tree)
    for finding in findings:
        where = rules.clean(finding.path, 200)
        print(f'::error file={where},line={finding.line}::{finding.rule}: {finding.found}' if args.diff
              else f'{where}:{finding.line}: {finding.rule}: {finding.found}')
    if args.json:
        args.json.write_text(json.dumps([vars(f) for f in findings], indent=1) + '\n', encoding='utf-8')
    what = f'lines added since {args.diff[:12]}' if args.diff else 'every customer string'
    print(f'customer text: {len(findings)} problem(s) in {what}')
    return 1 if findings else 0


if __name__ == '__main__':
    sys.exit(main())
