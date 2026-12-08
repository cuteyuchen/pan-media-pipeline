# 网盘影视自动化流水线

一句话要片 → 自动搜源 → 转存网盘 → 挂载入库 → 客厅大屏播放。全程 **0 本地硬盘占用**。

> 本项目是一个 **AI 可执行的部署 Skill**。把 [`SKILL.md`](./SKILL.md) 喂给你的 AI Agent（Claude Code / Codex / Hermes / Cursor 等），它能照着从零把这套环境搭起来，每一步都有验收命令。

---

## 这套东西解决什么问题

想看一部 4K 原盘电影，传统做法是：找种子站 → 挂 qBittorrent → 等几小时 → 手动重命名 → 拖进媒体库。占硬盘、费时间、还得盯着。

这套流水线是：**说一句话，30 秒后电视上就有海报了**。

```
你：「帮我把《沙丘2》4K 原盘搞下来」
 ↓
① 资源聚合搜索，拿到几十个网盘分享链接
② 直连网盘 API 校验每个链接是否还活着、多少集、多大（剔掉失效和引流假视频）
③ 调网盘「保存分享」API，文件直接落进自己的网盘目录
④ 三级刷新：Alist 目录缓存 → rclone VFS 缓存 → Jellyfin 库扫描
⑤ Jellyfin 自动问 TMDB 补海报、演职员表、4K HDR 标签
⑥ 电视/手机打开就是海报墙，点开即播
```

**视频文件从头到尾没进过你的硬盘。** 本地只是一个 FUSE 挂载点，文件实体在网盘，播放时走 CDN。

---

## 架构

```
                    ┌──────────────────────────────────────────┐
   用户：「看沙丘2」 │  家庭宽带机器（必须！不能用云服务器）        │
        │           │                                          │
        ▼           │  ┌────────────┐   ①搜索   ┌───────────┐  │
   ┌─────────┐      │  │ quark-media│─────────▶│  PanSou   │  │
   │   AI    │─────▶│  │    CLI     │          │ 资源聚合   │  │
   │ Agent   │      │  └─────┬──────┘          └───────────┘  │
   └─────────┘      │        │ ②校验 ③转存                      │
                    │        ▼                                 │
                    │  ┌────────────┐                          │
                    │  │  夸克网盘   │  (文件实体在这，不在本地)  │
                    │  └─────┬──────┘                          │
                    │        │ WebDAV                          │
                    │        ▼                                 │
                    │  ┌────────────┐   ④刷新                   │
                    │  │   Alist    │◀────────┐                │
                    │  └─────┬──────┘         │                │
                    │        │ WebDAV         │                │
                    │        ▼                │                │
                    │  ┌────────────┐         │                │
                    │  │   rclone   │  VFS 全量缓存              │
                    │  └─────┬──────┘         │                │
                    │        │ FUSE           │                │
                    │        ▼                │                │
                    │  ┌────────────┐         │                │
                    │  │  Jellyfin  │─────────┘  ④库扫描        │
                    │  └─────┬──────┘                          │
                    └────────┼─────────────────────────────────┘
                             │ HTTP :8096 (仅局域网 / Tailscale)
                             ▼
                  电视 / 手机 / 平板 海报墙点播
```

### 端口一览

| 服务 | 端口 | 暴露范围 |
|---|---|---|
| Alist | 5244 | 局域网（WebDAV 路径 `/dav`） |
| rclone RC | 5572 | **仅 127.0.0.1** |
| Jellyfin | 8096 | 局域网 / Tailscale |
| PanSou | 8888 | 仅 127.0.0.1 |

---

## 技术栈

| 组件 | 版本（实测） | 作用 | License |
|---|---|---|---|
| [quarkpan](https://github.com/lich0821/QuarkPan) | 1.0.5 | 夸克网盘 SDK | MIT |
| [Alist](https://github.com/AlistGo/alist) / [OpenList](https://github.com/OpenListTeam/OpenList) | latest | 网盘 → WebDAV | AGPL-3.0 |
| [rclone](https://github.com/rclone/rclone) | v1.60.1 | WebDAV → 本地 FUSE 挂载 | MIT |
| [Jellyfin](https://github.com/jellyfin/jellyfin) | latest | 媒体库 / 刮削 / 播放 | GPL-2.0 |
| [PanSou](https://github.com/fish2018/pansou) | latest | 网盘资源聚合搜索 | MIT |

实测环境：`Ubuntu 24.04.4 LTS` · `Docker 29.6.2` · `Compose v5.3.1` · `Python 3.12.3`

---

## 快速开始

```bash
git clone <this-repo> && cd <this-repo>

# 完整部署请看 SKILL.md，里面有每一步的验收命令
less SKILL.md

# 已经部署好了，只想用 CLI：
export ALIST_URL=http://127.0.0.1:5244
export ALIST_PASS='你的Alist密码'
export JELLYFIN_API_KEY='你的Jellyfin API Key'

python3 scripts/quark_media.py status
python3 scripts/quark_media.py search "沙丘2"
python3 scripts/quark_media.py save "https://pan.quark.cn/s/xxxx" "" "视频/电影/沙丘2 (2024)"
python3 scripts/quark_media.py refresh "视频/电影"
```

---

## 三条会毁掉整套系统的红线

写在这里是因为都真实踩过：

**1. 必须跑在家庭宽带机器上。** 机房 IP 调网盘 API 会被风控，Cookie 反复被踢。用云服务器等于给自己找麻烦。

**2. 远程播放绝对不能走家庭服务器中转。** 4K 单集 1.5~2GB，家宽上行 30~50Mbps，远程串流几小时就是几十 GB 上行且严重不对称 —— 100% 触发运营商 PCDN 风控，结果是限速到 5Mbps 甚至断网。远程看请用夸克 APP 原生播放，或播放器走 Alist 302 直链（家宽上行 0 消耗）。

**3. 三级刷新少一级就看不见片。** Alist 有目录缓存、rclone VFS 有 dir-cache-time、Jellyfin 只在扫描时读文件系统。三层都得刷。

详见 [`SKILL.md`](./SKILL.md) 第 1 节。

---

## 目录结构规范

Jellyfin 靠目录名认片，不规范就是一片乱码海报：

```
视频/
├── 电影/沙丘2 (2024)/Dune.Part.Two.2024.2160p.mkv
├── 电视剧/小城良方 (2026)/Season 1/小城良方.S01E01.mkv
└── 综艺/极限挑战 (2015)/Season 10/...
```

剧集和剧场版严禁混放：剧场版进 `电影/`，剧集进 `电视剧/`。

---

## 安全

- `.env`、`config/`、`cookies.json`、`rclone.conf` 全部已在 `.gitignore` 里
- 所有凭据走环境变量，源码里零硬编码
- rclone RC 只监听回环
- 网盘 / 媒体库端口不要暴露公网，外网访问走 Tailscale 或 Cloudflare Tunnel

---

## License

MIT
