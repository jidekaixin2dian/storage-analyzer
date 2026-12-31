"""What-if estimates for explicitly reviewed paths. No action permissions."""
import hashlib
import json
import os
import stat

from inventory import link, local_path, within
from scan_windows_full import api_path, coverage_path_key, scan_roots

if os.name == 'nt':
    import ctypes
    from ctypes import wintypes

    class _StandardInfo(ctypes.Structure):
        _fields_ = [('allocated', ctypes.c_longlong), ('length', ctypes.c_longlong),
                    ('links', wintypes.DWORD), ('pending', ctypes.c_byte),
                    ('directory', ctypes.c_byte)]

    _kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    _create = _kernel.CreateFileW
    _create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                        wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    _create.restype = wintypes.HANDLE
    _query = _kernel.GetFileInformationByHandleEx
    _query.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _query.restype = wintypes.BOOL
    _kernel.CloseHandle.argtypes = [wintypes.HANDLE]


def allocated_bytes(path, info):
    """Allocated data blocks, not logical length or a promise about free space."""
    if os.name != 'nt':
        return info.st_blocks * 512
    # Query metadata only; share with all writers and never follow reparse points.
    # OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT, FileStandardInfo.
    handle = _create(api_path(path), 0, 7, None, 3, 0x00200000, None)
    if handle == wintypes.HANDLE(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        result = _StandardInfo()
        if not _query(handle, 1, ctypes.byref(result), ctypes.sizeof(result)):
            raise ctypes.WinError(ctypes.get_last_error())
        if (result.length != info.st_size or result.links != 1 or result.allocated < 0
                or result.directory or result.pending):
            raise OSError('文件发生变化')
        return result.allocated
    finally:
        _kernel.CloseHandle(handle)


def _identity(name, info):
    fields = (os.path.normcase(name), info.st_dev, info.st_ino, info.st_size,
              info.st_mtime_ns, info.st_mode, info.st_nlink)
    return hashlib.sha256(json.dumps(fields, ensure_ascii=True).encode('ascii')).digest()


class _Metadata:
    """Fingerprint requested targets in the existing walk, never file bodies.

    Directories arrive in stable pre-order. File entries can arrive in any
    order; only keep fixed-size tags for the files of one directory.
    """
    def __init__(self):
        self.digest = hashlib.sha256()
        self.entries = []
        self.valid = True

    def start(self, path):
        self.path = path

    def directory(self, info):
        self.end()
        self.digest.update(_identity(self.path, info))

    def file(self, name, info):
        self.entries.append(_identity(name, info))

    def end(self):
        for tag in sorted(self.entries):
            self.digest.update(tag)
        self.entries.clear()

    def excludes(self, path, name):
        return False

    def issue(self, path, kind=None):
        self.valid = False

    special = issue

    def result(self):
        self.end()
        return self.digest.hexdigest() if self.valid else None


def matches_snapshot(path, expected):
    """Recheck one *already allowlisted* target against the reviewed scan."""
    try:
        info = os.stat(api_path(path), follow_symlinks=False)
    except FileNotFoundError:
        return True  # Preserve the explicit already_missing outcome.
    except OSError:
        return False
    if not expected or link(info):
        return False
    actual = _Metadata()
    try:
        if stat.S_ISDIR(info.st_mode):
            scan_roots([path], {}, observer=actual)
        elif stat.S_ISREG(info.st_mode):
            actual.file(os.path.basename(path), info)
        else:
            return False
    except (OSError, ValueError):
        return False
    return actual.result() == expected


class Estimates:
    def __init__(self, paths, roots, history):
        self.targets = {}
        for raw in paths:
            path = local_path(raw, estimate=True) if os.name == 'nt' else os.path.abspath(os.path.expanduser(raw))
            if (not any(within(path, root) for root in roots) or within(path, history)
                    or within(history, path)):
                raise ValueError('估算目标须在扫描范围内，且与历史目录分开：' + path)
            if any(within(path, p) or within(p, path) for p in self.targets):
                raise ValueError('估算目标重复或父子重叠：' + path)
            self.targets[coverage_path_key(path)] = dict(
                path=path, found=False, size_bytes=0, allocated=0, files=0,
                reason=None, metadata=_Metadata())

    def start(self, directory):
        self.current_dir = directory
        self.containing = None
        self.direct = {}
        here = coverage_path_key(directory)
        for path, row in self.targets.items():
            if within(here, path):
                row['found'] = True
                self.containing = row
            elif os.path.dirname(path) == here:
                self.direct[os.path.basename(path)] = row

    def directory(self, info):
        if self.containing is not None:
            metadata = self.containing['metadata']
            metadata.start(self.current_dir)
            metadata.directory(info)

    def issue(self, path):
        for target, row in self.targets.items():
            if within(path, target) or within(target, path):
                row['reason'] = '有遗漏、特殊文件或跳过的链接'
                row['metadata'].issue(path)

    def file(self, name, info):
        row = self.containing
        if row is None and self.direct:
            row = self.direct.get(os.path.normcase(name))
        if row is None:
            return
        row['found'] = True
        row['metadata'].file(name, info)
        row['files'] += 1
        row['size_bytes'] += info.st_size
        if info.st_nlink != 1:
            row['reason'] = '包含硬链接或共享关系未知'
        if not row['reason']:
            try:
                row['allocated'] += allocated_bytes(os.path.join(self.current_dir, name), info)
            except (OSError, AttributeError, ValueError, OverflowError):
                row['reason'] = '未能确认已分配空间'

    def result(self):
        items, known, unknown = [], 0, 0
        for target in self.targets.values():
            row = dict(target)
            metadata = row.pop('metadata')
            row['metadata_digest'] = metadata.result() if row['found'] else None
            if not row.pop('found'):
                row['size_bytes'] = row['files'] = None
                if not row['reason']:
                    row['reason'] = '未找到目标'
            allocated = row.pop('allocated')
            if row['reason']:
                unknown += 1
                row['estimated_bytes'] = None
            else:
                known += allocated
                row['estimated_bytes'] = allocated
            items.append(row)
        items.sort(key=lambda r: -(r['estimated_bytes'] or 0))
        return dict(items=items, unknown_count=unknown, known_bytes=known if len(items) > unknown else None,
                    estimated_bytes=known if items and not unknown else None)
