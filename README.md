# yun139-downloader · 移动云下载器（单进程直连版，飞牛 fnOS 可用）

`v2.3.0` · AGPL-3.0 · 单容器单进程 · 无第三方网盘后台

[![tests](https://github.com/CFM-tx/yun139-downloader/actions/workflows/test.yml/badge.svg)](https://github.com/CFM-tx/yun139-downloader/actions/workflows/test.yml)

```bash
git clone https://github.com/CFM-tx/yun139-downloader.git
```

**一个容器、一个进程，不依赖 OpenList / AList / aria2 或任何其他网盘软件。**

浏览中国移动云盘（139）目录 → 点文件下载 → 多线程分段下载到 NAS 本地盘，带任务队列、实时速度、暂停/继续、断点续传；分享链接直接粘进来就能浏览、下载；也可以建「同步任务」，按计划把网盘目录增量补到本地。

```
浏览器 ──HTTP──> yun139-downloader（FastAPI 单进程）
                    ├─ 139 直连驱动（登录 / 续期 / 列目录 / 取直链 / 分享 AES）
                    ├─ 下载引擎（分段并发 + .part 续传 + 队列）
                    ├─ 同步调度（目录扫描 + 增量入队）
                    └─ 单页面板（无构建步骤）
                          │
                          └──> /downloads（NAS 本地盘）
```

## 界面预览

演示数据，实际以你的云盘内容为准。

| 网盘文件 | 下载任务 |
|---|---|
| ![网盘文件](docs/screenshots/browse.png) | ![下载任务](docs/screenshots/tasks.png) |

| 网速详情 | 账号管理 |
|---|---|
| ![网速详情](docs/screenshots/speed.png) | ![账号管理](docs/screenshots/account.png) |

| 下载设置 | 访问令牌 |
|---|---|
| ![设置](docs/screenshots/settings.png) | ![访问令牌](docs/screenshots/token.png) |

| 日志与诊断 | 分享链接 |
|---|---|
| ![日志](docs/screenshots/logs.png) | ![分享](docs/screenshots/share.png) |

| 同步任务 | 设置中心 |
|---|---|
| ![同步任务](docs/screenshots/sync.png) | ![设置中心](docs/screenshots/settings-menu.png) |

| 外观设置 |
|---|
| ![外观设置](docs/screenshots/appearance.png) |

移动端：

<img src="docs/screenshots/mobile.png" alt="移动端" width="320">

## 支持范围

| 能力 | 状态 |
|---|---|
| 个人云（新版）列目录、取直链、下载 | ✅ |
| 分享链接：解析、列目录、取直链、下载 | ✅ |
| 授权串登录 + 自动续期（15 天阈值） | ✅ |
| 邮箱 Cookie + 手机号快速登录（SSO 两层 AES） | ✅ |
| 多线程分段、断点续传、暂停/继续、队列并发 | ✅ |
| 同名文件处理、磁盘预留、全局限速、重试策略 | ✅ |
| 同步任务：网盘目录按计划增量下载到本地 | ✅ |
| 设置中心：主题、默认页面、同步默认参数 | ✅ |
| 访问令牌验证（可启停、界面修改） | ✅ |
| 日志搜索 / 诊断包下载 | ✅ |
| 授权串与 Cookie 加密落盘 | ✅ |
| 飞牛应用包（.fpk）与桌面入口 | ✅ |
| 家庭云、共享群 | ⛔ 暂未接（接口不同，下一轮可加） |
| 账号密码 + 短信验证码登录 | ⛔ 暂未做（要处理邮箱登录表单、RSA、风控短信，建议先用上面两种方式） |
| 上传 / 转存 / 在线播放 | ⛔ 不做，这是下载器 |

## 同步任务（v2.2.0）

面板「同步任务」把 139 网盘的一个目录按计划补到 NAS 本地，方向和规则都是固定的：

- **单向增量**：只从云端下载到本地，不上传、不删除云端文件。
- **只补缺失**：本地没有的文件才建下载任务；本地已有且大小一致则跳过。
- **不覆盖、不删除**：本地文件大小与云端不一致时只记数并写日志，不替换；本地多出来的文件不动。
- **保留目录层级**：递归云端子目录，按原目录结构落到「本地目录」下。
- **复用下载队列**：同步只负责扫描和入队，实际下载仍走并发、限速、重试、断点续传与磁盘预留。
- **可控批量**：单次最多新建 1–500 个任务（默认 50），没排上的文件下一轮继续。
- **计划间隔**：5 分钟–7 天；可随时停用、启用或「立即同步」，停用只保留配置。

配置项只有网盘目录、本地目录、间隔和单次上限。网盘目录按名称逐级解析（例如 `/影视/剧集`），留空表示根目录；本地目录相对下载根目录，会做路径清理，不能用 `../` 跳出去。

## 设置中心（v2.3.0）

顶栏「设置」不再是直接弹出下载设置，而是一个分组菜单：

- **偏好设置**：外观设置（浅色 / 深色 / 跟随系统、默认打开页面）、下载设置、同步设置、访问令牌设置。
- **同步设置**：只改新建同步任务的默认间隔、单次上限与默认本地目录；已有任务在各自编辑里改。
- **系统工具**：日志与诊断，顶栏不再单独放「日志」按钮。
- **关于项目**：支持作者、鸣谢、项目主页，底部显示当前版本。

外观偏好保存在浏览器 `localStorage`，不写服务器；同步默认参数写服务器配置，所有设备一致。

## 飞牛 fnOS 部署

生产环境（非 root、env_file、反代、排障）见 [`docs/DEPLOY-FNOS.md`](docs/DEPLOY-FNOS.md)；
直接可用两套样板：[`docker-compose.deploy.yml`](docker-compose.deploy.yml) + [`.env.example`](.env.example)。

要点：容器建议以 `user: "1000:1001"` 或 `PUID/PGID` 运行，下载目录要对该 UID 可写。
v2.2.0 起面板按「网盘文件 / 下载任务 / 同步任务 / 网速详情 / 分享链接」五个视图组织，设置里可改下载策略与访问令牌，顶栏「日志」可查运行事件与导出诊断包。

v1.0.3 起启动会做自检：数据目录不可写直接打印中文诊断并以退出码 2 退出；下载目录不可写则继续启动，
在面板里换目录即可，同时 `/healthz` 会带上逐项检查结果。

快速跑：

```bash
# 把项目放到 /vol1/1000/docker/yun139-downloader，改 compose 里的下载目录：
#   - /vol1/1000/下载:/downloads
cd /vol1/1000/docker/yun139-downloader
docker compose up -d --build
```

打开 `http://飞牛IP:8500`，设置里登录即可。只有一个服务、一个端口，不需要再去配第二个后台。

### 作为飞牛应用包安装

仓库内 `fnos/yun139-downloader/` 是按飞牛开发者平台规范整理的 Docker 应用项目，
打包后可在应用中心手动安装，桌面入口、`downloads` 数据共享、启停状态检查都已声明：

```bash
cd fnos/yun139-downloader
fnpack build --nosign        # 本地测试包，不能提交上架
```

镜像发布、正式签名、上架流程和安装后验证清单见 [`docs/FNOS-PACKAGE.md`](docs/FNOS-PACKAGE.md)。

也可以只跑镜像：

```bash
docker build -t yun139-downloader .
docker run -d --name yun139-downloader --restart unless-stopped \
  -p 8500:8500 \
  -e PANEL_PASSWORD=你的访问令牌 \
  -e PUID=1000 -e PGID=1001 \
  -v /vol1/1000/docker/puller-data:/data \
  -v /vol1/1000/下载:/downloads \
  yun139-downloader
```

`PUID/PGID` 让容器内进程降权到这两个 ID，下载文件属主就是它们；不设则沿用镜像默认用户（root）。

## 登录：两种方式

### A. 授权串（最快）

1. 浏览器打开 `https://yun.139.com` 并登录；
2. F12 → 网络 → 刷新 → 找任意一个 `file/list` 请求；
3. 请求头 `Authorization` 形如 `Basic cGM6MTM4...`，复制 **Basic 后面那段 base64**；
4. 面板「账号管理 → 授权串登录」粘贴 → 登录并保存。

授权串里自带账号与过期时间，过期前程序会自动调 `authTokenRefresh` 续期，续期结果写回 `/data/config.json`。

### B. 邮箱登录 URL / Cookie + 手机号

1. 浏览器打开 `https://mail.10086.cn` 登录，最终会跳到 `appmail.mail.10086.cn`；
2. **推荐**：直接复制地址栏完整 URL，面板「登录后完整 URL」粘贴。URL 里的 `sid` 就是 `Os_Sso_Sid`，配合 `RMKEY` 即可；
3. 也可以 F12 复制完整 `Cookie`（需含 `Os_Sso_Sid` 与 `RMKEY`），或只粘 `sid=…; RMKEY=…`；
4. 面板填手机号 → 登录并保存。

> `Os_Sso_Sid` 是 `mail.10086.cn` 的 host-only Cookie，在 `appmail` 域下看不到；
> 从登录跳转 URL 的 `sid` 还原是最省事的方式。后端也会自动归一化这三种输入。

程序会用这两个 Cookie 换 artifact，再走 139 的单点登录（两层 AES）拿授权串，之后同 A 一样自动续期。

> 两种方式都不需要密码和短信。Cookie 失效时重新抓一次即可。

## 下载怎么用

- **网盘文件**：进目录 → 每个文件点「下载」。文件夹点「进入」，顶部面包屑可回上级；搜索只过滤当前目录。
- **分享链接**：粘贴 `https://yun.139.com/w/#/share/xxxx`（+ 提取码）→ 自动列目录 → 点文件下载；最近的分享会留在列表里。
- **下载任务**：卡片显示进度、速度、剩余时间；按状态给暂停 / 继续 / 重试 / 取消 / 删除记录。面板重启后 `.part` 与分段进度都在，继续即可续传。
- **删除记录不删文件**：点「删除记录」只清任务和 `.parts` 临时分段，已下载的成品保留；要连文件一起删，调接口时带 `?purge=true`。
- **下载设置**：同名文件可改名 / 覆盖 / 跳过；可设磁盘预留、全局 MB/s 限速、重试次数与间隔、浏览器通知；历史任务超过上限会自动清记录，不删成品。
- **日志与诊断**：顶栏「日志」查看运行事件，支持搜索、级别筛选和诊断包下载；诊断包会脱敏授权串与 Cookie。

## 安全建议

- **一定启用访问令牌**：未启用时同网段任何人都能浏览、建下载任务。入口是「设置 → 访问令牌设置」。
- 令牌可以先用 `PANEL_PASSWORD` / `PANEL_PASSWORD_FILE` 做初始值，再在面板里改。启停状态与派生值存 `/data/access_token_settings.json`（600，不存明文），环境变量只作兜底。
- **停用验证需要当前令牌**；停用后重新启用可以沿用已有令牌。忘记令牌时删除 `/data/access_token_settings.json` 并重启，会回落到环境变量。
- 授权串与 `mail_cookies` 在 `config.json` 里是 AES-256-GCM 密文，密钥单独存 `/data/.config_key`（600）。只拷走 `config.json` 拿不到凭据；但能同时读到密钥文件的 root 仍可解密，这是自托管的能力边界。
- 备份 `/data` 时请把 `config.json` 与 `.config_key` 一起备份，否则恢复后需要重新登录。
- 分享记录接口不再回传提取码，只返回 `has_password`，打开时由服务端取。
- 响应头带 CSP（`default-src 'self'`、`frame-ancestors 'none'`），面板只允许加载本站资源。
- `/data/config.json` 与 `/data/.config_key` 都是 `600`；`tasks.json` 同样 `600`，且**不落盘下载直链**（直链带鉴权参数，只在内存里用）。
- 建议只监听内网 / 通过反代加 HTTPS，不要把 8500 直接映射到公网。

## 参数

环境变量（也可在面板里改）：

| 变量 | 默认 | 说明 |
|---|---|---|
| `DOWNLOAD_ROOT` | `/downloads` | 落盘目录 |
| `MAX_TASKS` | 2 | 同时下载任务数 |
| `THREADS` | 8 | 单任务分段线程（建议 4–8） |
| `PANEL_PASSWORD` | 空 | 访问令牌初始值；为空时启动日志告警、面板顶部提示。面板里改过后以 `/data/access_token_settings.json` 为准 |
| `PANEL_PASSWORD_FILE` | 空 | 从文件读令牌（compose secrets / docker secret），优先于明文变量 |
| `PUID` / `PGID` | 空 | 以 root 启动时降权到该 UID:GID；已在 compose 写了 `user:` 时忽略 |
| `PORT` | 8500 | 容器内监听端口 |
| `FORWARDED_ALLOW_IPS` | 127.0.0.1 | 信任的代理 IP（反代后日志记真实来源），反代同机可设 `*` |
| `YUN139_AUTHORIZATION` | 空 | 直接注入授权串，省得面板里填 |
| `YUN139_MAIL_COOKIES` / `YUN139_USERNAME` | 空 | 直接注入 Cookie 与手机号 |
| `DATA_DIR` | `/data` | 配置与任务状态目录 |

## 性能与限制

- 分段策略：每段取 `文件大小 / (线程×4)`，夹在 4–64MB；48MB 文件按 6 线程切成 12 段。线程建议 4–8，太高容易被风控。
- 直链有时效，每次开跑和失败重试都会重新取链；单条流不支持 Range 时无法断点续传，只能重下。
- 目录一次最多翻 200 页（约 2 万项），防止异常目录把接口拖死。
- 同一文件在队列里只允许一个任务，避免两个任务抢同一个 `.parts`。
- 历史任务默认保留 200 条，超出按创建时间清理记录（不删成品），可在设置里改；0 表示不限制。
- 总限速按 256KB 分块在全任务之间共享；设置过低会拉长暂停响应时间。

## 已验证内容（本地假服务，未碰真实账号）

`tests/e2e_local.py` 启动一个假的 139 服务，**会逐请求校验 `mcloud-sign` 签名**，覆盖：

- 授权串 → 路由 → 个人云列表 → 取直链（签名错了直接 403）
- 分享接口 AES-CBC 请求加密 / 响应解密 → 列目录 → 取直链
- 邮箱 Cookie 快速登录：artifact → 单点登录 → 两层 AES 解出 authToken
- 下载引擎：48MB 文件分段下载 SHA-256 一致、暂停/继续一致、分享文件一致
- 任务状态持久化

`tests/preflight_smoke.py` 覆盖启动自检：正常目录、路径被文件占用、源码缺失、修复建议文案；
容器层面实测过三种场景（正常启动 / 数据目录不可写 / 下载目录不可写）与 SIGTERM 优雅关闭。

`tests/api_smoke.py` 覆盖面板 API：登录、浏览、建任务、完成落盘、分享解析、状态、首页、配置字段、同名跳过、日志、诊断包、密文落盘、登录 400。
`tests/panel_auth_smoke.py` 覆盖访问令牌：401、停用/重启用、改令牌、文件 600、新进程仍生效。

真实 139 的返回体、签名是否放行、Cookie 换取流程，只能你用自己的账号实测；接口来自网页端，**139 改版后有失效风险**。

## 目录结构

```
yun139-downloader/
├── app/
│   ├── yun139.py        # 139 直连驱动：登录、续期、路由、列表、直链、分享 AES
│   ├── downloader.py    # 分段并发下载、断点续传、队列
│   ├── main.py          # FastAPI：配置、浏览、任务、分享
│   ├── config.py        # /data/config.json（敏感字段加密）
│   ├── auth.py          # 访问令牌启停/校验/派生值存储
│   ├── secretbox.py      # AES-256-GCM 配置字段加解密
│   ├── logs.py          # 500 条环形运行日志
│   ├── preflight.py     # 启动自检：目录权限、源码可读、磁盘余量
│   └── static/          # 单页面板
├── docker-entrypoint.py # PUID/PGID 降权、端口与反代真实 IP
├── tests/
│   ├── e2e_local.py     # 假 139 + Range 文件服务
│   ├── api_smoke.py     # 面板 API
│   ├── panel_auth_smoke.py # 访问令牌
│   └── preflight_smoke.py  # 启动自检
├── Dockerfile
├── docker-compose.yml
└── LICENSE              # AGPL-3.0
```

## 许可与来源

本项目的 139 驱动行为（接口地址、请求头、签名算法、AES 材料、分享协议）参考自
OpenList 的 `139Yun` 驱动（AGPL-3.0），并用 Python 重写实现，因此整体以
**AGPL-3.0** 发布，见 `LICENSE`。

只用于下载自己有权访问的文件；不要批量抓取、公开分发或商用中转。接口非官方公开，
高频多连接容易触发风控，建议线程 ≤ 8、任务 ≤ 2。

## 本地自测

```bash
pip install -r requirements.txt
python tests/preflight_smoke.py
python tests/e2e_local.py
python tests/api_smoke.py
python tests/panel_auth_smoke.py
uvicorn app.main:app --reload --port 8500
```

## 免责声明

- 本项目非中国移动官方产品，接口来自 139 网页端/App 端，**官方随时可能改版导致失效，不承诺修复**。
- 仅用于下载你自己账号有权访问的文件；不得用于批量抓取、公开分发、商用中转或绕过任何付费/权限限制。
- 使用产生的账号风控、限速、封禁等后果由使用者自行承担；建议线程 ≤ 8、并发任务 ≤ 2。
- 代码以 AGPL-3.0 提供，不附带任何担保。
