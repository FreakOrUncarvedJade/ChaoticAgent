# SSA Workforce 运营闭环 A 组设计（待办 / 催确认 / 导出 / 日历订阅）

- 日期：2026-11-27
- 状态：已确认，待实现
- 依赖：workforce Phase 1（团队、员工、发布、确认、通知、审计）已完成
- 不在本设计内：请假/换班（Phase 2）、缺口补位/LLM（Phase 3）、考勤/工资/HR 集成

## 1. 背景与目标

Phase 1 解决了“排出来、发出去、员工确认”。排班人员的日常重复劳动仍集中在三件事：

1. 发布后逐个团队查看谁没确认、谁拒绝了；
2. 挨个提醒未确认员工；
3. 导出班表贴墙/发群，员工反复来问自己的班次。

本设计把这三件事收敛为一组通用能力，不依赖行业数据源（客流、话务、考勤机）。

成功标准：

- 管理员/主管登录后一页看到各团队最新一期班表的待确认/已拒绝数量，并能进入详情处理；
- 一次操作给所有未确认且有账号的员工发站内提醒，并给出可复制到群里的文案；
- 主管可打印“员工×日期”网格，并导出带中文表头的 CSV；
- 员工可获得个人只读日历订阅 URL，新版本发布后日历自动更新；主管可重置泄露的链接。

## 2. 范围与非目标

### 2.1 本次范围

- 「排班待办」页与跨团队汇总接口；
- 发布详情：确认统计、批量提醒、打印网格、CSV 导出；
- 员工端：个人日历订阅 URL、复制与说明；
- 员工目录：主管重置日历链接；
- 审计：批量提醒、日历链接重置。

### 2.2 非目标

- 邮件、短信、飞书/企业微信机器人发送；
- PDF / xlsx 服务端导出；
- 定时自动催办、升级通知；
- 通用 todo 表与请假/换班/缺口事件；
- 考勤、工资、排班成本（成本看板属于下一批 B 组）。

## 3. 权限与角色

| 能力 | admin | manager（本团队） | employee |
|---|---|---|---|
| 待办汇总 | 全部启用团队 | 被授权且启用的团队 | 403 |
| 发布详情 / CSV / 提醒 | 全部 | 本团队 | 404 |
| 重置日历链接 | 全部 | 本团队 | 404 |
| 个人日历 URL / ICS | — | — | 本人 |

- 跨团队访问统一 404，不泄露资源是否存在。
- 角色级拒绝（员工访问待办汇总）返回 403 `forbidden`。
- 停用团队不出现在待办汇总；如需继续处理，先在团队管理启用该团队。

## 4. 数据模型

只新增一张表，避免给既有表加列（workforce 库只有 `create_all`，没有迁移工具）：

```python
class CalendarToken(Base):
    __tablename__ = "calendar_tokens"

    employee_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
```

- token = `secrets.token_urlsafe(32)`（43 字符，256 bit 熵）。
- 明文存储：员工需要反复复制同一订阅地址；token 只授予“读取本人班次”，不授予写操作。
- 重置即覆盖 token，旧 URL 立即 404。
- 新表由 `create_all` 自动创建，对现有库无破坏性变更。

## 5. 接口

所有路径均在 workforce 服务，经 nginx `/workforce-api/` 暴露。

### 5.1 待办汇总

`GET /workforce/api/operations/summary`

```json
{
  "items": [
    {
      "team_id": "team__...",
      "team_name": "A店",
      "publication": {
        "id": "pub__...",
        "version": 2,
        "period_start": "2026-12-07",
        "days": 7,
        "status": "published",
        "published_at": "2026-11-27T09:30:00Z"
      },
      "counts": { "pending": 3, "confirmed": 8, "declined": 1, "total": 12 }
    }
  ]
}
```

- 每个团队取最新 `status='published'` 的版本（`superseded` 不计）。
- 没有发布：`publication=null`，`counts` 全 0。
- 排序：`pending + declined` 降序，其次团队名升序。
- 员工调用：403 `forbidden`。

### 5.2 批量提醒

`POST /workforce/api/publications/{publication_id}/reminders`

```json
{ "employee_ids": ["emp__..."] }
```

- `employee_ids` 可省略，默认该版本所有 `pending` 员工。
- 传入的 ID 中，非本版本、非 `pending`、或不存在的一律忽略，不计入 `reminded`，也不额外报错（避免借此探测他队员工）。
- 只为 `pending` 且有 `user_id` 的员工写 `notifications`（type=`reminder`，title=`请确认班表`，link=`/me`）。
- 返回：

```json
{
  "reminded": 3,
  "skipped_no_account": 2,
  "message": "【班表提醒】A店 2026-12-07 起 7 天班表尚未确认，请尽快在「我的班表」确认。"
}
```

- 提醒可重复触发；每次调用独立写通知并写审计，不做冷却。
- 审计：`publication.remind`，detail 含 publication_id、team_id、reminded、skipped_no_account。
- 未知 publication / 跨团队：404；body 非法：422。

### 5.3 CSV 导出

`GET /workforce/api/publications/{publication_id}/export.csv`

- 表头：`员工工号,员工姓名,日期,班次,开始时间,结束时间,确认状态,拒绝原因`
- 确认状态中文：待确认 / 已确认 / 已拒绝。
- 排序：日期升序，同日期按工号升序。
- UTF-8 BOM（Excel 中文兼容）；字段含逗号/引号/换行时按 RFC 4180 转义。
- `Content-Type: text/csv; charset=utf-8`，`Content-Disposition: attachment; filename="schedule-{publication_id}.csv"`。
- 只导出 assignment 行；被移出班表、无 assignment 的员工不在 CSV 中（详情页会单独列出）。
- 未知 publication / 跨团队：404。

### 5.4 个人日历

`GET /workforce/api/me/calendar`（employee）

```json
{ "url": "/workforce-api/calendar/{token}.ics" }
```

- 首次调用懒创建 token 并提交；已存在则复用。
- 身份不是员工或没有 employee 记录：404。

`POST /workforce/api/employees/{employee_id}/calendar-token/reset`（manager/admin）

```json
{ "url": "/workforce-api/calendar/{new_token}.ics" }
```

- 覆盖 token；旧 URL 立即 404；写审计 `employee.calendar_reset`。

`GET /workforce/api/calendar/{token}.ics`（**无需登录**）

- 按 token 查员工；无效 token 一律 404。
- 合并该员工所属团队**所有未结束的 `published` 版本**（`period_start + days - 1 >= 团队时区今天`）中属于本人的 assignment；`superseded` 与已结束周期忽略。
- 周期重叠时同一天可能有多个版本：以 `published_at` 最新者为准，保证同一员工每天最多一个事件。
- 没有班表时返回合法空日历（200），不报错。
- 待办汇总与「我的班表」仍按“团队最新一期”展示，不在本次合并范围内（多期待办与按周期确认另议）。
- 响应：`Content-Type: text/calendar; charset=utf-8`，`Cache-Control: no-cache`。
- 不返回同事、团队人数、确认状态、拒绝原因等任何其他信息。

#### iCalendar 生成规则

- `BEGIN:VCALENDAR` / `VERSION:2.0` / `PRODID:-//SSA//Workforce//CN` / `CALSCALE:GREGORIAN` / `METHOD:PUBLISH` / `X-WR-CALNAME:{team_name} 班表`。
- 每个 assignment 一个 `VEVENT`：
  - `UID:{employee_id}-{date}@ssa-workforce`：多期合并后仍按“每人每天一个事件”去重（重叠周期取 `published_at` 最新者），因此 UID 保持稳定、不会因新增周期产生重复；若未来允许同日多班，需把 `shift_id` 纳入 UID 并重新评估旧事件清理；
  - `DTSTAMP` 当前 UTC；
  - `DTSTART` / `DTEND` 用团队 `timezone` 把本地时间换算成 UTC（`...Z`），夜班 `end <= start` 时结束日期 +1 天；
  - `SUMMARY:班次 {shift_id}`；
  - `DESCRIPTION:{team_name} {start_time}-{end_time}`。
- 文本按 RFC 5545 转义 `\`、`;`、`,`、换行；每行按 75 字节折行（UTF-8 安全）。
- 时区非法视为数据错误：记录 error 日志并返回 500（fail-loud），不做静默回退。

## 6. 前端

### 6.1 路由与导航

- 新增 `/workforce/todos`（「排班待办」），仅 admin/manager 可见；员工访问重定向回 `/me`。
- 现有 `/workforce` 支持查询参数 `team` 与 `tab`：从待办页跳转时自动选中团队与「班表发布」标签；团队不在权限内则忽略并提示。

### 6.2 排班待办页

- 加载 `GET /operations/summary`。
- 卡片：团队名、最新版本与周期、`待确认 / 已拒绝 / 已确认` 数量；`pending+declined > 0` 高亮。
- 操作：「查看并处理」→ `/workforce?team=<id>&tab=publications`。
- 空态：无团队 → 引导去「团队排班」创建；有团队但无发布 → 显示「暂无已发布班表」。

### 6.3 发布详情增强

- 顶部统计：待确认 / 已确认 / 已拒绝 / 总计。
- 「提醒未确认 (n)」：n=0 时禁用；成功后弹窗展示 `message` 与复制按钮，并提示跳过的无账号人数。
- 「导出 CSV」：直接下载当前版本。
- 「打印」：前端把 assignment 透视成「员工×日期」网格（单元格为班次与时间，多班次换行），`window.print()`；`@media print` 隐藏导航、按钮、其他面板，A4 横向。
- 被移出班表的员工继续在「本周期未排班」区块展示确认状态。

### 6.4 员工端与员工目录

- 「我的班表」新增「订阅日历」：展示完整 URL（`location.origin + url`）、复制按钮、说明“订阅包含所有未结束的已发布班表，新版本自动更新；链接等同密码，泄露后请联系主管重置”。
- 员工目录行操作新增「重置日历链接」（确认弹窗）；重置后提示新链接需重新分发。

## 7. 审计

| action | 触发 | detail |
|---|---|---|
| `publication.remind` | 批量提醒 | publication_id、team_id、reminded、skipped_no_account |
| `employee.calendar_reset` | 重置日历 | employee_id、team_id |

CSV、summary、ICS 为只读，不写审计。

## 8. 错误语义

- 401：未登录（沿用现有 identity）。
- 403 `forbidden`：员工访问待办汇总。
- 404：团队/发布/员工不存在、跨团队、无效日历 token。
- 422：提醒 body 非法（employee_ids 不是字符串数组等）。
- 500：团队时区非法（fail-loud，记录 error）。
- 无发布、无 assignment、无 token 都属于正常空态，不用错误码。

## 9. 测试

### 9.1 后端

- summary：admin 全团队、manager 仅授权启用团队、employee 403、无发布空态、计数与排序、superseded 不入选。
- reminders：默认 pending、指定 employee_ids、跳过无账号、经理他队 404、审计行、可重复触发。
- CSV：权限、BOM、中文表头、RFC 4180 转义、排序、未知发布 404。
- calendar：
  - 懒创建与复用；重置后旧 token 404；
  - 仅本人；合并所有未结束 published 周期；superseded 与已结束周期忽略；重叠周期按 `published_at` 最新者去重；无班表返回空日历；
  - UTC 换算正确（含夜班跨天）；
  - ICS 转义与 75 字节折行；
  - 响应头与 Content-Type。
- 现有 544 个用例保持通过；`pytest` 默认离线。

### 9.2 前端

- API 函数：summary、remind、CSV URL、calendar URL、reset。
- 待办页排序/空态/错误重试；发布详情统计与按钮禁用逻辑；打印网格透视（纯函数）。
- `npm run test:unit`、`npm run build`、`vue-tsc --noEmit` 通过。

### 9.3 端到端

1. admin 登录 → 待办页看到 A店 待确认/已拒绝数量；
2. 进入发布详情 → 提醒未确认 → 员工收到站内通知，未读 +1；
3. 下载 CSV → 中文表头与确认状态正确；
4. 打印预览 → 员工×日期网格、无导航/按钮；
5. 员工复制日历 URL → 浏览器/curl 返回 `VCALENDAR`，事件时间与班表一致；
6. 主管重置 → 旧 URL 404，新 URL 可用。

## 10. 实施顺序与验收

按三个独立 commit 推进，每步 TDD：

1. **汇总 + 提醒 + 待办页**：summary/reminders 接口、审计、前端页面与导航。
2. **CSV + 打印**：CSV 接口、前端下载与打印网格。
3. **日历订阅**：CalendarToken 表、me/reset/public ICS、员工端与员工目录入口。

完成标准：

- 第 9 节全部测试通过；
- Docker 重建后 9 容器 healthy；
- 端到端 6 步全部通过；
- README 补充待办页、提醒、导出与日历订阅说明；
- 不新增环境变量、不改变现有发布/确认语义。
