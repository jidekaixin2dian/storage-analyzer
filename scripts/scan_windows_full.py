"""Read-only, one-pass Windows volume inventory with explicit coverage diagnostics."""
import os
import stat
import time


def api_path(path):
    """Preserve long paths and trailing dots/spaces in Windows native calls."""
    path = os.fspath(path)
    if os.name != 'nt' or path.startswith('\\\\?\\'):
        return path
    if not os.path.isabs(path):
        path = os.path.abspath(path)
    if path.startswith('\\\\'):
        return '\\\\?\\UNC\\' + path[2:]
    return '\\\\?\\' + path


def display_path(path):
    if path[:8].upper() == '\\\\?\\UNC\\':
        return '\\\\' + path[8:]
    return path[4:] if path.startswith('\\\\?\\') else path


def coverage_path_key(value):
    path = value['path'] if isinstance(value, dict) else os.fspath(value)
    return os.path.normcase(os.path.abspath(display_path(path)))


COVERAGE_SAMPLE_LIMITS = {'denied': 500, 'skipped_reparse': 100}


class Coverage(dict):
    """Keep all diagnostic identities in memory and bounded samples in JSON."""

    def __init__(self):
        super().__init__(denied_count=0, denied=[], skipped_reparse_count=0,
                         skipped_reparse=[], groups={}, volumes=[],
                         size_basis='logical file bytes; hard links not deduplicated')
        self.paths = {key: set() for key in COVERAGE_SAMPLE_LIMITS}

    def record(self, kind, value):
        key = coverage_path_key(value)
        if key in self.paths[kind]:
            return
        self.paths[kind].add(key)
        self[kind + '_count'] += 1
        if len(self[kind]) < COVERAGE_SAMPLE_LIMITS[kind]:
            self[kind].append(value)


def fixed_drives():
    """Only local fixed volumes; never traverse a mapped network drive implicitly."""
    if os.name != 'nt':
        return []
    import ctypes
    return [f'{letter}:\\' for letter in 'ABCDEFGHIJKLMNOPQRSTUVWXYZ'
            if ctypes.windll.kernel32.GetDriveTypeW(f'{letter}:\\') == 3]


def watch_paths(roots):
    home = os.environ.get('USERPROFILE', os.path.expanduser('~'))
    local = os.environ.get('LOCALAPPDATA', os.path.join(home, 'AppData', 'Local'))
    roaming = os.environ.get('APPDATA', os.path.join(home, 'AppData', 'Roaming'))
    watches = {f'drive_{root[0].upper()}': root for root in roots}
    watches.update({
        'user_profile': home, 'appdata_local': local, 'appdata_roaming': roaming,
        'temp': os.environ.get('TEMP', os.path.join(local, 'Temp')),
        'downloads': os.path.join(home, 'Downloads'),
        'program_files': os.environ.get('ProgramFiles', 'C:\\Program Files'),
        'program_files_x86': os.environ.get('ProgramFiles(x86)', 'C:\\Program Files (x86)'),
        'program_data': os.environ.get('ProgramData', 'C:\\ProgramData'),
        'user_cache': os.path.join(home, '.cache'),
        'local_programs': os.path.join(local, 'Programs'),
        'app_packages': os.path.join(local, 'Packages'),
    })
    return watches


def disjoint_roots(roots):
    """A watch inside a requested parent does not require a second walk."""
    selected = []
    for root in sorted(roots, key=lambda p: coverage_path_key(p).split(os.sep)):
        key = coverage_path_key(root)
        if any(key == parent or key.startswith(parent.rstrip(os.sep) + os.sep)
               for parent, _ in selected):
            continue
        selected.append((key, root))
    return [root for _, root in selected]


def scan_roots(roots, watches, min_kb=51200, limit=80, progress=None, observer=None):
    """Walk each volume once. Watches aggregate immediate children in that pass.

    Sizes are logical file lengths; hard links and compression may differ from
    physical disk usage. No file contents are read and no links are followed.
    An optional history observer sees each directory before presentation
    thresholds, in stable depth-first order. Only that mode pays the cost
    of obtaining independent file identities on Windows.
    """
    groups = {key: {} for key in watches}
    by_path = {}
    for key, path in watches.items():
        by_path.setdefault(coverage_path_key(path), []).append(key)
    diagnostics = Coverage()
    last_progress = 0

    def failed(path, exc, active, reason=None):
        if observer is not None:
            observer.issue(path, 'denied')
        reason = reason or ('permission_denied' if isinstance(exc, PermissionError) else
                            'not_found' if isinstance(exc, FileNotFoundError) else 'io_error')
        diagnostics.record('denied', {'path': path, 'error': str(exc), 'reason': reason})
        for row in active:
            row['partial'] = True
            row['denied_count'] = row.get('denied_count', 0) + 1

    def skipped(path, active):
        if observer is not None:
            observer.issue(path, 'link')
        diagnostics.record('skipped_reparse', path)
        for row in active:
            row['skipped_reparse_count'] = row.get('skipped_reparse_count', 0) + 1

    for root in disjoint_roots(roots):
        stats = {'root': root, 'files': 0, 'directories': 0, 'bytes': 0}
        root_device = None
        diagnostics['volumes'].append(stats)
        stack = [(display_path(os.path.abspath(root)), [])]
        while stack:
            path, active = stack.pop()
            children = []
            if observer is not None:
                observer.start(path)
            try:
                root_stat = os.stat(api_path(path), follow_symlinks=False)
                if stat.S_ISLNK(root_stat.st_mode) or getattr(root_stat, 'st_file_attributes', 0) & 0x400:
                    skipped(path, active)
                    continue
                if observer is not None:
                    if root_device is None:
                        root_device = root_stat.st_dev
                    elif root_device != root_stat.st_dev:
                        # A POSIX mount does not have to be a symlink. Neither
                        # a scan nor a review may silently cross onto it.
                        failed(path, OSError('已跳过另一卷的挂载目录，请按需单独扫描。'),
                               active, reason='other_volume')
                        continue
                    observer.directory(root_stat)
                keys = by_path.get(os.path.normcase(display_path(path)), [])
                stats['directories'] += 1
                with os.scandir(api_path(path)) as entries:
                    for entry in entries:
                        child_path = display_path(entry.path)
                        if observer is not None and observer.excludes(child_path, entry.name):
                            continue
                        child_active = active
                        if keys:
                            child_active = active[:]
                            for key in keys:
                                row = groups[key].setdefault(entry.name, {'name': entry.name, 'path': child_path, 'size_bytes': 0, 'files': 0})
                                child_active.append(row)
                        try:
                            info = entry.stat(follow_symlinks=False)
                            if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
                                skipped(child_path, child_active)
                                continue
                            if stat.S_ISDIR(info.st_mode):
                                children.append((child_path, child_active))
                            elif stat.S_ISREG(info.st_mode):
                                if observer is not None:
                                    # DirEntry.stat() on Windows does not populate
                                    # st_ino/st_nlink. A path must never get credit
                                    # for space also referenced by another name.
                                    if not getattr(info, 'st_nlink', 0):
                                        info = os.stat(entry.path, follow_symlinks=False)
                                        if (not stat.S_ISREG(info.st_mode)
                                                or getattr(info, 'st_file_attributes', 0) & 0x400):
                                            skipped(child_path, child_active)
                                            continue
                                    observer.file(entry.name, info)
                                stats['files'] += 1
                                stats['bytes'] += info.st_size
                                for row in child_active:
                                    row['size_bytes'] += info.st_size
                                    row['files'] += 1
                            elif observer is not None:
                                # Sockets, pipes and other special entries must
                                # not make a directory look safe to remove.
                                observer.special(child_path)
                        except OSError as exc:
                            failed(child_path, exc, child_active)
            except OSError as exc:
                failed(path, exc, active)
            finally:
                if observer is not None:
                    # Output I/O failures must abort, not look like missed input.
                    observer.end()
            if observer is not None:
                children.sort(key=lambda pair: os.path.normcase(os.path.basename(pair[0])),
                              reverse=True)
            stack.extend(children)
            now = time.monotonic()
            if progress and now - last_progress >= 5:
                progress(dict(stats))
                last_progress = now
        if progress:
            progress(dict(stats))

    output = {}
    for key, entries in groups.items():
        rows = []
        for row in entries.values():
            if row['size_bytes'] >= min_kb * 1024 or row.get('partial') or row.get('skipped_reparse_count'):
                row['size_kb'] = row['size_bytes'] // 1024
                value = row['size_bytes'] / 1024**3
                row['size_h'] = f'{value:.2f} GB' if value >= 1 else f'{row["size_bytes"]/1024**2:.1f} MB'
                rows.append(row)
        rows.sort(key=lambda row: row['size_bytes'], reverse=True)
        output[key] = rows[:limit]
        diagnostics['groups'][key] = {'path': watches[key], 'min_kb': min_kb,
                                      'limit': limit, 'children_seen': len(entries),
                                      'below_threshold': len(entries) - len(rows),
                                      'omitted_by_limit': max(0, len(rows) - limit)}
    diagnostics['denied_sample_truncated'] = diagnostics['denied_count'] > len(diagnostics['denied'])
    diagnostics['status'] = 'partial' if diagnostics['denied_count'] else 'complete_with_exclusions'
    return output, diagnostics
