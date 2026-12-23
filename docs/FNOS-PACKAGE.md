# 飞牛 fnOS 应用包（.fpk）

`fnos/yun139-downloader/` 是按飞牛开发者平台规范整理的 Docker 应用项目，复用同一个镜像，
不复制后端代码。应用包负责 manifest、权限、资源声明、桌面入口和启停检查。

## 结构

| 路径 | 作用 |
|---|---|
| `manifest` | 包名、版本、显示名、服务端口、入口 ID |
| `config/privilege` | 专用应用用户 `docker-yun139-downloader` |
| `config/resource` | Docker 项目、`downloads` 数据共享、平台配置 API Scope |
| `app/docker/docker-compose.yaml` | 镜像、端口、数据卷、fnOS API socket |
| `app/ui/config` | 桌面 iframe 入口，端口 8500 |
| `cmd/main` | 启动/停止由应用中心处理，`status` 检查容器 |
| `ICON.PNG` / `ICON_256.PNG` | 64 / 256 应用图标 |

## 数据落点

| 数据 | 路径 |
|---|---|
| 配置、任务、日志、密钥 | `/var/apps/yun139-downloader/var/data`（`${TRIM_PKGVAR}/data`） |
| 下载成品 | `/var/apps/yun139-downloader/shares/downloads`（文件管理器可见） |
| 面板端口 | `8500`（`manifest.service_port`） |

`downloads` 共享目录里文件名冲突、删除等仍由面板控制；卸载应用时是否保留该共享目录，
按 fnOS 应用中心的卸载提示处理。

## 开放 API

只声明实际用到的 `trim.system.getPlatformConfig`。容器通过只读挂载访问
`/var/run/trim_open_gateway_apiscope.socket`，读取 `TRIM_API_TOKEN`，在诊断包的
`runtime.json` 里写入 `fnos.system_language` / `fnos.system_version`。

没有声明文件授权类 Scope：下载器只写自己的 `downloads` 共享，不读取用户其他目录。
如果以后要加“在 fnOS 里选择任意目录”，再按开放 API 文档增加 `trim.file.userAccess`、
前端 SDK 与路径校验，不能只加 Scope 不加实现。

## 本地构建（无签名）

```bash
# 安装 fnpack（Linux x86 示例）
curl -fsSL -o fnpack https://static2.fnnas.com/fnpack/fnpack-1.3.4-linux-amd64
chmod +x fnpack && sudo mv fnpack /usr/local/bin/fnpack

cd fnos/yun139-downloader
fnpack build --nosign
```

产物：`yun139-downloader.fpk`。`--nosign` 只能本地手动安装，不能提交上架。

## 镜像

`.github/workflows/docker.yml` 在推送 `v*` 标签或手动触发时构建
`linux/amd64` + `linux/arm64`，推送到：

```
ghcr.io/cfm-tx/yun139-downloader:2.3.0
ghcr.io/cfm-tx/yun139-downloader:latest
```

首次发布后需要在 GitHub 的 Package 设置里把可见性改为 **Public**，否则 fnOS 拉取镜像会失败。
发新版本时同步修改三处：`app/__init__.py`、`fnos/yun139-downloader/manifest`、workflow 里的版本标签。

## 正式签名与上架

```bash
openssl req -new -newkey rsa:2048 -nodes -keyout developer.key -out developer.csr \
  -subj "/CN=fnOS Development/O=CFM-tx/OU=P1"
# 开发者中心上传 developer.csr，下载 developer.crt
fnpack cert import -key ./developer.key -crt ./developer.crt
fnpack cert status
fnpack build
```

私钥不要进仓库、不要打进 `.fpk`。签名后的包先在 fnOS 测试设备完成安装、启动、下载、
停止/启动、升级、卸载验证，再到开发者中心提交审核。

## 安装后验证清单

1. 应用中心手动安装 `.fpk`，确认镜像能拉取、容器状态为 running。
2. 桌面入口能打开 `139 下载器`，端口 8500 可访问。
3. 登录后下载一个小文件，确认成品落在 `downloads` 共享目录。
4. 应用中心停止/启动，`cmd/main status` 返回正确状态。
5. 诊断包里 `runtime.json` 出现 `fnos` 字段；没有该字段说明 token 或 socket 未注入。
6. 卸载/升级后 `/var/apps/yun139-downloader/var/data` 配置与密钥仍在。

## 已知边界

- 应用包依赖 GHCR 镜像；镜像未公开或目标架构未构建时，安装后容器起不来。
- 端口入口直接暴露 8500，公网访问仍需反代 + HTTPS，并在面板启用访问令牌。
- 应用包没有做文件选择器；下载目录固定为 `downloads` 共享，面板里改目录只应对该共享内的路径生效。
- 未签名包只用于本地测试，正式分发必须用当前开发者证书签名。
