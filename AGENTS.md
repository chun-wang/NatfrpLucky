# AGENTS.md — Lucky × natfrp 映射管理中心

本文件面向在本仓库中工作的编码 Agent，固化**当前已经实现并可验证的功能规格、数据契约和不可擅自破坏的约束**。开始修改前先读本文件与 [README.md](README.md)；若行为发生变化，必须同步更新测试、[README.md](README.md)、前端和后端，并使本文件继续反映真实实现。

## 1. 项目定位

本地运行的 Python Web 工具，用一套「域名 → 内网 IP:端口」映射同时管理：

- **Lucky**：为映射域名创建 / 更新反向代理子路由，并维护 Lucky 动态域名中的 CNAME；
- **natfrp / SakuraFrp**：将启用 natfrp 的域名按每 3 个一组纳入穿透隧道，目标指向 Lucky 的监听端口；
- **natfrp 启动器容器（可选）**：通过挂载进本服务的 Docker socket 与 Docker CLI，更新启动器容器 `config.json` 中的 `auto_start_tunnels` 并按需重启容器；
- **平台导入**：只读读取 Lucky 与 natfrp 现有配置，生成 / 匹配本地映射；
- **外网状态指示**：Web 界面展示每个受管外部域名是否可访问；
- **全局变量与模板**：在服务配置中维护全局变量，设置和映射字段支持 `{{变量名}}` 引用，保存或修改变量时重新解析并校验。

Web 界面和 API **没有内置登录认证**，服务必须只监听本机回环地址或置于带认证的反向代理之后，不能直接暴露到公网。

## 2. 运行、测试与工具

- Python 3.10+；本机开发与测试使用 Python 3.14；依赖只有 `Flask>=3.0`、`requests>=2.31`（见 [requirements.txt](requirements.txt)）。
- 本地启动：`.venv\Scripts\python.exe app.py`，默认 `http://127.0.0.1:5000`。
- 当前环境变量：`APP_HOST`（默认 `127.0.0.1`；Docker 镜像内 `0.0.0.0`）、`APP_PORT`（默认 `5000`）、`APP_DEBUG`（默认关闭）、`APP_DB_PATH`（本地默认 `./data/app.db`，镜像内 `/data/app.db`）。
- 测试：`.venv\Scripts\python.exe -m unittest discover -s tests -q`。当前基线为 **131 个用例全部通过**（`tests/` 下 9 个测试模块，包括 `test_variables`、`test_clients`、`test_sync`、`test_api`、`test_validation`、`test_connectivity`、`test_natfrp_service`、`test_lucky_crypto`）。
- 测试使用 [tests/fakes.py](tests/fakes.py) 和 `tests/rsa_test_key.json` 等假实现，**禁止**让单元测试访问真实 Lucky / natfrp / Docker。
- 前端是无构建的静态文件（`natfrp_lucky/static/app.js`、`style.css`、`templates/index.html`）。修改 JS 后至少执行 `node --check natfrp_lucky/static/app.js`（有 Node 时）；Python 修改后执行字节码编译检查。
- 数据库为 SQLite，无 ORM；不要引入数据库迁移框架，沿用 `db.py` 的 `CREATE TABLE IF NOT EXISTS` + 轻量 `ALTER TABLE` 兼容模式。
- RSA 登录加密由 [natfrp_lucky/lucky_crypto.py](natfrp_lucky/lucky_crypto.py) 自带实现，不依赖 `cryptography`。

## 3. 分层与文件职责

| 文件 | 职责 |
| --- | --- |
| [natfrp_lucky/app.py](natfrp_lucky/app.py) | Flask 应用工厂、JSON 中文响应、2 MB 请求体限制、错误处理、依赖注入工厂入口 |
| [natfrp_lucky/routes.py](natfrp_lucky/routes.py) | HTTP API、参数解析、凭据掩码与设置保存、映射 CRUD、错误映射 |
| [natfrp_lucky/db.py](natfrp_lucky/db.py) | SQLite 表结构、默认设置、CRUD、同步日志、natfrp 分组与导入快照 |
| [natfrp_lucky/validation.py](natfrp_lucky/validation.py) | 域名 / IP / 端口 / 映射 / 设置校验与规范化 |
| [natfrp_lucky/variables.py](natfrp_lucky/variables.py) | 全局变量校验与 `{{变量}}` 递归渲染（循环 / 未定义变量检测） |
| [natfrp_lucky/templating.py](natfrp_lucky/templating.py) | 设置 / 映射模板字段解析、原始模板保留与变量更新重解析 |
| [natfrp_lucky/lucky_crypto.py](natfrp_lucky/lucky_crypto.py) | RSA 公钥解析、PKCS#1 v1.5 分块加密（UTF-8 安全） |
| [natfrp_lucky/lucky_client.py](natfrp_lucky/lucky_client.py) | Lucky 登录、监听器选择、路由增删改、动态域名任务与手动同步 |
| [natfrp_lucky/natfrp_client.py](natfrp_lucky/natfrp_client.py) | natfrp v4 API：用户/节点/隧道 CRUD、迁移、用户信息 |
| [natfrp_lucky/natfrp_service.py](natfrp_lucky/natfrp_service.py) | 启动器 `config.json` 的原子读写、`auto_start_tunnels` 合并、Docker CLI 调用 |
| [natfrp_lucky/connectivity.py](natfrp_lucky/connectivity.py) | 外网域名 HTTPS/HTTP 探测与汇总 |
| [natfrp_lucky/sync.py](natfrp_lucky/sync.py) | 同步引擎：映射同步、natfrp 分组对账、DDNS、导入、启动器同步与重试 |
| [natfrp_lucky/templates/index.html](natfrp_lucky/templates/index.html) | 单页界面结构与 DOM id |
| [natfrp_lucky/static/app.js](natfrp_lucky/static/app.js) | 前端状态、API 调用与渲染（IIFE，无模块构建） |
| [natfrp_lucky/static/style.css](natfrp_lucky/static/style.css) | 深色响应式界面样式 |

## 4. 数据模型与设置契约

### 4.1 `settings` 默认值

| key | 默认值 | 说明 |
| --- | --- | --- |
| `lucky_base_url` | `http://127.0.0.1:16601` | Lucky 管理地址，必须 http/https，去尾部 `/`，无协议时补 `https://` |
| `lucky_account` / `lucky_password` / `lucky_twofa_code` | 空 | Lucky 管理员凭据；密码与 2FA 为空提交时保留旧值 |
| `lucky_admin_token` | 空 | 登录缓存 Token，**不通过设置 API 返回** |
| `lucky_rule_key` | 空 | 首选 Lucky Web 服务监听器 key |
| `lucky_listen_port` | 空 | 指定监听端口，或用于匹配监听器 |
| `lucky_ddns_task_key` | 空 | 用于维护 CNAME 的 Lucky 动态域名任务 key |
| `natfrp_base_url` | `https://api.natfrp.com/v4` | natfrp API 地址 |
| `natfrp_token` | 空 | natfrp 访问密钥；空提交时保留旧值 |
| `natfrp_tunnel_node` | 空 | 统一隧道节点 ID |
| `natfrp_tunnel_type` | `https` | 仅 `http` / `https` |
| `natfrp_service_enabled` | `0` | 是否启用启动器容器同步，以 `"1"` / `"0"` 持久化 |
| `natfrp_service_container` | `natfrp-service` | 启动器容器名 |
| `natfrp_service_config_path` | `/config/natfrp/config.json` | 容器内可见的启动器配置绝对路径 |
| `natfrp_service_pending` | `0` | 内部重试标记，**不通过设置 API 返回** |
| `global_variables` | `{}` | 全局变量 JSON（name → value）；通过 `/api/variables` 维护，不在设置 API 中暴露为独立字段 |
| `variable_templates` | `{}` | 已保存的设置字段原始模板 JSON（仅含 `SETTINGS_TEMPLATE_FIELDS` 中的字段），**不通过设置 API 原样返回**（以 `templates` 形式返回解析后的字典） |

- `GET /api/settings` 只返回：`lucky_base_url`、`lucky_account`、`lucky_password_set`、`lucky_password_hint`、`lucky_twofa_set`、`lucky_configured`、`lucky_rule_key`、`lucky_listen_port`、`lucky_ddns_task_key`、`natfrp_base_url`、`natfrp_token_set`、`natfrp_token_hint`、`natfrp_tunnel_node`、`natfrp_tunnel_type`、`natfrp_service_enabled`、`natfrp_service_container`、`natfrp_service_config_path`、`natfrp_service_configured`、`templates`。凭据只展示掩码 / 提示，不回显明文；`natfrp_service_configured` 需已启用、容器名和配置路径都非空；`templates` 只包含有模板的字段。
- `PUT /api/settings` 局部更新；支持清除标志：`clear_lucky_credentials`（清账号、密码、2FA、登录缓存）、`clear_lucky_password`、`clear_lucky_twofa`、`clear_lucky_session`、`clear_natfrp_token`。凭据或 Lucky 地址变化会清除缓存登录 Token；显式禁用启动器同步会清除 `natfrp_service_pending`。对可模板化字段传入含 `{{变量}}` 的文本时，按当前变量解析后校验并保存，同时把原始模板写入 `variable_templates`；传入普通文本会移除该字段模板。
- 新建映射的 `enabled`、`lucky_enabled`、`natfrp_enabled` 经校验层默认为 `true`（注意 SQL 列默认值与 API 默认值不同，新建必须走校验层）。

### 4.2 SQLite 表

- `settings(key, value)`：上述字符串设置。
- `mappings`：映射全部字段，包括 `id,name,domains,local_ip,local_port,lucky_target,templates,enabled,lucky_enabled,natfrp_enabled,natfrp_name,natfrp_node,natfrp_type,natfrp_remote,natfrp_remote_actual,natfrp_tunnel_id,lucky_rule_key,lucky_route_key,last_sync_at,last_sync_status,last_sync_message,created_at,updated_at`。
  - `domains` 为规范化后逗号分隔的域名列表。
  - `templates` 为 JSON 字典，保存映射字段的原始模板（仅 `name,domains,local_ip,local_port,lucky_target`）；解析后的普通值仍写入对应字段，同步引擎只读解析值。旧数据库通过 `ALTER TABLE mappings ADD COLUMN templates TEXT NOT NULL DEFAULT '{}'` 自动迁移。
  - `natfrp_name/node/type/remote/remote_actual/tunnel_id`、`lucky_rule_key`、`lucky_route_key` 是历史 / 平台回写字段，**全局 natfrp 分组由 `natfrp_tunnel_node` + `natfrp_tunnel_type` 控制**，不要把旧版逐映射设置重新当作分组依据。
  - `lucky_target` 保存从 Lucky 导入的原始上游表达式；服务地址未变化时优先原样写回，服务地址改变或显式传空时清除。
- `sync_logs(id,mapping_id,mapping_name,provider,action,ok,message,created_at)`：同步 / 导入 / 启动器日志，按最新优先查询。
- `natfrp_groups(slot,tunnel_id,name,node,frp_domain,remote,domains,updated_at)`：本地认定为“自有”的 natfrp 分组记录。
- `natfrp_observed(tunnel_id,name,type,node,local_ip,local_port,frp_domain,remote,domains,updated_at)`：从 natfrp 平台导入时的快照，用于临时匹配和 UI 展示；**一次成功的 natfrp 同步后清空**，不能把快照当成当前平台状态。

### 4.3 校验规则（[natfrp_lucky/validation.py](natfrp_lucky/validation.py)）

- 域名：去空白、转小写、容忍带 scheme/路径的输入并取 host、去尾部点、允许 `*.` 泛域、IDNA 编码，总长 ≤253；域名切分支持空白、`,`、`，`、`;`、`；`，去重保序，至少一个。`natfrp_enabled` 时禁止泛域。
- `local_ip`：仅接受 IPv4 / IPv6 字面量（用 `ipaddress.ip_address`），**当前不接受主机名**；非标准主机名或模板变量只通过导入的 `lucky_target` 保存并在写回 Lucky 时保留。
- 端口 1–65535；映射名缺省取首域名、最长 80 字符（超长截断并加 `...`）。
- 设置校验：`lucky_base_url` / `natfrp_base_url` 仅 http/https；`lucky_listen_port` 为空或 1–65535；容器名须匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$`；配置路径必须为绝对路径（POSIX/Windows）、无控制字符、≤1000。
- 旧版逐映射 natfrp 字段仍被校验，但分组不使用：`natfrp_name` 3–20 位字母数字下划线；`natfrp_node` 数字或空；`natfrp_type` ∈ `tcp/udp/http/https`；`natfrp_remote` 为端口或 ≤3 个非泛域域名。

### 4.4 全局变量与模板契约（[natfrp_lucky/variables.py](natfrp_lucky/variables.py)、[natfrp_lucky/templating.py](natfrp_lucky/templating.py)）

- 语法：`{{变量名}}`（允许变量名两侧空格）；不匹配 `{{...}}` 的残留花括号视为格式错误。变量值可递归引用其他变量，最大深度 20；未定义变量、循环引用、格式错误均抛 `ValidationError`（中文消息）。
- 变量限制：名称非空、≤64 字符、不能含空白 / `{}` / 控制字符；值去首尾空白、≤4096 字符，只接受标量（拒绝 dict/list/tuple/set）；最多 200 个；名称不得重复。`GET /api/variables` 返回 `items:[{name,value}]` 与 `variables` 映射（保持顺序）；`PUT /api/variables` 接受 `items`、`variables` 或直接 `{name:value}`。
- 可模板化设置字段（`SETTINGS_TEMPLATE_FIELDS`）：`lucky_base_url`、`lucky_account`、`lucky_rule_key`、`lucky_listen_port`、`lucky_ddns_task_key`、`natfrp_base_url`、`natfrp_tunnel_node`、`natfrp_tunnel_type`、`natfrp_service_container`、`natfrp_service_config_path`。可模板化映射字段（`MAPPING_TEMPLATE_FIELDS`）：`name`、`domains`、`local_ip`、`local_port`、`lucky_target`。Lucky 密码 / 2FA / 会话 Token、natfrp Token 不可模板化。
- 保存设置或映射时先渲染所有含模板的字段，再走原有 `normalize_settings` / `normalize_mapping_payload` 校验；解析后的值存储到普通字段，原始文本写入 `templates` / `variable_templates`；传入普通文本会清除对应模板。字段错误带前缀：`映射「name」的{label}模板解析失败：...`、`{label}模板解析失败：...`。
- 保存变量时：先校验变量定义，再重新解析所有设置模板与所有映射模板；全部成功后才会写入变量、设置和映射（失败时不修改任何已有数据，包括变量）。变量更新只刷新本地解析值，**不自动调用 Lucky / natfrp / Docker 同步**。
- 变量更新使原有映射解析后的配置不合法时，返回 400 并保留旧值与旧变量；绝不写入半更新状态。模板在保存、映射更新与变量更新时解析；读取接口不重新解析。

## 5. Lucky 功能规格

### 5.1 登录与会话

- 兼容 **Lucky 3.x 挑战登录**：从 `/api/login/challenge` 获取 challengeId、nonce、publicKey，用 `lucky_crypto` 对 `{account,password,twoFA,challengeId,nonce}` 做 RSA PKCS#1 v1.5 分块加密，再 `POST /api/login` 提交 `{challengeId,cipherText}`。
- challenge 接口返回 404/405 时回退旧版明文 `POST /api/login`（字段 `Account/Password/TwoFACode`）。
- 成功后缓存 Token 并以 `Lucky-Admin-Token` 请求头发送；遇到 401 / 会话失效只重登并重试一次；失败原因保留中文可读信息。
- 不添加跳过 TLS 校验等不安全开关。

### 5.2 监听器与反向代理子路由

- **不创建监听器或证书**：只从已启用的 Web 服务监听器中选择并维护其中的反向代理子路由。
- 选择优先级：指定的首选监听器 key（必须启用）→ 指定监听端口匹配的已启用监听器 → 持久化的旧监听器 key（更新时）→ 已启用 TLS 监听器（优先 443，否则首个 TLS）→ 有路由列表的已启用监听器 → 首个已启用监听器；都没有时抛中文错误。
- 支持 Lucky 3.x 路由结构（`WebServiceType=reverseproxy`、`Domains`、`Locations`）和旧结构回退（`ProxyType`、`ProxyPass`、`Locations`）。新建路由优先克隆现有模板 / `DefaultProxy` 并重置身份与认证相关字段；没有模板时使用安全默认值。
- 应用路由时按已存路由 key 或域名匹配已有路由；写入后确保路由 key；监听器变化时尽量从旧监听器删除旧路由，清理失败只记录警告、不回滚主更新。
- 写回 Lucky 的代理上游：有 `lucky_target` 时原样使用，否则使用 `http://<格式化后的内网IP>:<端口>`（IPv6 需加方括号）。
- 停用 / 删除映射且此前有 Lucky 路由时，删除对应路由并清空本地路由 key。
- 请求错误、Lucky `ret` 非成功或返回结构异常都要以用户可理解的中文错误反映到同步结果和日志中。

### 5.3 Lucky 动态域名（DDNS）

- 使用配置中选择的 DDNS 任务；存在多个任务且未显式选择时须报错并提示选择，不能擅自修改其他任务。
- 将受管域名的 CNAME 记录指向对应 natfrp 隧道的 FRP 域名（节点域名）；已有 CNAME 则更新，缺少则补充；**不得删除任务中的其他记录**。
- 保存任务后触发 Lucky 的 manualSync，并对失败做记录 / 保留可重试。
- 只在 natfrp 分组有效时维护 CNAME；不要修改不是受管域名的记录。

## 6. natfrp 功能规格

### 6.1 自动分组

- 目标集合 = `enabled && natfrp_enabled` 且域名合法的映射；域名小写、去重、按字符串排序，按每 3 个一组拆分。
- 组名固定 `lfgrp_01`、`lfgrp_02`…（`slot` 从 1 开始）；组内域名写为逗号分隔的 `remote`。
- 隧道类型仅取全局 `natfrp_tunnel_type`（`http` / `https`，默认 `https`）；节点取全局 `natfrp_tunnel_node`。
- 内网目标统一为 `127.0.0.1:<Lucky监听端口>`；无可用 Lucky 监听端口时不得新建组。
- 组内所有域名必须同一节点、同一隧道；不要把多节点 / 多隧道策略引入而不改测试与文档。

### 6.2 平台对账（[natfrp_lucky/sync.py](natfrp_lucky/sync.py)）

- 先读取平台全部隧道、节点与 `/user/info`。目标节点必须存在、非离线且具有 FRP 域名。
- **自有隧道**以本地 `natfrp_groups` 中 `tunnel_id` 为准。仅当“绑定域名集合 + 隧道类型”与目标组一致时才复用；否则删除并重建。
- 非自有隧道占用目标域名时视为冲突并中止本次对账（在开始修改前）；唯一例外：类型为 http/https、本地 IP ∈ {`127.0.0.1`,`localhost`,`::1`}、本地端口等于 Lucky 监听端口、且其绑定的全部域名都在本次目标集合内，才可纳管，避免破坏其他服务。
- 节点不一致使用 `/tunnel/migrate`；本地 IP / 端口 / 备注不一致使用 `/tunnel/edit`。**不假设可以原地修改名称、类型、节点或 remote**：名称冲突依次尝试 `lfgrp_xx`、`lfgrp_xx-2`、`lfgrp_xx-3`；类型和域名集合由删除重建处理。
- 创建新隧道前必须预检：节点 `allow_new` 不允许则中止；预估配额超过 `/user/info` 的隧道上限则中止。**任何预检失败都不得产生部分修改**。
- 删除仅限本工具自有的 `natfrp_groups` 隧道；绝不能批量删除账号下其他未纳管隧道（例如其他协议 / 手工创建的隧道）。
- 所有变更后重新读取平台并校验类型、节点、本地目标与绑定域名；读回失败时保留原本地分组记录，不能写入未验证状态。
- 无有效变更时返回 `noop`；有变更时计数 `created/updated/deleted/adopted`。成功对账后才更新 `natfrp_groups`，并在成功后清空 `natfrp_observed`。

## 7. 同步引擎规格

- `SyncEngine` 用进程内 `threading.RLock` 串行化所有映射同步、全量同步和导入；**因此生产部署必须保持 gunicorn 单 worker（多线程）**，不要改成多 worker 进程而保留该锁。
- `sync_mapping(id)`：先执行 Lucky 同步，再执行 natfrp / 启动器 / DDNS 等共享池同步，最后汇总状态；未知映射 id 抛 `LookupError`。
- 状态判定：`success`（全部尝试成功，或没有任何启用项）、`partial`（部分尝试失败）、`error`（尝试项全部失败或仅失败项）。每次结束都更新映射的 `last_sync_at/last_sync_status/last_sync_message`（消息截断到 1000 字符）。
- `sync_all()` 按 id 排序：先逐映射执行 Lucky 同步，再一次性统一执行 natfrp 池、DDNS、启动器同步；返回 `summary{total,success,partial,error}`、逐项 `results` 及共享池结果。共享池失败要同时反映到相关映射状态中。
- 删除映射：先置 `enabled=0` 并同步远端；只要远端清理状态不是 `success`，返回 409、保留停用记录供修复重试，不能物理删除。清理成功后才删除本地记录。
- 创建 / 更新映射支持 `auto_sync`（默认 true）；为 false 时不得调用任何远端接口。
- 所有远端操作都记录到 `sync_logs`（provider、action、ok、message）；日志与 API 错误信息使用中文；不得泄露 Token、密码或 2FA。

## 8. 平台导入规格（只读）

- `POST /api/mappings/import` 需要已保存的 Lucky 账号密码与 natfrp Token，缺失时报校验错误。
- 只读获取 Lucky 反向代理路由和 natfrp 隧道 / 节点；导入过程**不得修改任何远端配置**。
- 只导入单个上游的反向代理路由；无效域名、非反向代理、无 / 多上游、域名已存在于本地映射的路由跳过并给出原因；不创建仅存在于 natfrp 侧、Lucky 侧不存在的映射。
- 路由启用状态映射：`Enable=true` → 映射启用且 `lucky_enabled=1` 并记录 Lucky 路由 key；`Enable=false` 但匹配 natfrp → 映射启用、`lucky_enabled=0`；完全不涉及 → 映射停用且仅 Lucky 启用（不写路由 key）。
- 仅将本地目标指向 Lucky 端口的 HTTP/HTTPS 隧道纳入 `natfrp_observed` 快照；按域名匹配所有本地映射，命中则启用 natfrp 并尽量填充单隧道字段。跨隧道匹配时不得伪造单一隧道绑定。
- 返回结构包含 `created_count`、`created`、`skipped[{source,name,domains,reason}]`、`warnings`、`lucky` 与 `natfrp` 汇总（含 `unmanaged_domains`、`matched_mapping_count` 等）；导入不自动执行同步，需用户主动同步后才接管 / 调整平台配置。

## 9. natfrp 启动器服务规格

- 仅通过挂载进本服务容器的 Docker socket（`/var/run/docker.sock`）与容器内 Docker CLI 管理启动器容器；**已移除 SSH，不得重新引入 SSH 设置项或远端执行路径**。
- `NatfrpServiceManager` 读取 `natfrp_service_config_path` 指向的 JSON 配置（容器内路径；生产 compose 将宿主机启动器目录挂载到 `/config/natfrp`）；只修改 `auto_start_tunnels` 字段，其余配置原样保留。
- 合并规则：保留仍然存在于账号隧道列表中的已有项（含未纳管隧道），清理已失效的旧项，追加本工具自有的纳管组隧道 ID（去重、稳定排序；托管组 ID 必须存在于账号隧道列表中，否则报错）。没有变化且未要求重启时**不得重启容器**。
- 写入配置用同目录临时文件 + fsync + 保留权限 + `os.replace` 原子替换；权限 / 配置错误、Docker 命令失败要作为服务结果上报，不能静默吞掉。
- 容器重启会中断所有隧道：仅当配置实际变化或确实需要重启时执行 `docker restart <container>`；默认设置下该功能关闭。
- 启动器同步作为共享池的一部分执行：natfrp 分组有变更且服务已启用时，先持久化 `natfrp_service_pending=1` 再执行，成功清除；失败时下次同步继续重试。服务启用但没有任何活跃隧道时也应同步空托管集合，避免遗留过期的自动启动项。服务被显式禁用时清除 pending。
- 运行 Docker 容器需对 Docker socket 与挂载配置有访问权限；`docker-compose.yml` 因此以 root（`user: "0:0"`）运行，这是已知安全权衡，README 已有说明，不要在没有替代权限方案的情况下改成非 root。

## 10. 外网状态探测规格

- 服务端实时探测，无缓存；`GET /api/domains/status` 对当前映射中的所有域名去重（小写）后，对启用域名并发探测（超时 4 秒，最多 12 个并发），返回汇总与逐域名结果。
- 每个域名按 `https://域名/` → 仅当 HTTPS 传输失败时 `http://域名/` 的顺序探测；`requests.get(..., stream=True, allow_redirects=True)`，拿到状态码和最终 URL 后立即 `close()`，**不读取响应体**。
- 状态语义：
  - 收到 HTTP 状态码 `< 500`（包括 4xx）→ `online`（在线）；
  - 收到 HTTP 状态码 `>= 500` → `unhealthy`（服务异常），**不再回退尝试 HTTP**；
  - HTTPS 与 HTTP 均无响应（超时、TLS、DNS、连接失败等）→ `offline`（无法访问），错误信息合并各协议原因；
  - 仅出现在停用映射中的域名 → `disabled`（已停用），**不发起探测**。
- 汇总字段 `summary{total,online,unhealthy,offline,disabled}`；逐域名项含 `domain,state,ok,http_status,url,final_url,scheme,latency_ms,error,enabled,mapping_ids`；根对象含 `checked_at`。单个探测异常不得导致整个接口失败。
- 前端：映射卡片和 natfrp 分组表显示状态标签 / 圆点，页面显示「外网状态」汇总按钮 `statusRefreshBtn` 及 `statusSummaryText`、`statusSummaryDot`；页面加载、刷新和映射保存后自动重新检测，点击按钮手动检测。变更 DOM 结构时同步修改 `tests/test_api.py` 中的页面断言和 `app.js`。

## 11. HTTP API 契约

所有 API 错误返回 JSON：校验错误 400 `{error}`；Lucky / natfrp 远端错误 502；未知 `/api/*` 路由 404 `{error:"接口不存在"}`；不支持的方法 405；未处理异常 500 且不暴露堆栈。

| 方法与路径 | 行为 |
| --- | --- |
| `GET /` | 返回管理页面 |
| `GET /api/health` | `{"ok":true,"service":"natfrp-lucky-manager"}` |
| `GET /api/settings` | 返回脱敏设置、配置完成标志与 `templates` 原始模板 |
| `PUT /api/settings` | 局部更新设置，支持清除标志与 `{{变量}}` 模板；校验失败 400 |
| `GET /api/variables` | 返回 `items` 与 `variables` 全局变量 |
| `PUT /api/variables` | 保存变量并重新解析所有设置 / 映射模板；解析或校验失败 400 且不写入；返回 `items,variables,updated_mapping_count,settings` |
| `POST /api/providers/test/<provider>` | 测试 `lucky` / `natfrp` / `natfrp-service`；未知 provider 404；结果含 `provider,ok,message,...` |
| `GET /api/lucky/listeners` | 返回 `{"items":[...]}`；需凭据 |
| `GET /api/lucky/ddns-tasks` | 返回 `{"items":[...]}`；任务摘要含 `task_key,name,enabled,record_count,cname_count` 等 |
| `GET /api/natfrp/nodes` | 返回 `{"items":[...]}` |
| `GET /api/natfrp/groups` | 返回 `items/observed/plan/node/local_port/ddns_task_key/tunnel_type` |
| `GET /api/domains/status` | 实时外网状态（见 §10） |
| `POST /api/mappings/import` | 只读导入平台现状（见 §8） |
| `GET /api/mappings` | 返回 `{"items":[...]}` |
| `POST /api/mappings` | 新建；`auto_sync` 默认 true；成功 201，返回 `mapping,sync,natfrp,ddns,service` |
| `GET /api/mappings/<id>` | 单映射详情；不存在 404 |
| `PUT /api/mappings/<id>` | 更新并按需自动同步；不存在 404 |
| `DELETE /api/mappings/<id>` | 先清理远端；清理未成功 409 且保留停用映射；成功返回 `deleted:true` 及同步结果 |
| `POST /api/mappings/<id>/sync` | 同步单映射；不存在 404 |
| `POST /api/sync` | 全量同步（Lucky 逐映射 + 共享池） |
| `GET /api/logs?limit=N` | 最新优先日志；`limit` 默认 100，非法值按 100 处理 |

## 12. 前端约束

- `app.js` 为无构建 IIFE：`state` 统一保存数据；所有来自 API 的文本必须经 `escapeHtml` 后才拼入 `innerHTML`，错误 / 提示通过 `toast`；`switchTab` 与 `index.html` 的标签按钮 / 面板 id 必须保持一致。
- 保留现有中文界面、深色主题与映射/分组/服务配置/同步日志四个标签页结构；新增功能同时更新 HTML、CSS、JS 与页面测试断言。
- 全局变量面板位于「服务配置」页顶部：`#variablesForm`（`#variableRows`、`#addVariableBtn`、`#saveVariablesBtn`、`#variablesResult`、`#variablesState`）。表单保存后必须重新加载映射、日志、监听器、DDNS 任务、节点与分组，但不得自动触发远端同步。
- 设置与映射表单使用 API 返回的原始模板回显（`settings.templates` / `mapping.templates`），保存时提交原始字符串，不要把模板解析结果写回表单；映射 `local_port` 在含模板时必须按字符串提交。监听器 / 节点 / 隧道类型在模板值不在下拉选项时需保留或追加对应选项。
- 不提交任何运行时数据到仓库：`data/` 下包含用户的 SQLite 数据库、日志与截图；`.gitignore` 和 `.dockerignore` 已排除它们。

## 13. 部署规格

- [Dockerfile](Dockerfile)：`python:3.12-slim`，从 `docker:28-cli` 复制 Docker CLI；默认非 root 用户（uid/gid 10001）仅适用于不启用 Docker 启动器同步的运行；gunicorn 以 `--workers 1 --worker-class gthread --threads 8 --timeout 120` 运行；健康检查 `/api/health`；`APP_DB_PATH=/data/app.db`。
- [docker-compose.yml](docker-compose.yml)：单服务部署，容器 `natfrp-lucky-manager`，映射 `${NATFRP_LUCKY_BIND:-127.0.0.1}:5000:5000`，挂载 `./data:/data`、`/var/run/docker.sock:/var/run/docker.sock`、`${NATFRP_LAUNCHER_DIR:-/vol1/1000/docker/natfrp/launcher}:/config/natfrp`，`user: "0:0"`。部署变量示例见 [.env.example](.env.example)。
- [docker-compose.joint.yml](docker-compose.joint.yml) + [.env.joint.example](.env.joint.example)：联合部署本服务、Lucky（`gdy666/lucky:v3`，`network_mode: host`，`LUCKY_CONF_DIR:/app/conf`）和 natfrp 启动器（`natfrp.com/launcher`，容器名 `natfrp-service`，`network_mode: host`，`NATFRP_LAUNCHER_DIR:/run`）。管理服务保持 bridge，挂载同一个 `NATFRP_LAUNCHER_DIR` 到 `/config/natfrp`，并通过 `extra_hosts: host.docker.internal:host-gateway` 访问宿主机网络中的 Lucky；页面 Lucky 地址应为 `http://host.docker.internal:16601`。Lucky 与 natfrp 必须共享 host 网络，才能让 natfrp 隧道的 `127.0.0.1:<Lucky监听端口>` 转发成立。`.env.joint`、`lucky/`、`natfrp-config/` 已被 Git 忽略，不得提交真实配置或密钥。
- 启动器配置的容器内路径为 `/config/natfrp/config.json`；宿主机实际路径由 `NATFRP_LAUNCHER_DIR` 决定。不要把宿主机路径直接写进容器内设置。
- [.github/workflows/docker.yml](.github/workflows/docker.yml)：在 main/master push、PR、`v*` tag、手动触发时构建镜像；PR 仅 amd64，其他 linux/amd64 + linux/arm64 并推送 GHCR，latest 仅在默认分支启用。
- 本仓库开发机（Windows）没有 Docker CLI；Docker 相关代码只能通过假 runner / 单元测试验证，真实重启需在 Docker 主机验证。

## 14. 已知限制与禁止事项

- 不要新增对真实平台的外部调用到测试中；不要为了让测试通过而放宽实际校验语义或删除冲突 / 配额 / 读回校验。
- 不要假设 natfrp `/tunnel/edit` 能修改名称、节点、类型、remote；不要假设配额与节点限制可以在创建后补救。
- 不要删除未纳管隧道、其他 DDNS 记录或 Lucky 监听器 / 证书。
- 不要在 README 或 API 描述中承诺主机名内网目标；当前 `local_ip` 仅接受 IP 字面量。
- 不要恢复 SSH 传输；不要把 Web 界面直接暴露公网；不要回显明文 Token / 密码 / 验证码 / 内部 pending 标记。
- 全局变量更新只刷新本地解析值，不自动同步远端；凭据 / Token 字段不得模板化；变量模板只在保存、映射更新与变量更新时解析，不要在读取接口临时解析。
- 若改变分组大小、组名前缀、状态码语义、API 返回结构或数据表结构，必须同步更新测试、README、本文件及前端消费逻辑。

## 15. 提交前检查清单

1. 修改 Python 后：`.venv\Scripts\python.exe -m py_compile ...`，并运行 `python -m unittest discover -s tests -q` 确认全绿。
2. 修改前端后：`node --check natfrp_lucky/static/app.js`；检查 `index.html` 与 `app.js` 的 DOM id / 文案断言仍一致。
3. 若涉及 DB 字段或设置键：确认旧的 `data/app.db` 可自动迁移（`CREATE TABLE IF NOT EXISTS` / `ALTER TABLE`），且不将内部字段暴露到设置 API。
4. 若涉及真实平台协议：先补假客户端测试并覆盖失败 / 重试 / 预检失败路径；不要只在本机无 Docker / 无外网条件下“手工验证”。
5. 更新 [README.md](README.md) 与任务相关的 API、示例和限制说明；不得把真实凭据、数据、临时调试文件提交进仓库。
