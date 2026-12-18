"""Validate one proposal-only release record. Runs in Ship without the model or Estimator checkout."""
from datetime import datetime
import json
import os
from pathlib import Path
import re
import sys

MODEL = 'gemini-4-neon-xhigh'
STATEMENT = 'This check proposes cuts only and removes nothing.'
ALWAYS_PROTECTED = ('pop-out side panels for dual monitors', 'selected model name in chat')
IDEA = {'item', 'where', 'reason', 'verdict'}
FLAGS = {'protected', 'needs_tim_yes', 'action'}
FIELDS = {'schema_version', 'tag', 'candidate_commit', 'previous_commit', 'model', 'model_mode', 'generated_at',
          'protected_list_found', 'protected_features', 'proposals_only', 'statement', 'proposals', 'unclear_for_tim'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def strict_json(text):
    def unique(pairs):
        obj = dict(pairs)
        require(len(pairs) == len(obj), 'duplicate JSON key')
        return obj

    try:
        return json.loads(text, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise ValueError('invalid JSON') from None


def valid_text(value):
    # Never relay multiline commands or credential-like output to Actions or the public report.
    return (isinstance(value, str) and value.strip() and value.isprintable()
            and not re.search(r'(?<!\w)(?:ya29\.|1//|eyJ|sk-|gh[pousr]_|github_pat_)[\w./+=~-]{8,}|##\[', value))


def release_args(tag, *commits):
    require(re.fullmatch(r'v[0-9]+\.[0-9]+\.[0-9]+', tag), 'invalid release tag')
    for sha in commits:
        require(isinstance(sha, str) and re.fullmatch('[0-9a-f]{40}', sha), 'expected full Estimator commit')


def protected(idea, names):
    def normalize(text):
        return re.sub(r'[\W_]', '', text.casefold())

    text = ' '.join(normalize(idea[k]) for k in ('item', 'where', 'reason'))
    if any(normalize(name) in text for name in names):
        return True
    # Also catch abbreviated labels and filenames for the two permanent protections.
    panel = any(word in text for word in ('panel', 'sidebar', 'pane'))
    return (('popout' in text or (panel and any(word in text for word in ('detach', 'undock', 'dualmonitor'))))
            or ('model' in text and any(word in text for word in ('chat', 'selected', 'current', 'modelname'))))


def validate_idea(idea, fields=IDEA):
    require(isinstance(idea, dict) and idea.keys() == fields, 'invalid proposal fields')
    require(all(valid_text(idea[k]) for k in IDEA), 'invalid proposal text')
    require(idea['verdict'] in ('clearly_obsolete', 'unclear'), 'invalid proposal verdict')


def validate(report, tag, candidate):
    require(isinstance(report, dict) and report.keys() == FIELDS, 'invalid report fields')
    require(type(report['schema_version']) is int and report['schema_version'] == 1, 'invalid schema version')
    release_args(tag, candidate, report['previous_commit'])
    require(report['tag'] == tag and report['candidate_commit'] == candidate, 'wrong release tag or Estimator commit')
    require(report['previous_commit'] != candidate, 'previous commit is the candidate itself (empty self-diff)')
    require(report['model'] == MODEL and report['model_mode'] == 'neon', 'requires Gemini 4 Neon xhigh in neon mode')
    require(report['proposals_only'] is True and report['statement'] == STATEMENT, 'requires proposals only')
    try:
        datetime.strptime(report['generated_at'], '%Y-%m-%dT%H:%M:%SZ')
    except (ValueError, TypeError):
        raise ValueError('invalid UTC generation time') from None
    names = report['protected_features']
    require(type(report['protected_list_found']) is bool and isinstance(names, list)
            and all(valid_text(n) for n in names) and all(n in names for n in ALWAYS_PROTECTED),
            'invalid protected feature list')
    require(isinstance(report['proposals'], list), 'expected proposals list')
    unclear = []
    for idea in report['proposals']:
        validate_idea(idea, IDEA | FLAGS)
        require(idea['action'] == 'proposal_only', 'only proposal_only actions allowed')
        require(type(idea['protected']) is bool and idea['needs_tim_yes'] is idea['protected']
                and (idea['protected'] or not protected(idea, names)), 'protected features require Tim’s explicit yes')
        if idea['verdict'] == 'unclear':
            unclear.append(idea['item'])
    require(report['unclear_for_tim'] == unclear, 'inconsistent unclear list')
    return unclear


def manifest_commit(image):
    """Estimator commit in an AppImage's build-manifest.json (SquashFS 4.0 payload), or '' if unreadable."""
    import mmap
    import shutil
    import struct
    import subprocess
    import tempfile
    tools = [t for t in (shutil.which('7z'), shutil.which('7zz'), shutil.which('unsquashfs')) if t]
    if not tools:
        return ''
    try:
        with open(image, 'rb') as handle, tempfile.TemporaryDirectory(dir=os.environ.get('RUNNER_TEMP') or None) as tmp:
            data = mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                i = -1
                while True:
                    i = data.find(b'hsqs', i + 1)
                    if i < 0:
                        return ''
                    if struct.unpack_from('<H', data, i + 28)[0] != 4:
                        continue
                    fs = Path(tmp) / 'fs.squashfs'
                    with fs.open('wb') as out:
                        out.write(memoryview(data)[i:])
                    manifest = Path(tmp) / 'build-manifest.json'
                    for tool in tools:
                        if manifest.exists() or manifest.is_symlink():
                            manifest.unlink()
                        if Path(tool).name == 'unsquashfs':
                            command = [tool, '-q', '-f', '-d', tmp, str(fs), 'build-manifest.json']
                        else:
                            command = [tool, 'x', '-y', f'-o{tmp}', str(fs), 'build-manifest.json']
                        subprocess.run(command, capture_output=True, timeout=300)
                        if manifest.is_file() and not manifest.is_symlink():
                            parsed = strict_json(manifest.read_text(encoding='utf-8'))
                            commit = str(parsed.get('source_commit', '')) if isinstance(parsed, dict) else ''
                            return commit if re.fullmatch('[0-9a-f]{40}', commit) else ''
            finally:
                data.close()
    except (OSError, ValueError, KeyError, AttributeError, struct.error, subprocess.SubprocessError):
        return ''
    return ''


def previous_from_latest_installer():
    """Estimator commit of the current Latest release, from its published Linux AppImage's build-manifest.json.
    Used when Latest's tag carries no 'Estimator <sha>' line (v5.2.0 and earlier). Returns '' if unresolvable."""
    import shutil
    import tempfile
    import urllib.request
    try:
        repo = os.environ.get('GITHUB_REPOSITORY') or 'Timothy-design77/takeoffpal-releases'
        url = f'https://github.com/{repo}/releases/latest/download/TakeoffPal-Linux-x86_64.AppImage'
        with tempfile.TemporaryDirectory(dir=os.environ.get('RUNNER_TEMP') or None) as tmp:
            image = Path(tmp) / 'latest.AppImage'
            with urllib.request.urlopen(url, timeout=300) as response, image.open('wb') as out:
                shutil.copyfileobj(response, out)
            return manifest_commit(image)
    except (OSError, ValueError):
        return ''


def main(args):
    try:
        require(len(args) == 3, 'expected tag, candidate commit and records directory')
        tag, candidate, records = args
        release_args(tag, candidate)
        folder = Path(records) / tag
        record, markdown = folder / 'cut-check.json', folder / 'cut-check.md'
        require(not folder.is_symlink() and all(p.is_file() and not p.is_symlink() for p in (record, markdown)),
                'missing cut-check.json or cut-check.md')
        require(markdown.read_text(encoding='utf-8').strip(), 'empty cut-check.md')
        report = strict_json(record.read_text(encoding='utf-8'))
        unclear = validate(report, tag, candidate)
        # Ship saves Latest's annotated Estimator commit here when it can resolve the tag.
        ship = os.environ.get('CUT_CHECK_SHIP') == '1'
        if os.environ.get('RUNNER_TEMP') or ship:
            prev = Path(os.environ['RUNNER_TEMP']) / 'prev' if os.environ.get('RUNNER_TEMP') else None
            previous = prev.read_text(encoding='utf-8').strip() if prev and prev.exists() else ''
            if not previous and ship:
                # Latest tag without an Estimator line (v5.2.0): read the commit from its published installer.
                previous = previous_from_latest_installer()
            if ship:
                require(previous, 'previous Latest Estimator commit unknown (no tag line and installer unreadable)')
            require(not previous or previous == report['previous_commit'], 'wrong previous Latest commit')
    except (OSError, UnicodeError):
        print('::error::Cannot read UTF-8 cut-check report')
        return 1
    except ValueError as error:
        print(f'::error::Front-end cut check failed - {error}')
        return 1
    print(f'Front-end cut check passed for {tag}. {STATEMENT}')
    if unclear:
        print('Unclear for Tim')
        for item in unclear:
            print(f'- {item}')
    return 0


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.exit(main(sys.argv[1:]))
