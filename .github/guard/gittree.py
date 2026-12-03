"""Read a commit or tree of a repository as data: regular blobs only, straight from the object store.

The trusted checks never read the candidate through the file system (a symlink or a submodule in a PR could point
outside it) and never execute it. A guarded path that is a symlink or a submodule is an error, not something to follow.

    tree = Tree(repo, 'HEAD')                    # any commit or tree id
    tree = Tree.merge(repo, base, head)          # the merge result, computed here (git merge-tree), conflicts fail
"""
from __future__ import annotations

from pathlib import PurePosixPath
import re
import subprocess


class Unsafe(Exception):
    """A guarded path is a symlink, a submodule or otherwise not a regular file."""


def git(repo, *args: str, data: bytes | None = None, env=None) -> bytes:
    return subprocess.run(['git', '-C', str(repo), *args], check=True, capture_output=True, input=data, env=env).stdout


def safe_path(path: str) -> bool:
    """A normalized relative POSIX path inside the tree (no "..", no leading "/", no empty or "." parts)."""
    parts = PurePosixPath(path).parts
    return bool(parts) and not path.startswith('/') and all(p not in ('', '.', '..') for p in parts) \
        and PurePosixPath(*parts).as_posix() == path and '\\' not in path and '\x00' not in path


class Tree:
    def __init__(self, repo, treeish: str):
        self.repo, self.treeish = repo, treeish
        out = git(repo, 'ls-tree', '-r', '-z', '--full-tree', treeish).decode('utf-8', 'surrogateescape')
        self.entries: dict[str, tuple[str, str, str]] = {}  # path -> (mode, type, oid)
        for record in filter(None, out.split('\0')):
            meta, path = record.split('\t', 1)
            mode, kind, oid = meta.split()
            self.entries[path] = (mode, kind, oid)

    @classmethod
    def merge(cls, repo, base: str, head: str) -> 'Tree':
        run = subprocess.run(['git', '-C', str(repo), 'merge-tree', '--write-tree', '--no-messages', base, head],
                             capture_output=True, text=True)
        if run.returncode != 0:
            raise Unsafe(f'the pull request does not merge cleanly into {base[:12]}: update the branch')
        tree = run.stdout.split()[0]
        if not re.fullmatch(r'[0-9a-f]{40,64}', tree):
            raise Unsafe('git merge-tree gave no tree')
        return cls(repo, tree)

    def has(self, path: str) -> bool:
        return path in self.entries

    def is_regular(self, path: str) -> bool:
        return self.entries.get(path, ('', '', ''))[0] in ('100644', '100755')

    def read(self, path: str) -> bytes:
        if path not in self.entries:
            raise FileNotFoundError(path)
        mode, kind, oid = self.entries[path]
        if kind != 'blob' or mode not in ('100644', '100755'):
            raise Unsafe(f'{path} is not a regular file (mode {mode}): the guard does not follow links or submodules')
        return git(self.repo, 'cat-file', 'blob', oid)

    def text(self, path: str) -> str:
        return self.read(path).decode('utf-8')

    def paths(self, prefix: str = '') -> list[str]:
        return sorted(p for p in self.entries if p.startswith(prefix))

    def unsafe_under(self, prefixes: tuple[str, ...]) -> list[str]:
        """Guarded paths that are not regular files."""
        return [p for p, (mode, kind, _) in self.entries.items()
                if p.startswith(prefixes) and (kind != 'blob' or mode not in ('100644', '100755'))]


class DirTree:
    """A built directory read like a Tree (the site deploy's built output, an unpacked installer): regular files only;
    a symlink anywhere is reported by unsafe_under and refused by read."""

    def __init__(self, root):
        from pathlib import Path
        self.root = Path(root)
        self.treeish = str(root)
        self.entries = {}
        for path in sorted(self.root.rglob('*')):
            rel = path.relative_to(self.root).as_posix()
            if path.is_symlink():
                self.entries[rel] = ('120000', 'blob', '')
            elif path.is_file():
                self.entries[rel] = ('100644', 'blob', '')

    has, is_regular, paths, unsafe_under = Tree.has, Tree.is_regular, Tree.paths, Tree.unsafe_under

    def read(self, path: str) -> bytes:
        if path not in self.entries:
            raise FileNotFoundError(path)
        if self.entries[path][0] != '100644':
            raise Unsafe(f'{path} is a link: the guard does not follow links')
        return (self.root / path).read_bytes()

    def text(self, path: str) -> str:
        return self.read(path).decode('utf-8')
