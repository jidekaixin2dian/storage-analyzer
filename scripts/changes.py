"""Merge two ordered inventories. Rankings are views of disjoint measurements."""
import heapq
import ntpath
import os

from inventory import path_key


class _Top:
    """Stable ties without keeping every directory or materializing both scans."""
    def __init__(self, limit):
        self.limit, self.heap, self.count = limit, [], 0

    def add(self, score, item):
        self.count += 1
        if len(self.heap) < self.limit:
            heapq.heappush(self.heap, (score, -self.count, item))
        elif score > self.heap[0][0]:
            heapq.heapreplace(self.heap, (score, -self.count, item))

    def rows(self):
        return [v for _, _, v in sorted(self.heap, reverse=True)]


def _pairs(previous, current):
    before = ((path_key(row.path), row) for row in previous)
    after = ((path_key(row.path), row) for row in current)
    a, b = next(before, None), next(after, None)
    while a or b:
        if not b or (a and a[0] < b[0]):
            yield a[0], a[1], None
            a = next(before, None)
        elif not a or b[0] < a[0]:
            yield b[0], None, b[1]
            b = next(after, None)
        else:
            yield b[0], a[1], b[1]
            a, b = next(before, None), next(after, None)


def _branch(path, direct):
    return dict(path=path, direct=direct, size_bytes=0, files=0,
                change_bytes=0, partial=False, comparable=True, driver=None,
                driver_bytes=0, largest_path=None, largest_bytes=0)


def summarize(roots, current, previous=None, elapsed=0, limit=50, focus=None):
    """Rank direct changes, plus an alternative first-level rollup.

    A failed directory listing invalidates its subtree on either side. A
    failed child stat invalidates the parent's direct measurement and that
    one child, but not known siblings. A changed link may turn an old
    independent file into a shared file without writing any new data.
    """
    comparing = previous is not None
    growth, decrease, unknown = _Top(limit), _Top(limit), _Top(12)
    occupancy, branches = _Top(5), _Top(12)
    root_keys = {path_key(root) for root in roots}
    focus_key = path_key(focus) if focus else None
    if focus_key and not any(focus_key[:len(root)] == root for root in root_keys):
        raise ValueError('下钻目录必须是历史中的扫描根或其子目录。')
    seen_roots, frames = set(), []
    gained = lost = 0
    branch = None

    def close_branch():
        if not branch:
            return
        if not branch.pop('comparable') or not comparing:
            branch['change_bytes'] = None
        if branch['size_bytes'] > 0:
            occupancy.add(branch['size_bytes'], branch)
        if branch['change_bytes'] is not None and branch['change_bytes'] > 0:
            branches.add(branch['change_bytes'], branch)

    for key, old, new in _pairs(previous if comparing else (), current):
        path = (new or old).path
        while frames and len(frames[-1][0]) >= len(key):
            frames.pop()
        direct = key in root_keys
        if direct:
            frames.clear()  # consecutive disjoint roots can have different depths
            if not new or (comparing and not old):
                raise ValueError('索引缺少扫描根目录')
            seen_roots.add(key)
        elif not frames or key[:-1] != frames[-1][0]:
            raise ValueError('索引缺少父目录')
        blocked = set()
        hidden = bool(frames and (frames[-1][1] or key[-1] in frames[-1][2]))
        incomplete = hidden
        for row in (old, new):
            if row:
                incomplete |= row.incomplete
                blocked.update(os.path.normcase(child) for child in row.blocked)
        frames.append((key, incomplete, blocked))
        # Filter after inheriting unreadable ancestors. A focused historical
        # view must not silently reclassify an inaccessible subtree as gone.
        if focus_key and key[:len(focus_key)] != focus_key:
            continue
        level = len(key) - len(focus_key) if focus_key else len(frames) - 1
        if focus_key and branch is None and level != 0:
            raise ValueError('索引缺少指定的下钻目录。')
        if level <= 1:
            close_branch()
            branch = _branch(path, level == 0)
        now, then = new.size if new else 0, old.size if old else 0
        branch['size_bytes'] += now
        branch['files'] += new.files if new else 0
        if new and (new.partial or new.incomplete):
            branch['partial'] = True
        if now > branch['largest_bytes']:
            branch.update(largest_path=path, largest_bytes=now)
        if not comparing:
            continue

        reason = None
        if incomplete or (old and old.partial) or (new and new.partial):
            reason = '读取不完整或上级目录未能核实'
        elif (old.blocked if old else []) != (new.blocked if new else []):
            reason = '跳过的路径发生变化'
        elif (old.shared if old else 0) != (new.shared if new else 0):
            reason = '硬链接共享量变化，无法单独归因'
        if reason:
            branch['comparable'] = False
            unknown.add(max(now, then), dict(path=path, reason=reason))
            continue

        delta = now - then
        if not delta:
            continue
        branch['change_bytes'] += delta
        if delta > branch['driver_bytes']:
            branch.update(driver=path, driver_bytes=delta)
        entry = dict(path=path, before_bytes=then, size_bytes=now, change_bytes=delta,
                     before_files=old.files if old else 0, files=new.files if new else 0,
                     kind='new' if not old else 'gone' if not new else 'changed',
                     per_day_bytes=round(delta * 86400 / elapsed) if elapsed >= 3600 else None)
        if delta > 0:
            growth.add(delta, entry)
            gained += delta
        else:
            decrease.add(-delta, entry)
            lost -= delta
    close_branch()
    if seen_roots != root_keys:
        raise ValueError('索引与声明的扫描范围不一致')
    if focus_key and branch is None:
        raise ValueError('两次记录中都没有这个目录，不能认定大小为零')
    return occupancy.rows(), dict(
        status=('first_scan' if not comparing else 'partial' if unknown.count else 'compared'),
        elapsed_seconds=elapsed if comparing else None,
        net_bytes=gained-lost if comparing and not unknown.count else None,
        known_delta_bytes=gained-lost if comparing else None,
        growth_bytes=gained if comparing else None, decrease_bytes=lost if comparing else None,
        growth_count=growth.count, decrease_count=decrease.count, branches_count=branches.count,
        growth=growth.rows(), decrease=decrease.rows(), branches=branches.rows(),
        uncertain_count=unknown.count, uncertain=unknown.rows())


def workspace_changes(current, previous):
    """Only compare like roles observed on both sides of bounded AI lists."""
    def identity(item):
        return (os.path.normcase(item['path']), item['tool'], item['category'])

    index = {identity(item): item for item in (previous or {}).get('items', [])}
    for row in current['items']:
        other = index.get(identity(row))
        row['change_bytes'] = None
        if (other and not row.get('partial') and not other.get('partial')
                and not row.get('shared_files') and not other.get('shared_files')):
            row['change_bytes'] = row['size_bytes'] - other['size_bytes']


def system_changes(current, previous):
    """Supplementary clues only. These products can overlap the main scan."""
    def observations(probe):
        result = {}
        devices = (probe or {}).get('devices', {})
        for item in (probe or {}).get('items', []):
            if (item.get('partial') or item.get('skipped_reparse')
                    or item.get('denied') or not item.get('present')):
                continue
            for row in (item.get('by_drive') or item.get('disks') or [item]):
                path = row.get('path') or ''
                device = devices.get(ntpath.splitdrive(path)[0].upper())
                size = row.get('size_bytes')
                if device and type(size) is int and size >= 0 and not row.get('partial'):
                    key = (item['id'], device, ntpath.normcase(path))
                    result[key] = dict(name=item['name'], path=path, size_bytes=size)
        return result

    prior = observations(previous)
    changes = []
    for key, row in observations(current).items():
        if key in prior:
            before = prior[key]['size_bytes']
            if row['size_bytes'] != before:
                changes.append(dict(row, before_bytes=before, change_bytes=row['size_bytes']-before))
    return sorted(changes, key=lambda r: -abs(r['change_bytes']))
