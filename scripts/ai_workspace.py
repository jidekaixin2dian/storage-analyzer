"""Single-pass AI workspace hints. Only consumes metadata from the scanner.

Each observed directory entry belongs to at most one bucket. Several file
roles may share a state directory. Shared bytes count linked entries and
must stay out of additive totals. Only the walker knows unique identities.
No individual filenames, file bodies, commands or operation paths are retained.
"""
import math
import os
import re
import time
from datetime import datetime, timezone


# This threshold determines when to suggest *review*, never proof of disuse.
REVIEW_DAYS = 30
_DATE = re.compile(r"\d{4}-\d\d-\d\d")
_TOOLS = {".codex": "Codex", ".claude": "Claude Code", ".cursor": "Cursor"}
_STATE = {
    "sessions": "sessions", "projects": "sessions", "archived_sessions": "archived_sessions",
    "tmp": "temp", "temp": "temp", "log": "logs", "logs": "logs",
    "cache": "cache", "cacheddata": "cache", "code cache": "cache", "gpucache": "cache",
    "backups": "backup", "snapshots": "backup", "file-history": "backup",
    "skills": "extensions", "plugins": "extensions", "extensions": "extensions",
    "user": "settings", "config": "settings", "rules": "settings", "agents": "settings",
    "memories": "settings", "memory": "settings", "transcripts": "sessions",
    "models": "models", "worktrees": "project",
}
_PRIVATE = {".git", ".svn", ".hg", ".ssh", ".gnupg", ".venv", "venv", "node_modules"}
_PROTECTED_DIRS = _PRIVATE | {
    "src", "outputs", "models", "secrets", "credentials", "backups", "sessions",
}
_PROTECTED_FILES = (
    ".py", ".js", ".ts", ".tsx", ".jsx", ".go", ".rs", ".cs", ".c", ".cpp", ".h",
    ".java", ".sh", ".ps1", ".md", ".ipynb", ".pem", ".key", ".pfx", ".kdbx",
    ".sqlite", ".db", ".safetensors", ".gguf", ".blend", ".psd", ".prproj",
)
_RENDERS = {"preview", "previews", "frames", "thumbnails", "render-frames"}
_TRANSIENT = {"work", "logs", "temp", "cache"}
_ARTIFACTS = {"images": "帧图或预览", "logs": "日志", "temp": "临时文件或字节码"}
_POLICY = {
    # Category -> label, disposition for inactive files, suggested manual check
    "work": ("过程文件", "review", "先确认任务结束、成品可用，只核对能重新生成的中间文件。"),
    "logs": ("运行日志", "review", "先确认没有排错或审计需求，再按日期核对旧日志。"),
    "temp": ("临时文件", "review", "先退出相关任务，核对文件来源和恢复需要。"),
    "cache": ("工具缓存", "review", "先确认可重新下载或生成，优先用工具自身的清理入口。"),
    "outputs": ("交付成果", "archive", "先核对最终版本，在其他磁盘验证副本后再决定是否迁移。"),
    "sessions": ("会话与项目记录", "keep", "保留会话和续接任务所需的记录。"),
    "archived_sessions": ("已归档会话", "archive", "可能仍需检索。需要迁移时先保留可恢复的副本。"),
    "database": ("数据库与事务文件", "keep", "保留数据库及其配套文件，避免损坏历史记录。"),
    "backup": ("备份与恢复副本", "archive", "先核对恢复需求和备份完整性，保留可恢复版本。"),
    "settings": ("设置与本地状态", "keep", "保留配置、登录状态和工具数据，避免外发。"),
    "project": ("项目文件", "keep", "先核对源码、原始素材和未提交的修改。"),
    "runtime": ("运行环境", "keep", "保留运行环境，避免影响现有任务。"),
    "old_runtime": ("旧版运行环境线索", "inspect", "核对当前版本、回退需要及旧环境引用。"),
    "extensions": ("扩展与技能", "keep", "核对仍在使用的扩展和自定义内容。"),
    "models": ("本地模型", "keep", "先核对模型用途和重新取得的成本。"),
    "unknown": ("用途待核对", "inspect", "先确认所属任务、文件用途和恢复方式。"),
}


def _state_file(name):
    """Classify siblings in a tool home without retaining their names."""
    if (name.startswith((".env", "auth", "config", "credentials")) or name.endswith(".toml")
            or name in ("agents.md", "claude.md", "settings.json", "settings.local.json", "mcp.json")):
        return "settings"
    if ".bak-" in name or name.endswith((".bak", ".backup")):
        return "backup"
    if name.endswith((".sqlite", ".sqlite-wal", ".sqlite-shm", ".sqlite-journal",
                      ".db", ".db-wal", ".db-shm", ".sqlite3", ".vscdb")):
        return "database"
    if name.endswith(".log"):
        return "logs"
    if name.endswith(".jsonl"):
        return "sessions"
    return "unknown"


def _workspace(parts, start, collection=False):
    """Recognize a single project, a collection, or the dated Codex layout."""
    tail = parts[start:]
    branch = ("work", "outputs")
    if tail and _DATE.fullmatch(tail[0]):
        start += min(2, len(tail))
    elif tail and tail[0] not in branch and (collection or len(tail) >= 2 and tail[1] in branch):
        start += 1
    if start < len(parts) and parts[start] in branch:
        return start + 1, parts[start]
    return start, "project"


def _anchor(parts, explicit, codex_home):
    """Return tool, aggregate depth, role and whether to split direct files."""
    for i in range(len(parts) - 1, -1, -1):
        name = parts[i]
        end = i + 1
        child = parts[end] if end < len(parts) else ""
        cursor = (name == "cursor" and parts[max(i - 2, 0):i] in (
            ("appdata", "roaming"), ("library", "application support")))
        if name in _TOOLS or end == codex_home or cursor:
            tool = "Codex" if end == codex_home else _TOOLS.get(name, "Cursor")
            if child in _STATE:
                return tool, end + 1, _STATE[child], False
            return tool, end, "unknown", not child
        if name == "codex-runtimes" and i and parts[i - 1] == ".cache":
            old = "-runtime.previous-" in child
            return "Codex", end + bool(child), "old_runtime" if old else "runtime", False
        if name == "codex" and ((i and parts[i - 1] == "documents") or _DATE.fullmatch(child)):
            depth, role = _workspace(parts, end, collection=True)
            return "Codex", depth, role, False
        if end == explicit:
            depth, role = _workspace(parts, end)
            return "AI 工作区", depth, role, False
    return None


class _Bucket:
    def __init__(self, path, tool, role):
        self.path, self.tool, self.role = path, tool, role
        self.files = self.size = self.shared = self.shared_files = 0
        self.latest = 0
        self.artifacts, self.artifact_bytes = {}, {}
        self.bad_time = self.protected = self.mixed = self.partial = False

    def classify(self, name, render, independent_size):
        """Use fixed labels only. A log extension outside a tool is no signal."""
        if (name == ".git" or name.endswith(_PROTECTED_FILES)
                or _state_file(name) in ("settings", "database", "backup", "sessions")):
            self.protected = True
        elif self.role in _TRANSIENT:
            if name.endswith((".tmp", ".pyc")):
                kind = "temp"
            elif name.endswith(".log"):
                kind = "logs"
            elif render and name.endswith((".jpg", ".jpeg", ".png", ".webp")):
                kind = "images"
            else:
                # Opaque cache chunks often have no extension. Other unknown
                # inputs could be original footage, notes or the sole copy.
                if self.role != "cache" or "." in name:
                    self.mixed = True
                return
            self.artifacts[kind] = self.artifacts.get(kind, 0) + 1
            self.artifact_bytes[kind] = self.artifact_bytes.get(kind, 0) + independent_size

    def add(self, size, mtime, shared):
        self.files += 1
        if shared:
            self.shared += size
            self.shared_files += 1
        else:
            self.size += size
        if mtime is None or not math.isfinite(mtime) or mtime <= 0:
            self.bad_time = True
        else:
            self.latest = max(self.latest, mtime)

    def row(self, now, partial):
        stamp, days = None, None
        if not self.bad_time and 0 < self.latest <= now:
            stamp = datetime.fromtimestamp(self.latest, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            days = int((now - self.latest) // 86400)
        label, decision, step = _POLICY[self.role]
        notes = ["已读 %d 个文件" % self.files]
        for kind, caption in _ARTIFACTS.items():
            if self.artifacts.get(kind):
                notes.append("%s %d 个" % (caption, self.artifacts[kind]))
        if partial:
            notes.append("有遗漏，大小仅为已读部分")
        if self.shared_files:
            notes.append("%d 个共享文件单列" % self.shared_files)
        if days is None:
            notes.append("最近修改时间不确定")
        else:
            notes.append("最近修改在 %d 天前" % days if days else "最近 24 小时有修改")
        if self.protected:
            notes.append("路径或文件类型提示可能含源码、仓库或配置")
            decision, step = "keep", "先保留项目和恢复所需的数据，不要整目录处理。"
        elif self.mixed:
            notes.append("含用途未确认的文件")
            decision, step = "inspect", _POLICY["unknown"][2]
        elif decision in ("archive", "review"):
            if partial or self.shared_files or days is None:
                decision, step = "inspect", "先核对遗漏、共享关系和修改时间，再判断用途。"
            elif days < REVIEW_DAYS:
                decision, step = "keep", "近期仍有修改，先确认相关任务是否已结束。"
        return {
            "path": self.path, "name": label, "tool": self.tool, "category": self.role,
            "decision": decision, "files": self.files, "size_bytes": self.size,
            "shared_bytes": self.shared, "shared_files": self.shared_files,
            "partial": partial, "last_modified": stamp, "age_days": days,
            "artifacts": {k: self.artifacts[k] for k in _ARTIFACTS if k in self.artifacts},
            "artifact_bytes": {k: self.artifact_bytes[k] for k in _ARTIFACTS if k in self.artifact_bytes},
            "evidence": "，".join(notes) + "。", "next_step": step,
        }


class _Directory:
    """Bind the aggregate once per directory, not once per observed file."""
    def __init__(self, inventory, path, tool, role, split, tail):
        self.inventory, self.path, self.tool = inventory, path, tool
        self.split = split
        self.bucket = inventory._bucket(path, tool, role)
        self.render = bool(_RENDERS.intersection(tail))
        self.check = role in _TRANSIENT or role == "outputs"
        if self.check and _PROTECTED_DIRS.intersection(tail):
            self.bucket.protected = True

    def file(self, name, size, mtime, shared=False):
        bucket = self.bucket
        if self.split or self.check:
            name = name.lower()
            if self.split:
                bucket = self.inventory._bucket(self.path, self.tool, _state_file(name))
                if self.bucket.protected:
                    bucket.protected = True
            else:
                bucket.classify(name, self.render, 0 if shared else size)
        bucket.add(size, mtime, shared)


def _root_keys(roots):
    keys = {os.path.normcase(os.path.normpath(r)).rstrip(os.sep) for r in roots}
    return [(s, s + os.sep, s.count(os.sep) + 1) for s in sorted(keys, key=len, reverse=True)]


def _matching_depth(path, roots):
    for root, prefix, depth in roots:
        if path == root or path.startswith(prefix):
            return depth
    return 0


class WorkspaceInventory:
    """Metadata sink for one walk; paths are absolute, already normalized."""
    def __init__(self, ai_roots=(), now=None, codex_home=None, scan_roots=()):
        self.now = time.time() if now is None else now
        self.explicit = _root_keys(ai_roots)
        self.scopes = _root_keys(scan_roots)
        self.home = _root_keys([codex_home]) if codex_home else ()
        self.buckets = {}
        self.partial_homes = set()

    def _bucket(self, path, tool, role):
        key = (path, tool, role)
        if key not in self.buckets:
            self.buckets[key] = _Bucket(*key)
        return self.buckets[key]

    def directory(self, path):
        raw = os.fspath(path)
        key = os.path.normcase(raw).rstrip(os.sep)
        explicit = _matching_depth(key, self.explicit)
        home = _matching_depth(key, self.home)
        text = key if os.name == "nt" else key.lower()
        # Most directories on a full drive are unrelated to AI. Avoid path
        # object creation and component splitting on this hot path.
        if not (explicit or home or "codex" in text or ".claude" in text or "cursor" in text):
            return None
        parts = tuple(text.split(os.sep))
        route = _anchor(parts, explicit, home)
        if not route:
            return None
        tool, depth, role, split = route
        # A fixture, downloaded project or unrelated folder may itself be
        # nested under Documents/Codex/.../work. Do not claim its ancestors.
        scope = _matching_depth(key, self.scopes)
        if self.scopes and not scope:
            return None
        if depth < scope:
            # A direct scan of a specific session year or render folder
            # reports that subtree only, never the enclosing tool home.
            frames = role == "work" and scope == depth + 1 and parts[depth] in _RENDERS
            if role in ("project", "unknown", "outputs", "work") and not frames:
                return None
        if os.altsep:
            raw = raw.replace(os.altsep, os.sep)
        visible_depth = max(depth, scope)
        location = os.sep.join(raw.split(os.sep, visible_depth)[:visible_depth])
        if os.path.splitdrive(location)[0] == location:
            location += os.sep
        handler = _Directory(self, location, tool, role, split, parts[depth:])
        if _PRIVATE.intersection(parts[:depth]):
            handler.bucket.protected = True
        return handler

    def issue(self, path):
        """A failed read or skipped link must not look like inactivity."""
        # Entry stat may have failed before we knew whether the name was a
        # file. Never retain an arbitrary last component as a project name.
        parent, leaf = os.path.split(path)
        name = leaf.lower()
        handler = self.directory(parent) if name not in _STATE and name not in (
            "work", "outputs", ".codex", ".claude", ".cursor", "codex-runtimes") else None
        if handler and handler.split:
            self._bucket(handler.path, handler.tool, _state_file(name)).partial = True
            return
        handler = handler or self.directory(path)
        if handler:
            handler.bucket.partial = True
            if handler.split:
                self.partial_homes.add(handler.path)

    def result(self, limit=100):
        rows = [b.row(self.now, b.partial or b.path in self.partial_homes)
                for b in self.buckets.values() if b.files or b.partial]
        rows.sort(key=lambda r: (-r["size_bytes"], r["path"], r["category"]))
        totals = {k: sum(r[k] for r in rows) for k in ("size_bytes", "shared_bytes", "files")}
        totals.update(items=len(rows), partial=any(r["partial"] for r in rows))
        visible = rows[:max(0, limit)]
        return {"items": visible, "totals": totals, "omitted": len(rows) - len(visible)}
