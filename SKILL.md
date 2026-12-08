---
name: pan-media-pipeline
description: "Use when deploying or fixing a self-hosted pan-drive media pipeline (quark/Alist/rclone/Jellyfin). AI-executable end-to-end setup."
version: 1.0.0
license: MIT
---

# 网盘影视自动化流水线 —— AI 可执行部署 Skill

> 目标读者：一个能 SSH、能跑命令的 AI Agent（或人类运维）。
> 照着本文件从上到下执行，可以把「一句话要片 → 自动搜源 → 转存网盘 → 挂载入库 → 客厅大屏播放」整套环境从零搭起来。
>
> **每一节末尾都有 `✅ 验收`，必须真实跑通才进入下一节。禁止跳过验收假装完成。**

---

## 0. 这套系统到底在干什么

用户说一句「帮我把《沙丘2》4K 原盘下下来」，系统在 30 秒内完成：

```
① 搜索      资源聚合站（PanSou 协议）→ 拿到一堆 quark 分享链接
② 校验      直连夸克 API 问「这分享还活着吗、多少集、多大」→ 剔掉失效/引流假视频
③ 转存      夸克「保存分享」API → 文件落到自己的网盘目录（不占本地硬盘）
④ 刷新      Alist 目录缓存 → rclone VFS 缓存 → Jellyfin 库扫描（三级缺一不可）
⑤ 刮削      Jellyfin 自动问 TMDB 补海报、演职员表、4K HDR 标签
⑥ 播放      Jellyfin / VidHub / Infuse 直连，或 302 直链走夸克 CDN
```

**核心哲学：视频文件永远不进本地硬盘。** 本地只有一个「挂载点」，文件实体在夸克网盘，播放时由 CDN 直出。这样 4K 原盘不占空间、不用挂种子、不用等下载。

### 组件清单（全部开源，版本为 2026-12 实测）

| 层 | 组件 | 最新版 | 作用 | License |
|---|---|---|---|---|
| 网盘 API | [quarkpan](https://github.com/lich0821/QuarkPan) | 1.0.5 (PyPI) | 夸克网盘 Python SDK，做搜索校验/转存/建目录 | MIT |
| 资源搜索 | [PanSou](https://github.com/fish2018/pansou) | 滚动发布（15.5k★） | 多网盘资源聚合搜索（自建或公共实例） | MIT |
| 挂载聚合 | [Alist](https://github.com/AlistGo/alist) / [OpenList](https://github.com/OpenListTeam/OpenList) | v3.66.0 / v4.2.10 | 把夸克变成 WebDAV/HTTP 文件系统，带缓存与 302 | AGPL-3.0 |
| 本地挂载 | [rclone](https://github.com/rclone/rclone) | v1.76.0（本机跑 v1.60.1） | 把 Alist 的 WebDAV 挂成本地目录（FUSE），带 VFS 全量缓存 | MIT |
| 媒体库 | [Jellyfin](https://github.com/jellyfin/jellyfin) | v12.4 | 扫描目录、TMDB 刮削、海报墙、转码、多端播放 | GPL-2.0 |
| 播放端 | VidHub / Infuse / Fileball / Jellyfin 官方 App | — | 直连 Jellyfin 或 WebDAV | 闭源 App |

> 备选：一体化方案 [MoviePilot](https://github.com/jxxghp/MoviePilot)（GPL-3.0，v3.3.2，12.2k★，活跃）功能更全但假设你有 qBittorrent+PT 站，配置面大。见第 13 节。

> ⚠️ Alist 项目 2025 年被收购后社区分叉出 **OpenList**（AGPL-3.0，仍在活跃维护）。新部署建议优先评估 OpenList；本 skill 的 Alist 配置对两者通用（API 兼容）。

### 可选兜底工具链（网盘没资源时用）

主链路是「网盘转存」，但遇到网盘里压根没有的冷门片，需要本地下载兜底。实测环境里装了：

| 工具 | 实测版本 | 用途 |
|---|---|---|
| ffmpeg | 6.1.1-3ubuntu5 | 转码、混流、切片合并 |
| N_m3u8DL-RE | 0.6.0 | m3u8 在线流嗅探下载（AppleCMS 采集站兜底） |
| qBittorrent | **未安装** | 磁力/BT 离线。本方案没用到，需要再加 |

> 实测环境**没有装 qBittorrent**——因为主链路完全靠网盘转存，不需要挂种子。如果你要补 BT 兜底，`apt install qbittorrent-nox` 或用 linuxserver/qbittorrent 容器即可。
> 注意：本地下载的片子**绝对不要再上传回网盘**，那是数小时跑满家宽上行，直接触发 PCDN 风控。本地就放本地，Jellyfin 多路径聚合一样能看。

---

## 1. 部署前必须接受的 5 条铁律

违反任何一条，整套系统会废掉或账号被封。**这几条都是踩过坑写下来的，不是理论。**

### 铁律 1：必须部署在**家庭宽带**机器上，不能是云服务器

夸克（阿里系）对机房 IP 调用网盘 API 有强风控。用云服务器跑，轻则 Cookie 被踢需要反复扫码，重则账号限速/封禁。

- ✅ 正确：家里的 NAS / 小主机 / 旧笔记本 / 软路由，出口是家宽原生 IP
- ❌ 错误：阿里云/腾讯云/Oracle/Vultr 等任何机房 IP
- 检查方法：`curl -s https://ipinfo.io/json`，`org` 字段应该是运营商（如 `China Unicom`），不能是 `ASxxxx Alibaba` / `Oracle` 之类

### 铁律 2：远程播放**绝对不能**走家庭服务器中转

4K 单集 1.5~2GB，家宽上行通常只有 30~50Mbps。远程串流几小时 = 上行几十 GB 且上下行严重不对称，**100% 触发运营商 PCDN 风控**，后果是限速到 5Mbps / 断网 / 要求签保证书。

- ✅ 远程看：夸克 APP 原生播放（走阿里 CDN，家宽上行 0 消耗），或播放器走 Alist **302 重定向**直链
- ❌ 禁止：远程通过家里的 Jellyfin 中转串流
- 局域网内怎么播都行，千兆直连没这个问题

### 铁律 3：三级刷新必须全做，少一级 Jellyfin 就是看不见

新文件落进网盘后，三处缓存各挡一道：

1. **Alist** 有目录缓存 → 不刷新它自己列不出新目录
2. **rclone VFS** 有 `dir-cache-time` → 不刷新挂载点里就是空的
3. **Jellyfin** 只在库扫描时读文件系统 → 不触发就永远没海报

### 铁律 4：凭据全部走环境变量 / 权限 600 的配置文件

不要像早期版本那样把 `ALIST_PASS`、`JELLYFIN_API_KEY` 硬编码在 .py 里。源码一旦发到 GitHub 就是公开泄露。

### 铁律 5：目录结构必须规范，否则刮削全乱

Jellyfin 靠目录名和文件名认片。规范：

```
视频/
├── 电影/
│   └── 沙丘2 (2024)/                    ← 片名 (年份)
│       └── Dune.Part.Two.2024.2160p.mkv
├── 电视剧/
│   └── 小城良方 (2026)/                 ← 剧名 (年份)
│       └── Season 1/                    ← 必须 Season N
│           ├── 小城良方.S01E01.mkv
│           └── 小城良方.S01E02.mkv
└── 综艺/
    └── 极限挑战 (2015)/
        └── Season 10/
```

**剧集和剧场版严禁混放**：剧场版进 `电影/`，剧集进 `电视剧/`。

---

## 2. 前置条件

```bash
# 目标机（家宽机器）需要
uname -a                        # Linux x86_64 / arm64 均可
docker --version                # >= 20
docker compose version          # >= v2
python3 -V                      # >= 3.8（本项目在 3.12.3 验证）
sudo -v                         # 需要 root 做 mount

# 需要的系统能力
ls /dev/fuse                    # rclone mount 必需
ls /dev/dri                     # 可选，Jellyfin 硬解需要
df -h /path/to/media            # 预留空间给 VFS 缓存（建议 50G+）
```

实测参考环境：`Ubuntu 24.04.4 LTS` / `Docker 29.6.2` / `Compose v5.3.1` / `Python 3.12.3` / `rclone v1.60.1`

### ✅ 验收
```bash
docker run --rm hello-world | head -3
ls -l /dev/fuse
```

---

## 3. 目录规划（先定好，后面全部引用这些变量）

```bash
# ---- 按需修改这一段 ----
export NAS_ROOT=/srv/backups/nas          # 媒体与缓存根目录（大容量盘）
export APP_ROOT=/srv/apps                 # 应用配置目录
export LAN_IP=192.168.1.13                # 本机局域网 IP
export TZ_NAME=Asia/Shanghai
# ------------------------

sudo mkdir -p \
  $NAS_ROOT/{movies,tvshows,variety,photos,downloads,quark,vfs_cache} \
  $APP_ROOT/nas \
  /srv/nas/appdata/{alist,jellyfin/config,jellyfin/cache}
```

> 说明：`movies/tvshows/variety` 是**本地下载**目录（可选，用于 m3u8/磁力兜底）；
> `quark` 是**网盘挂载点**；`vfs_cache` 是 rclone 读缓存。

### ✅ 验收
```bash
ls -d $NAS_ROOT/{movies,tvshows,variety,quark,vfs_cache} && echo OK
```

---

## 4. 部署 Alist（网盘 → WebDAV）

### 4.1 compose 文件

写 `$APP_ROOT/nas/docker-compose.yml`：

```yaml
services:
  alist:
    image: xhofe/alist:latest          # 或 openlistteam/openlist:latest
    container_name: nas-alist
    restart: unless-stopped
    ports:
      - "5244:5244"
    environment:
      - PUID=1000
      - PGID=1000
      - UMASK=022
      - TZ=Asia/Shanghai
    volumes:
      - /srv/nas/appdata/alist:/opt/alist/data
      - /srv/backups/nas:/mount/nas:rslave
```

```bash
cd $APP_ROOT/nas && docker compose up -d alist
```

### 4.2 拿管理员密码

```bash
docker exec -it nas-alist ./alist admin random
# 输出形如：admin / xxxxxxxx   ← 立刻记下来，只显示一次
```

或者指定固定密码：`docker exec -it nas-alist ./alist admin set '你的密码'`

### ✅ 验收
```bash
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:5244/api/public/settings   # 期望 200
```

### 4.3 添加夸克存储（关键一步）

浏览器打开 `http://$LAN_IP:5244` → 登录 → **管理 → 存储 → 添加**：

| 字段 | 填什么 | 说明 |
|---|---|---|
| 驱动 | `夸克网盘 / Quark` | |
| 挂载路径 | `/夸克网盘` | **后面 rclone 的 URL 要用这个路径，必须记住** |
| 根文件夹 ID | `0` | 0 = 网盘根目录 |
| 刷新令牌 | 见下方 4.4 | 核心凭据 |
| 下载并发 | `3` | 太高容易被限速 |
| 分片大小 | `10` | MB |

### 4.4 获取夸克 Refresh Token

三种方式，任选：

**方式 A（推荐，有浏览器）：** 用 `quark-media` CLI 扫码登录，它会自动把 cookie 落到 `config/cookies.json`，Alist 侧可以直接复用。

**方式 B：** 浏览器登录 `pan.quark.cn` → F12 → Application → Cookies → 复制 `__pus` / `__puus` 等，或用 Alist 文档里的「获取 Token」小工具页面粘贴 cookie 换 refresh_token。

**方式 C：** 手机夸克 APP 扫码登录后抓包（抓 `refresh_token` 字段）。

> 🔒 这个 token 等于你网盘的钥匙。**永远不要**提交到 git、贴到聊天里、写进日志。

### 4.5 必须打开的两个开关（否则 302 直链不生效）

Alist 后台 → **设置 → 全局**：

- `签名所有` / `sign_all` → **开启**
- 如果有「WebDAV 代理」相关项 → 保持**关闭**（我们要 302 直链，不要本地中转）

Alist 后台 → **设置 → 预览/代理**：

- `proxy_types` = `m3u8,url`（只代理这两类，视频走直链）
- `proxy_ignore_headers` = `authorization,referer`

> 为什么：开了本地代理 = 视频流经你的家宽上行 → 触发 PCDN 风控（见铁律 2）。只做 302 跳转，播放器直接向夸克 CDN 要分片，家宽上行 0 消耗。

### ✅ 验收（真实验证挂载能列目录）

```bash
TOKEN=$(curl -s -X POST http://127.0.0.1:5244/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"你的密码"}' | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["token"])')

curl -s -X POST http://127.0.0.1:5244/api/fs/list \
  -H "Authorization: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"path":"/夸克网盘","refresh":true}' | head -c 500
```

期望：返回 `{"code":200,...,"content":[...]}`，里面能看到你网盘真实文件。

> ⚠️ 常见失败：`code:500 storage not found` → 存储没加成功；`401` → 密码错；`code:403` → 夸克 token 过期，重新走 4.4。

---

## 5. 部署 rclone 挂载（WebDAV → 本地目录）

### 5.1 配置 remote

```bash
sudo mkdir -p /root/.config/rclone
sudo tee /root/.config/rclone/rclone.conf > /dev/null <<'EOF'
[alist]
type = webdav
url = http://127.0.0.1:5244/dav/夸克网盘/视频
vendor = other
user = admin
pass = 你的Alist密码的混淆值
EOF
sudo chmod 600 /root/.config/rclone/rclone.conf
```

> `pass` 必须是 **rclone obscure** 后的值，不能填明文：
> ```bash
> rclone obscure '你的Alist密码'
> # 把输出粘到 pass = 后面
> ```

> 注意 URL 里的路径：`/dav/夸克网盘/视频` 表示只挂载「视频」子目录，这样挂载点里直接就是 `电影/电视剧/综艺`，Jellyfin 配置更干净。如果你想让挂载点包含整个网盘，改成 `/dav/夸克网盘`。

### ✅ 验收（挂载前先确认 WebDAV 通）
```bash
sudo rclone lsd alist: --config /root/.config/rclone/rclone.conf
```
期望：列出 `电影` `电视剧` `综艺` 等目录。失败就是 Alist 存储或密码问题，回去查第 4 节。

### 5.2 systemd 服务（带 RC 接口，供刷新用）

```bash
sudo tee /etc/systemd/system/rclone-quark.service > /dev/null <<'EOF'
[Unit]
Description=Rclone Mount Alist Quark Video (VFS Full Cache)
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
ExecStart=/usr/bin/rclone mount alist: /srv/backups/nas/quark \
  --config /root/.config/rclone/rclone.conf \
  --allow-other \
  --vfs-cache-mode full \
  --cache-dir /srv/backups/nas/vfs_cache \
  --rc --rc-no-auth --rc-addr 127.0.0.1:5572 \
  --vfs-read-ahead 2G \
  --vfs-cache-max-size 50G \
  --vfs-cache-max-age 48h \
  --vfs-cache-poll-interval 1m \
  --buffer-size 64M \
  --vfs-read-chunk-size 32M \
  --vfs-read-chunk-size-limit 2G
ExecStop=/bin/fusermount -uz /srv/backups/nas/quark
Restart=on-failure
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now rclone-quark.service
```

### 参数为什么这么设（都是调出来的）

| 参数 | 值 | 原因 |
|---|---|---|
| `--vfs-cache-mode full` | | 不设 full，4K 播放会因随机读直接卡死/报错 |
| `--vfs-read-ahead 2G` | 2G | 4K 高码率需要大预读，否则频繁 seek 卡顿 |
| `--vfs-cache-max-size 50G` | 50G | 缓存上限，按你盘大小调 |
| `--vfs-cache-max-age 48h` | 48h | 两天没看的自动清缓存 |
| `--vfs-read-chunk-size 32M` / limit 2G | | 渐进放大块大小，兼顾首播延迟与吞吐 |
| `--rc --rc-no-auth --rc-addr 127.0.0.1:5572` | | 只监听回环，供刷新脚本调 `/vfs/refresh` |
| `--allow-other` | | 让 Jellyfin 容器能读（宿主机 root 挂的） |

### ✅ 验收

```bash
systemctl is-active rclone-quark.service          # active
ls /srv/backups/nas/quark/                        # 应看到 电影 电视剧 综艺
ls /srv/backups/nas/quark/电影/ | head            # 应看到真实片名目录

# RC 接口探活
curl -s -X POST http://127.0.0.1:5572/core/version | head -5
# 期望 {"arch":"amd64",...,"version":"v1.60.1"...}
```

> ⚠️ 如果 `ls` 卡住不动：WebDAV 连不上。先 `systemctl status rclone-quark` 看日志。
> ⚠️ 如果 `ls` 报 `Transport endpoint is not connected`：FUSE 残留，`sudo fusermount -uz /srv/backups/nas/quark` 后重启服务。

---

## 6. 部署 Jellyfin（目录 → 海报墙）

### 6.1 compose 追加

在同一个 `docker-compose.yml` 里加：

```yaml
  jellyfin:
    image: jellyfin/jellyfin:latest
    container_name: nas-jellyfin
    restart: unless-stopped
    ports:
      - "8096:8096"
    environment:
      - TZ=Asia/Shanghai
      - JELLYFIN_PublishedServerUrl=http://192.168.1.13:8096   # 改成本机 LAN IP
    volumes:
      - /srv/nas/appdata/jellyfin/config:/config
      - /srv/nas/appdata/jellyfin/cache:/cache
      # 网盘挂载点（核心）
      - /srv/backups/nas/quark:/media/quark:ro,rslave
      # 本地下载目录（可选兜底）
      - /srv/backups/nas/movies:/media/movies:ro
      - /srv/backups/nas/tvshows:/media/tvshows:ro
      - /srv/backups/nas/variety:/media/variety:ro
    # 硬解（可选，有核显才加）
    devices:
      - /dev/dri:/dev/dri
    group_add:
      - "993"    # render 组 gid，用 `getent group render` 查你的
      - "44"     # video 组 gid
    extra_hosts:
      # 国内 DNS 污染 TMDB，必须写死 IP，否则刮削永远失败
      - "api.themoviedb.org:65.8.20.106"
      - "api.tmdb.org:65.8.20.106"
      - "image.tmdb.org:143.244.49.183"
```

```bash
cd $APP_ROOT/nas && docker compose up -d jellyfin
```

> ⚠️ **`rslave` 很重要**：让容器能感知宿主机挂载点的变化。不加的话 rclone 挂载后容器里可能是空的。

### 6.2 首次配置

打开 `http://$LAN_IP:8096`，走完向导，**语言选中文**。

### 6.3 建三个媒体库

控制台 → 媒体库 → 添加媒体库：

| 库名 | 内容类型 | 文件夹 |
|---|---|---|
| 电影 | 电影 | `/media/quark/电影` + `/media/movies` |
| 电视剧 | 节目 | `/media/quark/电视剧` + `/media/tvshows` |
| 综艺 | 节目 | `/media/quark/综艺` + `/media/variety` |

**一个库可以加多个路径** —— 这就是「网盘 + 本地」无缝融合的关键：同一个海报墙里既显示网盘片，也显示本地下载的片。

其他必开项：

- ✅ 实时监控（`EnableRealtimeMonitor`）
- ✅ 自动系列分组（`EnableAutomaticSeriesGrouping`）
- ✅ 优先使用内置标题（关闭 `EnableEmbeddedTitles`，否则内嵌文件名会盖掉 TMDB 标题）
- ❌ 保存本地元数据（`SaveLocalMetadata` 关掉，元数据存数据库里，别污染网盘目录）

### 6.4 拿 API Key

控制台 → 高级 → API 密钥 → 新建，命名 `quark-media`。记下来，第 7 节要用。

### ✅ 验收
```bash
curl -s http://127.0.0.1:8096/System/Info/Public | head -c 300
# 期望 {"LocalAddress":...,"ServerName":"...","Version":"...","ProductName":"Jellyfin Server"...}

# 确认容器能看到网盘文件（最容易翻车的地方）
docker exec nas-jellyfin ls /media/quark/电影 | head -5
```
**如果这条 `ls` 是空的但宿主机 `ls` 有内容** → 挂载少了 `rslave`，或 Jellyfin 容器启动早于 rclone 挂载。重启 Jellyfin 容器即可。

---

## 7. 部署 quark-media 自动化 CLI

### 7.1 装依赖

```bash
sudo mkdir -p /srv/apps/quark-media && cd /srv/apps/quark-media
python3 -m venv venv
./venv/bin/pip install -U pip
./venv/bin/pip install quarkpan requests
```

> `quarkpan` 是 MIT 协议的夸克网盘 SDK（`lich0821/QuarkPan`，PyPI 名 `quarkpan`）。
> 它内部模块名是 `quark_client`，提供 `QuarkClient` / `.shares` / `.files` 三组 API。

### 7.2 放代码

把本仓库的 `scripts/quark_media.py` 拷到 `/srv/apps/quark-media/quark_media.py`。

### 7.3 配置凭据

```bash
sudo tee /srv/apps/quark-media/.env > /dev/null <<'EOF'
ALIST_URL=http://127.0.0.1:5244
ALIST_USER=admin
ALIST_PASS=你的Alist密码
ALIST_QUARK_MOUNT=/夸克网盘
RCLONE_RC_URL=http://127.0.0.1:5572
JELLYFIN_URL=http://127.0.0.1:8096
JELLYFIN_API_KEY=你的JellyfinAPIKey
PANSOU_URL=
EOF
sudo chmod 600 /srv/apps/quark-media/.env
```

代码读取环境变量；用 systemd 或 wrapper 注入 `.env` 即可。最简单的方式是加一个 wrapper：

```bash
sudo tee /usr/local/bin/quark-media > /dev/null <<'EOF'
#!/bin/bash
set -a; . /srv/apps/quark-media/.env; set +a
exec /srv/apps/quark-media/venv/bin/python3 /srv/apps/quark-media/quark_media.py "$@"
EOF
sudo chmod +x /usr/local/bin/quark-media
```

### 7.4 夸克登录（扫码）

```bash
cd /srv/apps/quark-media
sudo -u $(id -un) QUARK_CONFIG_DIR=/srv/apps/quark-media/config \
  ./venv/bin/python3 -c "
from quark_client import QuarkClient
c = QuarkClient(auto_login=True)
print('cookies ->', c.auth.login(force_relogin=True, use_qr=True))
"
```

终端会打印一个 ASCII 二维码。**用手机夸克 APP 扫码确认**，cookie 会落到 `config/cookies.json`。

> ⏱ 二维码 5 分钟有效。过期就重跑。
> 登录成功后 cookie 通常能撑 1~3 个月，失效时 `search` 会报认证错误，重扫即可。

### ✅ 验收
```bash
quark-media status
```
期望输出（真实字段）：
```json
{
  "exit_ip": "124.90.x.x",
  "city": "Hangzhou",
  "org": "China Unicom",
  "quark_logged_in": true,
  "alist_online": true,
  "rclone_rc_online": true,
  "jellyfin_online": true
}
```

**`quark_logged_in` 必须 true，`org` 必须是运营商而不是机房。** 这两条不过，后面全白搭。

---

## 8. 资源搜索源怎么配

`search` 子命令需要 `PANSOU_URL`。

### 方案 A：自建 PanSou（推荐，稳定）

```bash
docker run -d --name pansou -p 8888:80 \
  --restart unless-stopped \
  ghcr.io/fish2018/pansou:latest
```
然后 `PANSOU_URL=http://127.0.0.1:8888`。

### 方案 B：用公共实例

网上有若干公开的 PanSou 实例，填到 `PANSOU_URL` 即可。公共实例稳定性不可控，且**搜索关键词会经过第三方**，敏感内容别用。

### 方案 C：不要自动搜索，手动给链接

```bash
quark-media save "https://pan.quark.cn/s/xxxxxxxx" "" "视频/电影/沙丘2 (2024)"
```
任何渠道拿到的夸克分享链接都能直接喂进来，`search` 不是必需品。

> ⚠️ **实测坑（2026-12 验证）**：`s.panhunt.com/api/search` 已经需要认证令牌，公开调用返回
> `{"code":"AUTH_TOKEN_MISSING","error":"未授权：缺少认证令牌"}`（HTTP 401）。
> 老教程里的「直接 GET 就能搜」已经失效。所以本 skill 统一走 PanSou 协议。

---

## 9. 完整日常流程（用户视角）

### 9.1 用户说「我想看《沙丘2》」

Agent 执行：

```bash
# ① 搜
quark-media search "沙丘2"
# 返回 JSON 数组，每条含 share_id / title / file_count / size_gb / sample_files
# 挑 size_gb 最大的、file_count 合理的（电影通常是 1，剧集是 N）

# ② 存（目录按第 1 节规范写）
quark-media save "<share_id>" "<提取码>" "视频/电影/沙丘2 (2024)"
# 返回 {"success":true,...,"pipeline_sync":{"alist":"cache_refreshed","rclone":"vfs_cache_purged","jellyfin":"library_scan_triggered"}}
```

### 9.2 剧集（追更场景）

```bash
quark-media save "<share_id>" "" "视频/电视剧/小城良方 (2026)/Season 1"
```

> 追更时**旧的 share_id 会失效**（作者取消分享，API 返回 41012「好友已取消了分享」）。
> 不要死磕同一个 id 反复重试，重新 `search` 拿当天的有效链接。

### 9.3 三级刷新单独跑（转存用了 `--no-refresh` 时）

```bash
quark-media refresh "视频/电影/沙丘2 (2024)"
```

### 9.4 用户在电视/手机上看到片

- **局域网**：Jellyfin App / 网页 `http://$LAN_IP:8096` → 海报墙直接点播（千兆直连，可 4K 原码）
- **外网**：⚠️ **不要**通过家里 Jellyfin 串流（见铁律 2）。改用：
  - 夸克 APP 直接看（走阿里 CDN）
  - 或 VidHub / Infuse / Fileball 配 Alist WebDAV + **开启 302 直链**

### 9.5 播放器接入对照

| 客户端 | 平台 | 连 Jellyfin | 连 WebDAV | 302 直链 | 备注 |
|---|---|---|---|---|---|
| Jellyfin 官方 | iOS/Android/TV/Web | ✅ 原生 | ❌ | 取决于服务端 | 免费，功能全 |
| VidHub | iOS/iPadOS/tvOS/macOS | ✅ | ✅ | ✅ | 免费版够用，刮削漂亮 |
| Infuse | iOS/tvOS/macOS | ✅ | ✅ | ✅ | 体验天花板，杜比需 Pro |
| Fileball | iOS/tvOS | ✅ | ✅ | ✅ | 轻量 |
| VLC | 全平台 | ❌ | ✅ | ✅ | 兜底 |

WebDAV 填法（以 Alist 为例）：
```
协议：WebDAV
地址：http://192.168.1.13:5244/dav
路径：/夸克网盘/视频
账号：admin
密码：你的Alist密码
```

---

## 10. 排错手册

| 症状 | 根因 | 处理 |
|---|---|---|
| `quark-media search` 返回 `[]` | PANSOU_URL 没配 / 实例挂了 | 先 `curl "$PANSOU_URL/api/search?kw=test"` 验证 |
| `search` 报 `AUTH_TOKEN_MISSING` | 用了 panhunt 直连（已失效） | 改走 PanSou |
| `quark_logged_in: false` | cookie 过期 | 重跑 7.4 扫码 |
| 转存 `success:true` 但网盘里没文件 | `wait_for_completion` 没等 | 检查 `save_result` 里的 task 状态；或稍等再 `refresh` |
| 网盘有文件，`ls /srv/backups/nas/quark` 看不到 | Alist 缓存 / rclone VFS 缓存 | `quark-media refresh`，或 `curl -X POST localhost:5572/vfs/refresh -d '{"recursive":"true"}'` |
| 宿主机 `ls` 有，Jellyfin 容器 `ls` 空 | 缺 `rslave` 或启动顺序 | compose 加 `:ro,rslave`，重启 jellyfin |
| Jellyfin 有文件但没海报 | TMDB 被墙 / DNS 污染 | 检查 `extra_hosts` 三个 TMDB IP 是否生效 |
| 播放卡顿、频繁缓冲 | VFS 参数太小 | 加大 `--vfs-read-ahead`、`--buffer-size` |
| `ls` 报 `Transport endpoint is not connected` | FUSE 挂载崩了 | `sudo fusermount -uz /srv/backups/nas/quark && systemctl restart rclone-quark` |
| 家宽被限速到 5Mbps | 走了远程串流触发 PCDN 风控 | 立刻停掉远程串流，改用夸克 APP / 302 直链，打运营商电话解封 |
| 刮削出奇怪片名 | 目录名不规范 | 按第 1 节规范重命名，删库重建 |

---

## 11. 安全与隐私红线

1. **绝不把 `.env`、`cookies.json`、`rclone.conf` 提交到 git**。`.gitignore` 必须包含：
   ```
   .env
   config/
   cookies.json
   cookie.txt
   *.conf
   ```
2. **绝不把 Alist / Jellyfin 端口暴露到公网**。要外网访问走 Tailscale / Cloudflare Tunnel / 反代 + 鉴权。
3. **rclone RC 只监听 127.0.0.1**（`--rc-no-auth` 只在回环安全，暴露出去等于把挂载控制权送人）。
4. **分享给别人用**：在 Alist 里建只读账号 + 限定路径，别给 admin。
5. 网盘账号密码、refresh_token、API Key 一律不落日志、不进聊天记录。

---

## 12. 部署完成验收清单

全部打勾才算部署成功：

- [ ] `quark-media status` → `quark_logged_in: true`，`org` 是运营商
- [ ] `curl $ALIST_URL/api/public/settings` → 200
- [ ] Alist 后台能看到 `/夸克网盘` 存储状态 `work`
- [ ] `sudo rclone lsd alist:` 能列出网盘目录
- [ ] `systemctl is-active rclone-quark` → active
- [ ] `ls /srv/backups/nas/quark/电影` 有真实内容
- [ ] `docker exec nas-jellyfin ls /media/quark/电影` 有同样内容
- [ ] Jellyfin 网页能看到三个媒体库且有海报
- [ ] `quark-media save <测试链接>` 后 30 秒内 Jellyfin 出现新片
- [ ] 手机 Jellyfin App 局域网能播
- [ ] `pan.quark.cn` 网页里能看到转存的文件（确认真的落盘了，不是只写了个记录）

---

## 13. 为什么不用 MoviePilot 之类的一体化方案

[MoviePilot](https://github.com/jxxghp/MoviePilot)（GPL-3.0，v3.3.2，12.2k★，2026-12 仍活跃）功能更全（自动追剧、订阅、RSS），但：

- 它假设你有 **qBittorrent + PT 站**，核心是「下载」而不是「转存」
- 配置面大得多，出问题难定位
- 对「网盘转存」支持是后加的，不如专用脚本直接

本方案的价值是**极简 + 可控**：一条命令、一个 JSON 输出、三级刷新显式可见。适合「我就想让 AI 一句话帮我搞片」的场景。要追剧订阅再上 MoviePilot，两者可以共存（共用同一个 Jellyfin）。

---

## 14. 参考与致谢

- [quarkpan](https://github.com/lich0821/QuarkPan) — MIT，夸克网盘 Python SDK
- [Alist](https://github.com/AlistGo/alist) / [OpenList](https://github.com/OpenListTeam/OpenList) — AGPL-3.0，网盘聚合与 WebDAV
- [rclone](https://github.com/rclone/rclone) — MIT，挂载与 VFS 缓存
- [Jellyfin](https://github.com/jellyfin/jellyfin) — GPL-2.0，媒体服务器
- [PanSou](https://github.com/fish2018/pansou) — MIT，网盘资源聚合搜索
- TMDB — 刮削元数据来源

---

## 15. 附录：生态备选方案（全部经 GitHub API 核实，2026-12）

如果你不想用本 skill 这套组合，或者想补功能，下面这些是真实存在且可用的替代品。
**所有数据来自 `gh api repos/...` 实查，不是抄的二手资料。**

### 15.1 网盘挂载与聚合

| 项目 | 仓库 | Star | License | 最近提交 | 状态 |
|---|---|---|---|---|---|
| Alist | [AlistGo/alist](https://github.com/AlistGo/alist) | 50.5k | AGPL-3.0 | 2026-12-02 | 活跃 |
| OpenList | [OpenListTeam/OpenList](https://github.com/OpenListTeam/OpenList) | 26.1k | AGPL-3.0 | 2026-12-08 | 活跃（Alist 分叉，推荐新项目） |
| rclone | [rclone/rclone](https://github.com/rclone/rclone) | 61.6k | MIT | 2026-12-07 | 活跃 |

> CloudDrive2 是**闭源商业软件**（免费版有功能限制），GitHub 上只有第三方镜像仓库，没有官方源码仓。需要它的「云盘秒传/秒开」特性可以单独评估，但不在开源方案范围内。

### 15.2 夸克网盘自动化

| 项目 | 仓库 | Star | License | 最新版 | 定位 |
|---|---|---|---|---|---|
| quarkpan | [lich0821/QuarkPan](https://github.com/lich0821/QuarkPan) | 164 | MIT | 1.0.5 (PyPI) | **本 skill 使用**。Python SDK，最底层、最灵活 |
| quark-auto-save | [Cp0204/quark-auto-save](https://github.com/Cp0204/quark-auto-save) | 3.2k | AGPL-3.0 | v0.8.7 | 定时自动转存（订阅式），适合「追更」而非「点播」 |
| SmartStrm | [Cp0204/SmartStrm](https://github.com/Cp0204/SmartStrm) | 810 | 未标注 | v0.5.1 | 生成 .strm 文件给 Emby/Jellyfin，省挂载 |

> **选择建议**：要「一句话点播」用 quarkpan（本方案）；要「自动追剧订阅」用 quark-auto-save。两者不冲突。

### 15.3 资源搜索聚合

| 项目 | 仓库 | Star | License | 状态 |
|---|---|---|---|---|
| PanSou | [fish2018/pansou](https://github.com/fish2018/pansou) | 15.5k | MIT | 活跃（2026-10-12），**本 skill 使用** |

> ⚠️ **PanHunt 已不可用**：`s.panhunt.com/api/search` 现在返回 `401 AUTH_TOKEN_MISSING`。GitHub 上也找不到对应的官方开源仓库（`PanHunt/panhunt` 返回 404）。老教程里的这个接口彻底废了。
> Telegram 频道聚合类工具多为闭源/私域分发，无可靠公开仓库，不建议作为长期依赖。

### 15.4 媒体库与刮削

| 项目 | 仓库 | Star | License | 最新版 | 说明 |
|---|---|---|---|---|---|
| Jellyfin | [jellyfin/jellyfin](https://github.com/jellyfin/jellyfin) | 60.3k | GPL-2.0 | v12.4 | **本 skill 使用**，完全开源免费 |
| Emby | [MediaBrowser/Emby](https://github.com/MediaBrowser/Emby) | — | GPL-2.0 | 停更 2024-03 | ⚠️ **现代 Emby 是闭源商业软件**，那个 GPL 仓库只是 2018 年前的开源快照，已废弃 |
| tinyMediaManager | [tinymediamanager/tinymediamanager](https://github.com/tinymediamanager/tinymediamanager) | 8 | — | 2022-03 | 官方仓库近乎空壳，实际是闭源 Java 应用，用它的官网而非 GitHub |

> **Jellyfin vs Emby**：Emby 已闭源且核心功能要付费（硬解、Cinema Mode）。Jellyfin 是它 2018 年的开源分叉，功能基本追平且全免费。**没有理由选 Emby。**

### 15.5 一体化媒体自动化

| 项目 | 仓库 | Star | License | 最新版 | 状态 |
|---|---|---|---|---|---|
| MoviePilot | [jxxghp/MoviePilot](https://github.com/jxxghp/MoviePilot) | 12.3k | GPL-3.0 | v3.3.2 (2026-12-07) | 活跃 |
| CloudSaver | [jiangrui1994/CloudSaver](https://github.com/jiangrui1994/CloudSaver) | 9.5k | MIT | 滚动发布 | 活跃（2026-11-21） |

> ⚠️ 注意仓库名：`xiangwushuo/CloudSaver` 和 `CloudSaver/CloudSaver` 都是 404，真实仓库是 **`jiangrui1994/CloudSaver`**。
> ⚠️ **nas-tools 已死**：`jxxghp/nas-tools` 返回 404（作者删库），只有第三方 fork（如 `dezhishen/another-nas-tools`，已 archived）。**不要再用 nas-tools 教程。** 作者的重心已全部转到 MoviePilot。

### 15.6 播放器客户端

| 客户端 | 平台 | Jellyfin 直连 | WebDAV | 302 直链 | 价格 |
|---|---|---|---|---|---|
| Jellyfin 官方 | iOS/Android/TV/Web | ✅ 原生 | ❌ | 服务端决定 | 免费开源 |
| VidHub | iOS/iPadOS/tvOS/macOS | ✅ | ✅ | ✅ | 免费版够用 |
| Infuse | iOS/tvOS/macOS | ✅ | ✅ | ✅ | 杜比/高级音频需 Pro 订阅 |
| Fileball | iOS/tvOS | ✅ | ✅ | ✅ | 买断 |
| SenPlayer | iOS | ✅ | ✅ | ✅ | 买断 |
| VLC | 全平台 | ❌ | ✅ | ✅ | 免费开源（兜底） |

> 这些都是**闭源商业 App**，无法从 GitHub 核实版本。表格依据各 App 官方文档的功能说明，非 GitHub API 数据。

### 15.7 一句话选型

- **想省事、要开源、不想花钱** → 本 skill 这套（Alist/OpenList + rclone + Jellyfin + quarkpan）
- **想自动追剧订阅** → 加 quark-auto-save 或上 MoviePilot
- **想少配一层挂载** → 用 SmartStrm 生成 .strm 文件代替 rclone mount
- **不要选** → Emby（闭源收费）、nas-tools（已删库）、PanHunt（接口失效）、CloudDrive2（闭源）
