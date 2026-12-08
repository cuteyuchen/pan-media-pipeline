#!/usr/bin/env python3
"""
prefetch_daemon.py —— Jellyfin 按需滑动窗口预取 + TTL 缓存管理

它解决什么问题：
    冷缓存第一次播要等回源。手动预热又不知道用户什么时候看哪集。
    这个守护进程盯着 Jellyfin 的播放会话，用户一点开某集，
    立刻把「往后 N 集」塞进队列预热 —— 等你看完这集，下一集已经躺本地了。

真实生产参数（来自 /srv/apps/nas/scripts/ondemand_prefetch.py）：
    WINDOW_AHEAD          = 8      往后预取 8 集
    TTL_HOURS             = 48     48 小时未访问则淘汰
    MIN_FREE_DISK_GB      = 20     磁盘剩余低于 20G 暂停
    MAX_VFS_CACHE_GB      = 45     VFS 缓存超 45G 暂停（比 rclone 50G 提前刹车）
    CHUNK_SIZE            = 4MB    分块读取
    POLL_INTERVAL_SEC     = 6      每 6 秒轮询 Jellyfin 会话
    TTL_CHECK_INTERVAL_SEC= 1800   每 30 分钟清理过期缓存

用法：
    export JELLYFIN_URL=http://127.0.0.1:8096
    export JELLYFIN_API_KEY=<你的 API Key>
    export QUARK_MOUNT=/srv/backups/nas/quark
    export VFS_CACHE=/srv/backups/nas/vfs_cache
    python3 prefetch_daemon.py

    # 调参
    python3 prefetch_daemon.py --window 5 --ttl 24 --max-cache 40

systemd 部署见 SKILL.md 第 7.6 节。
"""

from __future__ import annotations

import argparse
import copy
import json
import math
import os
import queue
import re
import shutil
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# ---------------------------------------------------------------------------
# 默认参数（与生产环境一致）
# ---------------------------------------------------------------------------
DEFAULT_WINDOW_AHEAD = 8
DEFAULT_TTL_HOURS = 48.0
DEFAULT_MIN_FREE_GB = 20.0
DEFAULT_MAX_CACHE_GB = 45.0
DEFAULT_CHUNK_MB = 4
DEFAULT_POLL_SEC = 6
DEFAULT_TTL_CHECK_SEC = 1800

# rclone mount 的实际缓存目录（与生产一致：vfs 数据 + vfsMeta 成对）
DEFAULT_VFS_CACHE = "/srv/backups/nas/vfs_cache/vfs/alist"
RCLONE_RC = "http://127.0.0.1:5572"

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".mov", ".ts", ".m2ts", ".webm"}

running = True


def log(msg: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _is_fuse_path(p: Path) -> bool:
    """判断路径是否落在 FUSE 挂载点内（rclone mount 就是 FUSE）。

    坑：p 本身等于挂载点时，`startswith(mnt + "/")` 会漏判，导致
    statvfs 读到网盘配额（实测 1PB）当成磁盘剩余。必须单独比等值。
    """
    sp = str(p).rstrip("/") or "/"
    try:
        with open("/proc/mounts", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mnt, fstype = parts[1].rstrip("/") or "/", parts[2]
                if not fstype.startswith("fuse"):
                    continue
                if sp == mnt or sp.startswith(mnt + "/"):
                    return True
    except OSError:
        pass
    return False


def disk_free_gb(path: Path, fallback: str | None = None) -> float:
    """真实磁盘剩余 GB。

    坑：FUSE 挂载点上 statvfs 返回网盘配额（实测恰好 1PB），必须绕开。
    """
    p = Path(path).resolve()
    while not p.exists() and p != p.parent:
        p = p.parent

    if not _is_fuse_path(p):
        try:
            st = os.statvfs(p)
            total = st.f_blocks * st.f_frsize
            if total > 0:
                return st.f_bavail * st.f_frsize / (1024**3)
        except OSError:
            pass

    for cand in (fallback, os.getenv("PREFETCH_DISK_CHECK"), "/"):
        if not cand:
            continue
        fp = Path(cand)
        if fp.exists() and not _is_fuse_path(fp):
            try:
                return shutil.disk_usage(fp).free / (1024**3)
            except OSError:
                continue
    return 0.0


def dir_size_gb(path: Path) -> float:
    """目录占用 GB（跳过无权限目录，不抛异常）。"""
    total = 0
    for root, _dirs, files in os.walk(path, onerror=lambda e: None):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total / (1024**3)


def vfs_cache_stats() -> dict | None:
    """从 rclone RC 拿真实 VFS 缓存占用。

    坑：直接 du 缓存目录会数到已淘汰的稀疏文件和 meta，和生产口径对不上。
    生产脚本用的就是这个 /vfs/stats 的 diskCache.bytesUsed，保持一致。
    """
    try:
        req = urllib.request.Request(
            f"{RCLONE_RC}/vfs/stats",
            data=b"{}",
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=3) as res:
            data = json.loads(res.read().decode())
        dc = data.get("diskCache") or {}
        used = int(dc.get("bytesUsed") or 0)
        return {
            "bytes_used": used,
            "gb_used": round(used / (1024**3), 2),
            "files": dc.get("files", 0),
        }
    except (urllib.error.URLError, OSError, ValueError):
        return None


class Jellyfin:
    def __init__(self, url: str, api_key: str):
        self.url = url.rstrip("/")
        self.key = api_key

    def get(self, endpoint: str, params: dict | None = None):
        url = f"{self.url}{endpoint}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url, headers={"Authorization": f'MediaBrowser Token="{self.key}"'}
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read().decode())

    def sessions(self):
        return self.get("/Sessions")

    def episodes(self, series_id: str, season: int | None = None):
        """拉取某剧全量剧集。

        用 /Shows/{id}/Episodes?fields=Path —— /Items 那套参数在这个
        Jellyfin 版本上返回空列表（实测），别用。

        坑：fields=Path 只保证顶层 Path 字段，MediaSources 不会返回（实测
        MediaSources 键根本不存在）。而 /Shows/{id}/Episodes 的 items 是
        BaseItemDto 精简版，顶层 Path 是**容器内路径**，宿主侧要自己映射。
        所以要显式把 MediaSources 也带上，两者取其一即可。
        """
        data = self.get(
            f"/Shows/{series_id}/Episodes",
            {"fields": "Path,MediaSources"},
        )
        items = [it for it in data.get("Items", []) if it.get("IndexNumber") is not None]
        if season is not None:
            items = [it for it in items if it.get("ParentIndexNumber", 1) == season]
        items.sort(key=lambda x: (x.get("ParentIndexNumber", 1), x.get("IndexNumber", 0)))
        return items


_EP_IN_NAME = re.compile(r"[Ss](\d{1,3})[Ee](\d{1,4})")
_EP_IN_NAME_BARE = re.compile(r"[Ee](\d{1,4})\b")


def _abs_ep_number(item: dict) -> int | None:
    """从文件名/标题里抠绝对集号（银魂S03E300 -> 300）。

    Jellyfin 的 IndexNumber 通常已经是绝对集号，但不同刮削来源会把它
    写成季内相对号（1..51）。文件名永远写的是绝对号，所以拿它当基准。
    """
    for field in ("Path", "Name"):
        raw = item.get(field) or ""
        if not raw:
            continue
        base = os.path.basename(raw) if field == "Path" else raw
        m = _EP_IN_NAME.search(base) or _EP_IN_NAME_BARE.search(base)
        if m:
            try:
                return int(m.group(m.lastindex or 1))
            except (TypeError, ValueError):
                continue
    return None


def _media_path(item: dict, mount: Path) -> str:
    """取剧集真实文件路径并映射到宿主机挂载点。

    Jellyfin 给的是容器内路径 /media/quark/...，宿主机是 $QUARK_MOUNT。
    MediaSources[0].Path 优先，顶层 Path 兜底（两者实测内容一致）。
    """
    raw = ""
    media = item.get("MediaSources") or []
    if media:
        raw = media[0].get("Path") or ""
    if not raw:
        raw = item.get("Path") or ""
    if not raw:
        return ""

    # 容器路径 -> 宿主机路径
    for marker in ("/media/quark", "/media"):
        if raw.startswith(marker):
            rel = raw[len(marker):].lstrip("/")
            return str(mount / rel)
    # 已经是宿主机绝对路径就原样返回
    return raw


def find_window(jf: Jellyfin, series_id: str, season: int, ep: int,
                window: int, mount: Path) -> list[dict]:
    """算出从当前集开始往后 window 集的本地路径列表（含当前集）。"""
    try:
        eps = jf.episodes(series_id, season)
    except Exception as exc:
        log(f"[WARN] 拉取剧集列表失败: {exc}")
        return []

    eps = [e for e in eps if e.get("IndexNumber") is not None]
    if not eps:
        log(f"[WARN] S{season} 没有任何剧集")
        return []

    # 每集都算一个「绝对集号」：优先文件名里的 E<n>，没有则退回 IndexNumber
    def keynum(e: dict) -> int:
        n = _abs_ep_number(e)
        return n if n is not None else int(e["IndexNumber"])

    eps.sort(key=keynum)

    # 定位当前集：先按绝对集号，再按 IndexNumber，再退回季内序号
    start = None
    for i, e in enumerate(eps):
        if keynum(e) == ep:
            start = i
            break
    if start is None:
        for i, e in enumerate(eps):
            if int(e["IndexNumber"]) == ep:
                start = i
                break
    if start is None:
        # 季内相对编号兜底：文件名说 S03E300，季内可能是第 35 集
        try:
            all_eps = jf.episodes(series_id)
        except Exception:
            all_eps = []
        all_eps = [e for e in all_eps if e.get("IndexNumber") is not None]
        all_eps.sort(key=lambda x: (x.get("ParentIndexNumber", 1), x.get("IndexNumber", 0)))
        for i, e in enumerate(all_eps):
            if e.get("ParentIndexNumber", 1) == season and (
                _abs_ep_number(e) == ep or int(e["IndexNumber"]) == ep
            ):
                # 在全剧序列里定位，再映射回本季窗口
                start = i
                eps = all_eps
                break

    if start is None:
        log(f"[WARN] 在 S{season} 里找不到 E{ep}（已试绝对号/IndexNumber/季内号）")
        return []

    # 季末要跨到下一季：本季切片不足 window+1 时，用全剧列表续上。
    # 否则用户在季末连看，下一季第一集永远不进缓存——那恰好是最容易卡的地方。
    tail = eps[start:start + window + 1]
    if len(tail) < window + 1 and eps is not None:
        try:
            all_eps = jf.episodes(series_id)
        except Exception:
            all_eps = []
        all_eps = [e for e in all_eps if e.get("IndexNumber") is not None]
        all_eps.sort(key=lambda x: (x.get("ParentIndexNumber", 1), x.get("IndexNumber", 0)))
        # 在全剧序列里找到当前集的位置，再往后切
        pos = None
        for i, e in enumerate(all_eps):
            if e.get("Id") and e.get("Id") == tail[0].get("Id"):
                pos = i
                break
        if pos is not None:
            tail = all_eps[pos:pos + window + 1]

    targets: list[dict] = []
    seen: set[str] = set()
    for e in tail:  # 含当前集
        path = _media_path(e, mount)
        if not path or path in seen:
            continue
        seen.add(path)
        targets.append({
            "id": e.get("Id"),
            "name": e.get("Name"),
            "season": e.get("ParentIndexNumber"),
            "episode": keynum(e),
            "path": path,
        })
    return targets


def _validate_cache_dir(cache_dir: Path) -> tuple[Path, Path]:
    """校验缓存目录是不是 rclone 的 VFS 目录，返回 (cache_dir, meta_dir)。

    这是一道**防删数据**的硬门禁。cleanup_ttl 会对 cache_dir 下所有超过 TTL
    的文件执行 unlink，一旦 VFS_CACHE 配成上层目录（比如 /srv/backups/nas），
    整盘媒体库会在一次巡检里被清空——实测该目录下有 1950 个文件 / 2450 GB。

    rclone 的目录结构是固定的：
        <base>/vfs/<remote>/        <- 数据块
        <base>/vfsMeta/<remote>/    <- 元数据
    所以同时要求三个条件，缺一即拒绝运行：
      1. 目录名不能是 vfs / vfsMeta / base 本身这类容器目录
      2. 父目录必须叫 vfs
      3. 兄弟目录 vfsMeta/<同名> 必须存在

    校验不过直接 sys.exit，宁可预取器不启动，也不能让它删掉真实文件。
    """
    p = cache_dir.resolve()
    problems = []

    if p.name in {"vfs", "vfsMeta", ""}:
        problems.append(f"目录名 {p.name!r} 是 rclone 容器目录，不是具体 remote")
    if p.parent.name != "vfs":
        problems.append(f"父目录应为 'vfs'，实际是 {p.parent.name!r}")

    meta = p.parent.parent / "vfsMeta" / p.name
    if not meta.exists():
        problems.append(f"配套 meta 目录不存在: {meta}")

    if problems:
        sys.exit(
            f"[FATAL] VFS_CACHE 校验失败，拒绝执行 TTL 清理（防止误删真实文件）\n"
            f"  当前值: {p}\n"
            + "".join(f"  - {x}\n" for x in problems)
            + "  正确示例: /srv/backups/nas/vfs_cache/vfs/alist\n"
            f"  提示: 若你的 rclone remote 名不是 alist，把最后一段换成实际名字。"
        )
    return p, meta


def cleanup_ttl(cache_dir: Path, max_age_hours: float,
                meta_dir: Path | None = None) -> tuple[int, float]:
    """删除超过 TTL 未被访问的缓存文件。返回 (删除数, 释放GB)。

    与生产一致：rclone 的 vfs 数据和 vfsMeta 必须成对删除，否则 meta 残留
    会让 rclone 以为块还在本地，回源时读不到数据。删完顺手清空目录。
    """
    if (isinstance(max_age_hours, bool)
            or not isinstance(max_age_hours, (int, float))
            or not math.isfinite(max_age_hours)
            or max_age_hours <= 0):
        raise ValueError(
            f"max_age_hours 必须是有限且 > 0 的数字，收到 {max_age_hours!r}"
        )
    if not cache_dir.exists():
        return 0, 0.0
    # 硬门禁：路径不像 rclone VFS 目录就直接退出，绝不静默删
    cache_dir, meta_dir = _validate_cache_dir(cache_dir)

    now = time.time()
    limit = max_age_hours * 3600
    evicted = 0
    freed = 0

    for root, dirs, files in os.walk(cache_dir, topdown=False, onerror=lambda e: None):
        for f in files:
            p = Path(root) / f
            try:
                st = p.stat()
                # 用 atime 和 mtime 里较新的那个，避免 noatime 挂载误删
                last = max(st.st_atime, st.st_mtime)
                if now - last <= limit:
                    continue
                size = st.st_size
                rel = p.relative_to(cache_dir)
                p.unlink()
                meta_p = meta_dir / rel
                if meta_p.exists():
                    try:
                        meta_p.unlink()
                    except OSError:
                        pass
                evicted += 1
                freed += size
            except (OSError, ValueError):
                continue

        # 清理空目录（生产也这么做）
        for d in dirs:
            dp = Path(root) / d
            try:
                if not any(dp.iterdir()):
                    dp.rmdir()
            except OSError:
                pass

    if evicted:
        log(f"[TTL] 清理 {evicted} 个过期缓存，释放 {freed / 1024**3:.2f} GB")
    return evicted, freed / (1024**3)


class Prefetcher:
    def __init__(self, args, mount: Path, cache: Path):
        self.args = args
        self.mount = mount
        self.cache = cache
        self.q: queue.Queue = queue.Queue()
        self.queued: set = set()
        # RLock 而不是 Lock：enqueue() 持锁时会调 save_status()，
        # 后者也要持锁做快照，普通 Lock 会直接死锁。
        self.lock = threading.RLock()
        self.status = {
            "state": "idle",
            "current_playing": None,
            "window_targets": [],
            "current_download": None,
            "completed_cache": [],
            "last_ttl_check": None,
            "disk_free_gb": None,
            "vfs_cache_gb": None,
            "updated_at": None,
        }
        self.thread = threading.Thread(target=self._worker, daemon=True)

    def start(self):
        self.thread.start()

    def save_status(self):
        try:
            # 必须持锁深拷贝：worker 线程在 append completed_cache，
            # 主线程直接 json.dumps(self.status) 会撞上
            # "list changed size during iteration"（RuntimeError，不是 OSError，
            # 原来那个 except OSError 根本接不住），状态文件从此停止更新。
            with self.lock:
                self.status["disk_free_gb"] = round(
                    disk_free_gb(self.mount, str(self.cache)), 2
                )
                stats = vfs_cache_stats()
                self.status["vfs_cache_gb"] = (
                    stats["gb_used"] if stats else round(dir_size_gb(self.cache), 2)
                )
                self.status["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                snapshot = copy.deepcopy(self.status)
            tmp = Path(self.args.status_file + ".tmp")
            tmp.write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            tmp.replace(self.args.status_file)
        except (OSError, RuntimeError, ValueError) as exc:
            log(f"[WARN] 写状态文件失败: {exc}")

    def enqueue(self, targets: list[dict], reason: str = ""):
        with self.lock:
            added = 0
            for t in targets:
                tid = t.get("id") or t.get("path")
                if tid and tid not in self.queued:
                    self.q.put(t)
                    self.queued.add(tid)
                    added += 1
            if added:
                log(f"[WINDOW] 入队 {added} 集（{reason}）")
                self.status["window_targets"] = [
                    {"name": t["name"], "path": t["path"], "episode": t["episode"]}
                    for t in targets
                ]
                self.save_status()

    def _worker(self):
        while running:
            try:
                item = self.q.get(timeout=2.0)
            except queue.Empty:
                continue
            tid = item.get("id") or item.get("path")
            try:
                self._prefetch(item)
            except Exception as exc:
                log(f"[ERROR] 预热失败 {item.get('name')}: {exc}")
            finally:
                # 必须释放：某集因限流失败后若一直留在 queued 里，
                # 用户再看这一集永远不会重新入队，那一集就永远没有缓存；
                # 长时间运行 queued 还会无界增长。
                with self.lock:
                    self.queued.discard(tid)
                self.q.task_done()

    def _prefetch(self, item: dict):
        path = Path(item["path"])
        name = item.get("name", path.name)

        # 门禁 1：磁盘剩余
        free = disk_free_gb(self.mount, str(self.cache))
        if free < self.args.min_free_gb:
            log(f"[PAUSE] 磁盘剩余 {free:.1f}G < {self.args.min_free_gb}G，跳过")
            return

        # 门禁 2：缓存占用（口径与生产一致，用 rclone RC 的 bytesUsed）
        stats = vfs_cache_stats()
        used = stats["gb_used"] if stats else dir_size_gb(self.cache)
        if used > self.args.max_cache_gb:
            log(f"[PAUSE] 缓存已占 {used:.1f}G > {self.args.max_cache_gb}G，跳过")
            return

        # FUSE 掉线时 exists()/stat() 不是返回 False，而是抛
        # OSError: Transport endpoint is not connected。不接住的话整个
        # worker 线程会带着 traceback 死掉，后续所有集都再也不预热。
        try:
            if not path.exists():
                log(f"[SKIP] 文件不存在: {path}")
                return
            size = path.stat().st_size
        except OSError as exc:
            log(f"[ERROR] 访问 {path} 失败（挂载可能掉线）: {exc}")
            return

        # 所有 status 写入都必须持锁：save_status() 在锁内 deepcopy，
        # 若这里裸 append，deepcopy 会撞上「list changed size during iteration」。
        with self.lock:
            self.status["state"] = "prefetching"
            self.status["current_download"] = {"name": name, "size_gb": round(size / 1024**3, 2)}
        self.save_status()

        chunk = self.args.chunk_mb * 1024 * 1024
        read = 0
        t0 = time.time()
        try:
            with open(path, "rb") as fh:
                while True:
                    buf = fh.read(chunk)
                    if not buf:
                        break
                    read += len(buf)
        except OSError as exc:
            log(f"[ERROR] 读取 {name} 失败: {exc}")
            return

        dt = time.time() - t0
        speed = read / dt / (1024**2) if dt > 0 else 0
        log(f"[DONE] {name}  {read / 1024**2:.0f} MB / {dt:.1f}s ({speed:.1f} MB/s)")

        with self.lock:
            if name not in self.status["completed_cache"]:
                self.status["completed_cache"].append(name)
            self.status["state"] = "idle"
            self.status["current_download"] = None
        self.save_status()


def write_once_status(args, evicted: int, freed_gb: float, stats: dict | None) -> None:
    """把 --once 这一轮 TTL 清理的结果写进 --status-file。

    cron 跑完没人看 stdout，只能靠这个文件确认「上次清理是什么时候、
    删了多少、现在缓存多大」。写入同样走 tmp + replace，避免读到半个 JSON。
    """
    payload = {
        "mode": "once",
        "state": "idle",
        "last_ttl_check": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "ttl_hours": args.ttl,
        "ttl_evicted_files": evicted,
        "ttl_freed_gb": round(freed_gb, 2),
        "vfs_cache_gb": stats["gb_used"] if stats else None,
        "disk_free_gb": round(
            disk_free_gb(Path(os.getenv("QUARK_MOUNT", "/srv/backups/nas/quark")),
                         os.getenv("VFS_CACHE", DEFAULT_VFS_CACHE)), 2),
    }
    try:
        tmp = Path(args.status_file + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        tmp.replace(args.status_file)
    except OSError as exc:
        log(f"[WARN] 写状态文件失败: {exc}")


def handle_sigterm(signum, frame):
    global running
    running = False
    log("收到退出信号，正在停止...")


def positive_int(v: str) -> int:
    """argparse 类型：只接受 > 0 的整数。"""
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"需要整数，收到 {v!r}")
    if n <= 0:
        raise argparse.ArgumentTypeError(f"必须 > 0，收到 {n}")
    return n


def non_negative_int(v: str) -> int:
    """argparse 类型：只接受 >= 0 的整数。"""
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"需要整数，收到 {v!r}")
    if n < 0:
        raise argparse.ArgumentTypeError(f"必须 >= 0，收到 {n}")
    return n


def positive_finite_float(v: str) -> float:
    """argparse 类型：只接受有限且 > 0 的浮点数。"""
    try:
        n = float(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"需要数字，收到 {v!r}")
    if not math.isfinite(n) or n <= 0:
        raise argparse.ArgumentTypeError(f"必须是有限且 > 0 的数字，收到 {v!r}")
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="Jellyfin 按需滑动窗口预取守护")
    ap.add_argument("--window", type=non_negative_int, default=DEFAULT_WINDOW_AHEAD,
                    help="往后预取集数")
    ap.add_argument("--ttl", type=positive_finite_float, default=DEFAULT_TTL_HOURS,
                    help="缓存留存小时数")
    ap.add_argument("--min-free-gb", type=positive_finite_float, default=DEFAULT_MIN_FREE_GB)
    ap.add_argument("--max-cache-gb", type=positive_finite_float, default=DEFAULT_MAX_CACHE_GB)
    ap.add_argument("--chunk-mb", type=positive_int, default=DEFAULT_CHUNK_MB)
    ap.add_argument("--poll-sec", type=positive_int, default=DEFAULT_POLL_SEC)
    ap.add_argument("--ttl-check-sec", type=positive_int, default=DEFAULT_TTL_CHECK_SEC)
    ap.add_argument("--status-file", default="/tmp/prefetch_status.json")
    ap.add_argument("--once", action="store_true", help="只跑一轮 TTL 清理然后退出")
    args = ap.parse_args()

    jf_url = os.getenv("JELLYFIN_URL", "http://127.0.0.1:8096")
    jf_key = os.getenv("JELLYFIN_API_KEY", "")
    mount = Path(os.getenv("QUARK_MOUNT", "/srv/backups/nas/quark"))
    cache = Path(os.getenv("VFS_CACHE", DEFAULT_VFS_CACHE))

    # --once 只做本地 TTL 清理，全程不碰 Jellyfin，也不读挂载点。
    # 所以不能强制要求 JELLYFIN_API_KEY / QUARK_MOUNT 存在——否则想用
    # cron 单独跑 TTL 清理就得伪造 key，挂载掉线时也清不了本地缓存。
    if args.once:
        n, gb = cleanup_ttl(cache, args.ttl)
        stats = vfs_cache_stats()
        log(f"TTL 清理完成：{n} 个文件，释放 {gb:.2f} GB")
        log(f"当前 VFS 缓存：{stats['gb_used'] if stats else 'N/A'} GB "
            f"| 磁盘剩余 {disk_free_gb(mount, str(cache)):.1f} GB")
        # 必须落盘：cron 跑完只能从文件确认结果，否则日志一滚就无从追溯。
        write_once_status(args, n, gb, stats)
        return 0

    if not jf_key:
        sys.exit("[error] 请设置 JELLYFIN_API_KEY 环境变量")
    if not mount.exists():
        sys.exit(f"[error] 挂载点不存在: {mount}")

    jf = Jellyfin(jf_url, jf_key)

    signal.signal(signal.SIGTERM, handle_sigterm)
    signal.signal(signal.SIGINT, handle_sigterm)

    log("=== Jellyfin 按需预取守护启动 ===")
    log(f"窗口 +{args.window} 集 | TTL {args.ttl}h | "
        f"磁盘门禁 {args.min_free_gb}G | 缓存门禁 {args.max_cache_gb}G")

    log("启动时先跑一次 TTL 清理...")
    cleanup_ttl(cache, args.ttl)

    pf = Prefetcher(args, mount, cache)
    pf.start()
    pf.save_status()

    last_ttl = time.time()
    last_key = None

    while running:
        try:
            active = None
            for s in jf.sessions():
                np = s.get("NowPlayingItem")
                if not np or np.get("Type") != "Episode":
                    continue
                active = s
                break
            if active is None:
                with pf.lock:
                    pf.status["current_playing"] = None
                last_key = None
            else:
                s = active
                np = s["NowPlayingItem"]
                sid = np.get("SeriesId")
                season = np.get("ParentIndexNumber", 1)
                ep = np.get("IndexNumber", 1)
                key = f"{sid}_S{season}E{ep}"

                with pf.lock:
                    pf.status["current_playing"] = {
                        "user": s.get("UserName"),
                        "series": np.get("SeriesName"),
                        "season": season,
                        "episode": ep,
                        "title": np.get("Name"),
                        "device": s.get("DeviceName"),
                    }

                if key != last_key:
                    log(f"[SESSION] {s.get('UserName')} 正在看 "
                        f"{np.get('SeriesName')} S{season}E{ep} ({s.get('DeviceName')})")
                    targets = find_window(jf, sid, season, ep, args.window, mount)
                    if targets:
                        pf.enqueue(targets, f"用户在播 S{season}E{ep}")
                    last_key = key

            pf.save_status()

        except (urllib.error.URLError, OSError) as exc:
            log(f"[WARN] 连不上 Jellyfin: {exc}")

        if time.time() - last_ttl >= args.ttl_check_sec:
            cleanup_ttl(cache, args.ttl)
            last_ttl = time.time()
            with pf.lock:
                pf.status["last_ttl_check"] = time.strftime("%Y-%m-%d %H:%M:%S")
            pf.save_status()

        time.sleep(args.poll_sec)

    log("已停止。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
