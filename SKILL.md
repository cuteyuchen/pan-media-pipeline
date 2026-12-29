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

## 执行约定（AI 必读，先读完再动手）

### 你的角色

你是一个有 SSH 权限、能跑 shell 的 Agent。用户可能只说一句「帮我部署这套影音库」。你要：

1. **先把第 2 节前置条件全部验一遍**，不满足就停下来告诉用户缺什么，不要硬着头皮往下装
2. **按 3 → 4 → 5 → 6 → 7 的顺序部署**，这个顺序有依赖关系，不能跳
3. **每节跑完的 `✅ 验收` 必须真跑**，输出贴进你的汇报里。验收不过就停下排查，不要「大概应该可以了」继续往下
4. **遇到需要人工介入的步骤**（扫码登录、设密码、拿 API Key），明确告诉用户「现在需要你做 X」，然后等
5. **不要自己编造版本号、路径、端口**。本文档里没写的一律先 `docker --version` / `ls` / `curl` 查了再说

### 需要用户亲自做的事（你无法代劳）

| 步骤 | 在哪节 | 用户要做什么 |
|---|---|---|
| 夸克扫码登录 | 7.4 | 手机夸克 APP 扫终端打印的二维码 |
| 设置 Alist 密码 | 4.2 | 给一个密码，或让 Alist 随机生成后抄下来 |
| 生成 Jellyfin API Key | 6.4 | 在 Jellyfin 后台点「创建 API 密钥」 |
| 确认网盘有空间 | 2 | 夸克免费号只有 10G，4K 原盘一部就 60G+ |

### 占位符约定

本文档里所有 `<尖括号>` 包起来的内容都要你或用户替换成真实值，**不要原样写进配置文件**。

```bash
export NAS_ROOT=/srv/backups/nas     # 改这里：媒体盘挂载点
export APP_ROOT=/srv/apps            # 改这里：应用目录
export LAN_IP=<本机局域网IP>          # 改这里：ip -4 addr 查
```

### 绝对不能做的事

- ❌ 在云服务器 / 机房 IP 上部署（见铁律 1，必被风控）
- ❌ 把 `.env`、`config/cookies.json`、Jellyfin API Key 提交到 git 或贴进聊天
- ❌ 远程播放走家里 Jellyfin 中转（见铁律 2，会触发 PCDN 风控断网）
- ❌ 跳过三级刷新（见铁律 3，少一级就是看不见片）
- ❌ 验收失败还报告「部署成功」

### 交付时怎么汇报

给用户一份这样的清单，每项都是真实命令输出：

```
✅ 前置条件     Ubuntu 24.04.4 / Docker 29.6.2 / Python 3.12.3 / /dev/fuse 存在
✅ Alist        v3.66.0 运行中，http://<IP>:5244 可访问，存储「夸克网盘」status=work
✅ rclone       v1.60.1 挂载 /srv/backups/nas/quark，VFS full 50G，rc:5572 在线
✅ Jellyfin     v12.4 运行中，http://<IP>:8096，3 个媒体库已扫描
✅ quark-media  status 全绿，quark_logged_in=true，org=<运营商>
✅ 端到端       转存测试片 → 三级刷新全绿 → Jellyfin 海报出现
```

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
| N_m3u8DL-RE | 0.6.0-beta | m3u8 在线流嗅探下载（AppleCMS 采集站兜底） |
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

> 📦 **先拿到仓库**。后文所有 `scripts/xxx.py` 都是**相对仓库根目录**的路径，没有这一步你会找不到文件。
>
> ```bash
> git clone https://github.com/cuteyuchen/pan-media-pipeline.git
> cd pan-media-pipeline
> ```
>
> 下文出现的 `scripts/quark_media.py`、`scripts/prefetch_daemon.py`、`scripts/warmup_cache.py` 均指此目录下的文件。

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

# rclone 必须装好，第 5 节的 unit 直接引用 /usr/bin/rclone
rclone version || curl https://rclone.org/install.sh | sudo bash
# 要求 v1.60+（vfs-cache-mode full 与 --rc 参数自该版本起稳定）
```

实测参考环境：`Ubuntu 24.04.4 LTS` / `Docker 29.6.2` / `Compose v5.3.1` / `Python 3.12.3` / `rclone v1.60.1`

#### 架构差异（ARM 用户必看）

本文档在 **x86_64** 上完整验证过。如果你在 ARM（如树莓派、Oracle Ampere、部分 NAS）上部署：

| 项 | x86_64 | ARM64 | 处理 |
|---|---|---|---|
| Alist / rclone / Jellyfin 镜像 | ✅ 官方多架构 | ✅ 官方多架构 | 直接拉，Docker 自动选对架构 |
| Jellyfin 硬解 | `/dev/dri` + VAAPI | ⚠️ 多数 ARM 板无 VPU 直通 | 关掉硬解，软解 4K 会卡；或只播 1080p |
| quarkpan | ✅ | ✅ 纯 Python，无二进制 | 无差异 |
| rclone mount | ✅ | ✅ | 无差异，`/dev/fuse` 必需 |

查架构：`uname -m`（`x86_64` / `aarch64`）。**ARM 上不要指望 4K 硬解**，这是硬件限制不是配置问题。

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
export APP_ROOT=/srv/apps                 # 应用代码目录
export APPDATA_ROOT=/srv/nas/appdata      # 应用配置/数据目录（compose 里挂的就是这个）
export LAN_IP=<本机局域网IP>              # 如 192.168.1.50，用 `ip -4 addr` 查
export TZ_NAME=Asia/Shanghai
# ------------------------

sudo mkdir -p \
  $NAS_ROOT/{movies,tvshows,variety,photos,downloads,quark,vfs_cache} \
  $APPDATA_ROOT/{alist,jellyfin/config,jellyfin/cache}
```

> ⚠️ `APPDATA_ROOT` 和 `APP_ROOT` 是**两个不同的地方**，不要混：
> - `APP_ROOT`（`/srv/apps`）= 程序代码、venv、compose 文件
> - `APPDATA_ROOT`（`/srv/nas/appdata`）= Alist/Jellyfin 的配置与数据库，`docker-compose.yml` 里硬编码挂的就是这个路径
>
> 建错了目录，Jellyfin 起来会是个全新实例（海报墙全空），因为它读不到原配置。

> 说明：`movies/tvshows/variety` 是**本地下载**目录（可选，用于 m3u8/磁力兜底）；
> `quark` 是**网盘挂载点**；`vfs_cache` 是 rclone 读缓存。

### ✅ 验收
```bash
# 注意：变量不会跨代码块保留。若新开终端，先把第 3 节 export 那几行重新执行一遍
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
| **Cookie** | 见下方 4.4 | **核心凭据，必填**。格式 `__pus=...; __puus=...` |
| 下载并发 | `3` | 太高容易被限速 |
| 分片大小 | `10` | MB |

> ⚠️ Alist v3.66 的夸克驱动认证字段就叫 **`Cookie`**（源码 `drivers/quark_uc/meta.go` 里 `Cookie string \`json:"cookie" required:"true"\``），**没有 refresh_token 这个字段**。填错会直接加不上存储，后面 4.5 验收报 `code:403` 时不要误以为是 token 过期。

### 4.4 获取夸克 Cookie（三种方式，任选）

三种方式最终都要产出一串 **cookie 字符串**：`__pus=xxx; __puus=yyy`。这是 Alist 唯一认的东西。

**方式 A（推荐，有浏览器）：** 用 `quark-media` CLI 扫码登录，它会自动把 cookie 落到 `config/cookies.json`。这是 **JSON 格式**，Alist 要的是 `k=v; k=v` 串，需要转换：

```bash
# 把 cookies.json 转成 Alist 能直接粘贴的 cookie 串
python3 -c '
import json
d = json.load(open("config/cookies.json"))
items = d if isinstance(d, list) else d.get("cookies", d)
print("; ".join(f"{c[\"name\"]}={c[\"value\"]}" for c in items))
'
```

**方式 B：** 浏览器登录 `pan.quark.cn` → F12 → Application → Cookies → 找到 `__pus` 和 `__puus`，拼成 `__pus=...; __puus=...` 直接填进 Alist 的 Cookie 字段。

**方式 C：** 手机夸克 APP 扫码登录后抓包，取请求头里的 `Cookie` 整串。

> 🔒 这串 cookie 等于你网盘的钥匙。**永远不要**提交到 git、贴到聊天里、写进日志。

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
# 第一步：登录拿 token（把 你的密码 换成 4.2 里设的密码）
TOKEN=$(curl -s -X POST http://127.0.0.1:5244/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"admin","password":"你的密码"}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["data"]["token"])')

# 第二步：用 token 列目录（注意 TOKEN 变量必须真的被引用）
curl -s -X POST http://127.0.0.1:5244/api/fs/list \
  -H "Authorization: $TOKEN" -H 'Content-Type: application/json' \
  -d '{"path":"/夸克网盘","refresh":true}' | head -c 500
```

期望：返回 `{"code":200,...,"content":[...]}`，里面能看到你网盘真实文件。

> ⚠️ 常见失败：`code:500 storage not found` → 存储没加成功；`401` → 密码错**或 token 变量为空**（先 `echo ${#TOKEN}` 看长度）；`code:403` → Cookie 填错/过期，重走 4.4。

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
pass = <rclone obscure 输出>
EOF
sudo chmod 600 /root/.config/rclone/rclone.conf
```

> `pass` 必须是 **rclone obscure** 后的值，不能填明文：
> ```bash
> rclone obscure '<你的Alist密码>'
> # 把输出粘到 pass = 后面
> ```

> 注意 URL 里的路径：`/dav/夸克网盘/视频` 表示只挂载「视频」子目录，这样挂载点里直接就是 `电影/电视剧/综艺`，Jellyfin 配置更干净。如果你想让挂载点包含整个网盘，改成 `/dav/夸克网盘`。
>
> ⚠️ 挂载路径只到「视频」时，网盘里其他目录（如照片）在 rclone 挂载点和 Jellyfin 里**都看不到**。用户问「能不能看到网盘里的照片」时：SDK 侧能列能取（整盘权限，`quark_client` 直接 `/file/sort` 遍历），挂载侧不能，除非把 URL 上移到 `/dav/夸克网盘`——那会改动现有影视目录结构，改之前先跟用户确认。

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
      - JELLYFIN_PublishedServerUrl=http://${LAN_IP}:8096   # 变量见第 3 节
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
sudo mkdir -p /srv/apps/quark-media
# 关键：sudo 建出来的目录属主是 root，直接建 venv 会 Permission denied
sudo chown -R $(id -u):$(id -g) /srv/apps/quark-media
cd /srv/apps/quark-media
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
ALIST_PASS=<你在4.2节设置的Alist密码>
ALIST_QUARK_MOUNT=/夸克网盘
RCLONE_RC_URL=http://127.0.0.1:5572
JELLYFIN_URL=http://127.0.0.1:8096
JELLYFIN_API_KEY=<你在6.4节生成的API Key>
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
quark-media login
```

等价于直接调 `quark_client`：

```bash
cd /srv/apps/quark-media
QUARK_CONFIG_DIR=/srv/apps/quark-media/config \
  ./venv/bin/python3 -c "
from quark_client import QuarkClient
c = QuarkClient(auto_login=True)
print('cookies ->', c.auth.login(force_relogin=True, use_qr=True))
"
```

终端会打印一个 ASCII 二维码。**用手机夸克 APP 扫码确认**，cookie 会落到 `config/cookies.json`。

> ⏱ 二维码 5 分钟有效。过期就重跑。
> 登录成功后 cookie 通常能撑 1~3 个月，失效时 `search` 会报认证错误，重扫即可。
>
> ⚠️ **只有 `login` 会触发扫码。** `status` / `search` / `save` 都不会，它们只报告状态或直接失败退出。

### ⚠️ 坑：本地 `expires_at` 过期 ≠ 会话失效

`cookies.json` 里有个 `expires_at` 时间戳，`quark_client` 的 `_load_cookies()` 会拿它跟当前时间比，过期就 `return None`，于是 `is_logged_in()` 报 false。

**但夸克服务端根本不看你本地的这个时间戳。** 实测过：`expires_at` 已过期 30 天，同一份 cookie 打 `/file/sort` 依然 `code=0`，正常列出全部目录。

所以正确做法是**以服务端返回码为准**：

| 服务端返回 | 判定 | 处理 |
|---|---|---|
| `code == 0` | 已登录 | 正常用，`expires_at` 过期只是提示 |
| `401` / `403` / `31001` | 真失效 | 重新 `quark-media login` |
| 连不上 / 超时 | 无法判断 | 报 `unknown`，别误报成未登录 |

`status` 输出里对应三个字段：

```json
"quark_logged_in": true,
"quark_login_state": "true",
"quark_login_reason": null,
"quark_login_note": "本地 expires_at 已过期，但服务端会话仍然有效"
```

- `quark_login_state`: `true` / `false` / `unknown`
- `quark_login_reason`: `null` / `cookie_expired` / `no_cookie` / `network_error`
- `quark_login_note`: 人话解释，直接看这句就行

判定走的是**服务端探针**：直接打 `/file/sort?pdir_fid=0&_size=1`，看返回的 `code`。`cookies.json` 顶层是 `{cookies: [...], timestamp, expires_at}`；这十几条 cookie 里真正管用的是 `__pus`（改坏它就 `HTTP 401 code=31001`），其余字段旧了不影响会话——别拿「本地 `expires_at` 到期」或某个字段看着旧就判失效。

异常分类按**异常类型**、不按消息子串：只有 `quark_client.exceptions.AuthenticationError` 算认证失败，`APIError` / `NetworkError` / `ShareLinkError` 都不算。用 `"token" in str(exc)` 这种子串匹配会误伤——分享 token 失败的消息里也带 token，会把网络/链接错误误报成 cookie 过期。

### ✅ 验收
```bash
quark-media status
```
期望输出（真实字段）：
```json
{
  "exit_ip": "<你的公网IP>",
  "city": "<城市>",
  "org": "<运营商，如 China Unicom>",
  "quark_logged_in": true,
  "quark_login_state": "true",
  "quark_login_reason": null,
  "quark_login_note": null,
  "quark_cookie_count": 12,
  "quark_local_expired": false,
  "alist_online": true,
  "rclone_rc_online": true,
  "jellyfin_online": true
}
```

**`quark_logged_in` 必须 true，`org` 必须是运营商而不是机房。** 这两条不过，后面全白搭。

> `quark_local_expired: true` 但 `quark_logged_in: true` 是**正常状态**，说明本地时间戳旧了但会话还活着，不影响使用。

---

## 7.5 本地缓存：为什么必须开

这一节是整套系统能不能流畅播放的**命门**。前面 7.1~7.4 只是让它「能跑」，这一节决定它「能不能看」。

**先给结论，别把顺序搞反：**

1. **主力是 7.6 的自动预取守护**。装好之后，用户一点播放，后面 8 集自动往缓存里搬，看完不用管，48 小时不碰自动删。日常零操作。
2. **7.5 讲的是缓存本身怎么配**（rclone 参数、容量、故障处理）。7.6 的预取器完全建立在 7.5 的 VFS 缓存之上——7.5 没配对，7.6 装了也白装。
3. **7.5.4 手动预热只是补充手段**。用于「今晚要在客厅放一部冷片」这种一次性场景，不是常态。

### 7.5.1 为什么必须有缓存

网盘是**随机读**的。播放器播 4K 时不会老实从头顺序读，它会 seek：跳片头、拖进度条、跳下一集。每一次 seek 都是一次跨公网 HTTP Range 请求。

不开缓存的后果：
- 拖进度条卡 5~10 秒
- 播放器频繁超时重试
- 夸克 CDN 对频繁 Range 请求限流，直接返回 403

rclone 的 `--vfs-cache-mode full` 会把**读过的数据块留在本地磁盘**，第二次 seek 直接命中本地，这才是「本地 NAS 手感」的来源。

### 7.5.2 实测参数（照抄即可）

> 📌 **unit 文件只在第 5.2 节创建一次**，本节只解释参数含义。若你已经按 5.2 建好，**不要在这里再 tee 一遍**——两份内容有差异会互相覆盖，导致你分不清哪份在跑。下面给出的是 5.2 那份的等价展开，仅供对照。

5.2 的 unit 关键行（完整版见 5.2）：

```
--vfs-cache-mode full \
--cache-dir /srv/backups/nas/vfs_cache \
--vfs-read-ahead 2G \
--vfs-cache-max-size 50G \
--vfs-cache-max-age 48h \
--vfs-cache-poll-interval 1m \
--buffer-size 64M \
--vfs-read-chunk-size 32M \
--vfs-read-chunk-size-limit 2G \
--rc --rc-no-auth --rc-addr 127.0.0.1:5572
```

> ⚠️ 注意 `After=` 不要写 `nas-alist.service`：Alist 是用 docker compose 起的**容器**，没有同名 systemd unit。systemd 对不存在的 `After=` 目标不报错、只是静默忽略，看起来「配了」其实没配。用 `After=network-online.target docker.service` 才对（容器由 docker.service 拉起）。

**10 个参数逐个解释，重点看最后一列：**

| # | 参数 | 值 | 作用 | 调错会怎样 |
|---|---|---|---|---|
| 1 | `--vfs-cache-mode` | `full` | 读写都缓存，支持 seek | 用 `off` 则 4K 完全没法拖进度，播到一半直接报错 |
| 2 | `--cache-dir` | `/srv/backups/nas/vfs_cache` | 缓存落大容量盘 | 落系统盘会写满根分区，整机起不来 |
| 3 | `--vfs-read-ahead` | `2G` | 顺序播放时预读 2G | 太小（如默认 128M）会频繁回源，高码率 4K 卡成 PPT；太大吃内存 |
| 4 | `--vfs-cache-max-size` | `50G` | 缓存硬上限 | 不设上限会吃光磁盘；设太小（如 10G）一部 4K 都存不下 |
| 5 | `--vfs-cache-max-age` | `48h` | 48 小时没访问就淘汰 | 太短（如 2h）刚看完就删，回看又要回源；太长占地方 |
| 6 | `--vfs-cache-poll-interval` | `1m` | 每分钟扫一次缓存目录做淘汰 | 设成 `0` 关掉扫描，缓存会一直涨到 `max-size` 才被动清 |
| 7 | `--buffer-size` | `64M` | 单次读内存缓冲 | 太小网络一抖动就卡；太大每个打开的文件都吃 64M 内存 |
| 8 | `--vfs-read-chunk-size` | `32M` | 初始分块大小 | 太小（如 1M）请求数爆炸被夸克限流；太大首播起播慢 |
| 9 | `--vfs-read-chunk-size-limit` | `2G` | 分块自动放大的上限 | 不设会无限增长，单次请求拖到超时 |
| 10 | `--rc --rc-no-auth --rc-addr` | `127.0.0.1:5572` | 开 HTTP 控制口，供刷新和 `vfs/forget` 用 | 不绑 `127.0.0.1` 等于把文件系统操作权交给整个局域网 |

> ⚠️ `--rc-no-auth` 只在本机回环安全。**绝对不要**把 `--rc-addr` 改成 `0.0.0.0`。

### 7.5.3 缓存占多大空间（实测）

```
$ du -sh /srv/backups/nas/vfs_cache
48K     ← 空闲时几乎为 0

$ ls /srv/backups/nas/vfs_cache
vfs  vfsMeta

$ df -h /srv/backups
458G 总容量，449.26G 可用
```

**空闲时缓存目录基本是空的**，只有实际播放过的文件才会落盘。一部 4K 电影完整看完约占 15~25G（取决于码率），看完 48 小时后自动淘汰。

所以 `--vfs-cache-max-size 50G` 大约能同时缓存 **2~3 部 4K 片**，够用且不会撑爆盘。想缓存更多就调大这个值，同时把 7.6 的 `--max-cache-gb` 一起调大（始终比 rclone 上限低 5G）。

### 7.5.4 手动预热（补充手段，不是主力）

> 日常播放**不需要**手动预热，那是 7.6 自动预取干的活。这一节只在两种情况下用：
> 1. 今晚要在客厅大屏给客人放一部冷片，不想有首播那几秒等待
> 2. 7.6 的服务暂时没装或挂了，临时救场

把文件顺序读一遍，数据就落进 VFS 缓存了。本仓库提供 `scripts/warmup_cache.py`：

```bash
# 预热单部片
python3 scripts/warmup_cache.py "/srv/backups/nas/quark/电影/沙丘2 (2024)/Dune.Part.Two.2024.2160p.mkv"

# 预热整个目录（递归找视频文件）
python3 scripts/warmup_cache.py --dir "/srv/backups/nas/quark/电影/沙丘2 (2024)"

# 先看会读哪些文件，不实际读
python3 scripts/warmup_cache.py --dir "/srv/backups/nas/quark/电视剧/银魂" --dry-run

# 调分块和磁盘安全阀
python3 scripts/warmup_cache.py <file> --chunk-mb 16 --min-free-gb 20
```

**实测机制：**

1. 按 **16MB 分块**顺序 `read()` 整个文件
2. 每 5 秒打印一次进度：百分比 / 已读 MB / 当前速度 / 平均速度
3. **磁盘安全阀**：剩余空间 < 20GB 立即中止
4. 状态实时写入 `/tmp/warmup_status.json`（每 5 秒的进度回调里落盘一次，不是等文件读完才写）
5. 读完后 VFS 缓存里就有完整数据，正式播放零等待

实测速度取决于夸克 CDN 给你的带宽，通常 15~40 MB/s。一部 20G 的 4K 片预热约 10~20 分钟。

> ⚠️ **预热不要并发跑多部**。并发会把家宽下行打满，同时触发夸克限流。串行一部一部来。
> ⚠️ 预热**只在局域网场景有意义**。远程播放不走家里中转（见铁律 2），预热了也用不上。
> ⚠️ `warmup_cache.py` 的磁盘检测走的是 `/proc/mounts` 判断 FUSE 再回退真实盘（见 7.6.6），不是裸 `shutil.disk_usage()`。如果你用的是网上抄来的老脚本，那个安全阀是失效的——它以为你有 1PB。

### 7.5.5 缓存出问题怎么修

| 症状 | 原因 | 处理 |
|---|---|---|
| `Transport endpoint is not connected` | FUSE 挂载掉了（rclone 崩了/被 OOM） | `sudo fusermount -uz /srv/backups/nas/quark && sudo systemctl restart rclone-quark` |
| 缓存目录涨到 50G 不降 | `--vfs-cache-max-age` 太长，或 poll 关了 | 改 24h，或手动 `rclone rc vfs/forget` |
| 播放卡但网速正常 | `--vfs-read-ahead` 太小 | 调到 2G |
| 拖进度条一直转圈 | 没开 `--vfs-cache-mode full` | 改 full 后重启服务 |
| 系统盘被写满 | `--cache-dir` 指向了系统盘 | 迁到 `/srv/backups`，清空旧目录 |
| 缓存盘满了但 `du` 只有几 G | 挂载点残留的 deleted 文件占着句柄 | `sudo systemctl restart rclone-quark` |

### ✅ 验收
```bash
# 1. 服务活着
systemctl is-active rclone-quark && echo ACTIVE

# 2. 挂载点可读
ls /srv/backups/nas/quark/ && echo MOUNT_OK

# 3. rc 口通
curl -s -X POST http://127.0.0.1:5572/core/version | head -c 100

# 4. 缓存参数真的生效了（看进程命令行）
ps aux | grep "[r]clone mount" | grep -o "\-\-vfs-cache-mode [a-z]*"
# 期望输出：--vfs-cache-mode full

# 5. 缓存上限与目录确认
ps aux | grep "[r]clone mount" | grep -o "\-\-vfs-cache-max-size [0-9A-Z]*"
ps aux | grep "[r]clone mount" | grep -o "\-\-cache-dir [^ ]*"
# 期望：--vfs-cache-max-size 50G / --cache-dir /srv/backups/nas/vfs_cache

# 6. 缓存盘空间
du -sh /srv/backups/nas/vfs_cache
df -h /srv/backups | tail -1
```

---

## 7.6 按需滑动窗口预取 + 48h TTL 淘汰

7.5 解决了「读过的东西留着」，但没解决「还没读的东西怎么提前搬过来」。用户连看三集，第三集起播还是要等回源——这就是 7.6 要补的一环。

**一个常驻守护进程**，盯着 Jellyfin 的播放会话：谁开始看某集，就把他**后面 8 集**（含当前集共 9 集）串行预热进 VFS 缓存；48 小时没人碰的缓存自动删。

### 7.6.0 先看这三个数字

| 问题 | 默认值 | 说明 |
|---|---|---|
| 能占多大缓存 | 50G（rclone 硬上限）/ 45G（预取器提前暂停） | 按 4K 单片 15~25G 算，约 2~3 部 |
| 多久失效 | 48 小时未被访问 | 每 30 分钟扫一次缓存目录 |
| 看完会自动缓存后续吗 | 会，往后预取 8 集 | 含当前集共 9 集 |

两个上限的关系是**故意错开的**：预取器在 45G 就停手，给 rclone 留 5G 缓冲，避免预取器一边写、rclone 一边按 50G 上限淘汰，互相打架。

### 7.6.1 工作机制

1. **每 6 秒** GET 一次 Jellyfin `/Sessions`，只看 `NowPlayingItem.Type == "Episode"` 的会话（电影不预取，电影是单文件，预读就够）。
2. 发现用户开始播某集（`SeriesId` + 季 + 集变了），调 `find_window_for_episode(series_id, season, ep, 8)`（仓库副本里函数名是 `find_window`），从 Jellyfin 的剧集列表里算出**从当前集往后 8 集**的宿主机路径，含当前集共 9 条。Jellyfin 给的是容器内路径 `/media/quark/...`，脚本按 `QUARK_MOUNT` 前缀映射回宿主机。
3. 把这 9 条塞进 `queue.Queue`，由**单个后台 worker 线程串行预热**——绝不并发，并发会打满家宽并触发夸克限流。
4. 每次真正动手前查**两道门禁**：磁盘剩余 < 20G 暂停；VFS 缓存已占 > 45G 暂停。任一触发就跳过本集，等下一轮。
5. 每 **30 分钟**扫一遍 `vfs_cache/vfs/alist` 下所有文件，`atime` 和 `mtime` 取**较新**的那个（防止 noatime 挂载误删），超过 48 小时未访问就 `unlink`，顺带删掉因此变空的目录。
6. 全程状态写 JSON（默认 `/tmp/prefetch_status.json`），可被外部读取监控。

预热本身是 4MB 分块顺序 `read()`，让 rclone 的 `--vfs-read-ahead` 顺着把块拉进缓存。

**跟「一次全下」的区别**：它不下载整季，只下当前集往后 8 集。看完第 1 集，窗口是 1~9；看到第 5 集，窗口推到 5~13。用户永远在「已缓存」区间里播，磁盘上永远只有 9 集左右。

### 7.6.2 部署（照抄可跑）

先把脚本放到固定位置。本仓库的副本是 `scripts/prefetch_daemon.py`：

```bash
sudo mkdir -p /srv/apps/nas/scripts
sudo cp scripts/prefetch_daemon.py /srv/apps/nas/scripts/
sudo chmod +x /srv/apps/nas/scripts/prefetch_daemon.py
```

> 生产机上的文件名是 `ondemand_prefetch.py`，服务名是 `jellyfin-ondemand-prefetch.service`。名字无所谓，**路径要和下面 `ExecStart` 里一致**。

```bash
sudo tee /etc/systemd/system/jellyfin-prefetch.service > /dev/null <<'EOF'
[Unit]
Description=Jellyfin 按需滑动窗口预取 + 48h TTL 缓存淘汰
After=network-online.target rclone-quark.service
Wants=network-online.target rclone-quark.service

[Service]
Type=simple
User=root
Environment=JELLYFIN_URL=http://127.0.0.1:8096
Environment=JELLYFIN_API_KEY=<在 6.4 节创建的 API Key>
Environment=QUARK_MOUNT=/srv/backups/nas/quark
Environment=VFS_CACHE=/srv/backups/nas/vfs_cache/vfs/alist
ExecStart=/usr/bin/python3 /srv/apps/nas/scripts/prefetch_daemon.py \
  --window 8 \
  --ttl 48 \
  --max-cache-gb 45 \
  --min-free-gb 20 \
  --status-file /tmp/prefetch_status.json
Restart=on-failure
RestartSec=10
KillSignal=SIGTERM
TimeoutStopSec=30

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now jellyfin-prefetch.service
```

几点必须对上：

- `User=root`：要读 `/srv/backups/nas/quark` 这个 FUSE 挂载点，非 root 需要 `--allow-other` 且 uid 匹配，直接用 root 最省事。
- `After=` 必须包含 `rclone-quark.service`，否则开机时挂载还没起来，预取器一启动就报「文件不存在」。
- `KillSignal=SIGTERM`：脚本注册了 SIGTERM 处理，会优雅退出，不会留下半截写入。
- API Key 不要写进 git。想避免写进 unit 文件，把 4 行 `Environment=` 换成 `EnvironmentFile=/etc/default/jellyfin-prefetch`，文件权限设 `chmod 600`。

### 7.6.3 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `JELLYFIN_URL` | `http://127.0.0.1:8096` | Jellyfin 地址，同机就是回环 |
| `JELLYFIN_API_KEY` | 空 | **daemon 模式必填**，缺了 `sys.exit` 报错。`--once` 模式（只做 TTL 清理）不碰 Jellyfin，可以不填。在 Jellyfin 后台「控制台 → API 密钥」创建 |
| `QUARK_MOUNT` | `/srv/backups/nas/quark` | 宿主机上的 rclone 挂载点。Jellyfin 里的 `/media/quark` 会按这个前缀映射回宿主机路径 |
| `VFS_CACHE` | `/srv/backups/nas/vfs_cache/vfs/alist` | **必须指到 `vfs/<remote名>` 这一层**，不是 `--cache-dir` 本身。TTL 清理靠它反推兄弟目录 `vfsMeta/<remote名>`，指错会删数据块却留下 meta（rclone 以为块还在，回源读空）。脚本启动时会校验，不合法直接拒绝运行 |

> ⚠️ `QUARK_MOUNT` 必须和 Jellyfin 容器里的媒体路径对得上。本仓库 compose 里是 `- /srv/backups/nas/quark:/media/quark:ro`，所以脚本约定把 `/media/quark` 前缀剥掉再拼 `QUARK_MOUNT`。**改了 compose 的挂载路径，这里要同步改。**

### 7.6.4 参数调优

| 参数 | 默认 | 调大会怎样 | 调小会怎样 |
|---|---|---|---|
| `--window` | `8` | 缓存更多集，用户跳着看也不回源；但一次要搬的数据更多，缓存更快撞 45G 门禁 | 设 0 等于只缓存当前集（等于没预取）；设 1~2 只缓冲一两集，用户连看就回源 |
| `--ttl` | `48`（小时） | 缓存留得久，隔天回看还在；但占盘更久，容易一直贴着 45G 上限 | 小于 12 时当天没看完的剧第二天要重新回源；小于 1 时 TTL 清理会和正在播的播放器抢文件 |
| `--max-cache-gb` | `45` | 能同时缓存更多片；但必须始终比 rclone 的 `--vfs-cache-max-size` 低至少 5G，否则两边互相淘汰 | 太低（如 20G）一部 4K 都存不完整，预取白做 |
| `--min-free-gb` | `20` | 更保守，磁盘更安全；但缓存盘本来只剩 30G 时会一直暂停不干活 | 低于 5 时有写满缓存盘的风险，写满后 rclone 挂载会整个卡死 |

另外三个默认值**不要动**：

| 参数 | 默认 | 为什么不动 |
|---|---|---|
| `--chunk-mb` | `4` | 比 rclone 的 `--vfs-read-chunk-size 32M` 小，一次读只覆盖单个 chunk，不跨块；调大反而让单次读等更久 |
| `--poll-sec` | `6` | 再小就是空转 Jellyfin API，对发现新会话没有实际收益 |
| `--ttl-check-sec` | `1800` | 每 30 分钟扫一次，够用且不占磁盘 IO；调到几分钟会让缓存盘一直处于扫描状态 |

**换算参考**：`--window 8` + 45G 上限，对 4K 剧（单集约 3~5G）刚好是 9 集约 30~45G，卡在门禁边上。如果你主要看 4K 剧，把 `--window` 降到 5~6 更稳；看 1080p（单集 1~2G）可以拉到 12。

### 7.6.5 状态文件怎么读

```bash
cat /tmp/prefetch_status.json | python3 -m json.tool
```

生产机上实测长这样（daemon 模式）：

```json
{
  "state": "idle",
  "current_playing": null,
  "window_targets": [
    {"name": "银魂S03E300 ...", "path": "/srv/backups/nas/quark/...", "episode": 300},
    {"name": "...", "episode": 301}
  ],
  "current_download": null,
  "completed_cache": [300, 301, 302, 303, 304, 305, 306, 307, 308],
  "last_ttl_check": "2026-12-08 21:02:57",
  "disk_free_gb": 449.54,
  "vfs_cache_gb": 0.56,
  "updated_at": "2026-12-08 21:02:57"
}
```

> ⚠️ 注意是标量 `vfs_cache_gb`，**不是** `vfs_cache_stats: {gb_used, ...}` 这种对象。生产机上的老脚本 `ondemand_prefetch.py` 输出的是后者，本仓库脚本输出前者——两个都认，但你按本仓库部署时按 `vfs_cache_gb` 判。

`--once` 模式（只做 TTL 清理）写的是另一套精简字段：

```json
{
  "mode": "once", "state": "idle",
  "last_ttl_check": "2026-12-08 21:02:57",
  "updated_at": "2026-12-08 21:02:57",
  "ttl_hours": 48.0,
  "ttl_evicted_files": 0,
  "ttl_freed_gb": 0.0,
  "vfs_cache_gb": 0.56,
  "disk_free_gb": 449.54
}
```

> 📌 上面的数字是本机实测，**你的机器会不一样**。验收只看量级对不对（`disk_free_gb` 应该是几百 GB 这个数量级，不是 1048576）。

字段含义：

| 字段 | 含义 | 怎么用 |
|---|---|---|
| `state` | `idle` / `prefetching` | 长期卡在 `prefetching` 说明某集读不动（文件损坏或网盘限流），看日志 |
| `current_playing` | 当前会话：用户 / 剧名 / 季 / 集 / 设备 | `null` = 没人在播 |
| `window_targets` | 本次算出来的窗口（9 条，含当前集） | **注意：`state: idle` 时它仍然挂着**，保留上一次的窗口，不是 bug |
| `completed_cache` | 本轮已预热完成的集号 | 用来确认「往后 8 集」真的搬完了 |
| `disk_free_gb` | 缓存盘剩余 | 低于 20 就该清了 |
| `vfs_cache_gb` | 缓存占用（GB，标量） | 超过 `--max-cache-gb`（默认 45）就会触发门禁暂停 |
| `ttl_evicted_files` / `ttl_freed_gb` | 仅 `--once` 模式：本轮删了几个文件、释放多少 GB | cron 跑完看这两个数确认清理生效 |

> 字段名两种写法都出现过：生产机的老脚本 `ondemand_prefetch.py` 是 `vfs_cache_stats`（含 `bytes_used` / `gb_used` / `files`），本仓库脚本写的是标量 `vfs_cache_gb`。含义一样，读的时候两个都认。

### 7.6.6 坑：FUSE 上的 `statvfs` 会撒谎

**这是最容易踩且最难发现的一个坑。**

如果预热脚本用 `shutil.disk_usage()` 或 `os.statvfs()` 判断「磁盘还剩多少」，而传入的路径在 rclone 挂载点里面（比如 `/srv/backups/nas/quark/电影`），返回的**不是本地磁盘，是网盘配额**。

实测返回：**恰好 1048576 GB = 1 PB**。

后果：磁盘安全阀彻底失效——脚本永远认为有 1PB 可用，`--min-free-gb` 形同虚设，缓存盘写满之后 rclone 挂载整个卡死，播放器全部报 `Transport endpoint is not connected`。

**正确做法**：先判断路径是不是落在 FUSE 挂载点里。读 `/proc/mounts`，找 `fstype` 以 `fuse` 开头的挂载点，路径命中就**退回检查真实缓存盘**——不是硬编码某个路径，而是用目标路径的 `st_dev` 去 `/proc/mounts` 里反查同设备的真实挂载点（找不到就逐级向上，最后兜底 `/`）。

```python
def _is_fuse_path(p) -> bool:
    s = str(Path(p))
    with open("/proc/mounts", "r", encoding="utf-8") as fh:
        for line in fh:
            parts = line.split()
            if len(parts) < 3:
                continue
            mnt = parts[1].rstrip("/") or "/"      # 挂载点结尾去掉 /，根挂载特判
            fstype = parts[2]
            if not fstype.startswith("fuse"):
                continue
            # 注意：挂载点自身也要算命中，不能只判前缀
            if s == mnt or s.startswith(mnt.rstrip("/") + "/"):
                return True
    return False
```

> 别写成只判 `startswith(mnt + "/")`——那样路径**正好等于**挂载点（`/srv/backups/nas/quark` 本身，不带子目录）时匹配不上，`statvfs` 照样返回 1PB。挂载点自身必须单独判一次。

修好之后实测输出（同一台机、同一时刻，三个路径对比）：

```
/srv/backups/nas/quark/电影   FUSE=True   free=449.26 GB
/srv/backups/nas/vfs_cache    FUSE=False  free=449.26 GB
/                             FUSE=False  free=71.52 GB
```

第一条在挂载点里，走的是回退逻辑（查 `/srv/backups`）；后两条是真实本地磁盘。三条都是可信数字，没有 1PB。

本仓库的 `scripts/warmup_cache.py` 按这个逻辑处理（它总是被传入挂载点**内部**的文件路径，前缀匹配就能命中）。**你自己写新脚本时必须照做**，否则安全阀是假的。

最容易漏的正是上面那条：预取器统计磁盘时传的往往是**挂载点本身**（`$QUARK_MOUNT`，不带子目录），而不是它下面的文件。前缀匹配 `startswith(mnt + "/")` 在这种情况下返回 False，`statvfs` 照样拿到 1PB。所以判断函数必须**先单独比一次相等**。

### 7.6.7 坑：`quarkpan` 的配置目录会跟着 cwd 跑

`quarkpan` 的 `get_config_dir()` 在**没设** `QUARK_CONFIG_DIR` 时退回 `Path.cwd() / "config"`——是**当前工作目录**，不是脚本所在目录。

后果：从别的目录调用（cron、systemd、`ssh host 'cd / && ...'`）就读不到 `cookies.json`，`status` 里 `quark_logged_in` 永远是 `false`，看起来像「登录失效了」，其实只是找错目录。

**解决**：脚本里显式兜底设这个环境变量，别依赖 cwd。

```python
os.environ.setdefault("QUARK_CONFIG_DIR", "/srv/apps/quark-media/config")
```

systemd unit 里也可以直接写 `Environment=QUARK_CONFIG_DIR=/srv/apps/quark-media/config`。

> 判断方法：`quark_logged_in: false` 但 `config/cookies.json` 明明存在且没过期 → 十有八九是这个坑。
>
> 另一种可能：目录找对了还是 `false`，先看 `quark_login_reason`：
> - `cookie_expired` → 服务端真拒绝，重新 `quark-media login`
> - `network_error` → 网络问题，别急着重扫
>
> ⚠️ 别只看本地 `cookies.json` 的 `expires_at`。那个时间戳过期不代表会话失效，详见 7.4 节。

### 7.6.8 只用 cron 做 TTL 清理（不跑常驻守护）

如果你不需要按需预取，只想定期清缓存，可以单独用 `--once` 跑一次巡检。它**只做本地 TTL 清理，不连 Jellyfin**，所以不需要 `JELLYFIN_API_KEY`：

```bash
# 手动跑一次
VFS_CACHE=/srv/backups/nas/vfs_cache/vfs/alist \
  python3 /srv/apps/quark-media/scripts/prefetch_daemon.py --once \
  --status-file /tmp/prefetch_once.json

# cron：每天凌晨 4 点清一次
0 4 * * * VFS_CACHE=/srv/backups/nas/vfs_cache/vfs/alist /usr/bin/python3 /srv/apps/quark-media/scripts/prefetch_daemon.py --once --status-file /tmp/prefetch_once.json
```

跑完看状态文件里的 `ttl_evicted_files` / `ttl_freed_gb` 确认生效。退出码 0 且输出为空表示正常（“让 0 纯静默”）。

> ⚠️ `VFS_CACHE` 必须指到 `vfs/<remote名>` 那层。指错了脚本会直接 `sys.exit` 拒绝运行——这是防你手滑把整盘媒体删掉。

### ✅ 验收
```bash
# 1. 服务在跑
systemctl is-active jellyfin-prefetch.service && echo ACTIVE
# 期望：active

# 2. 启动日志没有报错（应能看到连上 Jellyfin）
journalctl -u jellyfin-prefetch.service -n 20 --no-pager

# 3. 状态文件存在且在刷新（updated_at 应是 30 秒内）
ls -l /tmp/prefetch_status.json
python3 -m json.tool /tmp/prefetch_status.json
python3 - <<'PY'
import json
d = json.load(open("/tmp/prefetch_status.json"))
print("state        :", d.get("state"))
print("updated_at   :", d.get("updated_at"))
print("disk_free_gb :", d.get("disk_free_gb"))
print("window       :", len(d.get("window_targets") or []), "条")
PY

# 4. 磁盘数字必须可信（不能是 1048576，那是 1PB，说明踩了 FUSE 坑）
python3 - <<'PY'
import os
from pathlib import Path
def is_fuse(p):
    s = str(p)
    for line in open("/proc/mounts", encoding="utf-8"):
        parts = line.split()
        if len(parts) < 3 or not parts[2].startswith("fuse"):
            continue
        mnt = parts[1].rstrip("/")
        if s == mnt or s.startswith(mnt + "/"):
            return True
    return False

for path in ["/srv/backups/nas/quark/电影", "/srv/backups/nas/vfs_cache", "/"]:
    p = Path(path)
    if not p.exists():
        print(f"{path:32s} 路径不存在，跳过"); continue
    fuse = is_fuse(p)
    st = os.statvfs("/srv/backups" if fuse else p)   # FUSE 上退回真实盘
    print(f"{path:32s} FUSE={str(fuse):5s} free={st.f_bavail*st.f_frsize/1024**3:.2f} GB")
PY
# 期望形如（三条 free 必须都是几十~几百 GB 的量级）：
# /srv/backups/nas/quark/电影       FUSE=True  free=449.26 GB
# /srv/backups/nas/vfs_cache        FUSE=False free=449.26 GB
# /                                 FUSE=False free=71.52 GB
# 任何一条打出 1048576 或 1048576.00 GB，就是踩了 FUSE 坑。

# 5. 端到端：在 Jellyfin 里播一集，10 秒内应看到 state 变成 prefetching
# 不要用 watch（阻塞式，自动化会卡死），轮询 10 次后退出
timeout 20 bash -c 'for i in $(seq 10); do
  python3 -c "import json;d=json.load(open(\"/tmp/prefetch_status.json\"));print(d.get(\"state\"), len(d.get(\"completed_cache\") or []), d.get(\"disk_free_gb\"))"
  sleep 2
done'
```

**这一节算过，要同时满足三条：** 服务 `active`、状态文件 30 秒内刷新过、`disk_free_gb` 是个像 449 而不是 1048576 的数字。第三条不过，说明磁盘检测踩了 FUSE 坑，安全阀是假的，必须回头修脚本。

---

## 8. 资源搜索源怎么配

`search` 子命令需要 `PANSOU_URL`。

### 方案 A：自建 PanSou（推荐，稳定）

```bash
docker run -d --name pansou -p 8888:8888 \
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

## 8.5 非网盘抓取：网盘没有的片怎么办

主链路是「网盘转存」，但总有些片网盘里根本没有：冷门老片、刚上映的、下架的、或者分享全被和谐了。这时候需要**直接从源头抓**。

**先说清楚现状**：本 skill 的主脚本 `quark_media.py` **只做网盘转存，不做直接抓取**。下面这些是独立的兜底工具，需要你按需单独调。生产环境里 `ffmpeg` 和 `N_m3u8DL-RE` 已经装好了（见第 0 节工具表），但没有封装成自动化流程——因为这类抓取**源站变化极快，封装了也很快失效**。

### 8.5.1 三种兜底手段对比

| 手段 | 工具 | 适用 | 速度 | 稳定性 |
|---|---|---|---|---|
| m3u8 在线流嗅探 | `N_m3u8DL-RE` | AppleCMS 采集站、网页播放器 | 快（多线程） | 中，源站常换域名 |
| 磁力 / BT | qBittorrent（**未装**） | 老片、原盘、PT 站 | 慢，看种子热度 | 高，但需做种 |
| 直链 HTTP | `curl` / `aria2` | 已知直链 | 快 | 取决于源 |

### 8.5.2 m3u8 抓取（N_m3u8DL-RE 0.6.0-beta）

先装（生产环境已有）：

```bash
# 官方 release 拿 linux-x64 单文件
wget -qO /tmp/re.tar.gz https://github.com/nilaoda/N_m3u8DL-RE/releases/latest/download/N_m3u8DL-RE_v0.6.0-beta_linux-x64_20260629.tar.gz
tar -xzf /tmp/re.tar.gz -C /tmp && sudo mv /tmp/N_m3u8DL-RE /usr/local/bin/ && chmod +x /usr/local/bin/N_m3u8DL-RE
N_m3u8DL-RE --version
```

**用法**（实测参数，来自 `--help`）：

```bash
N_m3u8DL-RE "https://example.com/playlist.m3u8" \
  --save-dir /srv/backups/nas/movies \
  --save-name "沙丘2.2024.1080p" \
  --tmp-dir /srv/backups/nas/downloads \
  -mt \
  -M format=mp4
```

| 参数 | 作用 |
|---|---|
| `--save-dir` | 成品输出目录（放本地媒体盘，**不是**网盘挂载点） |
| `--save-name` | 输出文件名，**必须符合 Jellyfin 命名规范** |
| `--tmp-dir` | 分片临时目录，要够大 |
| `-mt` | 音视频字幕并发下载（**必开**，否则慢一倍） |
| `-M format=mp4` | 下完自动用 ffmpeg 混流成 mp4 |
| `-H "Cookie: xxx"` | 需要登录的站，带上 cookie |
| `--key KID:KEY` | 加密流（DRM）解密，需自己拿 key |

> ⚠️ **怎么拿到 m3u8 地址**：浏览器 F12 → Network → 筛 `m3u8` → 播放一下 → 复制请求 URL。这一步无法自动化，各站差异太大。
> ⚠️ **不要抓有 DRM 的**（Netflix/Disney+ 等）。`--key` 只对自家加密的源有效，商业 DRM 抓不了也不该抓。

### 8.5.3 磁力 / BT（需要自己装 qBittorrent）

生产环境**没装**，因为主链路用不到。要补：

```bash
# 方式一：宿主机装
sudo apt install -y qbittorrent-nox
sudo systemctl enable --now qbittorrent-nox
# WebUI 默认 http://<IP>:8080，首次登录 admin/adminadmin

# 方式二：容器
docker run -d --name qbittorrent \
  -p 8080:8080 -p 6881:6881 -p 6881:6881/udp \
  -v /srv/backups/nas/downloads:/downloads \
  -e PUID=1000 -e PGID=1000 \
  --restart unless-stopped \
  lscr.io/linuxserver/qbittorrent:latest
```

下载目录设成 `/srv/backups/nas/downloads`，Jellyfin 把它加进媒体库即可。

### 8.5.4 关键红线：本地下载的片子**不要传回网盘**

很多人第一反应是「下好了传网盘省空间」。**千万别**。

- 上传一部 20G 的 4K 片 = 家宽上行跑满几小时
- 上下行严重不对称 = **100% 触发 PCDN 风控**
- 后果：限速 5Mbps / 断网 / 被要求签保证书

正确做法：**本地下载的就放本地**。Jellyfin 支持多路径聚合，网盘挂载的 `quark/` 和本地的 `movies/` 同时加进同一个媒体库，用户侧看不出区别。

```bash
# Jellyfin 媒体库同时加两个路径
/media/quark/电影      ← 网盘（挂载点）
/media/movies          ← 本地下载
```

### 8.5.5 为什么不做成全自动

你可能会问：为什么不把「搜不到就自动抓」串起来？

因为：
1. **m3u8 地址无法可靠自动获取**，各站播放器实现不同，且经常改
2. **采集站域名每周都在换**，硬编码的源列表活不过一个月
3. 自动抓取容易踩到盗版/侵权内容，**责任在部署者**

所以这块**设计成手动兜底**：Agent 告诉你「网盘没有，你可以给我一个 m3u8 或磁力链接」，你给了它才抓。这样责任边界清晰，也不会因为源站变化导致整个系统报错。

### ✅ 验收
```bash
ffmpeg -version | head -1
N_m3u8DL-RE --version
# qbittorrent 可选
command -v qbittorrent-nox || echo "qbt 未装（正常，主链路不需要）"
```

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
地址：http://<本机局域网IP>:5244/dav
路径：/夸克网盘/视频
账号：admin
密码：<你在4.2节设置的Alist密码>
```

---

## 10. 排错手册

| 症状 | 根因 | 处理 |
|---|---|---|
| `quark-media search` 返回 `[]` | PANSOU_URL 没配 / 实例挂了 | 先 `curl "$PANSOU_URL/api/search?kw=test"` 验证 |
| `search` 报 `AUTH_TOKEN_MISSING` | 用了 panhunt 直连（已失效） | 改走 PanSou |
| `quark_logged_in: false` + `reason: cookie_expired` | 服务端真拒绝（401/31001） | 重跑 `quark-media login` 扫码 |
| `quark_logged_in: false` + `reason: no_cookie` | 找不到 cookies.json | 检查 `QUARK_CONFIG_DIR`，或先 login |
| `quark_logged_in: unknown` + `reason: network_error` | 连不上夸克，无法判断 | 查网络，别急着重扫 |
| `quark_logged_in: true` + `quark_local_expired: true` | **正常**，本地时间戳旧了但会话有效 | 不用管，想更新就重导 cookie |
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
