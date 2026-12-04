# ChaoticAgent

[中文](README.md) | [English](README.en.md)

ChaoticAgent 是面向企业运营场景的多 Agent 工作台，以「排班 + 员工服务」为主线，并已扩展出知识问答、文档审计与全链路可观测能力。

- **智能排班**：自然语言需求 → 可校验的约束 DSL → 人工审核 → OR-Tools CP-SAT 求解 → 结果审核 → 发布与审计留痕。
- **排班运营**：团队与员工档案、可用性、请假 / 换班审批、批量提醒、成本与覆盖看板、CSV 导出 / 打印 / 日历订阅。
- **知识问答**：主管「值班助手」与员工「我的问答」共用知识库，向量 + BM25 混合检索后重排，回答带引用并按权限隔离。
- **文档审计**：对制度 / 合同类文档做分块、事实抽取、检索比对与结论核验，输出可追溯的审核结果（内网服务）。
- **可观测**：HTTP 请求、编排节点与 LLM 调用统一记为 span，按 `trace_id` 跨服务串联。
- **评测与配置**：贪心 / CP-SAT / LLM 三基线离线评测，模型供应商与路由、知识库、提示词版本化管理。

面向企业生产场景，强调幂等、失败语义、审计与可复现。

## 架构一句话

8 个后端服务通过 HTTP 协作，Vue 3 前端只与编排服务（`/api/`）和员工服务（`/workforce-api/`）交互；排班与审计数据落主库，团队 / 员工 / 发布班表落独立的 workforce 库，调用链写入主库 `trace_spans`。

## 进程与端口

本期共 9 个进程：8 个后端服务（8000–8007）+ 1 个前端服务（8080）。

| 服务 | 端口 | 职责 |
|---|---|---|
| 编排服务 orchestrator | 8000 | 会话、审核 gate、流水线编排、SSE 状态推送 |
| 约束服务 constraints | 8001 | DSL 校验、冲突定位、制度引用 |
| 求解服务 solver | 8002 | CP-SAT 建模与求解（支持锁定重排） |
| 数据服务 data | 8003 | 员工、班次、需求曲线、场景数据 |
| 评测服务 evalsvc | 8004 | 场景生成、三基线、指标与报告 |
| 员工服务 workforce | 8005 | 团队、员工档案、可用性、发布 / 确认、员工端 `/me`、值班助手 |
| 知识库 kb_service | 8006 | SOP 分块与索引、向量 + BM25 混合检索、重排 |
| 文档审计 audit_service | 8007 | 文档分块、事实抽取、检索比对、结论核验（仅内网） |
| 前端 frontend | 8080 | 排班表、甘特图、团队排班、我的班表、知识库、问答、审计看板 |

数据库为两个独立 PostgreSQL 实例：主库宿主端口 `55432`（库 / 用户 `ssa`），workforce 库宿主端口 `55433`（库 / 用户 `workforce`）。

## 项目结构

服务即顶层目录（与 AllFusion 的仓库布局一致），无 `src/` 中间层；每个服务自带 `tests/`：

```
common/          配置、错误、DB、任务状态机、LLM 客户端、提示词（prompts/*.md）
constraints/     DSL、校验、冲突定位、条款库   + tests/
solver/          CP-SAT 建模、求解、复核、解释 + tests/
data_service/    场景与需求曲线                + tests/
evalsvc/         场景生成、基线、指标、报告     + tests/
orchestrator/    会话、审核 gate、流水线、审计  + tests/
workforce/       团队、员工、可用性、发布确认  + tests/
kb_service/      SOP 分块、索引、混合检索、重排  + tests/
audit_service/   文档审计流水线、作业队列、结论核验 + tests/
frontend/        Vue 3 + Vite
scripts/         冒烟 / 评测脚本
docs/            Spec 与实现计划
pytest.ini       测试入口（pythonpath = .）
conftest.py      共享 DB fixture
```

## 快速开始

1. **准备数据库**：两个独立 PostgreSQL 实例——主库宿主端口 `55432`（库 / 用户 `ssa`）、workforce 库宿主端口 `55433`（库 / 用户 `workforce`）；不要复用其他项目的实例或 DSN。未配置 workforce DSN 时该服务回落到本地 SQLite 文件。
2. **配置环境**：复制 `.env.example` 为 `.env`，至少设置 `SSA_DATABASE_URL`、`SSA_WORKFORCE_DATABASE_URL`、`SSA_SERVICE_TOKEN`（orchestrator ↔ workforce 服务间调用令牌，两侧必须一致）以及互相访问地址 `SSA_WORKFORCE_URL`（如 `http://localhost:8005`）与 `SSA_ORCHESTRATOR_URL`（如 `http://localhost:8000`）。两者缺失时按 fail-loud 处理：orchestrator 的团队排班 / 发布返回 503 `workforce_not_configured`，workforce 拒绝启动。默认 `SSA_LLM_PROVIDER=mock`，无需联网即可运行。
3. **安装依赖**：
   ```powershell
   python -m venv .venv
   .venv\Scripts\python -m pip install -e ".[dev]"
   Set-Location frontend; npm install; Set-Location ..
   ```
4. **启动全部服务**（推荐 Docker Compose，11 个容器）：
   ```powershell
   docker compose up -d --build
   ```
   详见「Docker Compose」一节；需先把两个模型目录放到仓库根，否则 `ssa-kb` 会因模型加载失败反复重启。
5. **本地手动启动单个服务**（示例：workforce；其他服务同理改为各自的 `module:app` 与端口）：
   ```powershell
   .venv\Scripts\python -m uvicorn workforce.main:app --host 0.0.0.0 --port 8005
   ```

## 验收脚本

```powershell
.venv\Scripts\python scripts\smoke_e2e.py   # 约束审核 → 求解 → 锁定 → 结果审核 → 发布 → 审计
.venv\Scripts\python scripts\run_eval.py    # 3 模板 × 多规模 × 三基线，报告写入 artifacts/
```

## 测试

```powershell
.venv\Scripts\python -m pytest -q -W error -m "not llm"
.venv\Scripts\ruff check .
Set-Location frontend; npm run test:unit; npm run build; npx vue-tsc --noEmit; Set-Location ..
```

### AI 模板向导测试

`pytest.ini` 默认带有 `-m "not llm"`，因此即使 `.env` 配置了真实 `DASHSCOPE_API_KEY`，直接运行 `pytest` 也不会联网；`llm` 标记的真实模型用例只有显式指定时才会执行：

    python -m pytest orchestrator/tests/test_assistant_real_llm.py -v -m llm

## 员工端与班表发布（Phase 1）

员工服务的面向前端接口挂在 `/workforce/api/` 下，前端经 nginx（容器内 `/workforce-api/` → `workforce:8005/workforce/api/`）或 vite dev proxy 访问。服务间内部接口 `/internal/snapshot`、`/internal/publications` **不在** `/workforce/api/` 之下，nginx 只反代 `/workforce-api/`，因此它们不经前端暴露，且只接受带 `X-SSA-Service-Token` 的服务调用。完整流程：

1. **建团队与员工**：管理员登录后进入「团队排班」创建团队（如「A店」），逐条录入员工（工号 `employee_no` + 姓名 + 技能 / 时薪 / 周工时上限）。
2. **开通账号**：员工行点「开通账号」，orchestrator 以 `employee_no` 为用户名创建账号并返回**临时密码**（仅显示一次）；员工首次登录被强制改密。改密成功后不会自动跳转，员工自行点击「我的班表」进入（改密会刷新登录态，守卫不再拦截）。
3. **维护可用性**：在「团队排班」为员工登记整日不可用或期望上班日期（`unavailable` / `preferred`），可选附说明。
4. **发起排班**：在工作台先选「团队」（管理员 / 主管必选，下拉来自 `/workforce/api/me/profile` 返回的可见团队；无团队时提示先到「团队排班」创建），再选模板并发起会话。orchestrator 用 `GET /internal/snapshot`（携带 `X-SSA-Service-Token`）拉取该团队在职员工、不可用日期与偏好，交给约束 / 求解流水线；审核 gate 通过后得到方案。会话详情会带上 `team_id`，只有团队排班会话才允许发布。
5. **发布班表**：结果审核通过后点「发布班表」。发布接口要求**已登录**，并校验调用者是管理员或该团队主管（通过 workforce profile）；不满足返回 404，未登录返回 401。编排服务随后把 `problem` + `solution` 通过 `POST /internal/publications` 写入 workforce。发布按 `(team_id, period_start)` 自增版本，同一 `result_hash` 幂等（重复发布返回同一版本），旧版本置为 `superseded`，并给受影响员工写站内通知；发布、确认/拒绝与开通账号都会写 `audit_log`。
6. **员工确认**：员工在「我的班表」（前端路由 `/me`）查看本人班次并「确认班表」；拒绝必须填写原因（≥4 字），主管会收到站内通知。新版本发布时只继承 `confirmed`：班次未变化且上一版本已确认的保持确认，此前 `declined`、班次被改动、或被移出班表的员工一律重置为 `pending`（被移出者会收到「班表已更新」通知）。
7. **主管查看确认状态**：「团队排班 → 班表发布」列出该团队的发布版本，可查看每个班次的员工与确认状态（待确认 / 已确认 / 已拒绝及拒绝原因）。

### 排班待办、导出与日历订阅

- **排班待办**：管理员/主管登录后进入「排班待办」，按团队查看最新一期班表的待确认/已拒绝数量与待处理项，点击进入发布详情或对应处理页；请假、换班待审批数量分别显示为入口。
- **批量提醒**：发布详情点「提醒未确认」，会给未确认且有账号的员工写站内通知，并生成可复制到群里的提醒文案；不会提醒已确认/已拒绝/无账号员工。
- **导出**：支持「导出 CSV」（UTF-8 BOM，Excel 可直接打开）与「打印」员工×日期网格（A4 横向）。
- **日历订阅**：员工在「我的班表」复制个人订阅 URL，可添加到系统日历；订阅包含所有未结束的已发布班表，新版本发布会自动合并更新。链接只包含本人班次，泄露后由主管在「员工」页「重置日历」。
- **审计**：批量提醒与日历链接重置写入 `audit_log`（`publication.remind`、`employee.calendar_reset`）。

### 成本与覆盖看板

- **待办页成本摘要**：每张团队卡片显示最新一期班表的人力成本与总工时；有员工未配置时薪时显式标注人数，不按 0 元静默计入。
- **发布详情「成本与覆盖」**：展示本期人力成本（可按时薪×工时核对）、与同周期上一版本的成本/工时/缺口差量、「日期 × 班次」的需求/已排/差值（缺口与超员分开展示）。
- **口径**：工时按 `assignment.start_time`/`end_time` 计算，`end <= start` 视为跨夜（如 `22:00–06:00` = 8h）；成本 = 工时 × `hourly_cost`；需求取发布时落库的 `problem.shifts`，按 `demand_by_weekday` 优先、`demand` 兜底。
- **显式提示而非猜测**：时薪为 0 的员工列入「未配置时薪」；按时间片需求（`interval_demand`）排出的班表不提供班次级缺口；需求声明不可用或员工超出周工时上限都会逐条提示。
- **周工时预警**：只对完整落在周期内的自然周判定超限，周期截断的周不报警。

### 请假闭环

- **员工提交**：在「我的班表 → 请假」填写起止日期与原因；提交后立即看到影响（`影响 2 个班次（v2）` 或 `不影响已发布班表`）。
- **主管审批**：「团队排班 → 请假」查看本团队申请与逐条影响，批准或拒绝（拒绝须填写理由）；待办页显示「待审批请假 N」入口。
- **批准后**：写入不可用日期（后续排班自动避开）；若该员工在已发布班表里有对应班次，生成新版本并置旧版本为已替换——不受影响的员工保持「已确认」且不重复打扰，请假本人不产生待确认项。
- **校验**：日期区间、过去日期、与本人未结束申请重叠均拒绝；过期申请无法批准；全部按团队时区判定「今天」。
- **审计**：`leave.submit`、`leave.approve` / `leave.reject`、`publication.leave_revision`。

### 换班 / 转让闭环

- **员工发起**：在「我的班表」每个班次点「换班/转让」，选择同事；转让只需确认自己的班次，换班还需选择对方在当前版本的一个班次，可填原因。
- **对方确认**：被选中的员工在「我的班表 → 换班 / 转让」接受或拒绝；发起人可在对方确认前撤回。
- **主管审批**：「团队排班 → 换班」查看双方、班次与当前校验结果；批准前重新校验，通过后生成新版本（旧版置为已替换），受影响双方确认重置为待确认并收到通知；不合规项直接展示并禁用批准。
- **规则**：班次存在、未锁定、员工在职、当天无其它班次、技能覆盖 `required_skills`、当天未登记不可用、变更后同一 ISO 周工时不超过上限。提交时违规返回 422 并逐条展示原因；审批时班表版本已变化返回 409 `swap_stale`，申请保持待审批。
- **审计**：`swap.submit`、`swap.target_accept` / `swap.target_reject`、`swap.cancel`、`swap.approve` / `swap.reject`、`publication.swap_revision`。

### 缺口与补位

- **缺口来源**：缺口不落库，实时按「需求 − 已排」计算；请假删班、员工拒绝确认等变化后自动重算。`interval_demand` 版本不提供班次级缺口。
- **候选人**：发布详情「缺口与补位」点「补位」查看本团队候选人，显示本周已排工时、补后工时与成本变化；不满足规则者折叠展示首条原因（当天已排班、请假中、技能不符、超工时、已停用等）。
- **补位**：确认后生成新版本（旧版置为已替换），该员工确认重置为待确认并收到通知；缺口已补满或版本已被替换时拒绝再次补位。
- **审计**：`publication.gap_fill`。

### Phase 1 边界与限制

- **`employee_no` 即全局唯一登录名**：开通账号时以工号作为 orchestrator 用户名，而用户名全局唯一，因此不同团队不能使用相同工号；工号在团队内还有唯一约束。跨团队同名工号需先在后续版本引入独立登录名映射。
- **只有整日可用性参与排班**：`/internal/snapshot` 只消费 `start_time` 为空的整日记录（整日不可用 / 整日期望上班）；`start_time` 非空的时间窗记录会被忽略并打一条 warning（显式告警，不静默丢弃），不影响排班。时间窗粒度排班留待后续版本。
- **依赖服务间令牌**：`SSA_SERVICE_TOKEN` 在 orchestrator 与 workforce 两侧必须一致。缺失 → 503 `service_token_not_configured`；令牌错误时直连内部接口返回 401 `service_token_invalid`，经业务链路会被上游映射为 502（发布 `workforce_publish_failed`、开通账号 `orchestrator_upstream_error`），或 503 `workforce_unavailable`（取团队快照）。全部 fail-loud，不降级。
- **团队元数据仅管理员可改**：主管可在被授权团队内维护员工、偏好、发布与查看确认，但团队名称 / 描述 / 时区 / 停用状态由管理员修改；停用团队不出现在主管列表中，也不参与排班（快照返回空名单，由 orchestrator 以 422 暴露）。
- **强制改密期间 workforce 同样拒绝**：`must_change_password=true` 的用户调用 `/workforce/api/**` 返回 403 `password_change_required`，不能只依赖前端守卫。
- 发布是版本化追加，不原地修改；发布数据落独立 workforce 库（`55433`），与主库隔离。

## 值班助手

主管 / 管理员在 `/workforce/assistant` 使用对话、每日简报、交接班草稿与催确认文案；员工访问会被路由守卫重定向到 `/me`，后端同样只对管理员或主管放行。助手依赖两个服务：workforce（HTTP 8005，提供页面接口 `/workforce/api/assistant/*`）与 kb_service（HTTP 8006，提供 SOP 检索）。

1. **启动知识库服务**（本地，需先 `pip install -e ".[rag]"` 并准备模型目录）：
   ```powershell
   .venv\Scripts\python -m uvicorn kb_service.main:app --host 0.0.0.0 --port 8006
   ```
   或用容器：`docker compose up -d --build kb`（镜像 `ssa-kb:local`，容器名 `ssa-kb`，索引落在命名卷 `ssa_kb_index`；同样要求两个模型目录已在仓库根，见「Docker Compose」的前置步骤）。
2. **启动 workforce 并指向知识库**：在 `.env` 中设置 `SSA_KB_URL=http://localhost:8006`（容器内为 `http://kb:8006`），再启动 workforce：
   ```powershell
   .venv\Scripts\python -m uvicorn workforce.main:app --host 0.0.0.0 --port 8005
   ```
   `SSA_KB_URL` 缺失或为空时，知识库工具 `search_sop` 会明确返回 `kb_not_configured`（不是静默无结果）；kb_service 与 workforce 必须共用同一个 `SSA_SERVICE_TOKEN`，否则调用返回 503 / 401。
3. **访问页面**：浏览器打开 `/workforce/assistant`（vite dev 为 `http://localhost:8080/workforce/assistant`，compose 为同一 8080 入口），选择团队后即可提问或生成场景文案。

**模型目录**：`BAAI--bge-small-zh-v1.5/`（嵌入）与 `bge-reranker-v2-m3/`（重排）位于仓库根目录，体积大且已在 `.gitignore` 中忽略，不随仓库分发，需自行放置；`kb_index/` 同样是本地产物，不入库。目录完全缺失时 kb_service 退化为纯 BM25 检索，`semantic_available` / `rerank_available` 显式返回 `false`；容器内 `SSA_KB_REQUIRE_MODELS=1`，模型缺失会直接启动失败而不是悄悄降级。注意「目录存在但为空」（compose 会为缺失的 bind mount 自动建空目录）也会通过目录检查，但模型加载会失败，表现为 `ssa-kb` 反复重启并打印模型加载错误——必须放入真实的模型文件。

**SOP 语料**：把 Markdown 文件放进 `docs/sop/`（`docs/sop/**/*.md` 递归读取）。按 `#` / `##` / `###` 标题分节，标题层级会拼成面包屑（如「投诉处理 / 升级时限」）作为引用出处展示；单节超过 400 字按段落切分并重叠 50 字，每块前缀「【文档标题·小节】」。修改语料后重启 kb_service 会自动按语料哈希重建索引，也可调用 `POST /internal/kb/reindex` 手动重建。语料为空时检索返回空命中（`corpus_version=empty`），助手会明确说明没有找到相关制度，而不是用模型常识作答。

## Docker Compose（容器化运行）

11 个容器：主库 PostgreSQL（`ssa-postgres`，宿主端口 `55432`）+ workforce 库 PostgreSQL（`ssa-workforce-db`，宿主端口 `55433`）+ 7 个后端 + 知识库 `kb`（`ssa-kb`，宿主端口 `8006`）+ 文档审计 `audit`（`ssa-audit`，宿主端口 `8007`）+ 前端 nginx（`8080`，`/api/` 反代编排服务、`/workforce-api/` 反代员工服务）。两种运行形态等价，可按需选择。

```powershell
# 0) 前置：把两个模型目录放到仓库根（体积大、不入库，需自行准备）
#    BAAI--bge-small-zh-v1.5/ 与 bge-reranker-v2-m3/
#    缺失时 compose 会自动创建空目录，kb 加载模型失败并反复重启（见下方说明）

# 1) 准备环境变量：真实 Key 只写在 .env（已被忽略），不进入镜像
Copy-Item .env.docker.example .env   # 若已有本地 .env 可跳过；默认 SSA_LLM_PROVIDER=mock

# 2) 构建并启动
docker compose up -d --build

# 3) 查看状态 / 健康（期望 11 个容器 healthy；ssa-kb 要求 SSA_SERVICE_TOKEN 非空）
docker compose ps
curl http://localhost:8000/healthz
curl http://localhost:8005/healthz

# 4) 停止（保留数据卷）或连同数据一起清理
docker compose down
docker compose down -v
```

说明：

- 后端镜像只有一个（`ssa-backend:local`），7 个服务通过 `command` 指定入口（workforce 入口为 `workforce.main:app`，audit 入口为 `audit_service.main:app`）；知识库使用独立镜像 `ssa-kb:local`（内置 `[rag]` 依赖，模型目录只读挂载）；前端为 `node:20-alpine` 构建 + `nginx:alpine` 托管。
- 服务间用容器名互连（`SSA_*_URL=http://<service>:<port>`），主库 DSN 指向 `postgres:5432`，workforce 库 DSN 指向 `workforce-db:5432`。
- workforce 容器显式设置 `SSA_WORKFORCE_DATABASE_URL`，并通过 `SSA_SERVICE_TOKEN` 与 orchestrator 互调；两库各自持久化到独立数据卷（`ssa_pgdata` / `ssa_workforce_pgdata`）。
- **kb 需要两个模型目录**：`BAAI--bge-small-zh-v1.5/` 与 `bge-reranker-v2-m3/` 作为只读 bind mount 挂到容器内，且 `SSA_KB_REQUIRE_MODELS=1`。新克隆的仓库里这两个目录不存在，空目录会被 Docker 自动创建——`is_dir()` 检查能通过，但随后 `SentenceTransformer` / `CrossEncoder` 加载失败，`ssa-kb` 在 `restart: unless-stopped` 下反复重启并刷出难懂的模型加载错误。请先把两个模型目录复制到仓库根再 `docker compose up -d --build`。
- **kb 的 /healthz 需要 `SSA_SERVICE_TOKEN`**：`ssa-kb` 的探活请求带 `X-SSA-Service-Token`，令牌为空时 `/healthz` 返回 503 `service_token_not_configured`，因此 `ssa-kb` 会显示 unhealthy（这是按设计 fail-loud）。其余容器在令牌为空时仍会 healthy，只是 workforce 内部接口（`/internal/snapshot`、`/internal/publications`）与「开通账号」返回 503；填好非空的 `SSA_SERVICE_TOKEN` 并 `docker compose up -d` 重建 kb / workforce / orchestrator 后恢复 healthy。
- 国内网络构建慢时可换 PyPI 镜像：`docker compose build --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple`。
- 表结构沿用 `init_db` + `create_all` 自动创建，无迁移脚本。

### 登录与模型配置

- 首次启动时空表会按 `SSA_ADMIN_USERNAME` / `SSA_ADMIN_PASSWORD` 创建管理员，用该账号登录前端（默认 `admin` / `ssa-admin-dev`，生产必须改）。
- 登录后进入「API 配置」填写 provider、base_url、model、api_key，保存后全局生效、无需重启。
- 保存需要配置 `SSA_SETTINGS_KEY`（Fernet 密钥）；API Key 加密存库，接口只返回脱敏值（如 `sk-1****cdef`），不会回显明文。
- HTTPS 部署时将 `SSA_COOKIE_SECURE=1`，会话 Cookie 只在加密连接下发送。

## 部署说明

本期验收形态为 Docker Compose（`docker compose up -d --build`，11 个容器，含 8005、8006、8007 与 55433）；如需本地调试，可参照「快速开始」第 5 步与「值班助手」一节，用 uvicorn 手动逐个启动服务。

## 远程访问（他人访问）

只转发前端端口（8080），**不要**把 8000-8007、55432、55433 等服务或数据库
端口暴露到公网。

### 同一局域网

放行防火墙后，他人访问 `http://<你的局域网IP>:8080`：

```powershell
netsh advfirewall firewall add rule name="ChaoticAgent 8080" dir=in action=allow protocol=TCP localport=8080
```

### 任意地点：Tailscale

```powershell
powershell -ExecutionPolicy Bypass -File scripts\public_access.ps1 -Mode tailscale
```

输出 `https://<机器名>.<tailnet>.ts.net/`，仅同一 tailnet 内的设备可访问。需已登录
Tailscale，且 tailnet 启用了 HTTPS（MagicDNS）。停止：`tailscale serve reset`。

### 临时公网链接：Cloudflare Quick Tunnel

```powershell
powershell -ExecutionPolicy Bypass -File scripts\public_access.ps1 -Mode cloudflare
```

脚本会自动下载 `cloudflared`（走 `HTTPS_PROXY`）并打印形如
`https://xxx.trycloudflare.com` 的临时链接；按 `Ctrl+C` 结束，链接立即失效。
两种方式一起开：`-Mode both`。

公网演示前建议：改掉默认管理员口令（`SSA_ADMIN_PASSWORD`）、设置真实的
`SSA_SETTINGS_KEY`、确认 `SSA_SERVICE_TOKEN` 非空；HTTPS 下设 `SSA_COOKIE_SECURE=1`。

## 调用链追踪（Trace）

参照 AllFusion 的 trace 设计，各服务把 HTTP 请求、编排节点与 LLM 调用记录为 span，统一写入
`ssa-postgres` 的 `trace_spans` 表，按 `trace_id` 串成一次完整链路。默认关闭，Docker Compose 已设
`SSA_TRACE_ENABLED=1` 开启；本地直接跑服务时默认不记录，避免测试与开发环境写入无关数据。

- 入口中间件为每个请求生成 `trace_id`，并在响应头返回 `X-Trace-Id`；orchestrator 调用
  constraints / solver / data 等下游服务时透传该头，因此一条排班请求会跨服务归到同一 `trace_id`。
- 编排节点（`node.*`）、LLM 调用（`llm.complete_json`）自动生成子 span，包含耗时、模型与 token 用量。
- 默认**不落** prompt / 回答正文，只记录长度；需要完整正文时设 `SSA_TRACE_STORE_PAYLOAD=1`。
- 采样比例由 `SSA_TRACE_SAMPLE` 控制（0~1，默认 1.0）；写入走有界队列与后台批量插入，队列满丢弃最旧数据，不阻塞业务。

查询接口：

```bash
curl http://localhost:8000/v1/traces/<trace_id>                 # 单条链路的全部 span
curl "http://localhost:8000/v1/sessions/<session_id>/traces"    # 某会话最近的调用链列表
```

## 安全提示

模型 Key、数据库口令等凭据只允许通过环境变量注入（如 `DASHSCOPE_API_KEY`），禁止写入代码、仓库、镜像、日志、错误响应或前端产物；`.env` 已被版本控制忽略。
