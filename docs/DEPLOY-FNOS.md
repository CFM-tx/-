# 飞牛 fnOS 实际部署记录

本文件记录一套已经在生产环境跑通的部署方式，供复现和排障参考。所有路径、用户、端口都是实际值。

## 1. 目录与卷位

| 用途 | 路径 |
|---|---|
| 项目/源码 | `/vol1/1000/Docker/yun139-downloader` |
| 容器数据（`/data`） | `/vol1/1000/Docker/yun139-downloader/puller-data` |
| 下载落盘（`/downloads`） | `/vol3/1000/Downloads/yun139` |
| 端口 | `8500`（容器内同为 8500） |

下载目录放在大容量卷上，`/vol1` 只放程序和配置，避免下载把系统卷写满。

## 2. 运行用户与权限

容器以 `1000:1001`（fnOS 的 admin 用户）运行，不用 root。两个前置条件：

1. **下载目录必须对该 UID 可写**，否则任务启动即失败：
   ```bash
   mkdir -p /vol3/1000/Downloads/yun139
   chown 1000:1001 /vol3/1000/Downloads/yun139
   chmod 775 /vol3/1000/Downloads/yun139
   ```
2. **源码目录不能是 700**。如果 `app/` 是 `700`，非 root 运行时导入会报
   `PermissionError: /app/app/__init__.py`，容器起不来：
   ```bash
   chmod -R a+rX /vol1/1000/Docker/yun139-downloader/app
   chmod 644 /vol1/1000/Docker/yun139-downloader/app/*.py
   ```

`/data` 下的 `config.json`、`tasks.json` 程序会写成 `600`，属主就是运行 UID，重启后配置不丢。

## 3. compose（生产用）

```yaml
services:
  puller:
    build: .
    image: yun139-downloader:1.0.2
    container_name: yun139-downloader
    user: "1000:1001"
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
    volumes:
      - /vol1/1000/Docker/yun139-downloader/puller-data:/data
      - /vol3/1000/Downloads/yun139:/downloads
```

`.env`（权限 `600`，不要进仓库）：

```dotenv
PANEL_PASSWORD=换成你自己的强密码
MAX_TASKS=2
THREADS=8
```

首次：

```bash
cd /vol1/1000/Docker/yun139-downloader
docker compose -f docker-compose.deploy.yml up -d --build
curl -s localhost:8500/healthz   # {"ok":true}
```

## 4. 反向代理与公网入口

面板本身只监听 `8500`，公网访问建议走外层 nginx：

- 保留 `Host` 头，并传 `X-Forwarded-For`，否则日志里全是反代 IP；
- 不要开 `proxy_buffering off` 以外的特殊配置，`/api/tasks` 是普通 JSON；
- 面板密码必设，公网暴露时再加一层 Basic 或 IP 白名单。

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

## 5. 验证清单

```bash
# 健康
curl -s localhost:8500/healthz
# 鉴权生效（应 401）
curl -s -o /dev/null -w '%{http_code}\n' localhost:8500/api/tasks
# 带面板密码（应 200）
curl -s -o /dev/null -w '%{http_code}\n' -H 'x-panel-key: <密码>' localhost:8500/api/tasks
# 配置持久化
docker restart yun139-downloader && sleep 5 && docker inspect -f '{{.State.Health.Status}}' yun139-downloader
```

## 6. 已知坑

| 现象 | 原因 | 处理 |
|---|---|---|
| 容器反复重启，日志 `PermissionError ... __init__.py` | 源码目录 700，运行用户读不到 | `chmod -R a+rX app` |
| 下载好的文件属主是 root | 首次用默认 root 跑过 | 加 `user: "1000:1001"` 后重启，旧文件手工 `chown` |
| 任务建了但速度只有单线程 | v1.0.0/v1.0.1 的 size 清零问题 | 升到 v1.0.2 |
| 面板登录 401，确认密码没错 | 授权串带了 `Basic ` 前缀（旧版本 bug） | v1.0.2 已修；旧版只粘贴 base64 段 |
| 续期后下载设置被重置 | v1.0.1 的 `setup()` 临时配置覆盖 | 升到 v1.0.2 |
