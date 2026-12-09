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
# 0. 登录态：以服务端返回码为准，本地 expires_at 只当提示
#
# ⚠️ 坑（实测踩过）：quarkpan 的 QuarkAuth._load_cookies() 只看本地
#    cookies.json 里的 expires_at 时间戳，过期就直接返回 None，
#    于是 QuarkClient.is_logged_in() 报 false。
#    但夸克服务端**不会**因为本地时间戳过期而吊销会话——同一份 cookie
#    打 /file/sort 依然 code=0 能列目录。结果 status/search/save 全部误报
#    「未登录」，还会去走扫码流程。
#
#    结论：本地时间戳不能当门禁。真正的判定是拿 cookie 打一次轻量只读
#    接口看返回码：code=0 → 已登录；401/403/31001 → 真未登录；
#    连不上 → unknown（不能误报成未登录）。
# ---------------------------------------------------------------------------
QUARK_API_BASE = "https://drive-pc.quark.cn/1/clouddrive"

# 探针用最小的只读接口：列根目录 1 条。不读内容、不写、不改。
QUARK_PROBE_PATH = "/file/sort"
QUARK_PROBE_PARAMS = {
    "pr": "ucpro",
    "fr": "pc",
    "pdir_fid": "0",
    "_page": 1,
    "_size": 1,
    "_fetch_total": 1,
}

# 明确代表「会话不认了」的业务码（31001 = require login [guest]）
QUARK_AUTH_ERROR_CODES = {31001, 31002, 31003, 31004, 401, 403}


def _fmt_ts(ts: Optional[int]) -> Optional[str]:
    if not isinstance(ts, (int, float)) or ts <= 0:
        return None
    try:
        import datetime

        return datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        return None


def load_cookie_meta(config_dir: Optional[str] = None) -> Dict[str, Any]:
    """读本地 cookies.json，返回 cookie 串 + 元数据。

    只读文件，不做任何过期判断——判断权交给服务端。
    绝不返回/打印 cookie 的值，只给条数、字段名和长度。
    """
    cdir = Path(config_dir or os.environ.get("QUARK_CONFIG_DIR") or DEFAULT_CONFIG_DIR)
    path = cdir / "cookies.json"
    meta: Dict[str, Any] = {
        "config_dir": str(cdir),
        "cookies_file": str(path),
        "exists": path.exists(),
        "cookie_string": None,
        "cookie_count": 0,
        "cookie_names": [],
        "expires_at": None,
        "expires_at_human": None,
        "timestamp": None,
        "timestamp_human": None,
        "local_expired": None,
    }
    if not path.exists():
        return meta

    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as exc:
        meta["read_error"] = f"{type(exc).__name__}: {exc}"
        return meta

    items = data if isinstance(data, list) else data.get("cookies", [])
    if not isinstance(items, list):
        items = []

    pairs = []
    names = []
    for c in items:
        if not isinstance(c, dict):
            continue
        name, value = c.get("name"), c.get("value")
        if name and value is not None:
            names.append(name)
            pairs.append(f"{name}={value}")

    meta["cookie_names"] = names
    meta["cookie_count"] = len(pairs)
    meta["cookie_string"] = "; ".join(pairs) if pairs else None

    if isinstance(data, dict):
        meta["expires_at"] = data.get("expires_at")
        meta["timestamp"] = data.get("timestamp")
        meta["expires_at_human"] = _fmt_ts(data.get("expires_at"))
        meta["timestamp_human"] = _fmt_ts(data.get("timestamp"))
        exp = data.get("expires_at")
        if isinstance(exp, (int, float)) and exp > 0:
            import time as _time

            meta["local_expired"] = int(_time.time()) > exp
    return meta


def check_quark_session(timeout: int = 10) -> Dict[str, Any]:
    """拿本地 cookie 打一次只读探针，以服务端返回码判定登录态。

    返回：
      {"logged_in": True,  "state": "true",    ...}  服务端确认有效
      {"logged_in": False, "state": "false",   "reason": "cookie_expired"|"no_cookie"}
      {"logged_in": None,  "state": "unknown", "reason": "network_error"|"api_error"}

    **绝不触发登录流程**：status 调用它时必须能立刻返回。
    """
    meta = load_cookie_meta()
    out: Dict[str, Any] = {
        "state": "unknown",
        "logged_in": None,
        "reason": None,
        "config_dir": meta["config_dir"],
        "cookies_file": meta["cookies_file"],
        "cookie_count": meta["cookie_count"],
        "cookie_names": meta["cookie_names"],
        "local_expires_at": meta["expires_at_human"],
        "local_timestamp": meta["timestamp_human"],
        "local_expired": meta["local_expired"],
        "note": None,
    }

    if not meta["exists"]:
        out.update(
            state="false",
            logged_in=False,
            reason="no_cookie",
            note=f"未找到 {meta['cookies_file']}，请先扫码登录（quark_media.py login）",
        )
        return out

    if not meta["cookie_string"]:
        out.update(
            state="false",
            logged_in=False,
            reason="no_cookie",
            note="cookies.json 存在但没有可用 cookie 条目，请重新扫码登录",
        )
        return out

    try:
        resp = requests.get(
            f"{QUARK_API_BASE}{QUARK_PROBE_PATH}",
            params=QUARK_PROBE_PARAMS,
            headers={"cookie": meta["cookie_string"]},
            timeout=timeout,
        )
    except requests.exceptions.Timeout:
        out.update(
            state="unknown",
            logged_in=None,
            reason="network_error",
            note=f"探针请求超时（{timeout}s），无法判断登录态——不是未登录",
        )
        return out
    except requests.exceptions.RequestException as exc:
        out.update(
            state="unknown",
            logged_in=None,
            reason="network_error",
            note=f"探针请求失败（{type(exc).__name__}），无法判断登录态——不是未登录",
        )
        return out

    try:
        body = resp.json()
    except ValueError:
        body = {}
    code = body.get("code") if isinstance(body, dict) else None
    message = (body.get("message") if isinstance(body, dict) else "") or ""
    out["http_status"] = resp.status_code
    out["code"] = code

    if resp.status_code == 200 and code == 0:
        out.update(state="true", logged_in=True, reason=None)
        if meta["local_expired"]:
            out["note"] = (
                "本地 expires_at 已过期，但服务端会话仍然有效——"
                "建议重新导出 cookie 更新元数据（不改也能正常用）"
            )
        elif meta["local_expired"] is None:
            out["note"] = "本地 cookies.json 缺少 expires_at 元数据，已按服务端返回判定为已登录"
        return out

    if resp.status_code in (401, 403) or code in QUARK_AUTH_ERROR_CODES:
        out.update(
            state="false",
            logged_in=False,
            reason="cookie_expired",
            note=(
                f"服务端拒绝会话（HTTP {resp.status_code}, code={code}"
                f"{', ' + message[:60] if message else ''}），"
                "cookie 已真实失效，请重新扫码：quark_media.py login"
            ),
        )
        return out

    out.update(
        state="unknown",
        logged_in=None,
        reason="api_error",
        note=f"探针返回无法判定的结果（HTTP {resp.status_code}, code={code}），不是未登录",
    )
    return out


def make_quark_client():
    """构造一个带 cookie 的 QuarkClient（不触发登录）。

    ⚠️ 必须显式传 cookies：QuarkClient(auto_login=False) 的 cookies 是 None，
    每个请求都不带 cookie，等于匿名调用，必 401。而且不能靠 auto_login=True，
    那条路会在本地时间戳过期时进扫码流程，把 status 卡死。
    """
    meta = load_cookie_meta()
    if not meta["cookie_string"]:
        raise RuntimeError(
            f"未找到可用 cookie（{meta['cookies_file']}），请先扫码登录：quark_media.py login"
        )
    return _quark_client_cls()(cookies=meta["cookie_string"], auto_login=False)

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
    client = make_quark_client()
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
            #
            # 但也不能按消息子串猜——`get_share_token` 失败的消息里就带
            # "token"，会被误判成认证失败，于是明明登录着却报「cookie 已过期」。
            # 按异常类型判：只有 AuthenticationError 才算认证问题。
            if _is_auth_error(exc):
                auth_errors += 1
            else:
                net_errors += 1
            continue

    if auth_errors:
        print(
            f"[WARN] {auth_errors} 条因认证失败被跳过，cookie 可能真的失效。"
            f"先跑 `quark-media status` 看 quark_login_state。",
            file=sys.stderr,
        )
    if net_errors and not verified:
        print(
            f"[WARN] {net_errors} 条全部请求失败（分享失效/接口变更/网络），检查网络或网盘接口是否变更。",
            file=sys.stderr,
        )

    return verified


def _is_auth_error(exc: Exception) -> bool:
    """判断异常是否为认证失败。

    只能按异常类型判，不能按消息子串猜：`get_share_token` 失败的消息里
    带 "token" 字样，子串规则会把「分享失效」误报成「cookie 过期」，
    实测出现过 2 条误报。

    依赖缺失时保守返回 False —— 宁可归为网络/资源问题，也不要
    在没装 quark_client 的环境里谎报认证失败。
    """
    try:
        from quark_client.exceptions import AuthenticationError
    except ImportError:
        return False
    return isinstance(exc, AuthenticationError)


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
def _alist_list_error(resp) -> str | None:
    """校验 Alist fs/list 响应；成功返回 None，失败返回可读原因。"""
    if resp.status_code != 200:
        return f"refresh_failed: HTTP {resp.status_code} {resp.text[:120]}"
    try:
        body = resp.json()
    except ValueError:
        return f"refresh_failed: 响应不是 JSON: {resp.text[:120]}"
    if not isinstance(body, dict) or body.get("code") != 200:
        detail = body.get("message") if isinstance(body, dict) else body
        return f"refresh_failed: {detail or resp.text[:120]}"
    return None


def _rclone_error(resp) -> str | None:
    """校验 rclone RC 响应；成功返回 None，失败返回可读原因。"""
    if resp.status_code != 200:
        return f"refresh_failed: HTTP {resp.status_code} {resp.text[:120]}"
    try:
        body = resp.json()
    except ValueError:
        return f"refresh_failed: 响应不是 JSON: {resp.text[:120]}"
    if isinstance(body, dict) and body.get("error"):
        return f"refresh_failed: {body['error']}"
    return None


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
        login_body = login.json()
        if (login.status_code == 200 and isinstance(login_body, dict)
                and login_body.get("code") == 200):
            token = login_body["data"]["token"]
            headers = {"Authorization": token, "Content-Type": "application/json"}
            # 从挂载根开始逐层 refresh: true
            cur = ALIST_QUARK_MOUNT
            list_resp = requests.post(
                f"{ALIST_URL}/api/fs/list",
                headers=headers,
                json={"path": cur, "refresh": True},
                timeout=10,
            )
            list_error = _alist_list_error(list_resp)
            if list_error is None:
                for part in [p for p in target_folder.strip("/").split("/") if p]:
                    cur += f"/{part}"
                    list_resp = requests.post(
                        f"{ALIST_URL}/api/fs/list",
                        headers=headers,
                        json={"path": cur, "refresh": True},
                        timeout=10,
                    )
                    list_error = _alist_list_error(list_resp)
                    if list_error is not None:
                        break
            report["alist"] = list_error or "cache_refreshed"
        else:
            report["alist"] = f"auth_failed: {login.text[:120]}"
    except Exception as e:
        report["alist"] = f"error: {e}"

    # --- 4.2 rclone VFS（需要 --rc --rc-addr 127.0.0.1:5572）---
    try:
        rc = requests.post(
            f"{RCLONE_RC_URL}/vfs/refresh", json={"recursive": True, "dir": ""}, timeout=10
        )
        report["rclone"] = _rclone_error(rc) or "dir_cache_refreshed"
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
            "library_scan_triggered"
            if jf.status_code in (200, 204)
            else f"refresh_failed: HTTP {jf.status_code} {jf.text[:120]}"
        )
    except Exception as e:
        report["jellyfin"] = f"error: {e}"

    return report


def _pipeline_ok(report: Dict[str, Any]) -> bool:
    return all(
        report.get(stage) in {
            "cache_refreshed",
            "dir_cache_refreshed",
            "library_scan_triggered",
        }
        for stage in ("alist", "rclone", "jellyfin")
    )


def _pipeline_failures(report: Dict[str, Any]) -> Dict[str, str]:
    return {
        stage: str(report.get(stage))
        for stage in ("alist", "rclone", "jellyfin")
        if report.get(stage) not in {
            "cache_refreshed",
            "dir_cache_refreshed",
            "library_scan_triggered",
        }
    }


_SAVE_ERROR_KEYS = {
    "error", "err", "error_code", "error_msg", "error_message",
    "fail", "failed", "failure", "reason",
}
_SAVE_MESSAGE_KEYS = {"message", "msg", "detail", "description"}
_SAVE_FAILED_STATUSES = {
    "failed", "fail", "error", "cancelled", "canceled", "aborted",
    "timeout", "timed_out", "rejected",
}
_SAVE_SUCCESS_TEXTS = {
    "ok", "success", "succeed", "succeeded", "done", "completed", "complete",
    "成功", "操作成功",
}
_SAVE_FAILURE_TEXT_MARKERS = (
    "error", "fail", "invalid", "expired", "denied", "forbidden", "not found",
    "cancel", "abort", "reject", "timeout", "timed out", "quota", "no space",
    "失败", "错误", "失效", "过期", "无效", "不存在", "无权限", "权限不足",
    "取消", "超时", "拒绝", "空间不足",
)


def _save_text_failure(value: Any) -> str | None:
    text = str(value).strip()
    if not text:
        return None
    lower = text.lower()
    if lower in _SAVE_SUCCESS_TEXTS:
        return None
    if any(marker in lower for marker in _SAVE_FAILURE_TEXT_MARKERS):
        return text
    return None


def _save_failure_reason(result: Any) -> str | None:
    """判断夸克转存结果；成功返回 None，失败返回可读原因。

    已按 quarkpan 1.0.5（本机实测安装确认）的真实返回结构写：
    save_shared_files 成功时返回夸克 API 原始响应
    {"status": 200, "code": 0, "message": ..., "data": {"task_id": ...},
     "task_result": {"status": 200, "code": 0,
                    "data": {"status": 2, ...}}}，
    其中 status 是 HTTP 状态码（200=成功），code 是业务码（0=成功），
    task_result.data.status 是任务枚举（0=待处理，1=运行中，2=完成，3=失败）。
    失败时该 SDK 直接抛 APIError，不返回失败字典——所以这里只按保守条件
    判失败：明确的错误信号才算失败，未知结构一律不判失败，避免误报。
    """

    def envelope_failure(obj: dict) -> str | None:
        """校验一层夸克 API 信封；成功返回 None，失败返回可读原因。"""
        for key in ("success", "ok", "succeeded"):
            if obj.get(key) is False:
                return f"转存失败：{key}={obj[key]!r}"
        if "code" in obj:
            try:
                code = int(obj["code"])
            except (TypeError, ValueError):
                return f"转存失败：code={obj['code']!r}"
            if code != 0:
                return f"转存失败：code={obj['code']!r}"
        status = obj.get("status")
        if isinstance(status, str):
            if status.strip().lower() in _SAVE_FAILED_STATUSES:
                return f"转存失败：status={status!r}"
        elif isinstance(status, int) and not isinstance(status, bool):
            if status not in (0, 200):
                return f"转存失败：status={status!r}"
        return None

    def message_failure(obj: dict) -> str | None:
        for key in _SAVE_MESSAGE_KEYS:
            value = obj.get(key)
            if not value:
                continue
            text_failure = _save_text_failure(value)
            if text_failure:
                return f"转存失败：{key}={text_failure}"
        return None

    if not result:
        return "转存失败：save_shared_files 返回空结果"
    if not isinstance(result, dict):
        return None

    for key in _SAVE_ERROR_KEYS:
        if result.get(key):
            return f"转存失败：{key}={result[key]}"

    reason = envelope_failure(result)
    if reason:
        return reason

    task = result.get("task_result") or result.get("task")
    if isinstance(task, dict):
        reason = envelope_failure(task)
        if reason:
            return reason
        task_data = task.get("data")
        if isinstance(task_data, dict) and "status" in task_data:
            # 任务枚举：0=待处理，1=运行中，2=完成，3=失败。
            # SDK 在任务失败/超时时直接抛 APIError，所以正常返回里
            # 这里应为 2；只有明确为 3 才判失败。
            if task_data["status"] == 3:
                return "转存失败：转存任务状态=失败"

    reason = message_failure(result)
    if reason:
        return reason
    return None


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

    client = make_quark_client()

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

    out = {
        "success": True,
        "share_id": share_id,
        "title": title,
        "target_folder": folder_name,
        "target_fid": target_fid,
        "file_count": len(file_list),
        "save_result": None,
        "pipeline_sync": None,
    }

    # quarkpan 失败时直接抛 APIError（如分享失效、任务失败、超时），
    # 不返回失败字典；这里接住转成结构化失败，否则调用方只看到 traceback，
    # JSON 输出里永远没有 success 字段。
    try:
        save_res = client.shares.save_shared_files(
            share_id=share_id,
            token=token,
            file_ids=fids,
            target_folder_id=target_fid,
            save_all=True,
            wait_for_completion=True,  # 内部轮询 task，确保真正落盘
        )
    except Exception as e:
        out["success"] = False
        out["error"] = f"转存失败：{e}"
        return out
    out["save_result"] = save_res

    save_error = _save_failure_reason(save_res)
    if save_error:
        out["success"] = False
        out["error"] = save_error
        return out

    if auto_refresh:
        out["pipeline_sync"] = refresh_media_pipeline(folder_name)
        failures = _pipeline_failures(out["pipeline_sync"])
        if failures:
            out["success"] = False
            out["error"] = "pipeline_sync 失败: " + "; ".join(
                f"{stage}={reason}" for stage, reason in failures.items()
            )

    return out


# ---------------------------------------------------------------------------
# 6. 健康检查
# ---------------------------------------------------------------------------
def get_status() -> Dict[str, Any]:
    """健康检查。

    ⚠️ 登录态绝不能走 QuarkClient.is_logged_in()——那玩意儿只看本地
    expires_at，过期就报 false（服务端明明还有效）；更不能用
    auto_login=True，本地时间戳一过期它就去扫码，status 直接卡死。
    这里只打只读探针，服务端返回码说了算。
    """
    ip_info = get_public_ip_info()
    session = check_quark_session()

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
        # 兼容老字段：true / false / null（无法判断）
        "quark_logged_in": session["logged_in"],
        "quark_login_state": session["state"],      # true | false | unknown
        "quark_login_reason": session["reason"],    # cookie_expired | no_cookie | network_error | api_error
        "quark_login_note": session["note"],
        "quark_cookie_count": session["cookie_count"],
        "quark_cookie_fields": session["cookie_names"],
        "quark_local_expires_at": session["local_expires_at"],
        "quark_local_timestamp": session["local_timestamp"],
        "quark_local_expired": session["local_expired"],
        "quark_config_dir": session["config_dir"],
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

    sub.add_parser("status", help="健康检查：出口 IP / 夸克登录 / Alist / rclone / Jellyfin（只报告，不登录）")

    sub.add_parser(
        "login",
        help="扫码登录夸克并写 config/cookies.json（唯一会进入交互式扫码的命令）",
    )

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

    if args.cmd == "login":
        # 唯一允许进入交互式扫码的地方。status/search/save 永不触发登录。
        client = _quark_client_cls()(auto_login=False)
        cookie_str = client.auth.login(force_relogin=True, use_qr=True)
        # 扫码拿到的 cookie 会由 quark_client 自己落盘；这里只报长度，不打印值
        meta = load_cookie_meta()
        print(
            json.dumps(
                {
                    "login": "ok",
                    "cookie_len": len(cookie_str or ""),
                    "cookies_file": meta["cookies_file"],
                    "cookie_count": meta["cookie_count"],
                    "expires_at": meta["expires_at_human"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    if args.cmd == "search":
        try:
            raw = search_media(args.keyword)
            result = verify_and_rank_shares(raw)
        except RuntimeError as exc:  # 无 cookie / 未配置
            print(f"[error] {exc}", file=sys.stderr)
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "save":
        try:
            result = save_share(args.share, args.pwd, args.folder, not args.no_refresh)
        except RuntimeError as exc:
            print(f"[error] {exc}", file=sys.stderr)
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "refresh":
        report = refresh_media_pipeline(args.folder)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if _pipeline_ok(report) else 1

    if args.cmd == "status":
        print(json.dumps(get_status(), ensure_ascii=False, indent=2))
        return 0

    ap.print_help(sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
