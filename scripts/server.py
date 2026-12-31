#!/usr/bin/env python3
"""Serve the storage report with a guarded one-click delete API (macOS + Windows).

Starts on 127.0.0.1 + a random port + a random per-session token, serves the
interactive report, and exposes POST /action to move green-tier paths to Trash
or delete them outright. Stop with Ctrl+C.

Usage:
    server.py <analysis.json> [--receipts <local-directory>]

Authorized rm/trash requests include per-volume free-space observations in
their responses. Only --receipts also saves a separate local JSON per batch.

SAFETY MODEL — read before changing:
- Allowlist: green trash_paths allow rm or trash, yellow trash_paths only trash.
  Every request path is realpath-resolved and must be in the allowlist
  AND under $HOME. Anything else is rejected. This is the core guard — the
  endpoint cannot be used to delete arbitrary files.
- One deliberate exception: mode "open" (non-destructive, reveals the folder in
  Finder/Explorer) additionally allows /Applications on macOS and the two
  Program Files roots and local fixed volumes on Windows, because whole-machine
  reports include applications and data outside $HOME.
  The rm/trash allowlists never gain those roots.
- Bound to 127.0.0.1 only; every POST requires the session token; Host header
  must be 127.0.0.1 (blocks DNS-rebinding from a malicious page).
- "trash" requests the OS Trash and "rm" permanently removes the target.
  The browser confirms each action before sending.
"""
import argparse
import ctypes
import hashlib
import json
import os
import secrets
import shutil
import stat
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cleanup_receipt
from report_html import render_report

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "assets", "report_template.html")
HOME = os.path.realpath(os.path.expanduser("~"))
TOKEN = secrets.token_urlsafe(24)

DATA = {}
TPL = ""
DATA_SOURCE = None
DATA_MTIME = None
DATA_DIGEST = ""
RECEIPT_DIR = None
RM_ALLOW = set()
TRASH_ALLOW = set()
OPEN_ALLOW = set()
TARGET_STATES = {}
ACTIVE_DELETIONS = set()
DELETION_LOCK = threading.Lock()
STALE_REPORT = "分析文件已更新或无法读取，请重新运行 server.py 打开报告。"


class OperationCancelled(OSError):
    """The OS cancelled an operation; earlier paths may already be processed."""


def expand(p):
    return os.path.realpath(os.path.expanduser(p))


def delete_target(path):
    """Never silently replace a confirmed path with another HOME target."""
    if not isinstance(path, str) or not path or '\0' in path:
        return None
    raw = os.path.expanduser(path)
    if not os.path.isabs(raw):
        return None
    if os.name == 'nt':
        drive, tail = os.path.splitdrive(raw)
        if (len(drive) != 2 or drive[1] != ':' or not drive[0].isalpha()
                or any(c in tail for c in '*?:')
                or any(part.endswith((' ', '.')) for part in tail.replace('/', '\\').split('\\'))):
            return None
    elif '..' in raw.split(os.sep):
        return None
    resolved = expand(path)
    if not resolved.startswith(HOME.rstrip(os.sep) + os.sep) or resolved == HOME:
        return None
    raw = os.path.normpath(raw)
    if os.path.normcase(raw) == os.path.normcase(resolved):
        return resolved
    if os.name == 'nt' or raw.startswith(HOME.rstrip(os.sep) + os.sep):
        return None
    # macOS may spell HOME's own parent as /var or /private/var. Compare the
    # components beneath HOME instead of rejecting these equivalent prefixes.
    suffix = os.sep + os.path.relpath(resolved, HOME)
    if not raw.endswith(suffix):
        return None
    if os.path.realpath(raw[:-len(suffix)] or os.sep) != HOME:
        return None
    return resolved


def target_present(path):
    """Permission and I/O failures are not evidence that a target is gone."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if (stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400
            or (stat.S_ISDIR(info.st_mode)
                and info.st_dev != os.stat(os.path.dirname(path)).st_dev)):
        raise PermissionError('路径是链接或挂载点，请重新核对。')
    return True


def target_state(path):
    """Fingerprint the target entry at load, never enumerate its contents."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns)


def changed_target(path):
    try:
        current = target_state(path)
    except OSError:
        return True
    # Missing targets are still reported individually as already_missing.
    return current is not None and path in TARGET_STATES and TARGET_STATES[path] != current


def local_urlopen(url, timeout=2):
    """Never route local heartbeat traffic or its URL through an HTTP proxy."""
    import urllib.parse
    import urllib.request
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost') or parsed.username or parsed.password:
        raise ValueError('Heartbeat URL must be a local HTTP service')
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(url, timeout=timeout)


def read_source(src):
    with open(src, "rb") as f:
        mtime = os.fstat(f.fileno()).st_mtime_ns
        source = f.read()
        if os.fstat(f.fileno()).st_mtime_ns != mtime:
            raise OSError("读取过程中分析文件已更新")
    return source, mtime


def reviewed_targets(data):
    """Tracked reports constrain an explicit approval to its measured input.

    Legacy tier reports have no inventory and retain their existing checks.
    The estimates alone never add any path to an authorization list.
    """
    if 'measurements' not in data and 'scope' not in data:
        return None
    from inventory import BASIS, within
    scope = data.get('scope') or {}
    if scope.get('basis') != BASIS:
        return {}
    verified = {}
    for row in (data.get('reclaim') or {}).get('items', []):
        path = row.get('path')
        digest = row.get('metadata_digest')
        if (isinstance(path, str) and isinstance(digest, str) and len(digest) == 64
                and any(within(path, root) for root in scope.get('roots', []))
                and not any(paths_overlap(path, p) for p in scope.get('excluded', []))):
            verified[os.path.normcase(path)] = digest
    return verified


def load(src):
    global DATA, TPL, DATA_SOURCE, DATA_MTIME, DATA_DIGEST
    global RM_ALLOW, TRASH_ALLOW, OPEN_ALLOW, TARGET_STATES
    src = os.path.abspath(src)
    source, mtime = read_source(src)
    data = json.loads(source.decode("utf-8"))
    with open(TEMPLATE, encoding="utf-8") as f:
        tpl = f.read()
    # 三套白名单，权限从严到宽：
    #   rm    = 仅绿灯 trash_paths（可直接删的纯缓存）
    #   trash = 绿灯 + 橙灯 trash_paths（橙灯只准移废纸篓，不准直接删）
    #   open  = trash 全集 + 橙灯 path + 红灯 app_paths（仅"在文件管理器打开"，非破坏性）
    rm_allow, trash_allow, open_allow = set(), set(), set()
    states = {}
    reviewed = reviewed_targets(data)
    for tier in ('green', 'yellow'):
        for it in data.get(tier, []):
            paths = it.get('trash_paths')
            if not isinstance(paths, list):
                continue
            for p in paths:
                rp = delete_target(p)
                if rp and (reviewed is None or os.path.normcase(rp) in reviewed):
                    try:
                        states[rp] = target_state(rp)
                    except OSError:
                        continue
                    trash_allow.add(rp)
                    open_allow.add(rp)
                    if tier == 'green':
                        rm_allow.add(rp)
    for it in data.get("yellow", []):
        if it.get("path"):
            rp = expand(it["path"])
            if os.path.exists(rp):
                open_allow.add(rp)
    # 红灯只允许"打开"（应用本体在 /Applications 或 Program Files，
    # 删除让用户在访达/资源管理器里自己走正规卸载）
    for it in data.get("red", []):
        for p in (it.get("app_paths") or []):
            rp = expand(p)
            if os.path.exists(rp):
                open_allow.add(rp)
    DATA, TPL = data, tpl
    RM_ALLOW, TRASH_ALLOW, OPEN_ALLOW = rm_allow, trash_allow, open_allow
    TARGET_STATES = states
    DATA_SOURCE, DATA_MTIME, DATA_DIGEST = src, mtime, hashlib.sha256(source).hexdigest()


def source_matches():
    try:
        source, mtime = read_source(DATA_SOURCE)
    except OSError:
        return False
    return mtime == DATA_MTIME and hashlib.sha256(source).hexdigest() == DATA_DIGEST


def receipt_policy():
    # Avoid sending a private directory path in heartbeat responses.
    directory_id = (hashlib.sha256(os.fsencode(os.path.normcase(RECEIPT_DIR))).hexdigest()
                    if RECEIPT_DIR else None)
    return {'version': cleanup_receipt.VERSION, 'directory': directory_id}


def reusable_report(url, *, require_same_policy=False):
    with local_urlopen(url + "heartbeat", timeout=2) as resp:
        info = json.load(resp)
    if not (info.get("ok") and info.get("mtime_ns") == DATA_MTIME
            and info.get("digest") == DATA_DIGEST and source_matches()):
        return False
    if info.get("receipt_policy") == receipt_policy():
        return True
    if require_same_policy:
        sys.exit('同一份分析已有不同回执设置或旧版服务。请先停止旧服务，再重新打开。')
    return False


def paths_overlap(path, other):
    path, other = os.path.normcase(path), os.path.normcase(other)
    return (path == other or path.startswith(other.rstrip(os.sep) + os.sep)
            or other.startswith(path.rstrip(os.sep) + os.sep))


def move_to_trash(path):
    if sys.platform == "darwin":
        _trash_macos(path)
    elif sys.platform.startswith("win"):
        _trash_windows(path)
    else:
        raise OSError("移到废纸篓仅支持 macOS / Windows")


def _trash_macos(path):
    # osascript Finder delete -> macOS Trash, recoverable. First run may prompt
    # for Finder automation permission. Never bypass cancellation with a move.
    # JSON escapes for non-ASCII names are not AppleScript string escapes.
    # Pass a literal path argument rather than interpolating it into code.
    script = ('on run argv\n'
              '  set targetItem to (POSIX file (item 1 of argv)) as alias\n'
              '  tell application "Finder" to delete targetItem\n'
              'end run')
    r = subprocess.run(["osascript", "-e", script, path], capture_output=True, text=True)
    if r.returncode != 0:
        if '-128' in r.stderr:
            raise OperationCancelled('废纸篓操作已取消，请检查原路径')
        raise OSError((r.stderr or 'Finder 废纸篓操作失败').strip())


def _trash_windows(path):
    # Keep the OS warning when recycling isn't possible. Only pass the
    # approved item, not any connected files (e.g. a saved HTML assets dir).
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004
    FOF_NO_CONNECTED_ELEMENTS = 0x2000
    FOF_WANTNUKEWARNING = 0x4000
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.abspath(path) + "\x00\x00"  # double-null terminated list
    op.fFlags = (FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT
                 | FOF_NO_CONNECTED_ELEMENTS | FOF_WANTNUKEWARNING)
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if op.fAnyOperationsAborted:
        raise OperationCancelled("回收站操作已取消或未完成，请检查原路径后重试")
    if rc != 0:
        raise OSError("SHFileOperation failed (code %d)" % rc)


def hard_delete(path):
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    else:
        os.remove(path)


WIN_WAIT_TIMEOUT = 3.0   # 等资源管理器窗口出现的上限（秒）
WIN_FOCUS_TIMEOUT = 2.5  # 反复尝试置前的上限（秒）


def _win_cabinet_windows():
    """当前桌面上所有资源管理器文件夹窗口（CabinetWClass）的句柄。"""
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    found = []

    def _collect(hwnd, _lparam):
        name = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, name, 64)
        if name.value == "CabinetWClass":
            found.append(hwnd)
        return True

    user32.EnumWindows(enum_proc(_collect), 0)
    return found


def _win_title(hwnd):
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def _win_foreground():
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.argtypes = []
    user32.GetForegroundWindow.restype = wintypes.HWND
    return user32.GetForegroundWindow()


def _win_shell_execute(target):
    """用 ShellExecuteW + SW_SHOWNORMAL 打开文件夹。

    直接 subprocess 起 explorer.exe 会继承本进程的窗口显示状态：报告服务常常是
    从后台/服务/WMI（STARTF_USESHOWWINDOW=SW_HIDE）拉起的，explorer 就把文件夹
    窗口建成隐藏/最小化，看起来像"静默打开、不弹窗"。ShellExecuteW 显式传
    SW_SHOWNORMAL，交给已经在跑的桌面 shell 去开，新窗口才是正常尺寸并置前。
    """
    from ctypes import wintypes
    shell32 = ctypes.windll.shell32
    shell32.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
                                      wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    shell32.ShellExecuteW.restype = ctypes.c_void_p
    rc = shell32.ShellExecuteW(None, "open", target, None, None, 1)  # SW_SHOWNORMAL
    return bool(rc) and int(rc) > 32  # <=32 是错误码


def _win_focus_window(hwnd, timeout=None):
    """恢复并置前窗口；返回是否确认已在前台。"""
    from ctypes import wintypes
    timeout = WIN_FOCUS_TIMEOUT if timeout is None else timeout
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.BringWindowToTop.argtypes = [wintypes.HWND]
    user32.BringWindowToTop.restype = wintypes.BOOL
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    user32.AttachThreadInput.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.c_void_p]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.ShowWindow(hwnd, 9)  # SW_RESTORE：最小化窗口先还原
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _win_foreground() == hwnd:
            return True
        user32.SetForegroundWindow(hwnd)
        if _win_foreground() == hwnd:
            return True
        # 前台锁：把当前线程临时挂到前台窗口的输入队列上再抢一次
        fg = _win_foreground()
        if fg:
            fg_tid = user32.GetWindowThreadProcessId(fg, None)
            cur_tid = kernel32.GetCurrentThreadId()
            if fg_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True):
                try:
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                finally:
                    user32.AttachThreadInput(cur_tid, fg_tid, False)
        if _win_foreground() == hwnd:
            return True
        # 兜底：SwitchToThisWindow（未文档化，但对资源管理器窗口稳定）
        try:
            user32.SwitchToThisWindow(hwnd, True)
        except Exception:
            pass
        if _win_foreground() == hwnd:
            return True
        time.sleep(0.15)
    return _win_foreground() == hwnd


def _win_wait_for_window(target, before, timeout=None):
    """等目标文件夹的窗口出现；返回句柄或 None。

    优先取"新出现的 CabinetWClass 窗口"（准确）；没有新窗口说明该文件夹本来就
    开着、shell 直接复用了它，退回标题匹配。
    """
    timeout = WIN_WAIT_TIMEOUT if timeout is None else timeout
    base = os.path.basename(os.path.normpath(target)).lower()
    deadline = time.time() + timeout
    while time.time() < deadline:
        fresh = [h for h in _win_cabinet_windows() if h not in before]
        if fresh:
            for hwnd in fresh:
                if base and base in _win_title(hwnd).lower():
                    return hwnd
            return fresh[0]
        time.sleep(0.1)
    if base:
        for hwnd in _win_cabinet_windows():
            if base in _win_title(hwnd).lower():
                return hwnd
    return None


def _win_open_folder(target):
    """在资源管理器打开 target 并置前；返回 'foreground' / 'background'。"""
    before = set(_win_cabinet_windows())
    if not _win_shell_execute(target):
        subprocess.run(["explorer", target])  # 兜底：可能仍继承隐藏状态，但至少能打开
    hwnd = _win_wait_for_window(target, before)
    if hwnd is None:
        return "background"
    return "foreground" if _win_focus_window(hwnd) else "background"


def open_in_file_manager(path):
    """非破坏性：在访达 / 资源管理器里打开并尽量置前，方便用户自己审查删除。

    返回 'foreground'（已确认在前台）/ 'background'（已打开但没抢到前台）/
    'opened'（macOS：已交给访达，前台由系统决定）。
    """
    target = path if os.path.isdir(path) else os.path.dirname(path)
    if sys.platform == "darwin":
        # .app 是 bundle，对它用 open 会"启动应用"而非显示；必须用 open -R 在访达里选中。
        if target.rstrip("/").endswith(".app"):
            r = subprocess.run(["open", "-R", target], capture_output=True, text=True)
            if r.returncode != 0:
                raise OSError((r.stderr or "open -R 失败").strip())
            return "opened"
        # 普通文件夹：先试直接打开看内容；沙盒容器（如微信）open 会报 -10814，
        # 退回 open -R 在父目录里选中它。两者都失败才算错。
        r = subprocess.run(["open", target], capture_output=True, text=True)
        if r.returncode != 0:
            r2 = subprocess.run(["open", "-R", target], capture_output=True, text=True)
            if r2.returncode != 0:
                raise OSError((r.stderr or r2.stderr or "open 失败").strip())
        return "opened"
    elif sys.platform.startswith("win"):
        return _win_open_folder(target)
    else:
        raise OSError("打开文件夹仅支持 macOS / Windows")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(b)

    def _local_host(self):
        # The served page contains the session token. Guard it as well as POST.
        hosts = self.headers.get_all('Host', [])
        if len(hosts) == 1 and hosts[0].lower() in {
                '127.0.0.1', 'localhost', '127.0.0.1:%d' % self.server.server_port,
                'localhost:%d' % self.server.server_port}:
            return True
        self._send(403, json.dumps({"ok": False, "error": "host 不被允许"}))
        return False

    def do_GET(self):
        if not self._local_host():
            return
        if self.path == "/heartbeat":
            fresh = source_matches()
            self._send(200 if fresh else 409,
                       json.dumps({"ok": fresh, "mtime": DATA_MTIME // 10**9,
                                   "mtime_ns": DATA_MTIME, "digest": DATA_DIGEST,
                                   "receipt_policy": receipt_policy()}))
        elif self.path in ("/", "/index.html"):
            if not source_matches():
                self._send(409, STALE_REPORT, "text/plain; charset=utf-8")
                return
            html = render_report(TPL, self._remaining_data(), {"token": TOKEN, "endpoint": "/action"})
            self._send(200, html, "text/html; charset=utf-8")
        else:
            self._send(404, "not found", "text/plain")

    def _remaining_data(self):
        # Refreshing a tab does not authorize another action on regenerated files.
        with DELETION_LOCK:
            handled = set(getattr(self.server, 'handled_paths', ()))
            latest = getattr(self.server, 'last_action', None)
        data = dict(DATA)
        if latest is not None:
            data['session_action'] = latest
        for tier, allowed in (('green', RM_ALLOW), ('yellow', TRASH_ALLOW)):
            if tier not in DATA:
                continue
            rows = []
            for item in DATA[tier]:
                row = dict(item)
                paths = item.get('trash_paths')
                if paths:
                    remaining = []
                    for p in paths if isinstance(paths, list) else ():
                        rp = delete_target(p)
                        if rp in allowed and os.path.normcase(rp) not in handled:
                            remaining.append(p)
                    row['trash_paths'] = remaining
                    if not isinstance(paths, list) or len(remaining) != len(paths):
                        row['action_note'] = '已处理或未通过路径核对的目标不再提供操作。体量仍是扫描时读数。'
                rows.append(row)
            data[tier] = rows
        return data

    def do_POST(self):
        if self.path != "/action":
            self._send(404, json.dumps({"ok": False, "error": "not found"}))
            return
        if not self._local_host():
            return
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n <= 1024 * 1024:
                raise ValueError('invalid request size')
        except ValueError:
            self._send(400, json.dumps({"ok": False, "error": "请求长度无效"}))
            return
        try:
            req = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            self._send(400, json.dumps({"ok": False, "error": "请求格式错误"}))
            return
        if not isinstance(req, dict):
            self._send(400, json.dumps({"ok": False, "error": "请求必须是对象"}))
            return
        if req.get("token") != TOKEN:
            self._send(403, json.dumps({"ok": False, "error": "token 校验失败"}))
            return
        mode = req.get("mode")
        if mode not in ('rm', 'trash', 'open'):
            self._send(400, json.dumps({"ok": False, "error": "未知操作"}))
            return
        allow = {"rm": RM_ALLOW, "trash": TRASH_ALLOW, "open": OPEN_ALLOW}[mode]
        paths = req.get("paths")
        if not isinstance(paths, list) or not paths or any(
                not isinstance(p, str) or not p or '\0' in p for p in paths):
            self._send(400, json.dumps({"ok": False, "error": "paths 必须是非空路径数组"}))
            return
        # Validate the ENTIRE batch before changing anything. An invalid second
        # path must not leave the first path deleted behind a 403 response.
        checked = []
        for p in paths:
            rp = expand(p) if mode == 'open' else delete_target(p)
            if not rp or rp not in allow:
                self._send(403, json.dumps({"ok": False, "error": "路径不在白名单：%s" % p}))
                return
            # 二级护栏：rm/trash 只允许用户目录；"打开"（非破坏性）额外放行应用本体所在目录
            roots = (HOME,)
            if mode == "open":
                roots += ("/Applications",)
                if sys.platform.startswith("win"):
                    # Windows 红灯 app_paths 指向 Program Files（应用本体不在 HOME），
                    # 仅在 open 下放行两个 Program Files，rm/trash 依旧够不到
                    roots += (os.environ.get("ProgramFiles", r"C:\Program Files"),
                              os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
                    # Full-machine reports include data on other fixed volumes.
                    # This extends OPEN only; destructive modes stay HOME-only.
                    from scan_windows_full import fixed_drives
                    roots += tuple(fixed_drives())
            if not any(rp == base or rp.startswith(base.rstrip(os.sep) + os.sep) for base in roots):
                self._send(403, json.dumps({"ok": False, "error": "路径越界：%s" % p}))
                return
            if mode != "open":
                if rp == HOME:
                    self._send(403, json.dumps({"ok": False, "error": "禁止删除用户目录根路径"}))
                    return
                for protected in (os.path.realpath(DATA_SOURCE), RECEIPT_DIR):
                    if protected and (protected == rp or protected.startswith(rp + os.sep)):
                        self._send(403, json.dumps({"ok": False, "error": "目标包含本次分析文件或回执目录，不能清理。"}))
                        return
            checked.append((p, rp))
        # One parent plus its descendant is not two independent operations.
        if mode != 'open':
            for i, (_, rp) in enumerate(checked):
                if any(paths_overlap(rp, other) for _, other in checked[:i]):
                    self._send(400, json.dumps({'ok': False, 'error': '目标路径重复或父子重叠，请分别审查后操作'}))
                    return
        if not source_matches():
            self._send(409, json.dumps({"ok": False, "error": STALE_REPORT}))
            return
        if mode == "open":
            code, payload = self._apply_actions(checked, mode)
            self._send(code, json.dumps(payload))
            return
        # Different cards may run concurrently, but an overlapping destructive
        # request must stop before starting any path in its batch.
        targets = {os.path.normcase(rp) for _, rp in checked}
        if any(changed_target(rp) for _, rp in checked):
            self._send(409, json.dumps({"ok": False, "error": "目标已变化或无法核对，请重新分析后再操作。"}))
            return
        with DELETION_LOCK:
            if not hasattr(self.server, 'handled_paths'):
                self.server.handled_paths = set()
            handled = not targets.isdisjoint(self.server.handled_paths)
            conflict = any(paths_overlap(path, active)
                           for path in targets for active in ACTIVE_DELETIONS)
            if not conflict and not handled:
                ACTIVE_DELETIONS.update(targets)
        if handled:
            self._send(409, json.dumps({"ok": False, "error": "这个目标已经处理过。请重新扫描后再判断新文件。"}))
            return
        if conflict:
            self._send(409, json.dumps({"ok": False, "error": "有重叠目标正在处理，请先查看当前操作结果。"}))
            return
        try:
            reviewed = reviewed_targets(DATA)
            if reviewed is not None:
                from reclaim import matches_snapshot
                if any(not matches_snapshot(rp, reviewed.get(os.path.normcase(rp)))
                       for _, rp in checked):
                    self._send(409, json.dumps({"ok": False, "error":
                        "目标或目录内的文件已变化，无法与估算时的记录核对。请重新扫描。"}))
                    return
                if not source_matches():
                    self._send(409, json.dumps({"ok": False, "error": STALE_REPORT}))
                    return
            try:
                measurement = cleanup_receipt.Measurement(checked, HOME)
            except Exception:
                measurement = None
            code, payload = self._apply_actions(checked, mode)
            with DELETION_LOCK:
                completed = set(payload['done'])
                self.server.handled_paths.update(os.path.normcase(rp) for p, rp in checked if p in completed)
            try:
                if measurement is None:
                    raise RuntimeError('measurement unavailable')
                payload['receipt'] = measurement.receipt(DATA.get('snapshot_id'), mode, payload)
                if RECEIPT_DIR:
                    payload['receipt_file'] = cleanup_receipt.save(RECEIPT_DIR, payload['receipt'])
            except Exception:
                # The action already ran. Keep its actual result even when
                # storage is full or receipt persistence is unavailable.
                payload['receipt_error'] = '回执未能完整记录，请核对逐项结果，不要重复执行。'
            # A refresh must not present a pre-action estimate as still
            # available. Retain only the latest batch readings in this process.
            with DELETION_LOCK:
                self.server.last_action = {'volumes': payload.get('receipt', {}).get('volumes', [])}
            self._send(code, json.dumps(payload))
        finally:
            with DELETION_LOCK:
                ACTIVE_DELETIONS.difference_update(targets)

    def _apply_actions(self, checked, mode):
        done, results = [], []
        for index, (p, rp) in enumerate(checked):
            open_state = None
            try:
                outcome = 'completed'
                if mode == "open":
                    if not os.path.exists(rp):
                        raise FileNotFoundError('目标路径已不存在：' + p)
                    open_state = open_in_file_manager(rp)
                    if open_state not in ('foreground', 'background', 'opened'):
                        open_state = 'opened'  # 只允许这三个值进 JSON，避免脏返回污染响应
                    outcome = 'submitted'
                else:
                    if delete_target(p) != rp or changed_target(rp):
                        raise PermissionError('目标路径已变化，请重新核对。')
                    if not target_present(rp):
                        outcome = 'already_missing'
                    else:
                        if mode == 'trash':
                            move_to_trash(rp)
                        else:
                            hard_delete(rp)
                        if target_present(rp):
                            raise OSError('操作返回后目标仍存在，请检查实际内容；目录可能已部分处理')
                done.append(p)
                entry = {'path': p, 'status': outcome}
                if mode == 'open':
                    entry['open_state'] = open_state
                results.append(entry)
            except Exception as e:
                status = 'cancelled' if isinstance(e, OperationCancelled) else 'failed'
                results.append({'path': p, 'status': status, 'error': str(e)})
                results.extend({'path': pending, 'status': 'not_attempted'} for pending, _ in checked[index+1:])
                return 500, {"ok": False, "status": 'partial' if done else status,
                             "error": str(e), "done": done, "failed": p, "results": results}
        payload = {"ok": True, "done": done,
                   "status": 'submitted' if mode == 'open' else 'completed',
                   "results": results}
        if mode == 'open':
            # 只有确认抢到前台才算"已弹出"；否则前端提示用户看任务栏
            payload['focused'] = all(r.get('open_state') == 'foreground' for r in results)
        return 200, payload


def main():
    global RECEIPT_DIR
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('analysis', help='local analysis JSON')
    parser.add_argument('--receipts', metavar='DIR',
                        help='save each authorized rm/trash batch as a new local JSON in DIR')
    args = parser.parse_args()
    load(args.analysis)
    RECEIPT_DIR = None
    if args.receipts is not None:
        from inventory import local_path
        try:
            RECEIPT_DIR = expand(local_path(args.receipts, allow_missing=True))
        except (OSError, ValueError) as exc:
            parser.error('请指定独立的本地回执目录：%s' % exc)
        try:
            os.makedirs(RECEIPT_DIR, mode=0o700, exist_ok=True)
        except OSError:
            print('无法创建回执目录，操作结果仍会返回页面。', file=sys.stderr, flush=True)
    # 单实例：同一份分析 JSON 已有存活实例时直接复用，避免多标签页指向死端口
    url_file = os.path.splitext(DATA_SOURCE)[0] + ".server-url.txt"
    if os.path.exists(url_file):
        try:
            with open(url_file, encoding="utf-8") as f:
                prev = f.read().strip()
            reuse = reusable_report(prev, require_same_policy=True)
        except Exception:
            reuse = False  # 旧地址已死或文件过期 -> 正常起新实例
        if reuse:
            print("已有实例在服务同一份分析：" + prev + "（复用，不再新起）", flush=True)
            webbrowser.open(prev)
            return
    if not source_matches():
        load(args.analysis)
        if not source_matches():
            sys.exit(STALE_REPORT)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    url = "http://127.0.0.1:%d/" % port
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print("报告服务已启动：" + url, flush=True)
    print("绿灯可删 %d 项 | 橙灯可移废纸篓/打开文件夹 %d 项 | 页面上点" % (len(RM_ALLOW), len(TRASH_ALLOW) - len(RM_ALLOW)), flush=True)
    print("用完按 Ctrl+C 停止服务（服务关掉后按钮即失效）", flush=True)
    # Deterministic URL handoff for detached launches (agent contexts): the
    # report URL lands next to the analysis JSON regardless of stdout buffering.
    try:
        with open(url_file, "w", encoding="utf-8") as f:
            f.write(url + "\n")
    except OSError:
        pass
    # 线程内未捕获异常落盘（ThreadingHTTPServer 默认只打到 stderr，agent 后台拉起时看不到）
    crash_log = os.path.splitext(DATA_SOURCE)[0] + ".server-crash.log"
    def _thread_hook(a):
        try:
            with open(crash_log, "a", encoding="utf-8") as f:
                f.write(time.strftime("[%Y-%m-%d %H:%M:%S] ") + repr(a.exc_type) + ": " + str(a.exc_value) + "\n")
        except Exception:
            pass
    threading.excepthook = _thread_hook
    webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务。")
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
