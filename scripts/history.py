"""Local append-only runs. The manifest is written last and commits a run."""
import hashlib
import json
import os
import re
import secrets
import stat
from datetime import datetime, timezone
from pathlib import Path

from inventory import BASIS, link

INDEX = 'inventory.jsonl.gz'
FORMAT = 1
ID = re.compile(r'scan-\d{8}T\d{12}Z-[a-f0-9]{8}')


def new_id(timestamp):
    stamp = datetime.fromtimestamp(timestamp, timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    return 'scan-' + stamp + '-' + secrets.token_hex(4)


def write_json(path, data):
    with open(path, 'x', encoding='utf-8', errors='backslashreplace') as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write('\n')


def _regular(path):
    info = os.lstat(path)
    if link(info) or not stat.S_ISREG(info.st_mode):
        raise ValueError('历史文件必须是本地普通文件')
    return path


def _digest(path):
    digest = hashlib.sha256()
    with open(_regular(path), 'rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def commit(folder, scan, scope):
    data = {
        'version': FORMAT, 'basis': BASIS, 'scope': scope,
        'snapshot_id': scan['snapshot_id'], 'generated_at': scan['generated_at'],
        'checkpoint': scan['cleanup']['checkpoint'],
        'receipt_ids': [r['id'] for r in scan['cleanup']['receipts']
                        if scan['cleanup']['checkpoint'] and not r.get('previously_covered')],
        'unique_bytes': scan['measurements']['unique_bytes'],
        'complete': scan['measurements']['complete'],
        'index_digest': _digest(folder / INDEX),
        'scan_digest': _digest(folder / 'scan.json'),
    }
    write_json(folder / 'manifest.json', data)
    return data


def list_scans(history):
    records, invalid = [], 0
    if not history.exists():
        return records, invalid
    with os.scandir(history) as entries:
        for entry in entries:
            if not ID.fullmatch(entry.name):
                continue
            try:
                info = entry.stat(follow_symlinks=False)
                if link(info) or not stat.S_ISDIR(info.st_mode):
                    raise ValueError()
                manifest = _regular(Path(entry.path) / 'manifest.json')
                _regular(Path(entry.path) / 'scan.json')
                _regular(Path(entry.path) / INDEX)
                data = json.loads(manifest.read_text(encoding='utf-8'))
                if not isinstance(data, dict):
                    raise ValueError()
                timestamp = datetime.fromisoformat(data.get('generated_at', ''))
                if (type(data.get('version')) is not int
                        or data.get('version') != FORMAT
                        or data.get('basis') != BASIS or data.get('snapshot_id') != entry.name
                        or not isinstance(data.get('scope'), dict)
                        or type(data.get('checkpoint')) is not bool
                        or not isinstance(data.get('receipt_ids', []), list)
                        or any(not isinstance(i, str) for i in data.get('receipt_ids', []))
                        or type(data.get('complete')) is not bool
                        or type(data.get('unique_bytes')) is not int
                        or data['unique_bytes'] < 0
                        or not all(isinstance(data.get(k), str)
                                   for k in ('scan_digest', 'index_digest', 'generated_at'))
                        or timestamp.tzinfo != timezone.utc
                        or timestamp.strftime('%Y%m%dT%H%M%S%fZ') != entry.name.split('-')[1]):
                    raise ValueError()
                records.append(data)
            except (OSError, TypeError, ValueError, OverflowError, RecursionError):
                invalid += 1
    return sorted(records, key=lambda d: d['generated_at'], reverse=True), invalid


def point(record):
    return {k: record[k] for k in ('snapshot_id', 'generated_at', 'checkpoint',
                                   'unique_bytes', 'complete')}


def load(history, record):
    folder = history / record['snapshot_id']
    index = folder / INDEX
    data = folder / 'scan.json'
    if _digest(data) != record['scan_digest'] or _digest(index) != record['index_digest']:
        raise ValueError('历史文件校验失败')
    scan = json.loads(data.read_text(encoding='utf-8'))
    try:
        valid = (scan['snapshot_id'] == record['snapshot_id'] and scan['generated_at'] == record['generated_at']
                 and scan['measurements']['unique_bytes'] == record['unique_bytes']
                 and scan['measurements']['complete'] == record['complete']
                 and scan['cleanup']['checkpoint'] == record['checkpoint']
                 and isinstance(scan['cleanup']['receipts'], list)
                 and isinstance(scan['reclaim']['items'], list)
                 and scan['scope'] == record['scope'] and isinstance(scan['scope']['roots'], list)
                 and all(isinstance(p, str) and os.path.isabs(p) for p in scan['scope']['roots'])
                 and isinstance(scan['system']['disks'], list) and isinstance(scan['coverage'], dict)
                 and isinstance(scan['workspaces']['items'], list))
    except (KeyError, TypeError):
        valid = False
    if not valid:
        raise ValueError('历史摘要与原扫描不一致')
    return scan, index


def cleanup_context(records, scope, when):
    """A checkpoint already reflects actions completed before its scan.

    Do not move it forward on replay, even if an old receipt has a new name.
    IDs additionally protect against resubmission with a changed timestamp.
    """
    latest, seen = None, set()
    for record in records:
        if not record['checkpoint'] or record['scope'] != scope:
            continue
        stamp = datetime.fromisoformat(record['generated_at']).timestamp()
        if stamp < when:
            seen.update(record.get('receipt_ids', []))
            latest = stamp if latest is None else max(stamp, latest)
    return latest, seen


def choose(history, scope, when, selector, catalog=None):
    """Return one compatible scan, its stream, recent points and explicit gaps."""
    records, invalid = list_scans(history) if catalog is None else catalog
    notes = []
    if invalid:
        notes.append('有 %d 份历史记录未写完、格式不兼容或无法读取。' % invalid)
    compatible = [r for r in records if r['scope'] == scope and
                  datetime.fromisoformat(r['generated_at']).timestamp() < when]
    timeline = [point(r) for r in compatible[:11]]
    candidates = compatible
    if selector == 'cleanup':
        candidates = [r for r in compatible if r['checkpoint']]
    elif selector.endswith('d') and selector[:-1].isdigit():
        target = when - int(selector[:-1]) * 86400
        candidates = [r for r in compatible
                      if datetime.fromisoformat(r['generated_at']).timestamp() <= target]
    elif selector != 'previous':
        candidates = [r for r in compatible if r['snapshot_id'] == selector]

    for candidate in candidates:
        try:
            scan, index = load(history, candidate)
            return scan, index, timeline, notes
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            notes.append('历史 %s 无法校验，已跳过。' % candidate['snapshot_id'])
            timeline = [p for p in timeline if p['snapshot_id'] != candidate['snapshot_id']]
    if selector == 'cleanup':
        notes.append('没有同范围的清理后记录。清理完成后，请用 --after-cleanup 或操作回执记录一次复扫。')
    elif selector != 'previous':
        notes.append('指定基准不存在、时间不符，或与本次目录、设备和计量方式不一致。')
    elif records and not compatible:
        notes.append('没有同范围、更早的记录。不同目录、设备或计量方式不能直接相减。')
    return None, None, timeline, notes
