# SSA 登录与 LLM 配置界面 设计说明

- 日期：2026-11-27
- 状态：设计已确认，待实现
- 涉及项目：`SmartSchedulingAgent`

## 1. 目标

为 SmartSchedulingAgent 前端补齐登录能力与 LLM 接入配置能力，使系统从“一个本地 demo”变成“有身份、可配置、可交付演示”的完整应用。视觉简洁，交互完整。

**成功标准**

1. 未登录访问任何页面自动跳转登录页；登录成功回到原目标页。
2. 登录态由后端会话校验，刷新页面与重启浏览器后仍有效（7 天内）。
3. 登录后可在界面修改 LLM 接入参数，保存后新排班会话使用新配置，无需重启容器。
4. 配置页的 API Key 永不回显明文。
5. 支持深色模式，刷新后保持。
6. 全局错误以 toast 呈现，接口 401 自动跳登录。

## 2. 范围

**包含**

- 账号密码登录、登出、修改密码
- httpOnly Cookie + 服务端会话
- LLM 配置读取 / 保存 / 连通性测试
- 登录页、API 配置页、个人中心
- 深色模式、全局 toast、按钮 loading、401 处理

**不包含（本期）**

- 用户管理（新建/禁用/重置他人密码）
- 注册开放
- 仪表盘、服务健康面板
- 多租户、角色权限矩阵
- 已有业务页面（排班/甘特/约束/对比/审计）的功能改动

## 3. 现状约束

- 前端：Vue3 + Vite + Pinia，无 vue-router，页面由 `App.vue` 内 tab 切换；请求封装为 `frontend/src/api/client.ts` 的 `fetch`，基址取 `VITE_API_BASE`，默认 `/api`。
- 后端：5 个 FastAPI 服务，前端 `/api/` 反代到 orchestrator:8000；统一 `SSA_DATABASE_URL`，容器内为 `postgres:5432`。
- LLM 约定：`SSA_LLM_PROVIDER`（mock/dashscope）、`SSA_LLM_BASE_URL`、`SSA_LLM_MODEL`、`SSA_LLM_API_KEY`，默认 mock 离线。
- 项目纪律（AGENTS.md）：代码/日志英文、用户文案中文；fail-loud，禁止静默降级；禁止复用 AllFusion 数据库。

## 4. 后端设计

### 4.1 模块位置

- `orchestrator/auth.py`：登录、登出、me、改密、依赖注入 `current_user`
- `orchestrator/settings_api.py`：LLM 配置读取 / 保存 / 测试
- `common/models.py`：新增 3 张表
- `common/security.py`：scrypt 哈希、会话 token 生成与哈希、Fernet 加密
- `orchestrator/service.py`：注册路由；启动时建表与初始化管理员

### 4.2 数据表

```text
users(id, username unique, password_hash, created_at, last_login_at)
user_sessions(id, user_id fk, token_hash unique, created_at, expires_at)
app_settings(key pk, value json, updated_at)
```

- `app_settings` 使用 key = `llm`，value 为 JSON：`{provider, base_url, model, api_key_enc}`
- 建表方式沿用项目现有 SQLAlchemy metadata 初始化，不做 Alembic 迁移

### 4.3 会话与密码

- 密码：`hashlib.scrypt`（n=2^14, r=8, p=1，16 字节随机盐），存储格式 `scrypt$n$r$p$salt_b64$hash_b64`，校验用 `hmac.compare_digest`
- 会话：登录生成 32 字节随机 token，Cookie 存原文，数据库存 `sha256(token)`
- Cookie：名 `ssa_session`，`HttpOnly`，`SameSite=Lax`，`Path=/`，有效期 7 天；HTTP 环境下 `Secure=False`（由 `SSA_COOKIE_SECURE` 控制）
- 登出：删除会话行并清 Cookie
- 修改密码：校验旧密码，更新哈希，删除该用户其他会话（当前会话保留）

### 4.4 接口

| 方法 | 路径 | 鉴权 | 请求 | 响应 |
|---|---|---|---|---|
| POST | `/v1/auth/login` | 否 | `{username, password}` | 204 + Set-Cookie；失败 401 |
| POST | `/v1/auth/logout` | 是 | 无 | 204 |
| GET | `/v1/auth/me` | 是 | 无 | `{id, username, created_at, last_login_at}` |
| POST | `/v1/auth/password` | 是 | `{old_password, new_password}` | 204；旧密码错 400 |
| GET | `/v1/settings/llm` | 是 | 无 | `{provider, base_url, model, api_key_masked, updated_at}` |
| PUT | `/v1/settings/llm` | 是 | `{provider, base_url, model, api_key?}` | 同 GET；`api_key` 为空表示不修改 |
| POST | `/v1/settings/llm/test` | 是 | 无（用已保存配置） | `{ok, latency_ms, model, message}` |

- 未登录统一 401，响应体 `{"detail": "not authenticated"}`
- 登录失败统一 401，文案“账号或密码错误”，不区分用户是否存在
- 登录限流：同 IP 每分钟 10 次，超出 429（内存计数即可）

### 4.5 密钥加密

- 读取 `SSA_SETTINGS_KEY`（Fernet key，base64），用于加密 `api_key`
- 缺失该变量时保存配置返回 500，并明确提示需配置 `SSA_SETTINGS_KEY`（fail-loud，不静默存明文）
- 依赖新增 `cryptography>=42,<46`

### 4.6 配置生效

- 新建排班会话时读取 `app_settings.llm`（进程内缓存 60 秒）
- 无记录或 `provider=mock` 时沿用现有 mock 路径
- 有记录时用该 base_url / model / api_key 构造 OpenAI 兼容客户端
- 保存配置后清除缓存，下一次新会话即生效，无需重启

### 4.7 首个管理员

- orchestrator 启动时若 `users` 为空，读取 `SSA_ADMIN_USERNAME` / `SSA_ADMIN_PASSWORD` 创建管理员
- 默认值写入 compose 与 `.env.docker.example`；日志打印“admin initialized, please change password”提示（不打印密码）
- 登录页首次登录后引导前往个人中心改密（文案提示，不强制）

## 5. 前端设计

### 5.1 路由

| 路径 | 页面 | 守卫 |
|---|---|---|
| `/login` | LoginPage | 已登录则跳 `/` |
| `/` | 现有业务页（5 个 tab） | 需登录 |
| `/settings/api` | LlmSettingsPage | 需登录 |
| `/settings/profile` | ProfilePage | 需登录 |

- 引入 `vue-router@4`，`createWebHistory`
- 全局前置守卫：首次进入调用 `auth.fetchMe()` 探测会话；未登录跳 `/login?redirect=...`
- nginx 已有 `try_files ... /index.html`，无需改动

### 5.2 组件

- `layouts/AuthLayout.vue`：居中卡片，品牌区 + 内容插槽
- `layouts/MainLayout.vue`：顶栏（标题、导航、用户菜单、主题切换）+ 内容区
- `views/LoginPage.vue`：账号、密码、登录按钮、错误提示；沿用 `#2563eb` 主色
- `views/LlmSettingsPage.vue`：provider 切换（mock/dashscope）、base_url、model、api_key（占位符显示脱敏值）、保存、测试连接
- `views/ProfilePage.vue`：用户名、创建时间、改密表单、退出登录
- `components/ToastHost.vue`：全局提示容器

### 5.3 状态与请求

- `stores/auth.ts`：`user`、`fetchMe`、`login`、`logout`、`changePassword`
- `stores/settings.ts`：`llm`、`load`、`save`、`test`
- `stores/toast.ts`：`push(type, message)`，自动 3 秒消失
- `stores/theme.ts`：`mode`（light/dark/system）、`apply()`，localStorage 键 `ssa_theme`
- `api/client.ts` 改造：
  - 所有请求带 `credentials: 'include'`
  - 统一解析 `{detail}` 或 `{message}`
  - 401 时清空 auth store 并跳 `/login`
  - 提供 `request` 的 JSON 解析复用

### 5.4 视觉

- 主色 `#2563eb`，圆角 8px，卡片白底细边框
- 深色模式用 CSS 变量（`--bg/--surface/--text/--muted/--border/--primary`），`data-theme` 挂在 `<html>`
- 不做插画、渐变、阴影堆叠；登录页单卡片，配置页单列表单
- 响应式：宽度 < 720px 时表单占满，顶栏折叠为图标菜单

## 6. 错误处理

- 后端：沿用现有统一异常处理；4xx 返回明确中文文案（但日志英文）
- 前端：请求失败 → toast；表单校验失败 → 行内红字；401 → 跳登录并保留 redirect
- 配置测试失败：toast 显示上游返回的 message 与耗时

## 7. 测试

**后端（pytest）**

1. 登录成功返回 204 且带 Cookie；密码错误 401
2. `/auth/me` 无 Cookie 401；带有效 Cookie 200
3. 会话过期后 401
4. 改密：旧密码错 400；成功后旧密码失效、其他会话被清除
5. `GET /settings/llm` 中 `api_key` 为脱敏值
6. `PUT /settings/llm` 未提供 api_key 时保留原值
7. `SSA_SETTINGS_KEY` 缺失时保存返回 500（fail-loud）
8. `POST /settings/llm/test` 在 mock 模式返回 ok=true；上游报错返回 ok=false 且带 message

**前端**

- `npm run build` 通过（含 vue-tsc 类型检查）
- 浏览器实测：未登录跳转、登录回跳、刷新保持、退出、配置保存与测试、深色模式持久化、401 回跳

**容器**

- 重建 orchestrator 与 frontend，经 `http://localhost:8080` 走 nginx `/api` 验证全链路

## 8. 配置项新增

| 变量 | 用途 | 默认 |
|---|---|---|
| `SSA_ADMIN_USERNAME` | 初始管理员账号 | `admin` |
| `SSA_ADMIN_PASSWORD` | 初始管理员密码 | 开发默认值，文档要求首登修改 |
| `SSA_SETTINGS_KEY` | Fernet 密钥，用于加密 API Key | 开发用固定值写入 `.env.docker.example` |
| `SSA_COOKIE_SECURE` | Cookie 是否仅 HTTPS | `0` |

## 9. 风险与取舍

- 单管理员模型：本期不做用户管理，安全性依赖密码强度；后续可平滑加 `role` 字段与用户管理页
- 配置全局生效：不做按用户隔离，符合单租户排程工具的定位
- 引入 `cryptography` 与 `vue-router` 两个依赖，均为成熟库，容器镜像需重建
- 会话表随时间增长：登录时顺带清理过期行，无需定时任务
