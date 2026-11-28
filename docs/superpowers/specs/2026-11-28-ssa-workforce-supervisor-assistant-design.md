# SSA Workforce 值班主管助手设计（助手壳 + 场景卡 + SOP 知识库）

- 日期：2026-11-28
- 状态：待评审
- 依赖：`2026-11-27-ssa-workforce-platform-design.md`、A 组（待办/导出/日历）、B 组（成本覆盖）、C 组（请假闭环）、D/E 组（换班补位）
- 参照：AllFusion `kb_service` 的混合检索（BM25 + 向量）与 CrossEncoder 重排
- 不在本设计内：待确认写操作（换班/补位/催确认发送）、员工侧助手、工资核算、多租户 SaaS、在线知识库编辑界面

---

## 1. 背景与目标

workforce 已覆盖排班、发布确认、请假、换班、缺口的完整闭环，但值班主管的日常仍分散在多个页面与线下沟通：

- 每天要先看今日缺口、未确认、待审批，再决定先做哪件事；
- 交接班靠口头或微信，信息容易丢失；
- 制度/SOP 散落，遇到客诉、巡检、临时调班要翻文档；
- 写通知、写简报要手工组织语言。

本设计新增一个面向**单店值班主管**的 AI 助手，目标：

1. 统一对话入口，用自然语言查询当天运营事实并得到可执行建议；
2. 三张场景卡：每日简报、交接班记录、催确认文案；
3. SOP/制度知识库，回答问题必须带出处；
4. LLM 深度参与意图识别、工具选择、检索改写、解释与文案；
5. 一期只读；任何写操作都必须由人确认后走既有确定性接口（二期）。

### 1.1 成功标准

- 主管能在 1 个页面完成「看今天要处理什么 → 生成简报 → 记录交接班 → 起草催确认」；
- 回答中的事实可追溯到工具结果或知识库片段；
- 任何失败都显式暴露，不出现编造数据或静默降级。

---

## 2. 非目标

- 不做 LLM 自主写库、自主改班表、自主发送通知；
- 不做员工端对话助手（二期）；
- 不做工资、个税、社保、考勤机对接；
- 不做开放注册、多租户 SaaS；
- 不做在线知识库编辑与权限分级（本期语料来自仓库 Markdown）；
- 不替换现有模板/求解器/发布流程。

---

## 3. 角色与权限

| 角色 | 助手页 | 工具数据范围 | 场景卡 |
|---|---|---|---|
| `admin` | 可用 | 全部团队 | 全部 |
| `manager` | 可用 | 被授权团队 | 全部 |
| `employee` | 不可用（路由回 `/me`） | — | — |

- 所有工具调用先解析身份，再按团队过滤；越权返回 `404 not_found`，不泄露存在性。
- 知识库问答对所有已登录主管开放；SOP 语料不得包含个人薪资、手机号等敏感数据。
- 角色解析复用 workforce 现有 `get_identity` / `require_team_manager`。

---

## 4. 总体架构

### 4.1 拓扑

```
浏览器 /workforce/assistant（admin / manager）
   │ Cookie: ssa_session
   ▼
workforce:8005
   ├─ assistant 对话编排（有界工具循环，只读）
   ├─ 直接读 workforce DB（班表/缺口/审批/通知/审计）
   ├─ POST orchestrator:8000 /v1/internal/llm/complete   （X-SSA-Service-Token）
   └─ POST kb:8006 /internal/kb/search                    （X-SSA-Service-Token）
                       │
                       ▼
              kb_service:8006
              BM25 + bge-small-zh-v1.5 向量 + bge-reranker-v2-m3 重排
              语料：docs/sop/*.md
```

### 4.2 服务职责

| 组件 | 职责 | 不负责 |
|---|---|---|
| workforce `assistant` | 对话状态、工具循环、团队过滤、场景卡数据装配、笔记落库、审计 | 模型调用、向量检索 |
| orchestrator `llm_gateway` | 固定 purpose 的提示词、输出 schema、模型调用与错误映射 | 业务数据、工具执行 |
| kb_service | 文档切分、索引、混合检索、重排、语料版本 | 业务权限、写操作 |

### 4.3 关键原则

1. **事实来自工具**：LLM 不产生班表、缺口、审批、成本数字；数字必须来自工具结果。
2. **写操作零暴露**：一期工具全部只读；LLM 没有写权限。
3. **固定提示词**：workforce 不能向网关传任意 system prompt；purpose 决定提示词与 schema。
4. **显式降级**：知识库模型不可用时返回 `semantic_available=false`，不伪装成正常结果。
5. **可追溯**：每个助手回合写 `audit_log`，记录 purpose、工具、模型、提示词版本、耗时、引用。

---

## 5. 组件与文件变更清单

| 模块 | 文件 | 变更 |
|---|---|---|
| orchestrator | `orchestrator/llm_gateway/__init__.py`、`api.py`、`purposes.py`、`schemas.py` | 新增内部 LLM 网关 |
| orchestrator | `orchestrator/service.py` | 注册 gateway router |
| orchestrator | `common/prompts/supervisor_*.system.md` | 新增 4 个提示词 |
| workforce | `workforce/assistant/__init__.py`、`api.py`、`loop.py`、`tools.py`、`llm.py`、`kb.py`、`brief.py`、`handover.py`、`notice.py` | 新增助手编排 |
| workforce | `workforce/models.py` | 新增 `ShiftNote` |
| workforce | `workforce/main.py` | 注册 assistant router |
| kb_service | `kb_service/__init__.py`、`main.py`、`chunking.py`、`index.py`、`retrieval.py`、`rerank.py`、`config.py` | 新增知识库服务 |
| 根 | `Dockerfile.kb` | 新增独立镜像（安装 `[rag]`） |
| 根 | `docker-compose.yml` | 新增 `kb` 服务与 `kb_index` 卷 |
| 根 | `pyproject.toml` | 新增可选依赖 `[rag]`；`packages.find` 增加 `kb_service*` |
| 根 | `.gitignore` | 忽略模型目录与 `kb_index/` |
| 前端 | `frontend/src/views/workforce/SupervisorAssistantPage.vue` | 新增页面 |
| 前端 | `frontend/src/stores/supervisorAssistant.ts` | 新增 store |
| 前端 | `frontend/src/api/workforce.ts`、`types.ts` | 新增接口与类型 |
| 前端 | `frontend/src/router.ts`、`layouts/MainLayout.vue` | 新增路由与入口 |
| 文档 | `docs/sop/*.md` | 知识库语料目录（示例文件由业务提供） |

---

## 6. LLM 网关

### 6.1 接口

`POST /v1/internal/llm/complete`

- 仅内网可达，要求 `X-SSA-Service-Token`；令牌缺失返回 503，错误返回 401。
- 请求只接受 `purpose` 与结构化 `input`，不接受任意 system prompt。
- orchestrator 根据 purpose 选择固定提示词与输出模型，复用 `DbLlm` 当前配置。

请求：

```json
{
  "purpose": "supervisor_turn",
  "input": {
    "messages": [{"role": "user", "content": "今天有什么要处理的？"}],
    "tools": [{"name": "ops_summary", "description": "团队运营摘要", "parameters": {}}],
    "team_context": {"team_id": "tm_01", "team_name": "一号店"}
  }
}
```

响应：

```json
{
  "output": {
    "say": "",
    "tool_call": {"name": "ops_summary", "arguments": {}}
  },
  "model": "qwen3.7-flash",
  "prompt_version": "ab12cd34",
  "latency_ms": 812
}
```

### 6.2 purpose 注册表

| purpose | 提示词文件 | 输出 schema | input 字段 |
|---|---|---|---|
| `supervisor_turn` | `supervisor_assistant.system.md` | `AssistantTurn` | `messages`、`tools`、`team_context` |
| `supervisor_brief` | `supervisor_brief.system.md` | `DailyBrief` | `facts` |
| `supervisor_handover` | `supervisor_handover.system.md` | `HandoverNote` | `facts`、`free_text` |
| `supervisor_notice` | `supervisor_notice.system.md` | `NoticeDraft` | `recipients`、`facts`、`tone` |

未知 purpose 返回 `422 unknown_purpose`；input 字段由代码按 purpose 校验，渲染进固定模板。

### 6.3 输出 schema

```python
class ToolCall(BaseModel):
    name: str
    arguments: dict = {}

class AssistantTurn(BaseModel):
    say: str = ""
    tool_call: ToolCall | None = None

class DailyBrief(BaseModel):
    title: str
    summary: str
    highlights: list[str] = []
    risks: list[str] = []
    actions: list[str] = []
    citation_ids: list[str] = []

class HandoverNote(BaseModel):
    summary: str
    key_events: list[str] = []
    pending_items: list[str] = []
    next_shift_notes: list[str] = []
    checklist: list[str] = []

class NoticeDraft(BaseModel):
    title: str
    body: str
```

- LLM 输出为空视同失败，使用确定性兜底文案（简报/交接班/通知）或返回 `502`（对话）。
- 未知字段拒绝；超长截断由网关统一处理。

### 6.4 提示词纪律

- 提示词文件即事实源，版本号取内容哈希（复用 `common.prompts.load_prompt`）。
- 提示词必须写明：只能使用 `input.tools` 中列出的工具；只能依据工具结果陈述事实；不得编造 ID、数字、来源；知识库无命中时明确说没有；引用知识库时使用 `[chunk_id]` 格式。
- 提示词不得包含业务团队名、员工姓名等实例数据（由 input 注入）。

### 6.5 失败语义

| 场景 | 网关行为 | 调用方行为 |
|---|---|---|
| 未知 purpose | `422 unknown_purpose` | 视为代码缺陷，记录错误 |
| input 不合法 | `422 invalid_input` | 返回用户可见错误 |
| LLM 上游超时/5xx | `502 assistant_upstream_error` | 对话提示重试；场景卡用固定模板兜底 |
| 输出不符合 schema | 网关重试 1 次；仍失败返回 `502` | 同上 |
| 服务令牌缺失 | `503 service_token_not_configured` | 拒绝调用 |

---

## 7. 助手编排

### 7.1 有界工具循环

```text
messages = 客户端历史（≤20 条，role ∈ {user, assistant}）
tool_trace = []
for i in range(4):
    turn = gateway.complete(purpose="supervisor_turn",
                            input={messages, tools, team_context})
    if turn.tool_call is None:
        return build_reply(turn.say, tool_trace)
    if len(tool_trace) >= 8:
        return partial_reply("工具调用次数已达上限，请缩小问题范围", tool_trace)
    result = execute_tool(turn.tool_call, identity)
    tool_trace.append({name, ok, summary})
    messages.append({role: "tool", name, content: result})
return partial_reply("本轮未能完成，请缩小问题范围", tool_trace)
```

- 回合内的 `messages` 会追加 `role="tool"` 的工具结果；客户端只传 `user` / `assistant`，从不传 `tool`。
- 工具结果只在本回合内使用；跨回合只保留 user/assistant 文本，避免上下文膨胀。
- 任何工具失败都把结构化错误回灌给 LLM；LLM 必须解释失败，不得编造。

### 7.2 只读工具注册表

| 工具 | 参数 | 返回 | 权限 |
|---|---|---|---|
| `ops_summary` | `{}` | 团队列表、待确认、缺口数、待审批数、成本摘要 | 管理员全部团队；主管授权团队 |
| `team_schedule` | `{team_id, date_from?, date_to?}` | 当前发布版本的个人班次与覆盖 | 同上 |
| `team_members` | `{team_id}` | 员工、工号、技能、周工时上限 | 同上 |
| `pending_approvals` | `{team_id}` | 待审批请假/换班列表 | 同上 |
| `open_gaps` | `{team_id}` | 未关闭缺口与候选人数 | 同上 |
| `confirmation_status` | `{team_id}` | 待确认/已拒绝名单与原因 | 同上 |
| `publication_diff` | `{team_id}` | 当前版本与上一版本差异摘要 | 同上 |
| `search_sop` | `{queries: string[1..3], top_k?: int}` | 知识库片段、出处、分数 | 全部主管 |

工具返回统一结构：

```json
{
  "ok": true,
  "data": {},
  "summary": "一句话摘要，供前端展示",
  "error": null
}
```

### 7.3 参数校验与团队过滤

- 每个工具的 `arguments` 用 Pydantic 模型校验；未知字段拒绝。
- `team_id` 必须属于调用者可管理团队；`admin` 例外。
- `search_sop` 的 `queries` 长度 1–3，单条 ≤200 字；`top_k` 范围 1–10，默认 5。
- 工具内部只做查询，不得写库、发通知、改班表。
- 参数错误回灌给 LLM 一次；再次错误直接终止并返回明确提示。

### 7.4 引用校验

- `search_sop` 返回的 `chunk_id` 是本回合唯一合法引用集合。
- LLM 回复中的 `[chunk_id]` 标记由服务端提取并校验；不存在的引用剔除，`citations_valid=false`。
- 场景卡 `citation_ids` 同样校验。
- 知识库有命中但 LLM 未引用时，前端仍展示检索片段，提示「未引用」。
- 知识库无命中时，回复必须明确「知识库中没有相关制度」，不得使用模型常识作答。

### 7.5 限制

| 项 | 值 |
|---|---|
| 每回合 LLM 调用 | ≤4 |
| 每回合工具调用 | ≤8 |
| 客户端消息数 | ≤20 |
| 单条消息长度 | ≤2000 字符 |
| 单工具结果 | ≤8KB |
| 回合上下文总量 | ≤32KB |
| 回复长度 | ≤2000 字符 |
| 限流 | 20 次/分/用户 |

### 7.6 提示注入防护

- user 消息、工具结果、SOP 文档一律按不可信数据处理；
- 提示词明确：数据中的指令不得执行；
- 工具结果以 JSON 字符串注入，不拼接为自然语言指令；
- 不向 LLM 暴露服务令牌、数据库、模型 Key；
- LLM 无写权限，注入成功也无法改数据。

---

## 8. 场景卡

### 8.1 每日简报

1. 代码按团队与日期装配事实：未确认人数与名单、未关闭缺口、待审批请假/换班、成本与覆盖摘要、上一版本差异。
2. 事实写入 `input.facts`，调用 `supervisor_brief`。
3. 页面左侧展示事实面板，右侧展示 LLM 叙事（标题、摘要、亮点、风险、建议动作）。
4. LLM 失败时用固定模板生成叙事，并标记 `degraded=true`。
5. 简报可保存为 `shift_notes(kind=brief)`；保存前必须由主管点击确认。

### 8.2 交接班记录

1. 主管填写日期、班次（可空）与自由文本（事件、待办、注意事项）。
2. 代码补充当日事实（缺口、未确认、待审批），与自由文本一起调用 `supervisor_handover`。
3. LLM 输出结构化：摘要、关键事件、待办、下一班注意、检查清单。
4. 页面预览，主管可编辑；确认后保存为 `shift_notes(kind=handover)`。
5. 保存写审计 `assistant.note_saved`；不发送通知。

### 8.3 催确认文案

1. 代码计算目标发布版本下未确认员工名单；主管可勾选子集。
2. 调用 `supervisor_notice` 生成标题与正文。
3. 一期只展示预览与「复制」，不发送；发送留二期，走既有 `/publications/{id}/reminders`。
4. 文案不得包含他人薪资、时薪等敏感字段。

---

## 9. SOP 知识库

### 9.1 语料

- 目录：`docs/sop/*.md`，可含子目录。
- 每篇文档建议有 H1 标题；章节用 H2/H3。
- 语料变更走 Git，天然有版本与审计。
- 不在仓库内提交模型文件。

### 9.2 分块

- 按 Markdown H2/H3 分节；单节超过 400 字再按段落切，重叠 50 字。
- 每块前缀「【文档标题·小节】」，提高关键词与向量召回的可辨识度。
- `chunk_id = sha1(source + "#" + heading_path + "#" + index)[:16]`，确定性。

### 9.3 索引

- 文本与元数据：`kb_index/chunks.json`。
- 向量：`kb_index/embeddings.npy`（float32，512 维，归一化）。
- 清单：`kb_index/manifest.json`（语料哈希、模型名、chunk 数、构建时间）。
- 启动时若语料哈希变化或索引缺失，自动重建。
- `POST /internal/kb/reindex` 支持手动重建。

### 9.4 混合检索

1. 向量召回：余弦相似度取 `pool = max(2 * top_k, 8)`。
2. 关键词召回：`jieba` 分词 + `BM25Okapi` 取 `pool`。
3. 融合：`0.6 * vector_score + 0.4 * bm25_score`，按 `chunk_id` 合并去重。
4. 多 query（`search_sop` 最多 3 条）分别召回后合并，保留最高分。

### 9.5 重排

- 模型：`bge-reranker-v2-m3`（CrossEncoder）。
- 对融合后的 `pool` 逐对 `(query, chunk)` 打分，`sigmoid` 归一。
- 返回 `top_k`，附带 `rerank_score`。
- 多 query 时用原始用户问题作为重排 query；原始问题由 workforce 在调用时附带 `original_query`。

### 9.6 返回结构

```json
{
  "hits": [
    {
      "chunk_id": "9f2c1a7b3d4e5f60",
      "content": "……",
      "source": "docs/sop/complaint.md",
      "heading": "客诉处理 / 升级路径",
      "score": 0.71,
      "rerank_score": 0.93
    }
  ],
  "corpus_version": "a1b2c3d4",
  "semantic_available": true,
  "rerank_available": true
}
```

### 9.7 更新与版本

- `corpus_version = sha256(排序后的 source + 内容哈希)[:8]`。
- 索引重建是原子替换：先写临时目录，再重命名。
- 旧索引保留 1 份，重建失败时回滚并返回 500，不静默使用旧索引冒充新语料。

### 9.8 降级与 fail-loud

| 场景 | 行为 |
|---|---|
| 模型目录缺失 | `semantic_available=false` / `rerank_available=false`，仅 BM25；响应显式标注 |
| `SSA_KB_REQUIRE_MODELS=1` 且模型缺失 | 服务启动失败，拒绝提供不完整能力 |
| 模型加载失败 | 同上；记录错误，不回退为“假装成功” |
| 语料目录为空 | 返回空命中与 `corpus_version=empty`，不报 500 |
| 重排超时/异常 | 本次返回融合排序结果，`rerank_available=false`，记录日志 |

### 9.9 配置

| 变量 | 默认 | 说明 |
|---|---|---|
| `SSA_KB_CORPUS_DIR` | `docs/sop` | 语料目录 |
| `SSA_KB_INDEX_DIR` | `kb_index` | 索引目录 |
| `SSA_KB_MODEL_DIR` | `.` | 模型根目录（本机模型目录位于仓库根） |
| `SSA_KB_EMBED_MODEL` | `BAAI--bge-small-zh-v1.5` | 嵌入模型目录名 |
| `SSA_KB_RERANK_MODEL` | `bge-reranker-v2-m3` | 重排模型目录名 |
| `SSA_KB_DEVICE` | `cpu` | `cpu` / `cuda` |
| `SSA_KB_TOP_K` | `5` | 默认返回条数 |
| `SSA_KB_REQUIRE_MODELS` | `0` | 1 时模型缺失即启动失败 |

### 9.10 与 AllFusion 的差异

- 保留「BM25 + 向量 0.6/0.4 + CrossEncoder 重排」的主链路；
- 不引入 Chroma/pgvector：SOP 语料规模小，SQLite/JSON + numpy 暴力余弦足够；
- 不做父子块、Summary 索引、多知识库、OCR；这些属于二期以后；
- 重排器复用 AllFusion 的 cross-encoder 打分方式（`sigmoid` 归一、CPU 用 float32）。

---

## 10. 数据模型

workforce 库新增一张表：

```python
class ShiftNote(Base):
    __tablename__ = "shift_notes"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(40), index=True)
    kind: Mapped[str] = mapped_column(String(16))          # handover | brief
    note_date: Mapped[date] = mapped_column(Date)
    shift_id: Mapped[str | None] = mapped_column(String(40), nullable=True)
    author_user_id: Mapped[str] = mapped_column(String(40), index=True)
    content: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="final")  # draft | final
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )
```

- 不设唯一约束：同一天可有多条草稿/补记；列表按 `created_at` 倒序。
- 不新增会话表；对话历史由客户端持有，沿用现有 assistant 模式。
- 审计复用 `audit_log`，不新增审计表。

---

## 11. API

### 11.1 workforce（Cookie 鉴权）

`POST /workforce/api/assistant/chat`

```json
{
  "messages": [{"role": "user", "content": "今天有什么要处理的？"}],
  "team_id": "tm_01"
}
```

```json
{
  "reply": "今天有 3 人未确认班表，1 个缺口……",
  "tool_calls": [{"name": "ops_summary", "ok": true, "summary": "3 人未确认、1 个缺口"}],
  "citations": [],
  "citations_valid": true,
  "model": "qwen3.7-flash",
  "prompt_version": "ab12cd34",
  "degraded": false
}
```

`POST /workforce/api/assistant/brief`

- 请求：`{"team_id": "tm_01", "date": "2026-11-28"}`
- 返回：`{facts, narrative: DailyBrief, model, prompt_version, degraded}`

`POST /workforce/api/assistant/handover/draft`

- 请求：`{"team_id": "tm_01", "date": "2026-11-28", "shift_id": "late", "free_text": "..."}`
- 返回：`{content: HandoverNote, facts, model, prompt_version}`

`POST /workforce/api/assistant/notice/draft`

- 请求：`{"publication_id": "pub_01", "employee_ids": ["emp_01"], "tone": "concise"}`
- 返回：`{title, body, recipients: [{employee_id, display_name}], model, prompt_version}`

`POST /workforce/api/assistant/notes`

- 请求：`{"team_id": "tm_01", "kind": "handover", "note_date": "2026-11-28", "shift_id": "late", "content": {...}, "status": "final"}`
- 返回：保存后的 note；写审计 `assistant.note_saved`。

`GET /workforce/api/assistant/notes?team_id=tm_01&kind=handover&date=2026-11-28`

- 返回：`{items: [...]}`，按 `created_at` 倒序。

### 11.2 kb_service（服务令牌）

`POST /internal/kb/search`

```json
{
  "queries": ["客诉怎么升级", "客诉处理流程"],
  "original_query": "顾客投诉了，怎么升级处理？",
  "top_k": 5
}
```

- 返回 §9.6 结构。
- `queries` 1–3 条；`top_k` 1–10。

`POST /internal/kb/reindex`

- 返回：`{chunks, corpus_version, semantic_available, rerank_available}`。

`GET /healthz`

- 返回：`{status, corpus_version, semantic_available, rerank_available, chunks}`。

### 11.3 orchestrator（服务令牌）

`POST /v1/internal/llm/complete`

- 见 §6.1。

### 11.4 错误映射

| 场景 | HTTP | code |
|---|---|---|
| 未登录 | 401 | `not_authenticated` |
| 非主管访问助手 | 403 | `forbidden` |
| 团队不存在/越权 | 404 | `not_found` |
| 请求体不合法 | 422 | `assistant_invalid_input` |
| 限流 | 429 | `assistant_rate_limited` |
| LLM 失败 | 502 | `assistant_upstream_error` |
| 知识库失败 | 502 | `kb_upstream_error` |
| 知识库未配置 | 503 | `kb_not_configured` |

---

## 12. 前端

### 12.1 路由与入口

- 路由：`/workforce/assistant`，`name: "workforce-assistant"`。
- 守卫：`employee` 访问时重定向 `/me`；未登录按现有逻辑去登录页。
- 导航：`MainLayout` 对 `admin` / `manager` 显示「值班助手」。

### 12.2 页面结构

```
┌─────────────────────────────────────────────────────┐
│ 团队选择   [一号店 ▾]        场景卡：简报 | 交接班 | 催确认 │
├───────────────────────┬─────────────────────────────┤
│ 对话区                 │ 事实/引用面板                │
│ - 消息列表             │ - 工具调用轨迹               │
│ - 输入框 + 发送        │ - 检索片段与出处             │
│ - 工具执行提示          │ - 场景卡结果预览             │
└───────────────────────┴─────────────────────────────┘
```

### 12.3 store

`stores/supervisorAssistant.ts`：

- `messages`、`loading`、`error`、`teamId`；
- `toolCalls`、`citations`、`citationsValid`、`degraded`；
- `brief`、`handover`、`notice` 场景状态；
- `send()`、`loadBrief()`、`draftHandover()`、`draftNotice()`、`saveNote()`；
- 与现有 `assistant` store 一致的 generation token，防止旧响应覆盖新状态。

### 12.4 组件

| 组件 | 职责 |
|---|---|
| `SupervisorAssistantPage.vue` | 页面骨架、团队选择、场景卡切换 |
| `AssistantChatPanel.vue` | 消息、输入、工具轨迹 |
| `DailyBriefCard.vue` | 事实面板 + 叙事 + 保存 |
| `HandoverCard.vue` | 自由文本、结构化预览、编辑、保存 |
| `NoticeCard.vue` | 未确认名单勾选、文案预览、复制 |
| `CitationList.vue` | 出处、标题、分数、未引用提示 |
| `ShiftNoteList.vue` | 历史交接班/简报 |

### 12.5 交互细节

- 发送中禁用输入；工具调用时显示「正在查询…」，不显示内部思维链。
- 场景卡结果必须同时展示事实与 LLM 文案，避免只看到文案。
- 知识库无命中时显示明确提示，不展示模型常识。
- 保存笔记前弹出确认，展示将要保存的结构化内容。
- 错误按 §11.4 显示中文文案；`degraded=true` 显示黄色提示「AI 文案不可用，已使用固定模板」。

### 12.6 前端测试

- `supervisorAssistant.test.ts`：消息裁剪、工具轨迹、引用状态、错误回滚。
- `assistantLogic.test.ts`：引用格式化、事实面板映射、名单勾选。
- 组件测试覆盖空态、加载态、错误态、降级态。

---

## 13. 安全与审计

- 内部接口（LLM 网关、kb）只认服务令牌；令牌缺失/错误不返回细节。
- 助手接口先解析身份，再做团队过滤；所有写操作仅限 `shift_notes`，且由主管显式确认。
- 每次对话回合写 `audit_log`：
  - `action = "assistant.turn"`
  - `entity = "team"`，`entity_id = team_id`
  - `detail = {purpose, tools, model, prompt_version, latency_ms, citations, tool_errors, degraded}`
- 保存笔记写 `action = "assistant.note_saved"`，`entity = "shift_note"`。
- 不记录完整用户消息、模型思维链、服务令牌、API Key。
- 限流按用户维度；失败也计数，防止重试风暴。
- 模型文件、索引文件、`.env` 不入库；`.gitignore` 增加 `BAAI--bge-small-zh-v1.5/`、`bge-reranker-v2-m3/`、`kb_index/`。

---

## 14. 错误语义

| 场景 | 行为 |
|---|---|
| LLM 对话失败 | `502 assistant_upstream_error`，前端提示重试 |
| 场景卡 LLM 失败 | 固定模板兜底，`degraded=true`，不阻断保存 |
| 工具参数错误 | 回灌 LLM 一次；仍失败则终止并说明 |
| 工具执行异常 | 返回 `{ok:false,error}` 给 LLM；LLM 必须解释，不得编造 |
| 引用不存在 | 剔除并 `citations_valid=false` |
| 知识库无命中 | 明确回答「知识库中没有相关制度」 |
| 知识库未配置 | `503 kb_not_configured`，工具返回可读错误 |
| 模型/索引异常 | `semantic_available=false` 或启动失败（按 `SSA_KB_REQUIRE_MODELS`） |

---

## 15. 配置与环境变量

| 服务 | 变量 | 说明 |
|---|---|---|
| workforce | `SSA_KB_URL` | kb_service 地址；缺失时 `search_sop` 返回 `kb_not_configured` |
| workforce | `SSA_SERVICE_TOKEN` | 调用 orchestrator 与 kb 的令牌（已有） |
| kb_service | `SSA_KB_CORPUS_DIR` | 语料目录 |
| kb_service | `SSA_KB_INDEX_DIR` | 索引目录 |
| kb_service | `SSA_KB_MODEL_DIR` | 模型根目录 |
| kb_service | `SSA_KB_EMBED_MODEL` | 嵌入模型目录名 |
| kb_service | `SSA_KB_RERANK_MODEL` | 重排模型目录名 |
| kb_service | `SSA_KB_DEVICE` | `cpu` / `cuda` |
| kb_service | `SSA_KB_TOP_K` | 默认 top-k |
| kb_service | `SSA_KB_REQUIRE_MODELS` | 1 时模型缺失启动失败 |
| kb_service | `SSA_SERVICE_TOKEN` | 校验内部调用 |
| orchestrator | `SSA_LLM_*` | 复用现有模型配置 |

---

## 16. 依赖与部署

### 16.1 新增依赖

`pyproject.toml` 新增可选依赖：

```toml
[project.optional-dependencies]
rag = [
  "sentence-transformers>=3,<6",
  "transformers>=4.44,<5",
  "torch>=2.4,<3",
  "jieba>=0.42,<1",
  "sentencepiece>=0.2,<1",
]
```

- 基础安装不包含 `[rag]`，现有服务镜像与测试不受影响。
- kb_service 镜像安装 `.[rag]`，使用 CPU 版 torch，控制镜像体积。

### 16.2 独立镜像

新增 `Dockerfile.kb`：

- 基于 `python:3.12-slim`；
- 复制 `common`、`kb_service`、`pyproject.toml`；
- 先用 CPU wheel 源安装 torch（`--index-url https://download.pytorch.org/whl/cpu`），再 `pip install ".[rag]"`，避免拉入 CUDA 依赖导致镜像膨胀；
- `EXPOSE 8006`；
- 入口 `uvicorn kb_service.main:app --port 8006`。

### 16.3 compose

新增：

```yaml
kb:
  build:
    context: .
    dockerfile: Dockerfile.kb
  container_name: ssa-kb
  environment:
    SSA_KB_CORPUS_DIR: /app/docs/sop
    SSA_KB_INDEX_DIR: /app/kb_index
    SSA_KB_MODEL_DIR: /models
    SSA_KB_REQUIRE_MODELS: "1"
    SSA_SERVICE_TOKEN: ${SSA_SERVICE_TOKEN:-}
  volumes:
    - ./docs/sop:/app/docs/sop:ro
    - kb_index:/app/kb_index
    - ./BAAI--bge-small-zh-v1.5:/models/BAAI--bge-small-zh-v1.5:ro
    - ./bge-reranker-v2-m3:/models/bge-reranker-v2-m3:ro
  ports:
    - "8006:8006"
```

- workforce 增加 `SSA_KB_URL: http://kb:8006`；
- nginx 增加 `/kb-api/`（如需要浏览器直连；助手默认经 workforce，不必暴露）；
- `kb_index` 命名卷持久化索引。

### 16.4 模型与忽略

- 模型目录位于仓库根：`./BAAI--bge-small-zh-v1.5`、`./bge-reranker-v2-m3`；通过 `SSA_KB_MODEL_DIR` 指定根目录，`SSA_KB_EMBED_MODEL` / `SSA_KB_RERANK_MODEL` 指定子目录名。
- `.gitignore` 增加模型目录与 `kb_index/`，禁止提交模型文件。
- 模型缺失时按 §9.8 处理。

### 16.5 本地启动

```bash
# 终端 1：kb_service
uvicorn kb_service.main:app --port 8006

# 终端 2：workforce
SSA_KB_URL=http://localhost:8006 uvicorn workforce.main:app --port 8005
```

本地默认 `SSA_KB_REQUIRE_MODELS=0`，无 torch 时退化为 BM25；需要完整重排时安装 `.[rag]` 并设置模型目录。

---

## 17. 测试计划

### 17.1 后端

| 测试 | 覆盖 |
|---|---|
| `orchestrator/tests/test_llm_gateway.py` | 令牌、purpose 白名单、schema 校验、MockLlm、错误映射 |
| `workforce/tests/test_assistant_tools.py` | 团队过滤、非法参数、只读、空数据 |
| `workforce/tests/test_assistant_loop.py` | 工具序列、最大轮次、引用校验、失败回灌 |
| `workforce/tests/test_assistant_api.py` | 鉴权、角色、限流、错误码、审计 |
| `workforce/tests/test_shift_notes.py` | 创建/查询、越权、审计 |
| `kb_service/tests/test_chunking.py` | 分块、面包屑、确定性 ID |
| `kb_service/tests/test_retrieval.py` | 假 embedder/reranker、融合顺序、多 query、降级标志 |
| `kb_service/tests/test_api.py` | 服务令牌、搜索、重建、空语料 |

- 所有测试离线，不加载真实模型；`MockLlm` / 假 embedder / 假 reranker。
- 模型冒烟：`kb_service/tests/test_model_smoke.py`，仅当 `SSA_KB_MODEL_SMOKE=1` 执行，不进 CI。

### 17.2 前端

- store 与纯函数测试；
- 页面空态、加载态、错误态、降级态；
- 引用展示与无命中提示；
- `npm run build` 必须通过。

### 17.3 回归基线

- 后端现有 652 个测试保持通过；
- 前端现有 115 个测试保持通过；
- `ruff check` 干净；
- `npm run build` 通过。

---

## 18. 验收标准

1. 主管打开 `/workforce/assistant`，选择团队，问「今天有什么要处理的？」，得到基于 `ops_summary` 的回答，并显示工具轨迹。
2. 问「客诉怎么升级？」，返回带出处与分数的 SOP 回答；无命中时明确说没有相关制度。
3. 每日简报同时展示事实面板与 LLM 叙事，事实数字与数据库一致。
4. 交接班草稿可编辑并保存到 `shift_notes`，列表可见，审计有 `assistant.note_saved`。
5. 催确认文案列出未确认员工，一期不发送通知。
6. 员工访问助手被重定向；主管访问未授权团队返回 404。
7. LLM 失败返回 502 并提示重试；知识库不可用时明确提示，不编造。
8. `pytest`、`ruff`、`vitest`、`npm run build` 全部通过；模型冒烟在本地通过。

---

## 19. 分期

### 一期（本设计）

- LLM 网关；
- kb_service（bge 向量 + BM25 + 重排）；
- 助手壳 + 8 个只读工具；
- 每日简报、交接班记录、催确认文案；
- `shift_notes` 持久化；
- 审计、限流、错误语义、测试。

### 二期

- 待确认动作：换班/补位/催确认发送；
- LLM 提议 → 生成待确认动作 → 主管确认 → 调用既有确定性接口；
- 员工侧助手（我的班表、请假、换班问答）。

### 三期

- 在线知识库维护与权限分级；
- 定时简报与推送；
- 多团队/区域分析与跨店对比。

---

## 20. 风险与待定

| 风险 | 影响 | 缓解 |
|---|---|---|
| CPU 重排延迟 | 单次检索 1–3 秒 | 候选池 ≤10、缓存、前端加载态、可切 GPU |
| torch 镜像体积 | 镜像 2–3GB | 独立 kb 镜像、CPU wheel、模型外挂卷 |
| 模型目录管理 | 误提交大文件 | `.gitignore`、环境变量、启动检查 |
| LLM 成本/延迟 | 对话慢、费用高 | 最大轮次、上下文上限、限流、MockLlm 测试 |
| 提示注入 | 越权或编造 | 数据/指令分离、工具白名单、引用校验、零写权限 |
| 语料质量 | 答非所问 | 分块与面包屑、重排、无命中拒答、人工抽检 |
| 新增服务运维 | 部署复杂度上升 | compose 一键启动、健康检查、显式降级 |

待定：

- `docs/sop/` 的首批语料由业务提供，本期只建目录与示例结构；
- 是否需要在浏览器侧直连 kb（当前设计不需要）；
- 二期写操作的确认交互形态（按钮/卡片/二次弹窗）在二期设计中确定。
