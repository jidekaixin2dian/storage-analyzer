#!/usr/bin/env python3
"""Track storage locally. One read-only scan, one new run folder, no actions.

Examples:
    python scripts/analyze.py --history D:/DiskHistory --root D:/Projects
    python scripts/analyze.py --history D:/DiskHistory --root D:/Projects --compare cleanup
    python scripts/analyze.py --history D:/DiskHistory --list
"""
import argparse
import json
import os
import platform
import re
import sys
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path

import history
import scan
from ai_workspace import WorkspaceInventory
from changes import summarize, system_changes, workspace_changes
from inventory import BASIS, collect_inventory, local_path, read_rows, select_roots, within
from reclaim import Estimates
from report_html import render_report
from review import reconcile, volume_changes
from scan_windows_full import api_path, coverage_path_key, disjoint_roots, fixed_drives, watch_paths

TEMPLATE = Path(__file__).resolve().parents[1] / 'assets' / 'report_template.html'


def options(argv):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--history', required=True, help='本地历史目录，每次新建一份记录')
    read = parser.add_mutually_exclusive_group()
    read.add_argument('--list', action='store_true', help='只列历史，不扫描')
    read.add_argument('--inspect', metavar='ID', help='用已有扫描 ID 或 latest 重算，不访问原目录')
    parser.add_argument('--focus', metavar='DIR', help='仅在 --inspect 时，按完整目录路径下钻')
    parser.add_argument('--root', action='append', default=[], help='只扫描指定目录，可重复')
    parser.add_argument('--ai-root', action='append', default=[], help='指定 AI 项目或集合目录，同时纳入扫描，可重复')
    parser.add_argument('--all-drives', action='store_true', help='Windows 本地固定盘')
    parser.add_argument('--no-system-probe', action='store_true', help='跳过 Windows 系统专项探测')
    parser.add_argument('--no-capacity', action='store_true', help='不读取卷容量，适用于隔离演示')
    parser.add_argument('--compare', default='previous', metavar='BASE',
                        help='previous、cleanup、7d 等天数，或 --list 中的扫描 ID')
    review = parser.add_mutually_exclusive_group()
    review.add_argument('--after-cleanup', action='store_true', help='把这次扫描标为清理后基准，不执行清理')
    review.add_argument('--receipt', action='append', default=[], help='复核基于所选基准的本地操作回执，可重复')
    parser.add_argument('--estimate', action='append', default=[], help='只估算指定文件或目录的数据块，不授予操作权限')
    parser.add_argument('--progress', action='store_true', help='向 stderr 输出进度')
    args = parser.parse_args(argv)
    if args.list or args.inspect is not None:
        if (args.root or args.ai_root or args.all_drives or args.estimate or args.receipt
                or args.after_cleanup or args.no_capacity or args.no_system_probe or args.progress):
            parser.error('读取历史不能与扫描、估算或复核选项混用')
    if args.inspect is not None and args.inspect != 'latest' and not history.ID.fullmatch(args.inspect):
        parser.error('--inspect 需要 latest 或有效扫描 ID')
    if args.focus is not None and (not args.inspect or not os.path.isabs(args.focus)):
        parser.error('--focus 需要 --inspect 和历史中的完整目录路径')
    if args.all_drives and (args.root or args.ai_root):
        parser.error('--all-drives 与指定目录互斥')
    if (args.compare not in ('previous', 'cleanup') and not history.ID.fullmatch(args.compare)
            and not re.fullmatch(r'[1-9]\d{0,3}d', args.compare)):
        parser.error('--compare 需要 previous、cleanup、天数（如 7d）或有效扫描 ID')
    return args


def _targets(args):
    """A selected root never falls back to a host scan, probe or drive list."""
    if args.root or args.ai_root or args.all_drives:
        if args.all_drives and sys.platform != 'win32':
            raise ValueError('--all-drives 仅支持 Windows')
        requested = fixed_drives() if args.all_drives else args.root + args.ai_root
        valid, omitted = {}, []
        for path in dict.fromkeys(requested):
            try:
                valid[path] = local_path(path)
            except OSError as exc:
                omitted.append({'path': path, 'error': str(exc)})
        if not valid:
            raise ValueError('没有可读取的扫描目录。' + (omitted[0]['error'] if omitted else ''))
        roots = disjoint_roots(valid.values())
        ai_roots = sorted({valid[p] for p in args.ai_root if p in valid})
        if not args.all_drives:
            watches = {'root_%d' % (i+1): p for i, p in enumerate(roots)}
            return 'selected_roots', roots, watches, omitted, ai_roots
        watches = {k: p for k, p in watch_paths(roots).items() if any(within(p, r) for r in roots)}
        return 'all_local_fixed_volumes', roots, watches, omitted, ai_roots
    if sys.platform == 'win32':
        watches = watch_paths([])
        primary = watches['user_profile']
        optional = [watches[k] for k in ('appdata_local', 'appdata_roaming', 'temp',
                                          'program_files', 'program_files_x86')]
        optional.append(os.path.join(os.environ.get('SystemDrive', 'C:') + '\\', '$Recycle.Bin'))
        mode = 'windows_hotspots'
    elif sys.platform == 'darwin':
        watches = {k: p for k, p, _ in scan.MAC_TARGETS if p}
        primary, optional = watches['home'], [watches['applications']]
        mode = 'macos_hotspots'
    else:
        raise ValueError('本机自动扫描仅支持 Windows 和 macOS。可用 --root 指定隔离目录。')
    roots, omitted = select_roots([primary]), []
    for path in disjoint_roots(optional):
        if any(within(path, root) for root in roots):
            continue
        try:
            roots.append(local_path(path))
        except FileNotFoundError:
            continue
        except (OSError, ValueError) as exc:
            omitted.append({'path': path, 'error': str(exc)})
    roots = disjoint_roots(roots)
    watches = {k: p for k, p in watches.items() if any(within(p, root) for root in roots)}
    return mode, roots, watches, omitted, []


def _system(roots, devices, no_capacity):
    disks, seen = [], set()
    for path, device in zip(roots, devices):
        if device and device in seen:
            continue
        seen.add(device)
        if no_capacity:
            disk = dict(total='?', used='?', free='?', capacity_error='本次未测量容量')
        else:
            disk = scan.drive_capacity(path)
        drive = os.path.splitdrive(path)[0]
        disk.update(name=drive + os.sep if drive else '卷 %s' % device, device=device)
        disks.append(disk)
    main = next((disk for disk in disks if disk['name'] == os.environ.get('SystemDrive', 'C:') + '\\'),
                disks[0])
    return dict(os='macOS' if sys.platform == 'darwin' else platform.system(),
                disk_name=main['name'], disk_total=main['total'], disk_used=main['used'],
                disk_free=main['free'], disks=disks)


def _progress(row):
    print(json.dumps({'scan_progress': row}), file=sys.stderr, flush=True)


def _size(value):
    units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB']
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return ('%.2f' % value).rstrip('0').rstrip('.') + ' ' + unit
        value /= 1024


def _ranking(rows):
    result = []
    for i, row in enumerate(rows):
        path = row['path']
        name = os.path.basename(path) or path
        note = '有读取遗漏，仅列已读部分' if row['partial'] else '未计入共享硬链接'
        if not row['direct'] and row['largest_path'] and row['largest_path'] != path:
            note += '。主要来自 %s 的直接文件' % os.path.relpath(row['largest_path'], path)
        result.append(dict(rank=i+1, size=_size(row['size_bytes']), name=name, note=note,
                           type='本层文件' if row['direct'] else '含子目录', **row))
    return result


def _summary(data):
    changes = data['changes']
    priorities = []
    if changes['growth']:
        item = changes['growth'][0]
        insight = '%s 里的直接文件增长最多，增加 %s。' % (item['path'], _size(item['change_bytes']))
    elif changes['status'] == 'first_scan':
        if data['top5']:
            item = data['top5'][0]
            label = '本层文件' if item['direct'] else '及其子目录'
            insight = '首次扫描，已读部分中“%s”%s占用最多，共 %s。' % (
                item['name'], label, item['size'])
        else:
            insight = '首次记录了这个范围，尚无可单独归属的文件体量。'
    elif changes['status'] == 'unavailable':
        insight = '没有找到可比的基准，先看当前占用。'
    else:
        insight = '可比目录的直接文件没有净增长。'
    if changes['status'] == 'partial' or not data['measurements']['complete']:
        priorities.append('存在不可比或未读内容，先查看遗漏，再判断空间是否真的减少。')
    returned = [entry for receipt in data['cleanup']['receipts'] for entry in receipt['results']
                if entry['status'] == 'completed' and entry['current'] == 'present']
    estimates = data['reclaim']['items']
    repeated = {os.path.normcase(item['path']) for item in returned}
    if returned:
        label = os.path.basename(returned[0]['path'])
        if len(returned) > 1:
            label += ' 等 %d 个位置' % len(returned)
        estimate = next((item['estimated_bytes'] for item in estimates
                         if os.path.normcase(item['path']) in repeated), None)
        detail = '，本次估算 %s' % _size(estimate) if estimate and len(returned) == 1 else ''
        priorities.append('%s 已有同名目标%s。先查哪个任务在生成它，避免反复清理。' % (label, detail))
    # Compare direction only. These quantities have different measurement
    # bases; subtracting the two would manufacture a spurious "missing" size.
    losses = [v for v in changes['volumes'] if (v['free_delta_bytes'] or 0) < 0]
    if losses and changes['net_bytes'] is not None and changes['net_bytes'] <= 0:
        loss = min(losses, key=lambda v: v['free_delta_bytes'])
        priorities.append('范围内的目录合计没有净增长，但 %s 可用空间减少 %s。请检查该卷其他目录、回收站和系统项。' %
                          (loss['name'], _size(-loss['free_delta_bytes'])))
    growing = next((row for row in changes['system'] if row['change_bytes'] > 0), None)
    if growing:
        priorities.append('系统探测中，%s 增加 %s。它可能已包含在扫描范围内，请勿手动删除。' %
                          (growing['name'], _size(growing['change_bytes'])))
    workspaces = data['workspaces']['items']
    leading = None
    if changes['growth']:
        path = changes['growth'][0]['path']
        matches = [row for row in workspaces if (row.get('change_bytes') or 0) > 0
                   and within(path, row['path'])]
        if matches:
            leading = max(matches, key=lambda row: (len(row['path']), row['change_bytes']))
            priorities.append('%s 的%s也在增长。%s' %
                              (leading['tool'], leading['name'], leading['next_step']))
    for row in estimates:
        if row['estimated_bytes'] and os.path.normcase(row['path']) not in repeated:
            priorities.append('先核对 %s 能否重新生成。彻底移除预计可释放 %s。' %
                              (os.path.basename(row['path']) or row['path'], _size(row['estimated_bytes'])))
            break
    for decision in ('review', 'archive'):
        target = next((item for item in workspaces if item is not leading and item['decision'] == decision), None)
        if target:
            priorities.append('%s 的%s占 %s。%s' %
                              (target['tool'], target['name'], _size(target['size_bytes']), target['next_step']))
    if not priorities and data['top5']:
        priorities.append('先看“%s”的用途。未核实来源前，保留原件。' % data['top5'][0]['name'])
    return {'overview': insight, 'priority': priorities[:3]}


def _compare(scan_data, current_index, baseline, index, when, selector, notes, focus=None):
    roots = scan_data['scope']['roots']
    elapsed = when - datetime.fromisoformat(baseline['generated_at']).timestamp() if baseline else 0
    try:
        top, changes = summarize(roots, read_rows(current_index),
                                 read_rows(index) if index else None, elapsed, focus=focus)
    except (OSError, ValueError, TypeError, EOFError, zlib.error):
        if not baseline or focus:
            raise
        # Verify the new stream independently. A broken current scan never commits.
        top, changes = summarize(roots, read_rows(current_index))
        notes.append('基准索引不完整，本次只展示当前占用。')
        baseline = None
    if not baseline and notes:
        changes['status'] = 'unavailable'
    if baseline and not focus and (
            baseline['coverage'].get('omitted_roots') or scan_data['coverage'].get('omitted_roots')):
        changes.update(status='partial', net_bytes=None)
    changes['baseline'] = ({k: baseline[k] for k in ('snapshot_id', 'generated_at')}
                           if baseline else None)
    changes['selector'] = selector
    changes['warnings'] = notes
    if not focus:
        changes['system'] = system_changes(scan_data.get('system_space'), (baseline or {}).get('system_space'))
        changes['volumes'] = volume_changes(scan_data['system']['disks'],
                                            baseline['system']['disks'] if baseline else [])
        workspace_changes(scan_data['workspaces'], baseline['workspaces'] if baseline else None)
    return _ranking(top), changes, baseline


def inspect_saved(args, store):
    catalog = history.list_scans(store)
    records, _ = catalog
    selected = next((r for r in records if args.inspect in ('latest', r['snapshot_id'])), None)
    if not selected:
        raise ValueError('找不到指定的历史记录')
    current, index = history.load(store, selected)
    scope = current['scope']
    when = datetime.fromisoformat(current['generated_at']).timestamp()
    old, other, _, notes = history.choose(store, scope, when, args.compare, catalog)
    focus = os.path.normpath(args.focus) if args.focus else None
    top, changes, _ = _compare(current, index, old, other, when, args.compare, notes, focus)
    result = dict(snapshot_id=selected['snapshot_id'], generated_at=current['generated_at'],
                  focus=focus, top5=top, changes=changes)
    if not focus:
        # No live receipt target checks: these observations belong to the
        # chosen run, independent of the newly selected comparison interval.
        result.update(scope=scope, measurements=current['measurements'],
                      workspaces=current['workspaces'], reclaim=current['reclaim'],
                      recorded_cleanup=current['cleanup'])
    return result


def capture(args, store, *, synthetic=False):
    started = time.monotonic()
    mode, roots, watches, omitted, ai_roots = _targets(args)
    if any(within(root, store) for root in roots):
        raise ValueError('扫描目录不能位于历史目录内')
    devices = [os.stat(api_path(p), follow_symlinks=False).st_dev for p in roots]
    scope = dict(platform=sys.platform, mode=mode, basis=BASIS,
                 roots=list(map(coverage_path_key, roots)), devices=devices,
                 ai_roots=sorted(set(map(coverage_path_key, ai_roots))),
                 excluded=[coverage_path_key(store)] if any(within(store, p) for p in roots) else [])
    estimates = Estimates(args.estimate, roots, store)
    when = time.time()
    catalog = history.list_scans(store)
    baseline, index, timeline, notes = history.choose(store, scope, when, args.compare, catalog)
    prior = history.cleanup_context(catalog[0], scope, when) if args.receipt else None
    snapshot = history.new_id(when)
    folder = store / snapshot
    folder.mkdir(mode=0o700, parents=True, exist_ok=False)
    workspace = WorkspaceInventory(ai_roots, now=when, scan_roots=roots,
                                   codex_home=os.environ.get('CODEX_HOME'))
    scan_data = collect_inventory(roots, watches, folder / history.INDEX, store, workspace,
                                  _progress if args.progress else None, estimates if args.estimate else None)
    if synthetic:
        scan_data['demo'] = True
    if omitted:
        scan_data['coverage'].update(omitted_roots=omitted, status='partial')
        scan_data['measurements']['complete'] = False
    scan_data.update(snapshot_id=snapshot, scope=scope, scan_scope=mode,
                     generated_at=datetime.fromtimestamp(when, timezone.utc).isoformat(timespec='microseconds'),
                     system=_system(roots, devices, args.no_capacity), reclaim=estimates.result())
    disks = {d['device']: d['name'] for d in scan_data['system']['disks'] if d.get('device')}
    for row, device in zip(scan_data['coverage']['volumes'], devices):
        row['disk_name'] = disks.get(device)
    if sys.platform == 'win32' and mode != 'selected_roots' and not args.no_system_probe:
        try:
            from probe_system import collect
            scan_data['system_space'] = collect()
            fixed = {}
            for drive in fixed_drives():
                try:
                    fixed[os.path.splitdrive(drive)[0].upper()] = os.stat(drive).st_dev
                except OSError:
                    continue
            scan_data['system_space']['devices'] = fixed
        except Exception as exc:
            scan_data['system_space'] = {'items': [], 'error': str(exc), 'elevated': False}
    scan_data['scan_seconds'] = round(time.monotonic() - started, 2)
    top, changes, baseline = _compare(scan_data, folder / history.INDEX, baseline, index,
                                      when, args.compare, notes)
    scan_data['cleanup'] = reconcile(args.receipt, args.after_cleanup, baseline, when, roots, store, prior)
    history.write_json(folder / 'scan.json', scan_data)
    analysis = {k: v for k, v in scan_data.items() if k != 'groups'}
    current = dict(snapshot_id=snapshot, generated_at=scan_data['generated_at'],
                   unique_bytes=scan_data['measurements']['unique_bytes'],
                   complete=scan_data['measurements']['complete'], checkpoint=scan_data['cleanup']['checkpoint'])
    timeline.reverse()
    analysis.update(top5=top, changes=changes, timeline=timeline + [current])
    analysis['summary'] = _summary(analysis)
    history.write_json(folder / 'analysis.json', analysis)
    html = render_report(TEMPLATE.read_text(encoding='utf-8'), analysis)
    with open(folder / 'report.html', 'x', encoding='utf-8') as stream:
        stream.write(html)
    history.commit(folder, scan_data, scope)
    return dict(snapshot_id=snapshot, status=changes['status'], summary=analysis['summary'],
                warnings=notes + scan_data['cleanup']['warnings'],
                scan=str(folder / 'scan.json'), analysis=str(folder / 'analysis.json'),
                report=str(folder / 'report.html'))


def main(argv=None):
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
    args = options(argv)
    try:
        store = Path(local_path(args.history, allow_missing=True))
        if args.list:
            records, invalid = history.list_scans(store)
            result = dict(scans=[dict(history.point(r), scope=r['scope']) for r in records],
                          invalid=invalid)
        elif args.inspect:
            result = inspect_saved(args, store)
        else:
            result = capture(args, store)
    except (OSError, ValueError, EOFError, zlib.error) as exc:
        print(json.dumps({'error': str(exc)}, ensure_ascii=False), file=sys.stderr)
        raise SystemExit(2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
