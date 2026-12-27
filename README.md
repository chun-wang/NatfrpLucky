# Lucky × natfrp 映射管理中心

一个本地运行的 Python Web 工具，用于统一管理「域名 → 内网 IP:端口」映射，并自动调用 **Lucky**（反向代理子路由）和 **natfrp / SakuraFrp**（内网穿透隧道）接口完成配置同步。

## 功能

- Web 界面配置 Lucky 地址 / 管理员账号、密码和可选 2FA 验证码（兼容 Lucky 3.x 的挑战-响应加密登录，旧版本回退到文档中的 `/api/login`；获取会话 Token 后作为 `Lucky-Admin-Token` 请求头发送），以及 natfrp API 地址 / 访问密钥；凭据保存后只显示掩码。
- 全局变量与模板：在「服务配置 → 全局变量」中维护变量，服务配置和映射字段可用 `{{变量名}}` 引用；保存设置 / 映射或修改变量时自动解析并校验，原始模板保留以便后续编辑和变量更新后自动重新解析。更新变量本身不会自动同步到远端平台。
- 配置映射：域名（你的域名，每行一个，支持泛域名）与服务地址（内网 IP、端口）；名称可选，新建时 Lucky 与 natfrp 默认都启用。
- 每个映射可分别启用 / 停用 Lucky 和 natfrp；保存后自动同步，也可单独同步、全部同步或重试。
- Lucky：自动选择已启用的 Web 服务监听器（优先 443 / HTTPS），也可在服务配置中指定监听器或监听端口；在监听器的 `ProxyList` 中创建 / 更新反向代理子路由（3.x 使用 `WebServiceType`、`Domains`、`Locations`，旧版本使用 `ProxyType`、`ProxyPass`），停用时清理路由。
- natfrp：所有启用 natfrp 的映射域名去重后按字符串排序，每 3 个域名自动归为一条隧道；隧道类型在「服务配置」中选择 HTTP 或 HTTPS，统一指向所选节点，内网目标为 `127.0.0.1:<Lucky 监听端口>`。页面展示每个本地域名关联的隧道与隧道 FRP 域名（节点域名）；停用或删除映射后自动重新分组并清理多余隧道。受平台接口限制，隧道名称与绑定域名不可原地修改：域名集合或隧道类型不一致时会删除重建，节点变化使用迁移接口；创建前会检查名额，同步后会读回平台校验，校验通过才写入本地分组。
- natfrp 启动器服务（可选）：通过挂载到本服务容器的 Docker socket 与 Docker CLI 管理启动器容器；每次 natfrp 隧道变更后更新挂载进容器的 `config.json` 中的 `auto_start_tunnels`，并在配置变化或隧道变更时重启启动器容器；失败会保留待重试标记，下次同步继续重试。
- Lucky 动态域名：自动把受管域名的 CNAME 记录指向对应 natfrp 节点域名，保存任务后触发立即同步；只修改或补充受管域名的 CNAME，不删除其它记录。
- 从平台导入：在「映射管理 → 从平台导入」只读查询 Lucky 当前监听器的反向代理子路由与 natfrp 隧道，把已有 Lucky 路由生成为本地映射，并将 natfrp 隧道快照保存到本地、按域名匹配本地映射（填充 natfrp 启用状态与隧道关联字段）；已有域名跳过，远端不做任何修改，导入后需执行同步才会接管 / 调整平台配置。
- 删除映射时先清理远端资源；清理失败则保留为停用状态，修复后可重试删除。
- 外网状态指示：映射卡片和 natfrp 分组表中每个域名旁显示连通状态（在线 / 服务异常 / 无法访问 / 已停用），页面顶部汇总外网状态数量，点击「外网状态」可手动重新检测。由服务端对启用映射中的域名并发探测，依次尝试 HTTPS 与 HTTP（不读取响应体，响应后立即关闭连接）；任一协议收到 HTTP 状态码小于 500 即显示在线，5xx 显示服务异常，两种协议都无法访问显示无法访问；仅出现在停用映射中的域名显示已停用且不发起探测。
- 同步日志、SQLite 本地持久化、响应式深色界面。

## 快速开始

环境要求：Python 3.10+（开发与测试使用 Python 3.14）。

```powershell
cd C:\Users\wangchun\Develop\natfrp_lucky
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe app.py
```

打开 <http://127.0.0.1:5000>。

> 不需要激活虚拟环境。若 PowerShell 提示“禁止运行脚本”导致 `Activate.ps1` 无法加载，直接使用上面的 `.venv\Scripts\python.exe` 即可；也可以仅为当前用户放开脚本策略：`Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`。

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_HOST` | `127.0.0.1` | 监听地址（Docker 镜像内默认为 `0.0.0.0`） |
| `APP_PORT` | `5000` | 监听端口 |
| `APP_DB_PATH` | `./data/app.db` | SQLite 数据库路径（Docker 镜像内默认为 `/data/app.db`） |
| `APP_DEBUG` | `0` | 设为 `1` 开启 Flask 调试模式 |

### 单服务 Docker 部署（管理已有的 Lucky / natfrp）

本节只部署本服务，Lucky 与 natfrp 使用已有实例。若希望在同一台 Docker 宿主机上同时部署**本服务、Lucky 和 natfrp 启动器**，请查看下文的「联合部署」章节。

项目提供 [Dockerfile](Dockerfile) 与 GitHub Actions 工作流 [docker.yml](.github/workflows/docker.yml)。将代码推送到 GitHub 仓库后：

- 推送到 `main` 或 `master` 分支、推送 `v*` 标签，或在 Actions 页面手动运行 `Build Docker Image`：构建 `linux/amd64`、`linux/arm64` 多架构镜像并推送到 GitHub Container Registry（GHCR）。
- 提交 Pull Request：只构建 `linux/amd64` 镜像，不推送，用于验证 Dockerfile。
- 镜像名称为 `ghcr.io/<owner>/<repo>`（自动转为小写）。标签规则：默认分支额外生成 `latest`；分支构建生成分支名标签；`v1.2.3` 生成 `1.2.3`、`1.2`；所有构建生成 `sha-<提交短哈希>`。首次发布后，如其他机器需要拉取，请在 GitHub 仓库的 Packages 设置中把该容器包改为公开。
- 工作流使用仓库自带的 `GITHUB_TOKEN` 登录 GHCR，不需要额外配置 Secrets；工作流已声明 `packages: write` 权限。

推荐使用项目自带的 [docker-compose.yml](docker-compose.yml) 与 [.env.example](.env.example) 部署。Compose 已配置好 SQLite 数据、Docker socket 与 natfrp 启动器配置目录的挂载：

```bash
cp .env.example .env
# 可选：使用 GHCR 镜像时编辑 .env，取消注释并设置 NATFRP_LUCKY_IMAGE=ghcr.io/<owner>/<repo>:latest
docker compose up -d --build
```

也可以先把上面工作流构建的镜像拉取到本机，再把 `.env` 里的 `NATFRP_LUCKY_IMAGE` 设为对应的 `ghcr.io/<owner>/<repo>:latest`，然后执行 `docker compose pull && docker compose up -d`。

`.env` 中可调整的部署项：

- `NATFRP_LAUNCHER_DIR`：启动器配置目录在**宿主机**上的路径，默认 `/vol1/1000/docker/natfrp/launcher`，挂载到本服务容器的 `/config/natfrp`；页面里的 config.json 路径填写容器内路径 `/config/natfrp/config.json`。如果启动器使用官方默认目录，可改为 `/etc/natfrp`。
- `NATFRP_LUCKY_BIND`：管理界面在宿主机上的发布地址，默认 `127.0.0.1`；需要从局域网访问时改为 `0.0.0.0`。管理界面**没有登录认证**，请放到带认证的反向代理或 VPN 后面。
- `NATFRP_LUCKY_IMAGE`：可选，指定要拉取/使用的镜像；默认使用本地构建的 `natfrp-lucky-manager:latest`。

打开 <http://127.0.0.1:5000>。容器说明：

- 容器内默认监听 `0.0.0.0:5000`，数据库固定在 `/data/app.db`；Compose 将 `./data` 挂载到 `/data` 持久化 SQLite 数据。
- 镜像内置 Docker CLI（从官方 `docker:28-cli` 镜像复制），用于通过挂载的 `/var/run/docker.sock` 执行 `docker inspect` 与 `docker restart`。**Docker socket 等同于宿主机 root 权限**，只应把本服务部署在可信环境。
- 镜像默认以非 root 用户（UID/GID `10001`）运行；Compose 中为读取 root 所有的启动器 `config.json` 并访问 docker.sock，将服务设置为 `user: "0:0"`。若不需要启动器同步，可移除该行恢复默认非 root 运行。
- 挂载启动器配置时请挂载**整个目录**（例如 `-v /vol1/1000/docker/natfrp/launcher:/config/natfrp`），不要只挂载单个 `config.json` 文件，避免启动器更新配置后本服务容器内仍看到旧文件。
- 修改容器端口：`-e APP_PORT=8080 -p 127.0.0.1:8080:8080`（容器内监听端口与宿主机映射端口保持一致）。`APP_DB_PATH` 在镜像中已设为 `/data/app.db`，一般不需要修改。
- 镜像内使用单个 Gunicorn worker 与 8 个线程，以配合 SQLite 与进程内同步锁；不要改成多 worker 进程。
- 未启用启动器同步时，natfrp 隧道变更后仍需在启动器中手动重启对应隧道。
- 容器版本同样**没有内置登录认证**；默认示例只把端口发布到宿主机的 `127.0.0.1`。不要直接使用 `-p 5000:5000` 暴露到公网。

### 联合部署（本服务 + Lucky + natfrp）

[docker-compose.joint.yml](docker-compose.joint.yml) 会在同一台宿主机上同时启动三套服务：

| Compose 服务 | 容器名 | 镜像 | 网络 | 作用 |
| --- | --- | --- | --- | --- |
| `natfrp-lucky-manager` | `natfrp-lucky-manager` | 本地构建 / `NATFRP_LUCKY_IMAGE` | bridge | 管理界面与 API；默认发布 `127.0.0.1:5000` |
| `lucky` | `lucky` | `${LUCKY_IMAGE:-gdy666/lucky:v3}` | host | Lucky 反向代理与动态域名；配置目录挂载到 `/app/conf` |
| `natfrp-service` | `natfrp-service` | `${NATFRP_IMAGE:-natfrp.com/launcher}` | host | SakuraFrp 启动器；配置目录挂载到 `/run` |

Lucky 与 natfrp **必须使用 `network_mode: host`**：natfrp 隧道固定转发到 `127.0.0.1:<Lucky 监听端口>`，两者需要共享宿主机的网络命名空间。管理服务仍在 bridge 网络内，通过 `extra_hosts` 注入的 `host.docker.internal` 访问宿主机上的 Lucky。

#### 1. 准备

- Linux 宿主机与 Docker Compose v2（`host` 网络模式不适用于 Windows / macOS 的 Docker Desktop）。
- 一个 SakuraFrp 访问密钥；一个可用的域名，以及 Lucky 动态域名所需的 DNS 服务商配置（可选）。
- 如果宿主机上已经有旧版 Lucky 或 natfrp 容器，请先停止它们，避免容器名、host 端口（尤其 80/443/7102）冲突。想沿用原配置，见下文两个目录变量的说明。

```bash
cp .env.joint.example .env.joint
# 编辑 .env.joint：至少填写 NATFRP_TOKEN；也可留空后通过启动器 WebUI 登录
mkdir -p data lucky/conf natfrp-config
docker compose --env-file .env.joint -f docker-compose.joint.yml up -d --build
```

`.env.joint` 常用配置：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `NATFRP_TOKEN` | 空 | SakuraFrp 访问密钥，同时用于启动器自动登录和页面中的 natfrp API 配置 |
| `NATFRP_LUCKY_BIND` | `127.0.0.1` | 管理界面在宿主机上的发布地址；局域网访问改为 `0.0.0.0`，并自行加认证层 |
| `NATFRP_LAUNCHER_DIR` | `./natfrp-config` | 启动器配置目录，**同时**挂载给 natfrp（`/run`）和本服务（`/config/natfrp`）；两个服务必须看到同一个目录。沿用原启动器时改为原宿主机目录（官方常见为 `/etc/natfrp` 或你原来的 `/vol1/.../launcher`） |
| `LUCKY_CONF_DIR` | `./lucky/conf` | Lucky 配置目录，挂载到 Lucky 容器 `/app/conf`；沿用原 Lucky 时改为原配置目录 |
| `LUCKY_IMAGE` | `gdy666/lucky:v3` | Lucky 镜像 |
| `NATFRP_IMAGE` | `natfrp.com/launcher` | 启动器镜像；拉取失败时可改用 `natfrp/launcher`、`ghcr.io/natfrp/launcher` 或 `registry.cn-hongkong.aliyuncs.com/natfrp/launcher` |
| `NATFRP_LUCKY_IMAGE` | 本地构建 | 可选；指定已有 GHCR / 本地镜像后执行 `docker compose ... pull && ... up -d` |
| `TZ` | `Asia/Shanghai` | 容器时区 |

> 相对路径以 [docker-compose.joint.yml](docker-compose.joint.yml) 所在目录为基准；建议在项目根目录执行命令。管理界面有 `docker.sock` 挂载且以 root 运行，相关安全说明同样适用于联合部署。

#### 2. 启动并配置 Lucky

1. 等容器启动后查看状态：`docker compose --env-file .env.joint -f docker-compose.joint.yml ps`。
2. 浏览器打开 `http://<宿主机IP>:16601`（本机也可以 `http://127.0.0.1:16601`），默认账号 `666`、密码 `666`。**登录后立即修改管理员账号密码并设置安全入口**；如启用 2FA，请记录当前验证码。
3. 在 Lucky 中手动创建并启用一个 **Web 服务反向代理监听器**（例如 443/HTTPS 或 80/HTTP），确定其监听端口，并确保宿主机防火墙放行该端口。本工具不会创建监听器或证书。
4. 如需使用自动 CNAME，在 Lucky 中提前配置好动态域名任务及 DNS 服务商。

Lucky 的配置持久化在 `LUCKY_CONF_DIR`。容器使用 host 网络，因此 Lucky 后续监听的端口直接占用宿主机端口。

#### 3. 启动并确认 natfrp 启动器

1. 执行 `docker logs natfrp-service`，找到 `WebUI 端口` 与 `WebUI 密码`（默认端口为 `7102`，新版本从 `4101` 改为 `7102`）。
2. 浏览器打开 `https://<宿主机IP>:7102`（注意是 `https://`），用日志中的密码登录，确认访问密钥已登录且能看到隧道。
3. 首次启动后 `${NATFRP_LAUNCHER_DIR}/config.json` 应已生成；本服务的启动器同步功能需要这个文件存在。如果在 `.env.joint` 中设置了 `NATFRP_TOKEN`，启动器会自动登录；未设置时会按首次使用流程生成配置，也可在 WebUI 中登录。

#### 4. 配置本服务（与联合部署对应的填写值）

打开 `http://127.0.0.1:5000`（需要局域网访问时，先设置 `NATFRP_LUCKY_BIND=0.0.0.0` 并自行加认证层），进入「服务配置」：

| 配置项 | 联合部署时的值 | 原因 |
| --- | --- | --- |
| Lucky 地址 | `http://host.docker.internal:16601` | 管理服务在 bridge 网络内；`host.docker.internal` 已映射到宿主机，**不要填 `127.0.0.1:16601`**（那是管理容器自身） |
| Lucky 管理员账号 / 密码 / 2FA | 上一步设置的 Lucky 凭据 / 当前验证码 | 登录 Lucky API |
| Lucky 监听器 | 留空自动选择，或选择上一步创建的反向代理监听器 | 优先 443 / HTTPS |
| Lucky 动态域名任务 | 需要 CNAME 时选择对应任务 | 用于维护受管域名的 CNAME |
| natfrp API 地址 | `https://api.natfrp.com/v4` | 默认值 |
| natfrp 访问密钥 | 与 `.env.joint` 中 `NATFRP_TOKEN` 相同 | 调用 natfrp API |
| 自动隧道节点 / 类型 | 选择在线节点，以及 HTTP 或 HTTPS | 所有分组隧道共用 |
| natfrp 启动器服务 | 启用；容器名 `natfrp-service`；config.json 路径 `/config/natfrp/config.json` | Compose 已将 `NATFRP_LAUNCHER_DIR` 同时挂载到 natfrp 的 `/run` 与管理服务的 `/config/natfrp` |

分别点击各卡片的「保存并测试」。之后在「映射管理」新建映射（域名 + 内网 IP:端口）或点击「从平台导入」，保存后会自动同步；页面顶部「外网状态」可手动重新探测域名连通性。启用启动器服务后，natfrp 分组变化会自动更新 `config.json` 并重启 `natfrp-service`；未启用时需自行在启动器中重启对应隧道。

> 排查提示：若页面测试 Lucky 提示无法连接，先确认 Lucky 容器正在运行并监听 `16601`，再确认宿主机允许 Docker 网桥访问该端口；极少数防火墙策略会拦截 bridge 到 host 的访问。此时可把管理服务也改为 `network_mode: host`（同时将 Lucky 地址改为 `http://127.0.0.1:16601`、`NATFRP_LUCKY_BIND` 不再适用，并注意管理界面安全）。

## 使用说明

### 1. 配置 Lucky

1. 先在 Lucky 中手动创建并启用一个 **Web 服务监听器**（反向代理），并确认 Lucky 管理员账号和密码；如已开启两步验证（2FA），请准备当前 6 位验证码。
2. 在「服务配置」中填写 Lucky 地址（如 `http://127.0.0.1:16601`）、管理员账号、管理员密码和可选的 2FA 验证码，点击「保存并测试」。
3. 登录流程：先向 `/api/login/challenge` 请求挑战（携带随机 `Lucky-Login-Session` 请求头），用返回的 RSA 公钥按 PKCS#1 v1.5 加密账号、密码、可选 2FA 验证码、`challengeId` 和 `nonce`，再向 `/api/login` 提交 `challengeId` 与 `cipherText`；长内容按 UTF-8 字符边界分块加密，以 `.` 连接。若挑战接口返回 404/405（旧版本 Lucky），自动回退到 `lucky_app_api.md` 中的明文 `POST /api/login`。
4. 登录得到的会话 Token 会以 `Lucky-Admin-Token` 请求头用于后续接口，并缓存到 SQLite 以便后续同步复用；接口返回 HTTP 401 或 `ret = -1` 时会用保存的凭据自动重新登录并重试一次。修改地址、账号、密码或清除凭据后，缓存 Token 会失效。
5. 保存并测试后，页面会读取监听器列表。监听器留空时自动选择已启用的监听器（优先 443 / HTTPS）；也可以指定具体监听器或监听端口。
6. 本工具只管理监听器下的反向代理子路由（3.x 的 `WebServiceType`、`Domains`、`Locations`，旧版本的 `ProxyType`、`ProxyPass` 等），**不会创建监听器、证书或 Lucky 其它类型规则**。

> 根目录的 `lucky_app_api.md` 说明了旧式 `/api/login` 登录方式；当前 Lucky 3.8.1 已改为挑战-响应加密登录，本工具会优先使用新流程并在旧接口返回 404/405 时回退。若账号启用了 2FA，Token 失效后的自动重新登录需要有效验证码；验证码过期时，请在「服务配置」中重新填写当前验证码并保存，再执行同步。

> 如果 Lucky 管理接口使用 HTTPS 且是自签名证书，请改为可信证书或通过本机 HTTP 接口访问；当前未提供跳过证书校验的开关。

### 2. 配置 natfrp

1. 在「服务配置」中填写 SakuraFrp 访问密钥，默认 API 地址为 `https://api.natfrp.com/v4`，点击「保存并测试」。
2. 测试成功后刷新节点列表，在「自动隧道节点」中选择用于所有自动分组的节点（可看到节点是否允许新建隧道），并在「自动隧道类型」中选择 `HTTPS` 或 `HTTP`；也可在「Lucky 动态域名任务」中选择用于维护 CNAME 的记录任务。保存后生效。
3. 配置映射时只需要填写你的域名和服务地址（内网 IP:端口）；名称可留空，会默认使用第一个域名；新建映射时 Lucky 与 natfrp 开关默认都打开，可按需关闭。不再为每条映射单独填写 natfrp 节点、类型、名称或远端信息。
4. 保存或同步时，所有「映射已启用且 natfrp 开关打开」的域名会去重并按字符串排序，每 3 个域名一组创建一条所选类型的隧道（例如 `lfgrp_01`、`lfgrp_02`），创建时把该组的域名填入隧道绑定域名，内网目标为 `127.0.0.1:<Lucky 监听端口>`。页面会为每个域名显示所属映射、隧道和隧道 FRP 域名。
5. 隧道 FRP 域名取所选节点的节点域名（来自 natfrp `/nodes` 接口的 `host` 字段），用于 Lucky 动态域名中相应 CNAME 的目标。没有在 Lucky 中配置动态域名任务时，只同步 natfrp 隧道，不改 DNS。

> natfrp 当前 API 的隧道编辑接口只支持修改备注、本地 IP/端口和 extra；名称、节点、绑定域名和类型不能通过编辑接口修改。本工具会原地保留「绑定域名集合与类型均匹配」的自有隧道（节点不同时调用迁移接口，本地 IP/端口/备注不同时调用编辑接口），其余受管隧道删除后按目标组重建；若目标名称仍被其它保留隧道占用，新建隧道名会自动追加 `-2`、`-3` 后缀。创建前会检查节点 `allow_new` 与账号隧道数量上限；同步完成后会重新读取平台隧道，校验类型、节点、内网目标和绑定域名，通过后才写入本地分组记录。

> natfrp 隧道创建、修改或重新分组后，需要在 natfrp 启动器中**重启对应隧道**才会生效。可以在下方启用「natfrp 启动器服务」来自动维护 config.json 并重启容器；未启用时请手动重启 frpc。

### 全局变量与模板引用

在「服务配置 → 全局变量」中维护全局变量，然后可以在配置字段中使用双大括号 `{{变量名}}` 引用（变量名两侧允许空格）。例如定义 `host=10.0.0.5`、`port=8080`、`domain=example.com` 后：

- Lucky 地址可填写 `http://{{host}}:16601`；Lucky 监听端口可填写 `{{port}}`；
- 映射域名可填写 `{{domain}}`，内网 IP 填写 `{{host}}`，内网端口填写 `{{port}}`；
- 变量值本身也可以引用其它变量（例如 `base=http://{{host}}:{{port}}`），但必须避免循环引用。

以下字段支持模板：

- 服务配置：Lucky 地址、Lucky 管理员账号、首选监听器、优先监听端口、动态域名任务，natfrp API 地址、自动隧道节点、自动隧道类型，启动器容器名、`config.json` 路径；
- 映射：名称、域名、内网 IP、内网端口、原始上游目标 `lucky_target`（导入的 Lucky 上游，界面不直接编辑）；
- **不支持模板**：Lucky 密码、2FA 验证码、会话 Token、natfrp 访问密钥等凭据 / 密钥字段。

解析规则：

- 保存设置或映射时解析并校验模板；解析后的值写入普通配置字段并用于同步，原始 `{{...}}` 模板单独保存，之后再次编辑时表单显示模板原文。
- 保存全局变量时，会重新解析所有引用变量的服务配置与映射；全部成功才写入。任一引用缺失、循环引用、格式错误或解析后的字段校验失败，整个保存请求会返回错误且不修改现有变量和配置。
- 更新变量只会更新本地数据库中的解析值，**不会自动向 Lucky / natfrp 同步**；需要随后点击「同步」或「同步全部」使远端配置生效。
- 将某个字段改回普通文本时，该字段的模板会被移除。本功能的模板使用双大括号 `{{...}}`，不会影响 Lucky 自身单大括号模板（例如 `{CRON_fnos_ip_1}`）。

### 配置 natfrp 启动器服务（可选）

在「服务配置 → natfrp 启动器服务」可以启用自动同步：每次 natfrp 同步后，本服务读取挂载进自身容器的启动器 `config.json`，通过 Docker CLI 与挂载的 `/var/run/docker.sock` 更新 `auto_start_tunnels`，在必要时执行 `docker restart`。本功能没有 SSH 远程模式，管理服务必须与 natfrp 启动器容器运行在同一个 Docker 主机上。

1. **挂载准备**：Compose 部署已自动完成以下挂载；直接使用 `docker run` 时需自行添加：
   - `/var/run/docker.sock:/var/run/docker.sock`：用于 `docker inspect` 和 `docker restart`。
   - 启动器 `config.json` 所在的**目录** → `/config/natfrp`：官方启动器通常把宿主机 `/etc/natfrp` 挂载到容器 `/run`，因此宿主机上的 config.json 一般在 `/etc/natfrp/config.json`。将整个目录挂载到本服务容器后，页面里的路径填写容器内路径 `/config/natfrp/config.json`。
   - `./data:/data`：持久化 SQLite 数据库。
2. **容器名**：填写 `docker ps` 中看到的 natfrp 启动器容器名，官方示例为 `natfrp-service`，默认值即为此；如实际是 `natfrpservice` 等，请按实际填写。
3. **config.json 路径**：填写**本服务容器内**的绝对路径，而不是宿主机路径。例如启动器配置目录挂载到 `/config/natfrp`，就填 `/config/natfrp/config.json`。
4. 点击「保存并测试」会先保存页面上的启动器配置，再读取并校验 `config.json`、执行 `docker inspect` 检查容器状态；此测试过程不会写入 `config.json`，也不会重启容器。
5. 启用后，同步会读取账号中的所有隧道，维护 `auto_start_tunnels`：保留仍存在的非托管隧道项，移除账号中已不存在的隧道 ID，并加入本工具托管的分组隧道。配置有变化，或 natfrp 分组同步发生新建、删除、纳管、更新时，会写回配置并执行 `docker restart <容器名>`；同步无变化时不重启。
6. 如果启动器更新或重启失败，本次同步结果标记为「部分成功」，并保留内部待重试标记；之后任意一次同步（即使 natfrp 分组无变化）都会继续尝试，成功后清除标记。重启启动器容器会短暂中断该容器内的全部隧道。

> 启动器维护依赖挂载的 Docker socket 与启动器配置目录，并需要确认 `config.json` 路径（本服务容器内）与 natfrp 容器名。请挂载配置目录而不是单个文件；Docker socket 等同于宿主机 root 权限，请只在可信环境中启用。工具不会修改 `auto_start_tunnels` 以外的字段，未启用启动器同步时请手动重启对应隧道。

### 3. 创建映射

在「映射管理」点击「新建映射」：

- **名称**：可选，留空时默认取第一个域名作为映射名称。
- **域名（我的域名）**：每行一个，自动去重、转小写并支持国际化域名；同一个域名会同时用于 natfrp 隧道绑定、Lucky 路由的 `Domains` 和动态域名 CNAME。Lucky 3.x 将域名写入路由的 `Domains`（旧版本写入 `Locations`）。启用 natfrp 时域名不能是泛域名，否则保存会被拒绝；仅启用 Lucky 时泛域名仍可用。
- **服务地址（内网 IP:端口）**：内网 IP（IPv4 / IPv6，当前编辑框不接受主机名）与端口；Lucky 3.x 将 `http://<IP>:<端口>` 写入路由的 `Locations`（旧版本写入 `ProxyPass`）。导入的原始上游若包含主机名或模板变量，会保存在 `lucky_target` 并原样写回。natfrp 隧道则统一转发到本服务的 Lucky 监听端口。
- **开关默认值**：新建映射时 Lucky 与 natfrp 都默认启用，可按需关闭；natfrp 开关打开的域名会参与全局自动分组。
- **Lucky / natfrp 开关**：可只启用其中一个，也可同时启用；natfrp 开关打开的域名会参与全局自动分组。
- **保存并同步**：保存后立即调用对应平台接口；natfrp 会重新计算并更新全部隧道分组。结果会同时显示在提示、映射卡片、自动分组面板和「同步日志」中。

### 4. 从平台导入已有配置

先在「服务配置」中保存 Lucky 管理员账号密码和 natfrp 访问密钥，然后在「映射管理」点击「从平台导入」。工具只会调用只读接口，不会修改 Lucky、natfrp 隧道或 DNS：

- **Lucky 路由**：读取服务配置所选 Lucky 监听器（选择规则与同步一致）下的反向代理子路由。启用、停用和泛域名路由都可读取；每次导入只针对当前监听器。
- **natfrp 关联**：读取 natfrp 隧道与节点信息，只把内网目标为 `127.0.0.1:<Lucky 监听端口>` 的 HTTP / HTTPS 隧道中的域名视为已绑定域名。本次读取到的隧道（隧道 ID、名称、类型、节点、本地目标、隧道 FRP 域名、绑定域名）会全量保存到本地 `natfrp_observed` 快照表，未做匹配的隧道也会保留用于页面展示。
- **匹配本地映射**：拿所有本地映射（包括本次因域名重复而跳过的已有映射）与 natfrp 快照按域名匹配：匹配到的映射自动启用 natfrp；若其全部匹配域名都在同一条隧道中，还会填入隧道 ID、名称、节点、类型、绑定域名和平台原始 remote；跨多条隧道的只启用 natfrp、不写单一隧道关联。该过程不会创建仅存在于 natfrp 的映射，未匹配的 natfrp 域名会列入报告的未纳管提示。
- **导入后面板展示**：存在 `natfrp_observed` 快照时，映射卡片与「natfrp 隧道分组」面板显示平台现有隧道及每个域名的隧道 / FRP 域名；成功完成一次 natfrp 同步后快照自动清空，改为显示工具实际管理的分组隧道。
- **映射内容**：域名写入映射域名；内网 `local_ip` / `local_port` 从路由上游的 `Locations`（旧版本为 `ProxyPass`）推导。若上游包含主机名、Lucky 模板变量（如 `{CRON_fnos_ip_1}:16601`）、非 HTTP 协议或非默认端口，则原样保存在 `lucky_target` 中，同步到 Lucky 时优先使用该原始上游。
- **启用状态**：Lucky 中启用的路由导入为 Lucky 启用；Lucky 中停用但域名属于 natfrp 关联隧道时，只启用 natfrp 自动分组；两者都不涉及的停用路由导入为停用映射。
- **跳过规则**：只要路由任一域名已在本地映射中存在，整条路由就跳过，不会覆盖本地配置；没有有效域名、上游目标不是唯一一个或不是反向代理的路由同样跳过，跳过原因会列在导入报告中。
- **导入报告**：显示新增 / 跳过数量、所选监听器、natfrp 关联隧道与域名数量、匹配到的本地映射数量，以及未被启用映射覆盖的 natfrp 域名等提示。
- **导入后需要同步**：导入只写入本地数据库；点击「同步」或「同步全部」后，工具才会按全局规则接管符合条件的已有 natfrp 隧道、重新分组，并在成功时维护 Lucky 动态域名 CNAME。

导入的映射卡片会显示「Lucky 原目标」提示；只改名称、开关等字段时会保留原目标，修改服务地址（内网 IP:端口）后改用新的地址并清除原目标。

### 同步与清理规则

- 映射停用、删除，或关闭某个提供方时，本工具会调用对应平台接口清理不再需要的远端路由 / 隧道（natfrp 会按仍启用的域名重新分组，仅在目标域名不再使用时删除隧道）；本地映射记录保留（删除映射时清理成功后才移除记录）。
- 再次启用会重新创建或更新远端配置；natfrp 每次都按当前所有启用 natfrp 的映射重新计算分组。
- Lucky 同步优先使用本地保存的 `RuleKey` + 路由 `Key`；若路由已不存在，会按域名（3.x 匹配 `Domains`，旧版本匹配 `Locations`）查找并更新，找不到再创建。新建 3.x 路由时从监听器的 `DefaultProxy` 克隆默认字段，再写入 `WebServiceType=reverseproxy`、`Domains`、`Locations` 和备注，并重置新路由的认证字段。
- 映射保存了导入时的原始上游 `lucky_target` 时，同步优先把它原样写入 Lucky。编辑映射时只要服务地址不变就继续保留；修改内网 IP / 端口或显式传入空的 `lucky_target` 会清除它，改用 `http://<IP>:<端口>`。
- 导入得到的 `natfrp_observed` 只是平台快照，不参与同步分组计算；natfrp 同步成功后会清除该快照，页面改为显示工具管理的 `natfrp_groups` 隧道。
- natfrp 分组隧道记录在本地 `natfrp_groups` 表，命名形如 `lfgrp_01`，每条只保存最多 3 个域名。同步时会读取平台现有隧道并核对：
  - 本工具创建并记录过、且在平台上仍存在的隧道视为自有隧道。只有「绑定域名集合与目标组一致、隧道类型一致」的自有隧道才原地保留；名称不会也不能通过编辑接口修改，节点不同时调用迁移接口，本地 IP/端口/备注不同时调用编辑接口。
  - 域名集合或隧道类型不一致的自有隧道（以及多余的自有隧道）会先被删除，再按目标分组创建新隧道。新隧道使用目标组名称；若名称仍被其它保留隧道占用，会自动追加 `-2`、`-3` 后缀。删除重建会使隧道 ID 变化。
  - 没有域名交集的非自有隧道不处理。若平台已有非自有隧道绑定了目标域名，则报错并**不做任何修改**（列出冲突隧道），以免误改手工隧道。
  - 唯一例外：非自有 HTTP / HTTPS 隧道的内网目标正好是 `127.0.0.1:<Lucky 监听端口>`，且它绑定的域名全部在本轮目标范围内，则可被纳管后参与分组；纳管隧道若域名集合或类型与目标不一致，也会先删除再创建。
- 选择节点必须在线且返回节点域名；创建前会检查节点是否允许新建隧道及账号隧道数量上限，预计超出时直接报错、不做部分修改。同步完成后会再次读取平台隧道，校验每条目标组的隧道类型、节点、内网目标和绑定域名；校验失败时保留旧的本地分组记录并返回错误，不会用未生效的配置更新 Lucky 动态域名。
- natfrp 同步成功后才会更新 Lucky 动态域名：未指定任务但 Lucky 只有一个任务时自动使用，有多个任务时要求先在「服务配置」选择；读取任务原始记录，把受管域名的 CNAME 目标（`CNAMEContent`）改为所属隧道对应的 FRP 域名。已有同域名非 CNAME 或多条 CNAME 记录时直接报错、不覆盖；没有 CNAME 时会根据任务中已有 CNAME 推断 DNS 区域并参考模板补建，无法推断区域时提示先手动添加。保存后调用 `manualSync` 触发立即生效。本工具不删除映射范围之外或已停用域名的旧 CNAME，避免误删手工记录。
- 同步失败不会丢失本地记录，失败详情写入日志，可在修复配置后重试。

## 安全与部署

- 直接运行 Python 时默认只监听 `127.0.0.1`；Docker 容器内默认监听 `0.0.0.0` 以便端口映射，示例命令把端口发布到宿主机 `127.0.0.1`。本服务**没有内置登录认证**，不要直接暴露到公网；如需远程访问，请放在带认证的反向代理 / VPN 后面。
- Lucky 管理员账号、密码、可选 2FA 验证码、缓存会话 Token 与 natfrp 访问密钥以明文保存在 SQLite（默认 `data/app.db`，Docker 容器内为 `/data/app.db`）中，请限制该文件访问权限并做好备份；`data/` 已加入 `.gitignore`，`.dockerignore` 也排除了 `data/` 与本地数据库文件。
- 本服务会分配 / 删除远端映射，请确认操作账号的权限范围。
- natfrp 启动器同步所需的 Docker socket 等同宿主机 root 权限，且本服务会对启动器容器执行 `docker restart`；请仅在该挂载可信时启用。Compose 默认把管理界面发布到宿主机 `127.0.0.1` 并以 root 运行本服务，如改为局域网访问请自行增加认证层（反向代理认证或 VPN）。
- 联合部署中 Lucky 与 natfrp 使用 host 网络，Lucky 的管理端口 `16601`、反向代理端口和 natfrp 启动器 WebUI（默认 `7102`）会直接监听在宿主机上；首次登录 Lucky 后务必修改默认账号密码 `666/666`，不要把 Lucky 与 natfrp 的管理界面直接暴露到公网。natfrp 启动器 WebUI 应只从可信内网访问。
- 启动器容器名与 `config.json`（本服务容器内）路径保存在 SQLite；修改挂载路径或更换启动器容器后需同步更新页面配置。

## 项目结构

```text
app.py                        启动入口
requirements.txt
Dockerfile                    Docker 镜像构建文件
.dockerignore                 镜像构建上下文排除规则
docker-compose.yml            单服务 Compose 部署（含 Docker socket 与启动器配置目录挂载）
docker-compose.joint.yml      联合部署 Compose（本服务 + Lucky + natfrp 启动器）
.env.example                  单服务 Compose 环境变量示例
.env.joint.example            联合部署环境变量示例
AGENTS.md                     功能规格与开发约束（面向编码 Agent）
.github/workflows/docker.yml  GitHub Actions 镜像构建与发布
lucky_app_api.md              Lucky API 参考文档
natfrp_lucky/
  app.py                      Flask 应用工厂
  routes.py                   HTML 与 REST API 路由
  db.py                       SQLite 持久化
  validation.py               输入校验与规范化
  variables.py                全局变量校验与 {{变量}} 递归渲染
  templating.py               设置 / 映射模板字段解析与原始模板保留
  connectivity.py             外部域名连通状态探测（HTTPS / HTTP 回退与并发去重）
  lucky_client.py             Lucky API 客户端（3.x 挑战登录、路由同步与旧版兼容）
  lucky_crypto.py             Lucky 3.x 登录挑战的 RSA 加密与 UTF-8 分块
  natfrp_client.py            SakuraFrp API v4 客户端
  natfrp_service.py           natfrp 启动器 config.json 维护与容器重启（挂载 Docker socket + 容器内 Docker CLI）
  sync.py                     同步引擎
  templates/index.html        页面
  static/app.js, style.css    前端逻辑与样式
tests/                        单元测试（假客户端，不访问真实平台）
data/                         运行时数据库（自动创建，已忽略）
```

## REST API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| GET / PUT | `/api/settings` | 读取 / 保存平台配置（凭据留空保持不变，读取时只返回掩码，并返回 `templates` 原始模板；支持 `{{变量}}`） |
| GET / PUT | `/api/variables` | 读取 / 保存全局变量（`GET` 返回 `items` 与 `variables`；`PUT` 可提交 `items`、`variables` 或变量映射，保存时重新解析所有引用模板） |
| POST | `/api/providers/test/<lucky\|natfrp\|natfrp-service>` | 测试平台 / 启动器连通性 |
| GET | `/api/lucky/listeners` | 读取 Lucky Web 服务监听器 |
| GET | `/api/lucky/ddns-tasks` | 读取 Lucky 动态域名任务（用于选择 CNAME 维护任务） |
| GET | `/api/natfrp/nodes` | 读取 natfrp 节点（含节点域名与是否允许新建隧道） |
| GET | `/api/natfrp/groups` | 读取自动分组规划、当前隧道/FRP 域名关联，以及导入得到的 `observed` 平台隧道快照 |
| POST | `/api/mappings/import` | 只读查询 Lucky 与 natfrp 已有配置并导入为本地映射；返回新增、跳过和提示，不修改远端 |
| GET | `/api/domains/status` | 探测所有映射域名的外部 HTTP / HTTPS 连通状态，返回汇总、逐域名状态与延迟 |
| GET / POST | `/api/mappings` | 列出 / 新建映射 |
| GET / PUT / DELETE | `/api/mappings/<id>` | 查看 / 修改 / 删除映射 |
| POST | `/api/mappings/<id>/sync` | 同步单个映射 |
| POST | `/api/sync` | 同步全部映射 |
| GET | `/api/logs?limit=100` | 同步日志（最新在前） |

新建 / 修改映射时可传 `auto_sync`（默认 `true`）控制是否立即同步。新建 / 修改映射与保存设置时，支持模板的字段可直接传入包含 `{{变量名}}` 的文本；解析后的值用于校验和远端同步，原始模板保存在 `templates` 字段（设置中为 `variable_templates`，接口读取时放在 `templates`）。

启动器服务配置通过 `/api/settings` 保存：`natfrp_service_enabled`、`natfrp_service_container`、`natfrp_service_config_path`。内部重试标记 `natfrp_service_pending` 不会由 `/api/settings` 返回。

## 测试

```powershell
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

测试覆盖输入校验、全局变量校验与递归渲染 / 循环与未定义变量检测 / 设置与映射模板解析和变量更新后重解析及失败原子性、Lucky 3.x 挑战加密登录 / 分块加密 / 旧接口回退、Token 缓存与失效重登、3.x 与旧版路由模板、natfrp 自动分组与现有隧道纳管 / 冲突拦截 / 按平台限制重建 / 节点迁移 / 名称冲突 / 名额与 allow_new 预检 / 读回校验、Lucky DDNS CNAME 更新与触发同步、平台导入与跳过规则 / 原始上游保留 / natfrp 快照与本地映射匹配、natfrp 启动器 config.json 维护（挂载 Docker socket + 容器内 Docker CLI、auto_start_tunnels 合并、容器重启、失败 pending 重试）、外网域名连通探测（HTTPS / HTTP 回退、状态分类、并发去重与停用跳过）、数据库迁移、同步引擎、停用清理、失败重试、API 错误处理等；当前共 131 个测试，全部使用假客户端与测试专用 RSA 密钥，不访问真实 Lucky / natfrp 服务。

## 已知限制

- 需要在 Lucky 中预先存在可用的 Web 服务监听器；本工具不创建监听器或证书；CNAME 由 Lucky 动态域名任务维护，仍需要在 Lucky 中预先配置 DNS 服务商与区域。
- 仅管理反向代理子路由，不支持按路径拆分、负载均衡或修改监听器本身。
- Lucky 接口以项目根目录的 `lucky_app_api.md` 为基础，并适配当前 Lucky 3.x 的挑战-响应登录、顶层 `ruleList`/`rule` 返回包装及 `Domains`/`Locations` 路由结构（已对 Lucky 3.8.1 做登录与只读验证）；不同版本字段可能有差异，请先在测试环境验证。
- Lucky 启用 2FA 时，自动重新登录依赖已保存的验证码；验证码过期后需在服务配置中更新验证码才能恢复同步。
- natfrp 所有分组隧道共用「服务配置」中选择的一个节点和一种隧道类型（HTTP / HTTPS）；域名全局按字符串排序后每 3 个一组，**不按映射归属分组**。如果平台已有其它隧道占用目标域名，同步会中止并提示冲突，需要先处理冲突隧道或在页面确认后再试。
- Lucky 动态域名任务需要在 Lucky 中提前配置好 DNS 服务商与区域；若新域名找不到可推断的 DNS 区域，会自动补建失败，此时请先在 Lucky 中手动添加该域名的 CNAME。本工具不会删除受管范围外或已停用域名的 CNAME，也不会修改 A/AAAA/TXT 等其它记录。
- 自动分组只创建「服务配置」中选择的 HTTP / HTTPS 隧道，且固定转发到 `127.0.0.1:<Lucky 监听端口>`；TCP / UDP 等其它类型和手工隧道不会被自动分组修改。natfrp 平台不允许修改隧道名称；分组域名或类型变化时工具会删除旧隧道并新建，隧道 ID 会变化，若旧名称被占用会自动加后缀；操作前请确认账号配额；若未启用 natfrp 启动器服务，操作后需手动重启受影响的 frpc 隧道。
- 平台导入只读取当前选定的 Lucky 监听器，且只接受单上游目标的反向代理路由；多上游、非反向代理或包含本地已有域名的整条路由会跳过，不会部分导入。导入还需要同时保存 Lucky 管理员账号密码和 natfrp 访问密钥。
- 导入会把 natfrp 隧道保存到 `natfrp_observed` 快照并按域名匹配本地映射（包括已有映射），但不会直接写入本地分组表 `natfrp_groups`，也不会为只在 natfrp 存在的域名创建映射；需要随后执行同步，工具才会纳管符合条件的隧道、重新分组并维护 CNAME。此过程可能涉及隧道改名、合并或删除（受冲突拦截规则保护），不会修改 TCP / UDP 等其它隧道。
- 导入的 `lucky_target` 可包含主机名、模板变量或非 HTTP scheme；界面只提供内网 IP:端口编辑框，修改它会改用新的 IP:端口并清除原目标。如需精确调整这类上游，目前可通过 API 直接设置 `lucky_target`。
- 全局变量最多 200 个，变量名不能包含空白或花括号、最长 64 个字符，值最长 4096 个字符；变量更新只更新本地解析值，不会自动同步到 Lucky / natfrp。凭据和密钥字段不支持模板引用。
- 变量模板在保存和变量更新时解析；如果后续在外部直接修改变量值以外的来源（例如手工改动数据库或平台配置），需要重新保存 / 同步才会生效。
- 未实现定时同步或后台自动重试；同步由页面操作触发。natfrp 启动器服务同步失败时会保留待重试标记，需要下一次手动触发同步才会重试；未启用启动器服务时仍需在 natfrp 启动器中手动重启对应隧道。
- 外网状态指示由本服务所在主机主动发起 HTTPS / HTTP 探测，并采用 4 秒超时；探测结果受本机网络、DNS 与代理环境影响，且只判断是否收到 HTTP 响应（状态码小于 500 即视为在线，包含 401/403/404 等；不校验证书或业务内容）。仅出现在停用映射中的域名不会发起探测；开启页面时、刷新或保存映射后会自动刷新，也可点击「外网状态」手动重新检测。
- 未内置认证与 TLS；对外部署需自行加反向代理认证。
- 联合部署要求宿主 Docker 支持 `network_mode: host`（Linux / NAS）；Lucky 与 natfrp 监听宿主端口可能与其他服务冲突。管理服务通过 `host.docker.internal:16601` 访问 Lucky；若宿主机防火墙阻止 bridge 访问 host 端口，需放行或改用其他网络方案。启动器配置文件必须位于共享的 `NATFRP_LAUNCHER_DIR` 目录，且挂载整个目录而不是单个文件。
