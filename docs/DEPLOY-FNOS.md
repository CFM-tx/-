# 飞牛 fnOS 实际部署记录

本文件记录一套已经在生产环境跑通的部署方式（v2.1.0），供复现和排障参考。所有路径、用户、端口都是实际值。

## 1. 目录与卷位

| 用途 | 路径 |
|---|---|
| 项目/源码 | `/vol1/1000/Docker/yun139-downloader` |
| 容器数据（`/data`） | `/vol1/1000/Docker/yun139-downloader/puller-data` |
| 下载落盘（`/downloads`） | `/vol3/1000/Downloads/yun139` |
| 端口 | `8500`（容器内同为 8500） |

下载目录放在大容量卷上，`/vol1` 只放程序和配置，避免下载把系统卷写满。

## 2. 运行用户与权限

容器以 `1000:1001`（fnOS 的 admin 用户）运行，不用 root。两种写法二选一：

```yaml
# 写法 1：compose 里直接写死
user: "1000:1001"
```

```dotenv
# 写法 2：.env 里给 PUID/PGID，由 docker-entrypoint.py 降权（推荐，群晖/Unraid 习惯）
PUID=1000
PGID=1001
```

前置条件：

1. **下载目录必须对该 UID 可写**，否则任务建不起来（v2.1.0 会直接返回 400 并说明原因）：
   ```bash
   mkdir -p /vol3/1000/Downloads/yun139
   chown 1000:1001 /vol3/1000/Downloads/yun139
   chmod 775 /vol3/1000/Downloads/yun139
   ```
2. **源码目录不能是 700**。v2.1.0 镜像内已用 `chmod -R a+rX` 处理；如果你是从旧镜像升级或挂载了本地源码，
   仍需保证目录可进入，否则非 root 运行会报 `ImportError: Could not import module "app.main"`：
   ```bash
   chmod -R a+rX /vol1/1000/Docker/yun139-downloader/app
   ```

`/data` 下的 `config.json`、`tasks.json` 程序会写成 `600`，属主就是运行 UID，重启后配置不丢。

## 3. 启动自检（v2.1.0 新增）

启动时会检查四项：数据目录可写、下载目录可写、程序源码可读、下载盘剩余空间。

| 失败项 | 行为 | 处理 |
|---|---|---|
| 数据目录不可写 | 打印诊断后**退出（码 2）** | 按提示 `chown -R <uid>:<gid> puller-data`，或用 PUID 对齐 |
| 下载目录不可写 | 继续启动，日志告警，`/healthz` 标记该项失败 | 面板「设置」里改成可写目录，建任务会返回 400 |
| 源码不可读 | **退出（码 2）** | `chmod -R a+rX app`，别用 700 |
| 磁盘余量 < 512MB | 仅告警 | 清理磁盘或换卷 |

失败时的输出示例（真实日志）：

```
启动自检未通过（当前进程 uid=1000 gid=1001）：
  - 数据目录（配置与任务队列）：目录不可写：Permission denied
    当前属主/权限：root:root (0:0, 0o700)
    宿主机上执行：chown -R 1000:1001 /data && chmod 775 /data
    或改为以目录属主运行：docker compose 里设置 user: "<你的 UID>:<GID>"
[启动] yun139-downloader v2.1.0 自检未通过，进程退出。
```

## 4. compose（生产用）

```yaml
services:
  puller:
    build: .
    image: yun139-downloader:2.1.0
    container_name: yun139-downloader
    restart: unless-stopped
    init: true
    security_opt:
      - no-new-privileges:true
    ports:
      - "8500:8500"
    env_file:
      - .env
    environment:
      - TZ=Asia/Shanghai
      - DOWNLOAD_ROOT=/downloads
      - FORWARDED_ALLOW_IPS=127.0.0.1
    volumes:
      - /vol1/1000/Docker/yun139-downloader/puller-data:/data
      - /vol3/1000/Downloads/yun139:/downloads
```

`.env`（权限 `600`，不要进仓库）：

```dotenv
PANEL_PASSWORD=换成你自己的强令牌
PUID=1000
PGID=1001
MAX_TASKS=2
THREADS=8
```

首次：

```bash
cd /vol1/1000/Docker/yun139-downloader
docker compose -f docker-compose.deploy.yml up -d --build
docker logs yun139-downloader        # 应看到 "v2.1.0 就绪" 与进程 uid
curl -s localhost:8500/healthz       # ok:true + version + checks
```

## 5. 反向代理与公网入口

面板本身只监听 `8500`，公网访问建议走外层 nginx：

- 保留 `Host` 头，并传 `X-Forwarded-For`；
- 容器侧设 `FORWARDED_ALLOW_IPS`：nginx 与容器同机用 `127.0.0.1`，走 docker bridge/frp 时用 `*`，
  否则面板日志里全是反代 IP（v2.1.0 起 uvicorn 会按这个值决定是否信任转发头）；
- 访问令牌验证必开，公网暴露时再加一层 Basic 或 IP 白名单。

fnOS 上常用的 frp + 本机 TLS 入口写法：

```nginx
map $host $site_upstream {
    default                "";
    yd.example.com         127.0.0.1:8500;
}

server {
    listen 60001 ssl default_server;
    set_real_ip_from 127.0.0.1;
    real_ip_header X-Forwarded-For;
    real_ip_recursive on;

    location / {
        proxy_pass http://$site_upstream;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection $connection_upgrade;
        proxy_read_timeout 3600s;
        proxy_send_timeout 3600s;
    }
}
```

`proxy_read_timeout` 要放大，长任务详情页是轮询请求，默认 60s 偶尔会被掐。

v2.1.0 起响应带 CSP，面板只加载本站资源；面板用内联 style 与 onclick，所以 `script-src`/`style-src`
仍保留 `'unsafe-inline'`，反代不要改写这些响应头。

## 6. 验证清单

```bash
# 健康（应 200，body 含 version/uid/checks）
curl -s localhost:8500/healthz
# 版本（需访问令牌）
curl -s -H 'x-panel-key: <令牌>' localhost:8500/api/version
# 鉴权生效（应 401）
curl -s -o /dev/null -w '%{http_code}\n' localhost:8500/api/tasks
# 带访问令牌（应 200）
curl -s -o /dev/null -w '%{http_code}\n' -H 'x-panel-key: <令牌>' localhost:8500/api/tasks
# 健康状态与重启后配置保留
docker inspect -f '{{.State.Health.Status}}' yun139-downloader
docker restart yun139-downloader && sleep 8 && docker inspect -f '{{.State.Health.Status}}' yun139-downloader
```

## 7. 从 v1.0.3 升级到 v2.1.0

```bash
cd /vol1/1000/Docker/yun139-downloader
cp -a puller-data puller-data.bak.$(date +%Y%m%d)   # 备份配置与任务队列
git fetch && git checkout v2.1.0                      # 或覆盖源码后重建
docker compose -f docker-compose.deploy.yml up -d --build
docker logs --tail 20 yun139-downloader               # 看到 "v2.1.0 就绪" 即成功
```

升级不需要改数据文件；`config.json`/`tasks.json` 结构未变。若启动直接退出，按第 3 节的诊断命令处理即可。

## 8. 已知坑

| 现象 | 原因 | 处理 |
|---|---|---|
| 容器退出码 2，日志是中文权限诊断 | 数据目录对运行 UID 不可写 | 按提示 `chown`，或用 PUID/PGID 对齐属主 |
| 启动即退出，日志 `ImportError: Could not import module "app.main"` | 镜像/源码目录被设成 644 或 700，非 root 无法进入 | `chmod -R a+rX app`；v2.1.0 镜像已修正 `--chmod` 写法 |
| 建任务提示「下载目录不可写」400 | `/downloads` 属主与运行 UID 不一致 | `chown <uid>:<gid> 下载目录`，或在面板换目录 |
| 面板顶部红色「访问令牌验证未启用」 | 未配置 `PANEL_PASSWORD` / `PANEL_PASSWORD_FILE` | 在设置里启用，或配置环境变量后重启；公网务必设置 |
| `/healthz` 返回 503 | 致命项（数据目录/源码）检查失败 | 看 body 里 `checks` 哪项 `ok:false` |
| 下载好的文件属主是 root | 以 root 跑且没设 PUID/PGID | 设 `PUID`/`PGID` 后重启，旧文件手工 `chown` |
| 面板日志里客户端 IP 全是 172.17.0.1 | 反代在 docker bridge，`FORWARDED_ALLOW_IPS` 只给了 127.0.0.1 | 设 `FORWARDED_ALLOW_IPS=*`（仅信任内网反代时用网段） |
| 任务建了但速度只有单线程 | v1.0.0/v1.0.1 的 size 清零问题 | 升到 v1.0.2+ |
| 面板登录 401，确认密码没错 | 授权串带了 `Basic ` 前缀（旧版本 bug） | v1.0.2 已修；旧版只粘贴 base64 段 |
| 续期后下载设置被重置 | v1.0.1 的 `setup()` 临时配置覆盖 | 升到 v1.0.2+ |
