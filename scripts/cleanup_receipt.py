"""Observe free space around an authorized batch. Never perform an action.

There is deliberately no "bytes released" total. Other writers, delayed frees,
hard links and Trash can all change the relationship between the two readings
and the operation. Results are per target, observations per device.
"""
import datetime
import json
import os
import secrets
import shutil
import stat
import tempfile


VERSION = 1


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _device(parent):
    info = os.stat(parent, follow_symlinks=False)
    if (not stat.S_ISDIR(info.st_mode) or not info.st_dev
            or getattr(info, 'st_file_attributes', 0) & 0x400):
        raise OSError('cannot identify the local volume')
    return info.st_dev


def _anchor(path, home):
    """Find a surviving parent without probing above the validated HOME."""
    parent = os.path.dirname(path)
    while True:
        try:
            return parent, _device(parent)
        except FileNotFoundError:
            if parent == home or os.path.dirname(parent) == parent:
                raise
            parent = os.path.dirname(parent)


def _read(parent, row, phase):
    try:
        if _device(parent) != row['device']:
            raise OSError('volume changed')
        free = shutil.disk_usage(parent)[2]
        if type(free) is not int or free < 0:
            raise ValueError('invalid capacity')
        row[phase + '_free_bytes'] = free
    except Exception:
        # Capacity errors must never turn an authorized operation into a retry.
        row['error'] = '无法确认同一卷的前后可用空间。'


class Measurement:
    """One pre/post pair per volume, even when many targets share a disk."""

    def __init__(self, checked, home):
        self.started_at = _now()
        self.volumes = {}
        self.targets = {}
        for path, resolved in checked:
            try:
                parent, device = _anchor(resolved, home)
            except Exception:
                parent, device = None, None
            self.targets[path] = (resolved, device)
            if device in self.volumes:
                continue
            name = '卷未知'
            if parent:
                drive = os.path.splitdrive(parent)[0]
                name = drive + os.sep if drive else '卷 %s' % device
            row = {'name': name, 'device': device, 'before_free_bytes': None,
                   'after_free_bytes': None, 'free_delta_bytes': None}
            if parent:
                _read(parent, row, 'before')
            else:
                row['error'] = '无法识别目标所在卷。'
            self.volumes[device] = (parent, row)

    def finish(self):
        rows = []
        for parent, row in self.volumes.values():
            if parent:
                _read(parent, row, 'after')
                before, after = row['before_free_bytes'], row['after_free_bytes']
                if before is not None and after is not None:
                    row['free_delta_bytes'] = after - before
            rows.append(row)
        return rows

    def receipt(self, snapshot_id, mode, payload):
        volumes = self.finish()
        # Only persist the exact target, its device and its outcome. Raw OS
        # errors, request headers, tokens and the analysis stay out of the log.
        results = []
        for entry in payload['results']:
            resolved, device = self.targets[entry['path']]
            results.append({'path': resolved, 'status': entry['status'], 'device': device})
        status = payload['status']
        if all(r['status'] == 'already_missing' for r in results):
            status = 'already_missing'
        return {'version': VERSION, 'id': secrets.token_hex(16),
                'snapshot_id': snapshot_id if isinstance(snapshot_id, str) else None,
                'started_at': self.started_at, 'finished_at': _now(),
                'mode': mode, 'status': status, 'results': results, 'volumes': volumes}


def save(directory, receipt):
    """Publish a complete new receipt, even when free space is running out."""
    directory = os.fspath(directory)
    if os.path.realpath(directory) != directory:
        raise OSError('receipt directory changed')
    name = 'receipt-%s.json' % receipt['id']
    destination = os.path.join(directory, name)
    staged = tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', errors='backslashreplace',
                                         dir=directory, prefix='.receipt-', delete=False)
    try:
        with staged:
            json.dump(receipt, staged, ensure_ascii=False, indent=2)
            staged.write('\n')
        # Windows rename is exclusive. POSIX rename would replace a prior file.
        if os.name == 'nt':
            os.rename(staged.name, destination)
        else:
            os.link(staged.name, destination)
    finally:
        try:
            os.unlink(staged.name)
        except FileNotFoundError:
            pass
    return name
