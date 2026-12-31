"""Streaming, directory-only history over the metadata walker.

Never add together the scanner's nested presentation groups. Store one row
per directory, for its *direct* files. Keep multiply-linked files in a single
separate pool, even when only one name is within the requested roots.
"""
import gzip
import json
import os
import stat
from pathlib import Path
from typing import NamedTuple

from scan_windows_full import (api_path, coverage_path_key, disjoint_roots,
                               display_path, scan_roots)

BASIS = 'independent-logical-v1'


class Row(NamedTuple):
    path: str
    size: int
    files: int
    shared: int
    partial: bool       # one or more child entries could not be examined
    incomplete: bool    # directory itself could not be fully listed
    blocked: list       # child names whose subtrees could not be measured


def path_key(path):
    """The order of the DFS, including a/b before a- (unlike string sort)."""
    return tuple(os.path.normcase(path).rstrip(os.sep).split(os.sep))


def within(path, root):
    path, root = coverage_path_key(path), coverage_path_key(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def link(info):
    return stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400


def local_path(path, allow_missing=False, *, estimate=False):
    """Validate ancestors before normalizing Windows aliases.

    An estimate can name a file. Its walker still has to observe the actual
    entry; an inaccessible or linked suffix receives no credit or approval.
    """
    if not os.fspath(path).strip():
        raise ValueError('需要明确指定本地路径')
    absolute = display_path(os.path.abspath(os.path.expanduser(path)))
    candidate = Path(absolute)
    if os.name == 'nt':
        import ctypes
        if (absolute.startswith('\\\\') or not candidate.drive
                or ctypes.windll.kernel32.GetDriveTypeW(candidate.anchor) == 4):
            raise ValueError('不跟踪网络或设备路径：' + absolute)
    checked = None
    for part in reversed([candidate] + list(candidate.parents)):
        try:
            info = os.stat(api_path(part), follow_symlinks=False)
        except OSError as exc:
            if estimate or (allow_missing and isinstance(exc, FileNotFoundError)):
                break
            raise
        if link(info):
            if estimate:
                break
            raise ValueError('不进入链接或重解析点：' + str(part))
        if not stat.S_ISDIR(info.st_mode):
            if estimate:
                if part == candidate and stat.S_ISREG(info.st_mode):
                    checked = part
                break
            raise ValueError('需要目录：' + str(part))
        checked = part
    if os.name == 'nt' and checked is not None:
        # realpath expands DOS 8.3 names on Python 3.8+. Only use it for
        # ancestors known not to be redirects, including a new store's parent.
        canonical = display_path(os.path.realpath(api_path(checked)))
        suffix = candidate.relative_to(checked)
        return os.path.join(canonical, *suffix.parts)
    return absolute


def select_roots(paths):
    roots = disjoint_roots([local_path(path) for path in paths])
    if not roots:
        raise ValueError('没有可扫描的本地目录')
    return roots


def read_rows(path):
    """A truncated, unsorted or invalid index must never imply removals."""
    previous = None
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        for line in stream:
            row = Row(*json.loads(line))
            if (not isinstance(row.path, str) or not os.path.isabs(row.path)
                    or any(type(n) is not int or n < 0 for n in (row.size, row.files, row.shared))
                    or not isinstance(row.partial, bool) or not isinstance(row.incomplete, bool)
                    or not isinstance(row.blocked, list)
                    or any(not isinstance(name, str) for name in row.blocked)):
                raise ValueError('目录记录格式错误')
            key = path_key(row.path)
            if previous is not None and key <= previous:
                raise ValueError('目录记录有重复或顺序异常')
            previous = key
            yield row
    if previous is None:
        raise ValueError('缺少目录记录')


class Inventory:
    def __init__(self, stream, history, workspace, estimates):
        self.stream = stream
        self.estimates = estimates
        self.history = coverage_path_key(history)
        self.exclude_name = os.path.basename(self.history)
        self.workspace = workspace
        self.seen_links = set()
        self.totals = dict(independent_bytes=0, shared_bytes=0, shared_entries=0,
                           unidentified_bytes=0, unidentified_files=0,
                           directories=0, files=0, logical_bytes=0)

    def excludes(self, path, name):
        # Comparing only the basename first avoids resolving every file.
        return (os.path.normcase(name) == self.exclude_name
                and coverage_path_key(path) == self.history)

    def start(self, path):
        if self.estimates:
            self.estimates.start(path)
        self.path = path
        self.size = self.files = self.shared = 0
        self.partial = self.incomplete = False
        self.blocked = []
        self.handler = self.workspace.directory(path) if self.workspace else None

    def directory(self, info):
        if self.estimates:
            self.estimates.directory(info)

    def special(self, path):
        if self.estimates:
            self.estimates.issue(path)
        if self.workspace:
            self.workspace.issue(path)

    def issue(self, path, kind):
        if self.estimates:
            self.estimates.issue(path)
        if path == self.path:
            self.incomplete = True
        else:
            self.blocked.append(os.path.basename(path))
            if kind == 'denied':
                self.partial = True
        if self.workspace:
            self.workspace.issue(path)

    def file(self, name, info):
        if self.estimates:
            self.estimates.file(name, info)
        n = info.st_size
        self.files += 1
        self.totals['logical_bytes'] += n
        shared = info.st_nlink != 1
        if not shared:
            self.size += n
        elif info.st_nlink > 1 and info.st_ino:
            self.shared += n
            self.totals['shared_entries'] += 1
            identity = (info.st_dev, info.st_ino)
            if identity not in self.seen_links:
                self.seen_links.add(identity)
                self.totals['shared_bytes'] += n
        else:
            self.totals['unidentified_bytes'] += n
            self.totals['unidentified_files'] += 1
            self.partial = True
            if self.workspace:
                self.workspace.issue(self.path)
        if self.handler is not None:
            self.handler.file(name, n, info.st_mtime, shared=shared)

    def end(self):
        self.totals['independent_bytes'] += self.size
        self.totals['directories'] += 1
        self.totals['files'] += self.files
        row = Row(self.path, self.size, self.files, self.shared, self.partial,
                  self.incomplete, sorted(self.blocked))
        self.stream.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')


def collect_inventory(roots, watches, index, history, workspace=None, progress=None,
                      estimates=None):
    """Write a new gzip stream. Memory scales with hard links, not all files."""
    if not roots or any(within(root, history) for root in roots):
        raise ValueError('扫描目录不能位于历史目录内')
    with gzip.open(index, 'xt', encoding='utf-8', errors='backslashreplace', compresslevel=3) as stream:
        observer = Inventory(stream, history, workspace, estimates)
        groups, coverage = scan_roots(roots, watches, progress=progress, observer=observer)
    coverage['excluded'] = [os.fspath(history)] if any(within(history, p) for p in roots) else []
    totals = observer.totals
    totals['unique_bytes'] = totals['independent_bytes'] + totals['shared_bytes']
    totals['complete'] = not (coverage['denied_count'] or totals['unidentified_files'])
    return {'groups': groups, 'coverage': coverage, 'measurements': totals,
            'workspaces': workspace.result() if workspace else None}
