"""Read receipt evidence, never replay an action or import a permission."""
import json
import os
import re
import stat
from datetime import datetime
from pathlib import Path

from inventory import link, local_path, within
from scan_windows_full import api_path

OUTCOMES = ('completed', 'already_missing', 'cancelled', 'failed', 'not_attempted')


def volume_changes(disks, before):
    """Compare raw readings on the same device only, never rounded text."""
    prior = {r['device']: r for r in before if r.get('device')}
    results = []
    for disk in disks:
        old = prior.get(disk.get('device'), {})
        previous, current = old.get('free_bytes'), disk.get('free_bytes')
        delta = None
        if (type(previous) is int and type(current) is int
                and not old.get('capacity_error') and not disk.get('capacity_error')):
            delta = current - previous
        results.append(dict(name=disk['name'], before_free_bytes=previous,
                            after_free_bytes=current, free_delta_bytes=delta))
    return results


def _time(value):
    date = datetime.fromisoformat(value)
    if not date.tzinfo:
        raise ValueError()
    return date.timestamp()


def _read(path, baseline, when):
    """Whitelist fields before storing any user-provided receipt in a report."""
    file = Path(path)
    info = file.lstat()
    if link(info) or not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024**2:
        raise ValueError()
    raw = json.loads(file.read_text(encoding='utf-8'))
    if (not baseline or not isinstance(raw, dict) or type(raw['version']) is not int
            or raw['version'] != 1 or raw['snapshot_id'] != baseline['snapshot_id']
            or raw['mode'] not in ('rm', 'trash') or not re.fullmatch('[0-9a-f]{32}', raw['id'])
            or raw['status'] not in ('completed', 'partial', 'already_missing', 'cancelled', 'failed')
            or not (_time(baseline['generated_at']) <= _time(raw['started_at'])
                    <= _time(raw['finished_at']) <= when)
            or not isinstance(raw['results'], list) or not raw['results']
            or not isinstance(raw['volumes'], list)):
        raise ValueError()
    receipt = {k: raw[k] for k in ('id', 'mode', 'started_at', 'finished_at', 'status', 'snapshot_id')}
    results, devices = [], set()
    estimates = {os.path.normcase(item['path']): item
                 for item in baseline.get('reclaim', {}).get('items', [])}
    for entry in raw['results']:
        if not isinstance(entry, dict):
            raise ValueError()
        target = entry['path']
        if (not isinstance(target, str) or not os.path.isabs(target) or '\0' in target
                or os.path.normpath(target) != target or entry['status'] not in OUTCOMES):
            raise ValueError()
        device = entry.get('device')
        if device is not None and type(device) is not int:
            raise ValueError()
        devices.add(device)
        estimate = estimates.get(os.path.normcase(target), {})
        results.append(dict(path=target, status=entry['status'], device=device,
                            estimated_bytes=estimate.get('estimated_bytes'),
                            prior_size_bytes=estimate.get('size_bytes')))
    volumes = []
    for volume in raw['volumes']:
        if not isinstance(volume, dict):
            raise ValueError()
        device = volume.get('device')
        if ((device is not None and type(device) is not int)
                or device not in devices or not isinstance(volume['name'], str)):
            raise ValueError()
        devices.remove(device)
        a, b = volume['before_free_bytes'], volume['after_free_bytes']
        if any(n is not None and (type(n) is not int or n < 0) for n in (a, b)):
            raise ValueError()
        # Derive the measured difference; never trust a supplied saving.
        delta = b-a if device and a is not None and b is not None else None
        volumes.append(dict(name=volume['name'], before_free_bytes=a, after_free_bytes=b,
                            free_delta_bytes=delta))
    receipt.update(results=results, volumes=volumes)
    return receipt


def _presence(target, roots, history):
    """Only lstat targets inside the current scope with no linked ancestors."""
    if within(target, history) or not any(within(target, root) for root in roots):
        return 'outside'
    try:
        local_path(os.path.dirname(target))
        info = os.stat(api_path(target), follow_symlinks=False)
        return 'unknown' if link(info) else 'present'
    except FileNotFoundError:
        return 'absent'
    except (OSError, ValueError):
        return 'unknown'


def reconcile(paths, manual, baseline, when, roots, history, prior=None):
    receipts, warnings, seen = [], [], set()
    source = 'manual' if manual else None
    if paths:
        source = 'receipt'
        for path in paths:
            try:
                item = _read(path, baseline, when)
            except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
                warnings.append('回执无法读取、时间不符或与基准扫描不匹配，未用于复核。')
                continue
            if item['id'] in seen:
                warnings.append('重复回执已忽略。')
                continue
            receipts.append(item)
            seen.add(item['id'])
    elif not manual and baseline and baseline['cleanup']['checkpoint']:
        source = 'baseline'
        receipts = [r for r in baseline['cleanup']['receipts'] if not r.get('previously_covered')]
    checkpoint = manual and not paths
    cutoff, imported = prior or (None, set())
    old_count = 0
    for receipt in receipts:
        for entry in receipt['results']:
            entry['current'] = _presence(entry['path'], roots, history)
        if source != 'receipt':
            continue
        if (receipt['id'] in imported or
                (cutoff is not None and _time(receipt['finished_at']) <= cutoff)):
            receipt['previously_covered'] = True
            old_count += 1
        elif any(e['status'] == 'completed' and e['current'] != 'outside' for e in receipt['results']):
            checkpoint = True
    if old_count:
        warnings.append('%d 份回执已处理或早于已有清理后记录，仅供复核，不重设基准。' % old_count)
    return dict(source=source, checkpoint=checkpoint, receipts=receipts, warnings=warnings)
