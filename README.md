# VideoDownload

自用的视频下载工具

基于 [yt-dlp](https://github.com/yt-dlp/yt-dlp) 下载 B 站视频，按 up 主自动分目录保存，
同时下载封面并维护 up 主 / 视频的 json 索引。

附带一个简易 WebUI：浏览已下载的 up 主 / 视频、在线播放，也可以直接输入 BV 号下载。

## 环境要求

- Python >= 3.11
- [uv](https://docs.astral.sh/uv/)（推荐）
- **ffmpeg**（必需）：`bestvideo+bestaudio` 需要它把音视频流合并成 mp4，缺失时 yt-dlp 会直接中止

## 安装

```bash
uv sync

# ffmpeg：放到项目内的 tools/ffmpeg/ 即可，程序会优先用这里的
#         获取方式见 tools/ffmpeg/README.md
mkdir -p tools/ffmpeg && cp /path/to/ffmpeg /path/to/ffprobe tools/ffmpeg/
```

## 配置

常规配置集中在项目根目录的 `config.json`：

```json
{
  "ffmpeg":   { "dir": "tools/ffmpeg", "path": "" },
  "download": { "dir": "downloads" },
  "cookie":   { "file": "cookies.txt" },
  "server":   { "host": "0.0.0.0", "port": 8000 },
  "trash":    { "dir": "trash", "retention_days": 0 },
  "platforms": {
    "list": [
      { "id": "bilibili", "name": "B站", "color": "#fb7299", "enabled": true },
      { "id": "douyin", "name": "抖音", "color": "#161823", "enabled": true },
      { "id": "youtube", "name": "YouTube", "color": "#ff0000", "enabled": true }
    ]
  }
}
```

| 配置项 | 说明 |
| --- | --- |
| `ffmpeg.dir` | ffmpeg 可执行文件所在目录，优先于系统 PATH |
| `ffmpeg.path` | 直接指定 ffmpeg 可执行文件，留空则用上面的目录 |
| `download.dir` | 视频保存目录 |
| `cookie.file` | Cookie 文件路径 |
| `server.host` / `server.port` | WebUI 监听地址与端口 |
| `trash.dir` | 回收站目录 |
| `trash.retention_days` | 回收站自动清理保留天数；`0` 表示关闭（只手动清理） |
| `platforms.list` | 视频库的平台大类；`enabled=false` 的页签置灰，`id` 用作目录名 |

所有路径都相对项目根目录解析。环境变量可以覆盖配置：
`VIDEODOWNLOAD_FFMPEG_PATH`、`VIDEODOWNLOAD_FFMPEG_DIR`、`VIDEODOWNLOAD_DOWNLOAD_DIR`、
`VIDEODOWNLOAD_COOKIE_FILE`、`VIDEODOWNLOAD_HOST`、`VIDEODOWNLOAD_PORT`、
`VIDEODOWNLOAD_TRASH_DIR`、`VIDEODOWNLOAD_TRASH_RETENTION_DAYS`、
`VIDEODOWNLOAD_CONCURRENCY`（同时下载数，默认 3）。

以上常规配置都可以在 WebUI 的「设置」页面（`/settings`）里直接修改并保存到 `config.json`；
修改监听地址/端口需要重启服务后生效。回收站配置修改后立即生效，并会立刻清理已过期条目。

## 使用

编辑 `Bilibili/main.py` 末尾的 `BVS` 列表，然后运行：

```bash
uv run python Bilibili/main.py
```

也可以直接调用函数：

```python
from Bilibili.main import download_bilibili_video

download_bilibili_video("BV1dfJk6hEjX")
```

### WebUI

```bash
uv run python -m webui                          # 默认监听 0.0.0.0:8000（局域网可访问）
uv run python -m webui --host 127.0.0.1         # 仅本机访问
uv run python -m webui --port 8080
```

启动后终端会打印本机地址和局域网地址，例如 `http://192.168.5.47:8000`，
同一局域网的设备（手机、电视、其它电脑）直接用浏览器打开即可。

界面分三层：

| 页面 | 路径 | 说明 |
| --- | --- | --- |
| 视频库 | `/`、`/p/<平台>` | 先按平台分类，再按 up 主分组展示已下载内容 |
| up 主详情 | `/p/<平台>/u/<up主名>` | 该 up 主下的视频列表（封面 + 名称 + 简介 + 清晰度） |
| 播放页 | `/v/<BV号>` | 在线播放，显示标题、时长、清晰度与简介 |
| 下载 | `/download` | 输入 BV 号或视频链接，解析后逐个选择清晰度再下载，进度条实时显示，可多条并行 |
| 登录 | `/login` | 扫码登录 B 站，解锁大会员画质 |
| 回收站 | `/trash` | 查看已删除视频，支持恢复、彻底删除、清空回收站 |
| 设置 | `/settings` | 修改 ffmpeg 路径、下载目录、Cookie 文件、回收站配置、监听地址等 |

### 扫码登录

打开 `/login` 页面，用 B 站手机客户端扫描二维码并在手机上确认，登录成功后
登录态会保存到 `config.json` 里 `cookie.file` 指定的文件（默认项目根目录的
`cookies.txt`，Netscape 格式，权限 600）。

之后所有下载都会自动带上登录态，可以下载 1080P60、4K 等大会员画质。

- 二维码过期会自动刷新，也可以点「刷新二维码」手动换一张；
- 页面顶部会显示当前登录用户名，点「退出登录」即可清除本地登录态；
- `cookies.txt` 已在 `.gitignore` 中忽略，不会误提交登录凭证。

手动放置 `cookies.txt`（从浏览器导出）同样有效，不一定要用扫码。

下载页支持：

- 直接粘贴 BV 号、B 站视频链接（含手机链接、带分享文案的整段文本）或多个混排，
  也可以用 `b23.tv` / `bili2233.cn` 短链（服务端跟随跳转解析 BV）；
- 解析后每个视频单独选择清晰度（如 `4K`、`1080P`、`720P`、`480P` 等），
  可用选项取决于当前 B 站登录状态；不选时默认「最高可用」；
- 所选清晰度在下载时不可用会**任务失败并明确提示**，不会静默降级；
- 一次添加多个视频后一起提交，**多条视频并行下载**；
- 从下拉框里直接挑选视频库中已有的视频重新下载（例如换了 cookie 后想要更高画质）；
- 每个任务一条进度条，显示百分比、已下载字节、速度与剩余时间。

重新下载同一个 BV 时：

- 旧文件会先移到 `downloads/.staging/` 暂存，yt-dlp 真正重新下载并合并；
  成功后删除旧文件，**失败则自动回滚**（恢复旧视频与封面、还原原有 json），
  不会出现"换了清晰度但文件没变"或失败把原有视频弄丢的情况；
- 写入 `videos.json` 的清晰度/分辨率/编码/帧率以 **ffprobe 实测本地文件**为准，
  并保留 `原视频状态`、`原视频检查时间` 字段；
- 如果查询清晰度或重新下载时发现 B 站上的原视频已失效（已删除、设为私密或需登录），
  会明确提示「原视频已删除 / 需登录」，**不会覆盖本地文件与记录**，只在
  `videos.json` 里打上 `原视频状态` 标记；列表页与播放页会显示「原视频已删除」徽章。
  按需检测（查询清晰度、重新下载时触发），不做后台批量请求。

任务列表在提交时就会带上标题与 up 主信息，不必等进度回调；
如果标题仍为空，任务结束后会从下载库按 BV 号补齐。

前端是原生 JS + JSON 接口，没有额外的模板引擎依赖。

### 平台分类与头像

- 视频库先按**平台**分类，再按 up 主分组。平台列表写在 `config.json` 的 `platforms.list`，
  也可以在「设置」页里直接增删改（id / 显示名 / 颜色 / 是否启用）；平台 id 同时用作目录名
  `downloads/<平台>/`，只能是小写字母、数字、`-` 和 `_`。
- 目前只有 **B站** 接入了下载与头像抓取，其它平台页签会标注「暂未接入」。
- **up 主头像**在下载时自动从 B 站抓取并缓存为该 up 主目录下的 `avatar.jpg`，
  列表页与详情页都会显示；没有头像时回退显示首字母。已有 up 主可以补齐：

  ```bash
  uv run python -m webui.backfill --avatars
  ```

- **登录入口在右上角**：登录后显示头像与用户名，下拉菜单里有「设置」和「退出登录」；
  未登录时右上角显示「登录」按钮。登录用户头像同样缓存到本地 `.cache/`，
  避免每次打开页面都回源 B 站。
- 目录结构从 `downloads/<up主>/` 调整为 `downloads/<平台>/<up主>/`；
  旧目录在服务启动时自动迁移到 `downloads/bilibili/`，无需手工操作。

### 删除与回收站

- 在 up 主视频列表和播放页都可以点击删除，删除会把视频与封面**移到回收站**，
  不会立刻丢失；视频下载进行中时不允许删除；
- 回收站（`/trash`）里可以单独「恢复」或「彻底删除」，也可以「清空回收站」；
- 若视频库里已经存在同一个 BV 号，恢复会被拒绝（409），避免覆盖现有文件；
- 删除最后一个视频后空的 up 主目录会被清理，恢复时会自动重建；
- 可在「设置」里配置 `trash.retention_days`：大于 0 时到期的回收站条目会被自动永久删除
  （服务启动、定时任务及访问回收站时都会检查）；默认为 `0`，关闭自动清理；
- 回收站目录默认是项目根目录的 `trash/`，已在 `.gitignore` 中忽略。

#### 访问口令（局域网共享时建议开启）

不设口令时，同网段任何设备都能打开页面并触发下载。设置环境变量即可启用：

```bash
export VIDEODOWNLOAD_TOKEN=你的口令
uv run python -m webui
```

之后访问 `http://<本机IP>:8000/?token=你的口令` 校验通过会写入 Cookie，
后续（含视频播放）无需再带参数。也支持 `X-Token` 请求头。

#### 作为系统服务常驻

仓库里提供了 systemd 配置：

```bash
sudo cp deploy/videodownload-webui.service /etc/systemd/system/
sudo cp deploy/videodownload-webui.env.example /etc/videodownload-webui.env
sudo chmod 600 /etc/videodownload-webui.env
sudo nano /etc/videodownload-webui.env        # 填入口令
sudo systemctl daemon-reload
sudo systemctl enable --now videodownload-webui

journalctl -u videodownload-webui -f          # 看日志
```

> unit 里的 `WorkingDirectory` 与 `ExecStart` 指向项目实际路径，换目录时记得改。

**回填视频简介**：早期版本下载的视频没有记录简介，可用下面的命令补齐：

```bash
uv run python -m webui.backfill           # 只补缺失的
uv run python -m webui.backfill --force   # 强制重新抓取
uv run python -m webui.backfill --probe-local  # 用 ffprobe 修正本地文件与记录不一致的清晰度
```

### Cookie（可选）

未登录状态下无法下载 1080P60 等大会员画质，可通过以下方式提供登录态：

| 方式 | 说明 |
| --- | --- |
| `cookies.txt` | Netscape 格式的 cookies 文件，默认读 `config.json` 的 `cookie.file`；可以用 WebUI 的扫码登录自动生成 |
| 浏览器 Cookie | 传入元组，如 `("chrome",)`、`("edge", "Default", None, None)`，直接从已登录浏览器读取 |

```python
download_bilibili_video("BV1dfJk6hEjX", cookie=("chrome",))
```

> `cookies.txt` 与 `cookies/` 已在 `.gitignore` 中忽略，避免误提交登录凭证。

### 风控与网络

B 站有较强的风控，程序已做三层处理：

1. **伪装浏览器 UA** —— 否则接口会直接返回 `412` 风控页；
2. **伪装 TLS 指纹**（`curl_cffi` 的 `impersonate`）—— 仅改 UA 仍会被识别并限流；
3. **重试** —— 页面、接口、封面与整体提取都带退避重试，应对链路抖动。

> 若所在网络的出口对 B 站存在干扰（连接被挂起或中途重置），下载仍可能失败。
> 此时建议配置 `cookies.txt`（登录态请求通常不受未登录风控限制），或在网络正常的机器上运行。

## 输出结构

下载结果默认保存在项目根目录的 `downloads/` 下，每个 up 主一个文件夹：

```
downloads/
└── <平台>/
    └── <up主名称>/
        ├── BVxxxx.mp4        # 视频
        ├── BVxxxx.jpg        # 封面
        ├── avatar.jpg        # up 主头像（缓存）
        ├── up.json           # up 主信息 + 视频 BV 号列表 + 平台
        └── videos.json       # 以 BV 号为 key 的视频明细
```

被删除的视频暂存在回收站目录（默认 `trash/`）：

```
trash/
└── <trash_id>/
    ├── meta.json         # 原 up 主、videos.json 记录快照、文件列表、删除时间、大小
    ├── BVxxxx.mp4
    └── BVxxxx.jpg
```

- `up.json`：记录 up 主名称、uid，以及该 up 主下已下载视频的 BV 号列表（增量、去重、按 BV 号排序）
- `videos.json`：以 BV 号为 key 记录视频名称、封面、简介、时长、**清晰度**、分辨率、编码、帧率、原视频状态、原视频检查时间与下载更新时间（增量、覆盖、按 BV 号排序）

其中「清晰度」是根据分辨率换算出来的标签，例如 `1080P`、`1080P60`、`4K`，
列表页与播放页都会显示。

## 配置项

除 `config.json` 外，`Bilibili/main.py` 顶部还有一些可调常量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `DOWNLOAD_DIR_PATH` | 取自 `config.json` 的 `download.dir` | 视频保存目录 |
| `BILIBILI_URL_PREFIX` | `https://www.bilibili.com/video/` | 视频 URL 前缀 |
| `COOKIE_FILE_PATH` | `cookies.txt` | Cookie 文件路径 |
| `USER_AGENT` | Chrome/131 | 请求 UA，需伪装成浏览器以绕过风控 |
| `IMPERSONATE_NAME` | `chrome` | TLS 指纹伪装目标 |
| `SOCKET_TIMEOUT` | 60 | 单次请求超时（秒） |
| `MAX_RETRIES` | 3 | 单个请求的重试次数 |
| `MAX_ATTEMPTS` | 5 | 整体提取的重试次数 |
| `UP_INFO_FILE_NAME` | `up.json` | up 主信息文件名 |
| `VIDEO_INFO_FILE_NAME` | `videos.json` | 视频明细文件名 |
