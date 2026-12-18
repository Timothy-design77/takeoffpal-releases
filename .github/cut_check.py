"""Generate one proposal-only record from two Estimator commits. See cut-check/README.md."""
import argparse
from datetime import datetime, timezone
import html
import importlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from check_cut_check import (ALWAYS_PROTECTED, MODEL, STATEMENT, protected, release_args, require,
                             strict_json, valid_text, validate_idea)

e2e = importlib.import_module('check-e2e-record')
LISTS = ('protected-features.json', '.github/protected-features.json', 'frontend/protected-features.json')


def ui(path):
    return (path.startswith(('site/media/', 'src/estimator/legal/'))
            or any(e2e.touched(path, platform) for platform in e2e.FRONTEND))


def protected_names(data):
    if isinstance(data, dict):
        data = data.get('features', data.get('protected_features'))
    require(isinstance(data, list), 'invalid protected feature list')
    for feature in data:
        if isinstance(feature, str):
            feature = {'name': feature}
        require(isinstance(feature, dict) and isinstance(feature.get('aliases', []), list), 'invalid feature')
        names = [feature.get('name', feature.get('id')), *feature.get('aliases', [])]
        if 'id' in feature:
            names.append(feature['id'])
        require(all(valid_text(n) for n in names), 'invalid feature name')
        yield from names


def collect(repo, tag, candidate, previous):
    def git(*args):
        return subprocess.run(['git', '--literal-pathspecs', *args], cwd=repo, check=True,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout.decode('utf-8', 'replace')

    for sha in (candidate, previous):
        require(git('cat-file', '-t', sha).strip() == 'commit', 'expected an Estimator commit')
    tree = git('ls-tree', '-rz', '--name-only', candidate).split('\0')
    lists = [p for p in LISTS if p in tree]
    names = list(ALWAYS_PROTECTED)
    for path in lists:
        names.extend(protected_names(strict_json(git('cat-file', 'blob', f'{candidate}:{path}'))))
    options = ['diff', '--no-renames', '--no-ext-diff', '--no-textconv', '--no-color']
    paths = git(*options, '--name-only', '-z', previous, candidate, '--').split('\0')
    changed = [p for p in paths if ui(p)]
    # An empty pathspec means the whole repository. Never pass it for an empty UI range.
    diff = git(*options, previous, candidate, '--', *changed) if changed else ''
    metadata = dict(tag=tag, candidate_commit=candidate, previous_commit=previous,
                    protected_list_found=bool(lists), protected_features=list(dict.fromkeys(names)))
    header = dict(metadata, ui_files=[p for p in tree if ui(p)], changed_ui_files=changed)
    return metadata, json.dumps(header) + '\n' + diff


def run_model(source, installed):
    override = os.environ.get('CUT_CHECK_MODEL_CMD')
    if override is not None:
        command = shlex.split(override)
        require(command and not installed, 'invalid test command')
    else:
        command = ['sudo', '-n', '-H', '-u', 'tpreview', '--']
        if installed:
            command += ['/usr/local/libexec/cut-check-run']
        else:
            # tim can run the same fixed script without an install or sharing checkout permissions.
            command += ['/bin/bash', '-c', (HERE / 'tier_runner/cut-check-run').read_text(encoding='utf-8')]
    with tempfile.TemporaryDirectory(prefix='cut-check-') as directory:
        path = Path(directory) / 'changes.diff'
        path.write_text(source, encoding='utf-8')
        # Pass only the input across the user boundary. No ACLs or access to the private checkout needed.
        with path.open('rb') as stream:
            result = subprocess.run(command, cwd=directory if override else '/tmp', stdin=stream, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, check=True, timeout=900)
    require(len(result.stdout) <= 65536, 'model output too large')
    data = strict_json(result.stdout.decode('utf-8'))
    require(isinstance(data, dict) and data.keys() == {'proposals'} and isinstance(data['proposals'], list),
            'expected proposals object')
    return ('test' if override is not None else 'neon'), data['proposals']


def plain(text):
    return re.sub(r'([\\*_\[\]`~])', r'\\\1', html.escape(text, quote=False))


def markdown(report):
    lines = [f"# Front-end cut check for {report['tag']}", '', STATEMENT, '',
             f"Estimator `{report['previous_commit']}` → `{report['candidate_commit']}`", '',
             f"Reviewed by {report['model']} ({report['model_mode']}) at {report['generated_at']}.",
             'Protected list found.' if report['protected_list_found'] else 'Using the two built-in protections.',
             '', '## Proposed cuts', '']
    for p in report['proposals']:
        verdict = 'Clearly obsolete' if p['verdict'] == 'clearly_obsolete' else 'Unclear'
        warning = ' **Protected. Requires Tim’s explicit yes.**' if p['protected'] else ''
        item, where, reason = (plain(p[key]) for key in ('item', 'where', 'reason'))
        lines.append(f"- **{item}** ({where}) — {reason} ({verdict}).{warning}")
    if not report['proposals']:
        lines.append('None.')
    lines += ['', '## Unclear for Tim', '']
    lines.extend(f'- {plain(item)}' for item in report['unclear_for_tim'] or ['None.'])
    return '\n'.join(lines) + '\n'


def generate(args):
    release_args(args.tag, args.candidate, args.previous)
    require(args.candidate != args.previous, 'previous commit is the candidate itself')
    metadata, source = collect(args.estimator, args.tag, args.candidate, args.previous)
    mode, ideas = run_model(source, args.installed_runner)
    for idea in ideas:
        validate_idea(idea)
        locked = protected(idea, metadata['protected_features'])
        idea.update(protected=locked, needs_tim_yes=locked, action='proposal_only')
    report = dict(metadata, schema_version=1, model=MODEL if mode == 'neon' else 'stub', model_mode=mode,
                  generated_at=datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                  proposals_only=True, statement=STATEMENT, proposals=ideas,
                  unclear_for_tim=[p['item'] for p in ideas if p['verdict'] == 'unclear'])
    folder = Path('cut-check') / args.tag
    require(not folder.parent.is_symlink() and not folder.is_symlink(), 'invalid report directory')
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        md, record = Path(tmp) / 'cut-check.md', Path(tmp) / 'cut-check.json'
        md.write_text(markdown(report), encoding='utf-8')
        record.write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')
        md.replace(folder / md.name)
        record.replace(folder / record.name)
    print(f'Wrote {folder} ({mode} mode). {STATEMENT}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('tag')
    parser.add_argument('estimator', type=Path)
    parser.add_argument('candidate')
    parser.add_argument('previous')
    parser.add_argument('--installed-runner', action='store_true')
    try:
        generate(parser.parse_args())
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        detail = f' {error}' if isinstance(error, ValueError) else f' ({error.__class__.__name__})'
        sys.exit(f'Cut check failed.{detail} Check the release inputs, protected list and model run. No model output logged.')
