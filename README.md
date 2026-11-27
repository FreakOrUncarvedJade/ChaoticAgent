# SmartSchedulingAgent（智能排班 Agent）

把自然语言排班需求转成可校验的约束 DSL，经人工审核后由 OR-Tools CP-SAT 求解，再经结果审核、发布与审计留痕；同时提供离线评测与贪心 / CP-SAT / LLM 三基线对比。面向企业生产场景，强调幂等、失败语义、审计与可复现。

## 架构一句话

5 个后端服务通过 HTTP 协作，Vue 3 前端只与编排服务交互，排班与审计数据落独立 PostgreSQL。

## 进程与端口

本期共 6 个进程：5 个后端服务（8000–8004）+ 1 个前端开发服务（8080）。

| 服务 | 端口 | 职责 |
|---|---|---|
| 编排服务 orchestrator | 8000 | 会话、审核 gate、流水线编排、SSE 状态推送 |
| 约束服务 constraints | 8001 | DSL 校验、冲突定位、制度引用 |
| 求解服务 solver | 8002 | CP-SAT 建模与求解（支持锁定重排） |
| 数据服务 data | 8003 | 员工、班次、需求曲线、场景数据 |
| 评测服务 evalsvc | 8004 | 场景生成、三基线、指标与报告 |
| 前端 frontend | 8080 | 排班表、甘特图、约束 / 对比 / 审计面板 |

## 项目结构

服务即顶层目录（与 AllFusion 的仓库布局一致），无 `src/` 中间层；每个服务自带 `tests/`：

```
common/          配置、错误、DB、任务状态机、LLM 客户端、提示词（prompts/*.md）
constraints/     DSL、校验、冲突定位、条款库   + tests/
solver/          CP-SAT 建模、求解、复核、解释 + tests/
data_service/    场景与需求曲线                + tests/
evalsvc/         场景生成、基线、指标、报告     + tests/
orchestrator/    会话、审核 gate、流水线、审计  + tests/
frontend/        Vue 3 + Vite
scripts/         启动 / 冒烟 / 评测脚本
docs/            Spec 与实现计划
pytest.ini       测试入口（pythonpath = .）
conftest.py      共享 DB fixture
```

## 快速开始

1. **准备数据库**：独立 PostgreSQL 实例，宿主端口 `55432`，库与用户均为 `ssa`；不要复用其他项目的实例或 DSN。
2. **配置环境**：复制 `.env.example` 为 `.env`，至少设置 `SSA_DATABASE_URL`。默认 `SSA_LLM_PROVIDER=mock`，无需联网即可运行。
3. **安装依赖**：
   ```powershell
   python -m venv .venv
   .venv\Scripts\python -m pip install -e ".[dev]"
   Set-Location frontend; npm install; Set-Location ..
   ```
4. **一键启动**（5 个后端 + 前端）：
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\start_local.ps1
   ```
   常用参数：`-NoFrontend` 只起后端；`-Stop` 停止全部进程。日志写入 `%TEMP%\ssa-local-logs`。

## 验收脚本

```powershell
.venv\Scripts\python scripts\smoke_e2e.py   # 约束审核 → 求解 → 锁定 → 结果审核 → 发布 → 审计
.venv\Scripts\python scripts\run_eval.py    # 3 模板 × 多规模 × 三基线，报告写入 artifacts/
```

## 测试

```powershell
.venv\Scripts\python -m pytest -q -W error -m "not llm"
.venv\Scripts\ruff check common constraints solver data_service evalsvc orchestrator scripts
Set-Location frontend; npm run test:unit; npm run build; Set-Location ..
```

### AI 模板向导测试

离线套件默认跳过真实模型：

    python -m pytest -q -m "not llm"

发布前使用 .env 中的 DashScope/OpenAI 配置运行真实 LLM 用例：

    python -m pytest orchestrator/tests/test_assistant_real_llm.py -v -m llm

## Docker Compose（容器化运行）

7 个容器：独立 PostgreSQL（`ssa-postgres`，宿主端口 `55432`）+ 5 个后端 + 前端 nginx（`8080`，`/api/` 反代编排服务）。两种运行形态等价，可按需选择。

```powershell
# 1) 准备环境变量：真实 Key 只写在 .env（已被忽略），不进入镜像
Copy-Item .env.docker.example .env   # 若已有本地 .env 可跳过；默认 SSA_LLM_PROVIDER=mock

# 2) 构建并启动
docker compose up -d --build

# 3) 查看状态 / 健康
docker compose ps
curl http://localhost:8000/healthz

# 4) 停止（保留数据卷）或连同数据一起清理
docker compose down
docker compose down -v
```

说明：

- 后端镜像只有一个（`ssa-backend:local`），5 个服务通过 `command` 指定入口；前端为 `node:20-alpine` 构建 + `nginx:alpine` 托管。
- 服务间用容器名互连（`SSA_*_URL=http://<service>:<port>`），数据库 DSN 指向 `postgres:5432`。
- 国内网络构建慢时可换 PyPI 镜像：`docker compose build --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple`。
- 表结构沿用 `init_db` + `create_all` 自动创建，无迁移脚本。

### 登录与模型配置

- 首次启动时空表会按 `SSA_ADMIN_USERNAME` / `SSA_ADMIN_PASSWORD` 创建管理员，用该账号登录前端（默认 `admin` / `ssa-admin-dev`，生产必须改）。
- 登录后进入「API 配置」填写 provider、base_url、model、api_key，保存后全局生效、无需重启。
- 保存需要配置 `SSA_SETTINGS_KEY`（Fernet 密钥）；API Key 加密存库，接口只返回脱敏值（如 `sk-1****cdef`），不会回显明文。
- HTTPS 部署时将 `SSA_COOKIE_SECURE=1`，会话 Cookie 只在加密连接下发送。

## 部署说明

本期验收形态有两种，均纳入验收：① 本地多进程（`scripts/start_local.ps1`，后端 8000–8004 + 前端 8080）；② Docker Compose（`docker compose up -d --build`，7 个容器）。

## 安全提示

模型 Key、数据库口令等凭据只允许通过环境变量注入（如 `DASHSCOPE_API_KEY`），禁止写入代码、仓库、镜像、日志、错误响应或前端产物；`.env` 已被版本控制忽略。
