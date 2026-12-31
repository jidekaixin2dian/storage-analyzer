"""Five controlled scans, an isolated HTTP deletion and a portable sample.

No host inventory, elevation, OS Trash or real capacity readings. Only the
file created by this fixture can be removed; never reuse a destination.
"""
import argparse
import json
import os
import sys
import threading
import urllib.request
from contextlib import ExitStack
from datetime import datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import analyze
import server
from history import write_json
from report_html import render_report

MB = 1024**2


def _date(day):
    return datetime.fromisoformat('2026-' + day + 'T08:00:00+00:00')


def _write(path, megabytes, date='10-01'):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('wb') as stream:
        for _ in range(megabytes):
            stream.write(b'x' * MB)
    t = _date(date).timestamp()
    os.utime(path, (t, t))


def _usage(free):
    return 256 * MB, (256 - free) * MB, free * MB


def _cleanup(dest, root, original, target):
    """Use the same guarded POST and receipt writer as the report service."""
    if target != root / '工具缓存' / 'render.tmp' or target.is_symlink():
        raise ValueError('仅限本次合成清理目标')
    reviewed = dict(original, green=[dict(name='合成预览缓存', path=str(target),
                                         evidence='本演示生成的可再生样本', trash_paths=[str(target)])])
    source = dest / 'reviewed.json'
    write_json(source, reviewed)
    receipts = dest / 'receipts'
    receipts.mkdir()
    with ExitStack() as stack:
        for key in ('DATA', 'TPL', 'DATA_SOURCE', 'DATA_MTIME', 'DATA_DIGEST',
                    'RM_ALLOW', 'TRASH_ALLOW', 'OPEN_ALLOW', 'TARGET_STATES'):
            stack.enter_context(patch.object(server, key, getattr(server, key)))
        stack.enter_context(patch.object(server, 'HOME', str(root)))
        stack.enter_context(patch.object(server, 'RECEIPT_DIR', str(receipts)))
        stack.enter_context(patch('cleanup_receipt.shutil.disk_usage', side_effect=[_usage(44), _usage(50)]))
        stack.enter_context(patch('cleanup_receipt._now', side_effect=[
            '2026-12-08T09:00:00+00:00', '2026-12-08T09:00:03+00:00']))
        server.load(source)
        with ThreadingHTTPServer(('127.0.0.1', 0), server.Handler) as http:
            thread = threading.Thread(target=http.serve_forever, kwargs={'poll_interval': 0.02}, daemon=True)
            thread.start()
            try:
                payload = dict(token=server.TOKEN, mode='rm', paths=[str(target)])
                request = urllib.request.Request('http://127.0.0.1:%d/action' % http.server_port,
                                                 json.dumps(payload).encode('utf-8'),
                                                 {'Content-Type': 'application/json'})
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(request, timeout=10) as response:
                    result = json.load(response)
            finally:
                http.shutdown()
                thread.join()
    if not result.get('ok') or target.exists() or not result.get('receipt_file'):
        raise RuntimeError('合成目标未处理完成或回执未生成')
    return receipts / result['receipt_file']


def _portable(data, root):
    # Only the public sample uses illustrative paths. Raw files stay local.
    example = r'C:\示例工作区' if os.name == 'nt' else '/示例工作区'

    def mask(value):
        if isinstance(value, str):
            return value.replace(str(root), example).replace(os.path.normcase(str(root)), example)
        if isinstance(value, dict):
            return {k: mask(v) if k != 'device' else 1 for k, v in value.items()}
        if isinstance(value, list):
            return [mask(v) for v in value]
        return value

    result = mask(data)
    result['scope']['devices'] = [1]
    result['demo'] = True
    return result


def build_demo(destination):
    dest = Path(destination).resolve()
    dest.mkdir(parents=True, exist_ok=False)
    root, store = dest / 'synthetic', dest / 'history'
    render = root / 'Documents/Codex/2026-10-01/短片剪辑'
    frames = render / 'work/frames'
    cache = root / '工具缓存/render.tmp'
    media = root / '素材库/样片.mp4'

    def capture(day, free, *extra):
        args = analyze.options(['--root', str(root), '--history', str(store)] + list(map(str, extra)))
        with patch('analyze.time.time', return_value=_date(day).timestamp()), \
                patch('shutil.disk_usage', return_value=_usage(free)):
            files = analyze.capture(args, store, synthetic=True)
        return json.loads(Path(files['analysis']).read_text(encoding='utf-8'))

    _write(frames / 'frame-001.png', 1)
    _write(render / 'outputs/短片成品.mp4', 4)
    _write(render / 'src/偶然写进项目的素材.blend', 1)
    _write(root / '.codex/sessions/2026/session.jsonl', 1)
    _write(root / '.codex/state.sqlite', 1)
    _write(root / '.codex/log/tool.log', 1)
    _write(root / '.claude/projects/sample/history.jsonl', 1)
    _write(media, 6)
    _write(cache, 2)
    capture('12-01', 54)
    _write(cache, 8, '12-07')
    initial = capture('12-08', 44, '--estimate', cache)
    receipt = _cleanup(dest, root, initial, cache)
    capture('12-09', 50, '--receipt', receipt)
    _write(cache, 1, '12-12')
    _write(frames / 'frame-002.png', 2, '12-12')
    capture('12-15', 46)
    _write(frames / 'frame-003.png', 5, '12-22')
    _write(cache, 3, '12-23')
    _write(root / '下载/安装包.zip', 2, '12-26')
    _write(root / '.codex/sessions/2026/session.jsonl', 2, '12-25')
    _write(media, 4, '12-26')
    current = capture('12-30', 37, '--compare', 'cleanup', '--estimate', cache)
    output = dest / 'sample.html'
    html = render_report(analyze.TEMPLATE.read_text(encoding='utf-8'), _portable(current, root))
    with output.open('x', encoding='utf-8') as stream:
        stream.write(html)
    return output


if __name__ == '__main__':
    if hasattr(sys.stdout, 'reconfigure'):
        sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', help='全新的合成案例目录')
    print(build_demo(parser.parse_args().destination))
