#!/usr/bin/env python3
"""
quark-media —— 网盘影视「搜索 → 转存 → 入库 → 播放」一体化 CLI

链路：资源搜索聚合 → 夸克分享链接校验 → 夸克转存 → Alist 缓存刷新
      → rclone VFS 刷新 → Jellyfin 媒体库扫描

设计要点（踩过的坑都在这）：
1. 必须跑在**家庭宽带原生 IP** 上。云服务器机房 IP 调夸克 API 极易触发阿里风控，
   Cookie 被踢、账号被限。本项目所有操作都在家宽机器上执行。
2. 所有凭据走环境变量，禁止硬编码进代码（原版踩过这个坑）。
3. 转存后必须三级联动刷新，否则 Jellyfin 看不到新文件。

用法：
    quark_media.py status
    quark_media.py search "沙丘"
    quark_media.py save <share_url|share_id> [提取码] [目标目录] [--no-refresh]
    quark_media.py refresh [目标目录]

环境变量见 .env.example。
"""
from __future__ import annotations

import argparse
import sys
import os
import json
import re
from pathlib import Path
from typing import Dict, List, Optional, Any

import requests

# ---------------------------------------------------------------------------
# 配置目录：优先 QUARK_CONFIG_DIR，其次脚本同级 config/
#
# ⚠️ 坑：quarkpan 的 get_config_dir() 在未设置 QUARK_CONFIG_DIR 时会退回
#    Path.cwd()/config（当前工作目录），不是脚本目录。
#    所以从别的目录调用（cron、systemd、ssh 远程）会读不到 cookies，
#    status 里 quark_logged_in 就永远是 false。
#    这里显式兜底，保证无论在哪个 cwd 运行都能找到。
# ---------------------------------------------------------------------------
DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent / "config"
if "QUARK_CONFIG_DIR" not in os.environ:
    if DEFAULT_CONFIG_DIR.exists():
        os.environ["QUARK_CONFIG_DIR"] = str(DEFAULT_CONFIG_DIR)
    else:
        user_config = Path.home() / ".quark_config"
        os.environ["QUARK_CONFIG_DIR"] = str(
            user_config if user_config.exists() else DEFAULT_CONFIG_DIR
        )

def _quark_client_cls():
    """延迟导入 QuarkClient。

    quarkpan 是可选依赖（pip install quarkpan）。放在模块顶层会让
    `--help` / `status` 在没装的机器上直接 ImportError 崩掉——连用法都看不到。
    只有真正要调夸克的子命令才需要它。
    """
    try:
        from quark_client import QuarkClient  # noqa: F401
    except ImportError as exc:
        sys.exit(
            f"[error] 缺少依赖 quarkpan：{exc}\n"
            f"        安装：pip install quarkpan（或 pip install -r requirements.txt）"
        )
    return QuarkClient

# ---------------------------------------------------------------------------
# 下游服务地址（全部走本机回环，不暴露公网）
# ---------------------------------------------------------------------------
ALIST_URL = os.getenv("ALIST_URL", "http://127.0.0.1:5244")
ALIST_USER = os.getenv("ALIST_USER", "admin")
ALIST_PASS = os.getenv("ALIST_PASS", "")
ALIST_QUARK_MOUNT = os.getenv("ALIST_QUARK_MOUNT", "/夸克网盘")

RCLONE_RC_URL = os.getenv("RCLONE_RC_URL", "http://127.0.0.1:5572")

JELLYFIN_URL = os.getenv("JELLYFIN_URL", "http://127.0.0.1:8096")
JELLYFIN_API_KEY = os.getenv("JELLYFIN_API_KEY", "")

# 资源搜索聚合服务（PanSou 兼容接口；自建或公共实例）
PANSOU_URL = os.getenv("PANSOU_URL", "")

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"


# ---------------------------------------------------------------------------
# 出口 IP 审计：确认自己在跑家宽而不是机房
# ---------------------------------------------------------------------------
def get_public_ip_info() -> Dict[str, Any]:
    for url in ("https://ipinfo.io/json", "https://api.ipify.org?format=json"):
        try:
            r = requests.get(url, timeout=5)
            if r.status_code == 200:
                return r.json()
        except Exception:
            continue
    return {"ip": "unknown"}


# ---------------------------------------------------------------------------
# 1. 搜索：聚合多个网盘资源搜索源，提取夸克 share_id
# ---------------------------------------------------------------------------
def search_media(keyword: str, max_search: int = 30) -> List[Dict[str, Any]]:
    """从 PanSou 兼容接口聚合搜索夸克分享链接。

    注意：PanHunt 的 /api/search 自 2026 年起需要 AUTH_TOKEN，公开调用返回 401
    （AUTH_TOKEN_MISSING）。所以这里统一走 PanSou 协议，你可以自建 PanSou
    实例，或填一个可用的公共实例到 PANSOU_URL。
    """
    results: List[Dict[str, Any]] = []
    seen: set = set()

    if not PANSOU_URL:
        print(
            "[warn] 未配置 PANSOU_URL，跳过自动搜索。\n"
            "       你可以手动拿到夸克分享链接后直接执行 save 子命令。",
            file=sys.stderr,
        )
        return results

    # 关键词扩展：不带季/清晰度时补全常见后缀，提高命中率
    kw_list = [keyword]
    if not any(k in keyword for k in ["第", "季", "4k", "4K", "1080", "合集"]):
        kw_list += [f"{keyword} 第", f"{keyword} 4K", f"{keyword} 1080P"]

    for kw in kw_list:
        try:
            r = requests.get(
                f"{PANSOU_URL.rstrip('/')}/api/search",
                params={"kw": kw, "cloud_types": "quark"},
                headers={"User-Agent": UA},
                timeout=8,
            )
            if r.status_code != 200:
                continue
            data = r.json()
            # PanSou 返回 merged_by_type.quark[]
            items = (
                data.get("data", {}).get("merged_by_type", {}).get("quark", [])
                or data.get("merged_by_type", {}).get("quark", [])
            )
            for item in items[:max_search]:
                url = item.get("url", "")
                m = re.search(r"/s/([a-zA-Z0-9]+)", url)
                if not m:
                    continue
                sid = m.group(1)
                if sid in seen:
                    continue
                seen.add(sid)
                results.append(
                    {
                        "share_id": sid,
                        "url": f"https://pan.quark.cn/s/{sid}",
                        "pwd": item.get("password", "") or "",
                        "note": item.get("note", "") or "",
                        "source": "pansou",
                    }
                )
            if len(results) >= max_search:
                break
        except Exception:
            continue

    return results


# ---------------------------------------------------------------------------
# 2. 校验 + 排序：直接问夸克「这个分享还活着吗、里面有什么」
# ---------------------------------------------------------------------------
def verify_and_rank_shares(
    shares: List[Dict[str, Any]], max_valid: int = 5
) -> List[Dict[str, Any]]:
    """逐个校验分享有效性，按体积排序，返回真实文件清单。

    这一步是整个流程的关键：搜索结果里大量是失效链接、空目录、几十 MB 的
    引流假视频。必须真实调 get_share_token + get_share_info 才能过滤。
    """
    client = _quark_client_cls()(auto_login=False)
    verified: List[Dict[str, Any]] = []
    auth_errors = 0
    net_errors = 0

    for item in shares:
        sid = item["share_id"]
        pwd = item.get("pwd", "")
        try:
            token = client.shares.get_share_token(sid, pwd)
            info = client.shares.get_share_info(sid, token)
            share_meta = info.get("data", {}).get("share", {})
            file_list = info.get("data", {}).get("list", [])
            if not file_list:
                continue  # 空分享 / 已取消

            title = share_meta.get("title") or item.get("note") or sid
            total_size = share_meta.get("size") or sum(
                f.get("size", 0) for f in file_list
            )
            if not isinstance(total_size, (int, float)):
                total_size = sum(f.get("size", 0) for f in file_list)
            sorted_files = sorted(
                file_list, key=lambda x: x.get("size", 0), reverse=True
            )

            verified.append(
                {
                    "share_id": sid,
                    "url": item["url"],
                    "pwd": pwd,
                    "title": title,
                    "file_count": len(file_list),
                    "size_gb": round(total_size / (1024 ** 3), 2),
                    "source": item.get("source", "unknown"),
                    "sample_files": [
                        {"name": f.get("file_name"), "size": f.get("size", 0)}
                        for f in sorted_files[:5]
                    ],
                }
            )
            if len(verified) >= max_valid:
                break
        except Exception as exc:
            # 不能把所有异常都当成「资源失效」静默吞掉：
            # cookie 过期抛的也是异常，吞掉后 search 返回 []，
            # 用户会以为「网上没这个片」，其实是自己没登录。
            msg = str(exc).lower()
            if any(k in msg for k in ("auth", "login", "token", "cookie", "401", "403")):
                auth_errors += 1
            else:
                net_errors += 1
            continue

    if auth_errors:
        print(
            f"[WARN] {auth_errors} 条因认证失败被跳过，可能 cookie 已过期。"
            f"先跑 `quark-media status` 确认 quark_logged_in。",
            file=sys.stderr,
        )
    if net_errors and not verified:
        print(
            f"[WARN] {net_errors} 条全部请求失败，检查网络或网盘接口是否变更。",
            file=sys.stderr,
        )

    return verified


# ---------------------------------------------------------------------------
# 3. 目录：递归解析或创建 /视频/电影/xxx (2025) 这种多层路径
# ---------------------------------------------------------------------------
def _list_all(client: "QuarkClient", folder_id: str, page_size: int = 100,
              max_pages: int = 50) -> List[Dict[str, Any]]:
    """把目录下所有条目翻页取全。

    只取第一页（100 条）会在父目录条目多时漏掉目标目录，
    于是 resolve_or_create_folder 建一个同名新目录——夸克允许同名，
    片子就存进了影子目录，Jellyfin 永远扫不到。
    """
    out: List[Dict[str, Any]] = []
    for page in range(1, max_pages + 1):
        try:
            res = client.list_files(folder_id=folder_id, page=page, size=page_size)
        except Exception:
            break
        items = res.get("data", {}).get("list", []) or []
        if not items:
            break
        out.extend(items)
        meta = res.get("data", {}).get("metadata", {}) or {}
        total = meta.get("_total") or meta.get("total")
        if isinstance(total, int) and len(out) >= total:
            break
        if len(items) < page_size:
            break
    return out


def resolve_or_create_folder(client: "QuarkClient", folder_path: str) -> str:
    parts = [p.strip() for p in folder_path.strip("/").split("/") if p.strip()]
    if not parts:
        return "0"

    current_fid = "0"
    for part in parts:
        files_list = _list_all(client, current_fid)
        found_fid = None
        for f in files_list:
            if f.get("file_type") == 0 and f.get("file_name") == part:
                found_fid = f.get("fid")
                break

        if found_fid:
            current_fid = found_fid
            continue

        create_res = client.create_folder(folder_name=part, parent_id=current_fid)
        created_fid = create_res.get("data", {}).get("fid") or create_res.get("fid")
        if not created_fid:
            # 并发或缓存导致的竞态，回查一次
            for f in _list_all(client, current_fid):
                if f.get("file_type") == 0 and f.get("file_name") == part:
                    created_fid = f.get("fid")
                    break
        if not created_fid:
            raise RuntimeError(
                f"创建目录失败 '{part}' (parent={current_fid}): {create_res}"
            )
        current_fid = created_fid

    return current_fid


# ---------------------------------------------------------------------------
# 4. 三级联动刷新：Alist 缓存 → rclone VFS → Jellyfin 扫描
# ---------------------------------------------------------------------------
def refresh_media_pipeline(target_folder: str = "视频") -> Dict[str, Any]:
    """转存完成后必须调这个，否则新文件在 Jellyfin 里看不见。

    为什么需要三层：
    - Alist 有目录缓存，不刷新它自己都看不到新目录；
    - rclone VFS 有 dir-cache-time，不刷新挂载点里就是空的；
    - Jellyfin 只在库扫描时才去读文件系统。
    """
    report = {"alist": "not_run", "rclone": "not_run", "jellyfin": "not_run"}

    # --- 4.1 Alist ---
    try:
        login = requests.post(
            f"{ALIST_URL}/api/auth/login",
            json={"username": ALIST_USER, "password": ALIST_PASS},
            timeout=5,
        )
        if login.status_code == 200 and login.json().get("code") == 200:
            token = login.json()["data"]["token"]
            headers = {"Authorization": token, "Content-Type": "application/json"}
            # 从挂载根开始逐层 refresh: true
            cur = ALIST_QUARK_MOUNT
            requests.post(
                f"{ALIST_URL}/api/fs/list",
                headers=headers,
                json={"path": cur, "refresh": True},
                timeout=10,
            )
            for part in [p for p in target_folder.strip("/").split("/") if p]:
                cur += f"/{part}"
                requests.post(
                    f"{ALIST_URL}/api/fs/list",
                    headers=headers,
                    json={"path": cur, "refresh": True},
                    timeout=10,
                )
            report["alist"] = "cache_refreshed"
        else:
            report["alist"] = f"auth_failed: {login.text[:120]}"
    except Exception as e:
        report["alist"] = f"error: {e}"

    # --- 4.2 rclone VFS（需要 --rc --rc-addr 127.0.0.1:5572）---
    try:
        rc = requests.post(
            f"{RCLONE_RC_URL}/vfs/refresh", json={"recursive": True, "dir": ""}, timeout=10
        )
        report["rclone"] = (
            "dir_cache_refreshed" if rc.status_code == 200 else f"status_{rc.status_code}"
        )
    except Exception as e:
        report["rclone"] = f"error: {e}"

    # --- 4.3 Jellyfin ---
    try:
        jf = requests.post(
            f"{JELLYFIN_URL}/Library/Refresh",
            headers={"Authorization": f'MediaBrowser Token="{JELLYFIN_API_KEY}"'},
            timeout=5,
        )
        report["jellyfin"] = (
            "library_scan_triggered" if jf.status_code in (200, 204) else f"status_{jf.status_code}"
        )
    except Exception as e:
        report["jellyfin"] = f"error: {e}"

    return report


# ---------------------------------------------------------------------------
# 5. 转存
# ---------------------------------------------------------------------------
def save_share(
    share_input: str,
    pwd: str = "",
    folder_name: str = "视频",
    auto_refresh: bool = True,
) -> Dict[str, Any]:
    m = re.search(r"/s/([a-zA-Z0-9]+)", share_input)
    share_id = m.group(1) if m else share_input.strip()

    client = _quark_client_cls()(auto_login=False)

    target_fid = resolve_or_create_folder(client, folder_name)

    token = client.shares.get_share_token(share_id, pwd)
    info = client.shares.get_share_info(share_id, token)
    file_list = info.get("data", {}).get("list", [])
    if not file_list:
        return {"success": False, "error": "分享中无有效文件或链接已失效"}

    fids = [f["fid"] for f in file_list if f.get("fid")]
    if not fids:
        return {"success": False, "error": "分享内无可转存 fid（可能全是占位条目）"}
    title = info.get("data", {}).get("share", {}).get("title") or share_id

    save_res = client.shares.save_shared_files(
        share_id=share_id,
        token=token,
        file_ids=fids,
        target_folder_id=target_fid,
        save_all=True,
        wait_for_completion=True,  # 内部轮询 task，确保真正落盘
    )

    out = {
        "success": True,
        "share_id": share_id,
        "title": title,
        "target_folder": folder_name,
        "target_fid": target_fid,
        "file_count": len(file_list),
        "save_result": save_res,
        "pipeline_sync": None,
    }

    if auto_refresh:
        out["pipeline_sync"] = refresh_media_pipeline(folder_name)

    return out


# ---------------------------------------------------------------------------
# 6. 健康检查
# ---------------------------------------------------------------------------
def get_status() -> Dict[str, Any]:
    ip_info = get_public_ip_info()
    client = _quark_client_cls()(auto_login=False)
    logged_in = client.is_logged_in()

    def probe(url: str, method: str = "get") -> bool:
        try:
            r = getattr(requests, method)(url, timeout=3)
            return r.status_code == 200
        except Exception:
            return False

    return {
        "exit_ip": ip_info.get("ip"),
        "city": ip_info.get("city"),
        "org": ip_info.get("org"),
        "quark_logged_in": logged_in,
        "quark_config_dir": os.environ.get("QUARK_CONFIG_DIR"),
        "alist_online": probe(f"{ALIST_URL}/api/public/settings"),
        "rclone_rc_online": probe(f"{RCLONE_RC_URL}/core/version", "post"),
        "jellyfin_online": probe(f"{JELLYFIN_URL}/System/Info/Public"),
    }


def build_parser() -> argparse.ArgumentParser:
    """CLI 结构。

    保持完全向后兼容（文档、cron、脚本里都是这样调的）：
        quark_media.py status
        quark_media.py search "沙丘"
        quark_media.py save <share_url|share_id> [提取码] [目标目录] [--no-refresh]
        quark_media.py refresh [目标目录]

    坑：老代码用 `no_refresh = "--no-refresh" in sys.argv` 判断，若提取码
    字面量恰好是 `--no-refresh` 就会误判成关掉刷新。改成 argparse 的
    store_true 后，位置参数只能按位置填，不会被当成开关。
    """
    ap = argparse.ArgumentParser(
        prog="quark_media.py",
        description="网盘影视「搜索 → 转存 → 入库 → 播放」一体化 CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  quark_media.py status\n"
            "  quark_media.py search \"沙丘\"\n"
            "  quark_media.py save https://pan.quark.cn/s/abcd 1234 \"视频/电影\"\n"
            "  quark_media.py save abcd 1234 --no-refresh\n"
            "  quark_media.py refresh \"视频/电影\"\n"
        ),
    )
    sub = ap.add_subparsers(dest="cmd", metavar="<command>")

    sub.add_parser("status", help="健康检查：出口 IP / 夸克登录 / Alist / rclone / Jellyfin")

    p_search = sub.add_parser("search", help="搜索夸克分享并校验有效性")
    p_search.add_argument("keyword", help="搜索关键词")

    p_save = sub.add_parser("save", help="转存分享到网盘并联动刷新")
    p_save.add_argument("share", help="分享链接或 share_id")
    # nargs="?" 而不是默认值，是为了区分「没给」和「给了空串」
    p_save.add_argument("pwd", nargs="?", default="", help="提取码（无则省略）")
    p_save.add_argument("folder", nargs="?", default="视频", help="目标目录，默认 视频")
    p_save.add_argument("--no-refresh", action="store_true",
                        help="转存后不触发 Alist/rclone/Jellyfin 刷新")

    p_refresh = sub.add_parser("refresh", help="手动触发三级联动刷新")
    p_refresh.add_argument("folder", nargs="?", default="视频", help="目标目录，默认 视频")

    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    # 注意：不加 required=True 的子命令。老版本无参数时打印 usage 并 exit 1，
    # 保持同样的行为，避免 cron 里 `|| true` 之类依赖 exit code 的地方变味。
    args = ap.parse_args(argv)

    if not args.cmd:
        ap.print_help(sys.stderr)
        return 1

    if args.cmd == "search":
        raw = search_media(args.keyword)
        print(json.dumps(verify_and_rank_shares(raw), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "save":
        print(
            json.dumps(
                save_share(args.share, args.pwd, args.folder, not args.no_refresh),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.cmd == "refresh":
        print(json.dumps(refresh_media_pipeline(args.folder), ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "status":
        print(json.dumps(get_status(), ensure_ascii=False, indent=2))
        return 0

    ap.print_help(sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
