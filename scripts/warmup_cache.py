#!/usr/bin/env python3
"""
warmup_cache.py —— 把网盘文件顺序读一遍，让 rclone VFS 缓存落盘

用途：冷缓存首次播放要等回源。提前预热后，正式播放零等待。

用法：
    # 预热单个文件
    python3 warmup_cache.py "/srv/backups/nas/quark/电影/沙丘2 (2024)/xxx.mkv"

    # 预热整个目录下所有视频
    python3 warmup_cache.py --dir "/srv/backups/nas/quark/电影/沙丘2 (2024)"

    # 只看会做什么，不真读
    python3 warmup_cache.py --dir "..." --dry-run

    # 调整分块与磁盘安全阀
    python3 warmup_cache.py <file> --chunk-mb 16 --min-free-gb 20

设计要点（与生产脚本 warmup_movies.py 对齐）：
  * 16MB 分块顺序读，最大化 VFS read-ahead 命中
  * 每 5 秒汇报进度
  * 剩余磁盘 < min_free_gb 立即中止，避免写满缓存盘
  * 状态写 JSON，可被外部监控读取
  * 串行处理，绝不并发（并发会打满家宽并触发夸克限流）
"""

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path

VIDEO_EXT = {".mkv", ".mp4", ".avi", ".mov", ".ts", ".m2ts", ".wmv", ".flv", ".webm"}

DEFAULT_CHUNK_MB = 16
DEFAULT_MIN_FREE_GB = 20
DEFAULT_STATUS_FILE = "/tmp/warmup_status.json"
REPORT_INTERVAL = 5.0  # 秒


def human(nbytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if nbytes < 1024 or unit == "TB":
            return f"{nbytes:.2f} {unit}"
        nbytes /= 1024
    return f"{nbytes:.2f} TB"


def _is_fuse_path(p: Path) -> bool:
    """判断路径是否落在 FUSE 挂载点内（rclone mount 就是 FUSE）。

    两个必须避开的坑：
      1. p 本身正好等于挂载点时，只判 `startswith(mnt + "/")` 会漏判，
         导致 statvfs 读到网盘配额（实测 1PB）当成磁盘剩余。必须单独比等值。
      2. rstrip("/") 只能打在挂载点上，打到 fstype 上会让根挂载 "/" 变空串。
    """
    sp = str(p).rstrip("/") or "/"
    try:
        with open("/proc/mounts", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mnt = parts[1].rstrip("/") or "/"
                fstype = parts[2]
                if fstype.startswith("fuse") and (sp == mnt or sp.startswith(mnt + "/")):
                    return True
    except OSError:
        pass
    return False


def _mount_table() -> list[tuple[str, str, int | None]]:
    """解析 /proc/mounts 成 [(挂载点, fstype, st_dev)]。

    顺带 stat 一次挂载点拿 st_dev：同一块盘可能有 bind mount / 多层挂载，
    只有 st_dev 能说明「这个目录到底落在哪个设备上」。
    """
    rows: list[tuple[str, str, int | None]] = []
    try:
        with open("/proc/mounts", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mnt = parts[1].replace("\\040", " ")
                fstype = parts[2]
                try:
                    dev = os.stat(mnt).st_dev
                except OSError:
                    dev = None
                rows.append((mnt, fstype, dev))
    except OSError:
        pass
    return rows


def _real_disk_for(p: Path) -> Path | None:
    """沿目标路径向上找第一个**非 FUSE** 的真实挂载点。

    为什么不能硬编码：文档允许用户改 NAS_ROOT（见 SKILL.md 第 3 节），
    盘从 /srv/backups 挪到 /data 之后，写死 /srv/backups 的安全阀要么查不到、
    要么查到一块不相干的盘，误判「磁盘充足」然后把真实磁盘写满。
    """
    rows = _mount_table()
    if not rows:
        return None
    sp = str(p).rstrip("/") or "/"

    def covers(mnt: str) -> bool:
        m = mnt.rstrip("/") or "/"
        return sp == m or sp.startswith(m + "/")

    # 按挂载点深度从深到浅，最长前缀 = 真正承载这个路径的挂载点
    covering = sorted((r for r in rows if covers(r[0])),
                      key=lambda r: len(r[0]), reverse=True)
    if not covering:
        return None

    # 情况一：目标本身不在 FUSE 上 —— 用它的 st_dev 反查同设备的挂载点。
    # 这比按目录名猜可靠：盘换位置、bind mount 都能对上。
    try:
        pdev = os.stat(p).st_dev
    except OSError:
        pdev = None
    if pdev is not None:
        for mnt, fstype, dev in covering:
            if dev == pdev and not fstype.startswith("fuse"):
                return Path(mnt)

    # 情况二：目标在 FUSE 里（st_dev 是 fuse 的），向上退到第一个非 FUSE 挂载点
    for mnt, fstype, _dev in covering:
        if not fstype.startswith("fuse"):
            return Path(mnt)
    return None


def free_gb(path: Path) -> float:
    """返回 path 所在**真实磁盘**的剩余 GB。

    坑：如果 path 在 FUSE 挂载点（如 rclone mount）里，statvfs 会返回
    网盘配额而非本地磁盘（实测 1048576 GB = 恰好 1 PB），磁盘安全阀彻底失效。
    所以先识别 FUSE，命中就沿目标路径向上找第一个非 FUSE 真实挂载点。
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

    # FUSE 上或取不到：$WARMUP_DISK_CHECK → 目标路径的真实挂载点 → /
    candidates: list[str] = []
    env_check = os.getenv("WARMUP_DISK_CHECK")
    if env_check:
        candidates.append(env_check)
    real = _real_disk_for(p)
    if real is not None:
        candidates.append(str(real))
    candidates.append("/")

    for fallback in candidates:
        fp = Path(fallback)
        try:
            if not fp.exists() or _is_fuse_path(fp):
                continue
            return shutil.disk_usage(fp).free / (1024**3)
        except OSError:
            continue
    return 0.0



def dump_status(status: dict, status_file: str) -> None:
    """原子写状态 JSON：tmp + replace，监控不会读到半个文件。"""
    try:
        tmp = status_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(status, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, status_file)
    except OSError:
        pass


def collect_targets(args) -> list[Path]:
    # FUSE 掉线时 is_file()/is_dir()/rglob 抛 OSError（Transport endpoint is
    # not connected），不是返回 False。不接住的话用户只看到一大段 traceback。
    try:
        if args.file:
            p = Path(args.file)
            if not p.is_file():
                sys.exit(f"[error] 文件不存在: {p}")
            return [p]

        d = Path(args.dir)
        if not d.is_dir():
            sys.exit(f"[error] 目录不存在: {d}")
        files = sorted(
            f for f in d.rglob("*") if f.is_file() and f.suffix.lower() in VIDEO_EXT
        )
    except OSError as exc:
        sys.exit(
            f"[error] 访问路径失败: {exc}\n"
            f"        如果报 'Transport endpoint is not connected'，说明 FUSE 挂载掉线了，"
            f"先修挂载：sudo fusermount -uz <挂载点> && sudo systemctl restart rclone-quark"
        )
    if not files:
        sys.exit(f"[error] 目录下没有视频文件: {d}")
    return files


def warm_one(path: Path, chunk_bytes: int, min_free: float, status: dict,
             status_file: str | None = None) -> dict:
    try:
        size = path.stat().st_size
    except OSError as exc:
        # 挂载在遍历完到真读之间掉了：也要落一条 error 记录，不能凭空跳过
        entry = {
            "name": path.name,
            "path": str(path),
            "size_bytes": 0,
            "size_human": "0.00 B",
            "bytes_read": 0,
            "percent": 0.0,
            "speed_mb_s": 0.0,
            "state": f"error: stat 失败: {exc}",
        }
        status["files"].append(entry)
        status["status"] = "error"
        print(f"[error] 读取 {path.name} 的文件信息失败: {exc}", flush=True)
        return entry
    entry = {
        "name": path.name,
        "path": str(path),
        "size_bytes": size,
        "size_human": human(size),
        "bytes_read": 0,
        "percent": 0.0,
        "speed_mb_s": 0.0,
        "state": "in_progress",
    }
    status["files"].append(entry)

    print(f"[start] {path.name} ({human(size)}) | 磁盘剩余 {free_gb(path):.1f} GB", flush=True)

    read = 0
    t0 = time.time()
    last_t = t0
    last_bytes = 0

    try:
        with open(path, "rb") as fh:
            while True:
                # 磁盘安全阀
                if free_gb(path) < min_free:
                    entry["state"] = "aborted_low_disk"
                    status["status"] = "aborted"
                    print(
                        f"[abort] 磁盘剩余 < {min_free}GB，中止。缓存盘快满了。",
                        flush=True,
                    )
                    return entry

                chunk = fh.read(chunk_bytes)
                if not chunk:
                    break
                read += len(chunk)

                now = time.time()
                if now - last_t >= REPORT_INTERVAL:
                    speed = (read - last_bytes) / (now - last_t) / (1024**2)
                    avg = read / (now - t0) / (1024**2) if now > t0 else 0
                    pct = read / size * 100 if size else 100.0
                    entry.update(
                        bytes_read=read,
                        percent=round(pct, 1),
                        speed_mb_s=round(speed, 2),
                        avg_speed_mb_s=round(avg, 2),
                    )
                    print(
                        f"[{pct:5.1f}%] {human(read)} / {human(size)}  "
                        f"now {speed:.2f} MB/s  avg {avg:.2f} MB/s",
                        flush=True,
                    )
                    # 文档 7.5.4 说「状态实时写入」——所以进度回调里就要落盘，
                    # 不能等整个文件读完。大文件要跑十几分钟，中途崩了/被 kill
                    # 时外部监控只能看到上一次的文件级快照。
                    if status_file:
                        dump_status(status, status_file)
                    last_t, last_bytes = now, read

    except OSError as exc:
        entry["state"] = f"error: {exc}"
        status["status"] = "error"
        print(f"[error] 读取失败: {exc}", flush=True)
        return entry

    dt = time.time() - t0
    avg = read / dt / (1024**2) if dt > 0 else 0

    # 一个字节都没读到，却报 completed 是最坑的假成功：
    # 用户以为预热好了，实际缓存里啥都没有，第一次播放照样回源卡顿。
    if read == 0 and size > 0:
        entry.update(
            bytes_read=0,
            percent=0.0,
            state="empty_read",
            avg_speed_mb_s=0.0,
            duration_s=round(dt, 1),
        )
        status["status"] = "error"
        print(
            f"[error] {path.name} 读到 0 字节（文件 {human(size)}）。"
            f"检查 --chunk-mb 是否为正、挂载是否正常。",
            flush=True,
        )
        return entry

    entry.update(
        bytes_read=read,
        percent=100.0,
        state="completed",
        avg_speed_mb_s=round(avg, 2),
        duration_s=round(dt, 1),
    )
    print(f"[done] {path.name}  {human(read)} in {dt:.1f}s (avg {avg:.2f} MB/s)", flush=True)
    return entry


def positive_int(v: str) -> int:
    """argparse 类型：只接受 > 0 的整数。

    --chunk-mb 0 会让 fh.read(0) 立刻返回空、循环直接 break，
    结果「0 字节读完却报 completed」——最坑的假成功。
    """
    try:
        n = int(v)
    except ValueError:
        raise argparse.ArgumentTypeError(f"需要整数，收到 {v!r}")
    if n <= 0:
        raise argparse.ArgumentTypeError(f"必须 > 0，收到 {n}（0 等于一个字节都不读）")
    return n


def main() -> int:
    ap = argparse.ArgumentParser(description="预热 rclone VFS 缓存")
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("file", nargs="?", help="单个视频文件路径")
    src.add_argument("--dir", help="目录（递归找视频文件）")
    ap.add_argument("--chunk-mb", type=positive_int, default=DEFAULT_CHUNK_MB,
                    help="分块大小 MB（必须 > 0，否则等于一个字节都不读）")
    ap.add_argument("--min-free-gb", type=float, default=DEFAULT_MIN_FREE_GB,
                    help="磁盘剩余低于此值则中止")
    ap.add_argument("--status-file", default=DEFAULT_STATUS_FILE, help="状态 JSON 输出路径")
    ap.add_argument("--dry-run", action="store_true", help="只列出目标不实际读取")
    args = ap.parse_args()

    targets = collect_targets(args)
    try:
        total = sum(f.stat().st_size for f in targets)
    except OSError as exc:
        sys.exit(f"[error] 统计文件大小失败（挂载可能掉线）: {exc}")

    print(f"目标 {len(targets)} 个文件，共 {human(total)}")
    for f in targets:
        try:
            print(f"  - {f}  ({human(f.stat().st_size)})")
        except OSError as exc:
            print(f"  - {f}  (读取大小失败: {exc})")

    if args.dry_run:
        print("\n[dry-run] 未实际读取。")
        return 0

    if free_gb(Path(args.file or args.dir)) < args.min_free_gb:
        sys.exit(f"[error] 磁盘剩余不足 {args.min_free_gb}GB，拒绝开始。")

    status = {
        "status": "running",
        "start_time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total_files": len(targets),
        "total_bytes": total,
        "files": [],
    }

    chunk_bytes = args.chunk_mb * 1024 * 1024
    for idx, path in enumerate(targets, 1):
        print(f"\n=== [{idx}/{len(targets)}] {path.name} ===", flush=True)
        warm_one(path, chunk_bytes, args.min_free_gb, status, args.status_file)
        dump_status(status, args.status_file)

    # 汇总状态不能无条件写 completed：中途被磁盘安全阀中止、
    # 或某个文件读到 0 字节，都必须如实反映，否则外部监控会漏报。
    states = [f.get("state") for f in status["files"]]
    if not states:
        status["status"] = "completed"
    elif all(s == "completed" for s in states):
        status["status"] = "completed"
    elif any(s and s.startswith("error") for s in states):
        status["status"] = "error"
    elif any(s and s.startswith("aborted") for s in states):
        status["status"] = "aborted"
    else:
        status["status"] = "partial"
    status["end_time"] = time.strftime("%Y-%m-%d %H:%M:%S")
    dump_status(status, args.status_file)

    ok = sum(1 for f in status["files"] if f["state"] == "completed")
    print(f"\n=== 完成：{ok}/{len(targets)} 个文件已预热 ===")
    print(f"状态文件: {args.status_file}")
    return 0 if ok == len(targets) else 1


if __name__ == "__main__":
    sys.exit(main())
