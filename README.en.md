# ChaoticAgent

[English](README.en.md) | [中文](README.md)

ChaoticAgent is a multi-agent workspace for enterprise operations. Its core is scheduling and employee services, and it has grown to cover knowledge Q&A, document auditing, and end-to-end observability.

- **Intelligent scheduling**: natural-language requests → verifiable constraint DSL → human review → OR-Tools CP-SAT solving → result review → publication with audit trail.
- **Scheduling operations**: teams and employee profiles, availability, leave / shift-swap approvals, batch reminders, cost and coverage dashboards, CSV export / printing / calendar subscription.
- **Knowledge Q&A**: the supervisor's on-call assistant and the employee Q&A page share one knowledge base, using hybrid vector + BM25 retrieval with reranking, cited answers, and permission isolation.
- **Document auditing**: chunking, fact extraction, retrieval-based comparison, and conclusion verification for policy / contract documents, producing traceable audit results (internal service).
- **Observability**: HTTP requests, orchestration nodes, and LLM calls are recorded as spans and correlated by `trace_id` across services.
- **Evaluation and configuration**: offline evaluation against greedy / CP-SAT / LLM baselines, plus management of model providers, routes, the knowledge base, and versioned prompts.

Designed for enterprise production, with an emphasis on idempotency, failure semantics, auditing, and reproducibility.

## Architecture at a glance

Eight backend services cooperate over HTTP. The Vue 3 frontend interacts only with the orchestrator (`/api/`) and the workforce service (`/workforce-api/`). Scheduling and audit data are stored in the main database, teams, employees, and published schedules live in a separate workforce database, and call chains are written to the `trace_spans` table in the main database.

## Processes and ports

This release runs 9 processes: 8 backend services (8000–8007) + 1 frontend service (8080).

| Service | Port | Responsibility |
|---|---|---|
| orchestrator | 8000 | Sessions, review gate, pipeline orchestration, SSE status push |
| constraints | 8001 | DSL validation, conflict localization, policy references |
| solver | 8002 | CP-SAT modeling and solving (supports locked rescheduling) |
| data | 8003 | Employees, shifts, demand curves, scenario data |
| evalsvc | 8004 | Scenario generation, three baselines, metrics and reports |
| workforce | 8005 | Teams, employee profiles, availability, publish/confirm, employee-side `/me`, on-call assistant |
| kb_service | 8006 | SOP chunking and indexing, hybrid vector + BM25 retrieval, reranking |
| audit_service | 8007 | Document chunking, fact extraction, retrieval-based comparison, conclusion verification (internal only) |
| frontend | 8080 | Schedule table, Gantt chart, team scheduling, my schedule, knowledge base, Q&A, audit dashboard |

The databases are two independent PostgreSQL instances: the main DB is exposed on host port `55432` (database/user `ssa`), and the workforce DB on host port `55433` (database/user `workforce`).

## Project layout

Each service is a top-level directory (matching AllFusion's repository layout), with no intermediate `src/` layer; every service ships its own `tests/`:

```
common/          Config, errors, DB, job state machine, LLM client, prompts (prompts/*.md)
constraints/     DSL, validation, conflict localization, clause library + tests/
solver/          CP-SAT modeling, solving, verification, explanation + tests/
data_service/    Scenarios and demand curves + tests/
evalsvc/         Scenario generation, baselines, metrics, reports + tests/
orchestrator/    Sessions, review gate, pipeline, auditing + tests/
workforce/       Teams, employees, availability, publish/confirm + tests/
kb_service/      SOP chunking, indexing, hybrid retrieval, reranking + tests/
audit_service/   Document audit pipeline, job queue, conclusion verification + tests/
frontend/        Vue 3 + Vite
scripts/         Smoke / evaluation scripts
docs/            Specs and implementation plans
pytest.ini       Test entry (pythonpath = .)
conftest.py      Shared DB fixtures
```

## Quick start

1. **Prepare the databases**: two independent PostgreSQL instances — main DB on host port `55432` (database/user `ssa`), workforce DB on host port `55433` (database/user `workforce`). Do not reuse instances or DSNs from other projects. If no workforce DSN is configured, the service falls back to a local SQLite file.
2. **Configure the environment**: copy `.env.example` to `.env` and set at least `SSA_DATABASE_URL`, `SSA_WORKFORCE_DATABASE_URL`, `SSA_SERVICE_TOKEN` (the token used for orchestrator ↔ workforce service calls; both sides must match), plus the mutually reachable addresses `SSA_WORKFORCE_URL` (e.g. `http://localhost:8005`) and `SSA_ORCHESTRATOR_URL` (e.g. `http://localhost:8000`). Missing values fail loud: team scheduling / publishing in the orchestrator returns 503 `workforce_not_configured`, and workforce refuses to start. `SSA_LLM_PROVIDER=mock` is the default, so it runs without network access.
3. **Install dependencies**:
   ```powershell
   python -m venv .venv
   .venv\Scripts\python -m pip install -e ".[dev]"
   Set-Location frontend; npm install; Set-Location ..
   ```
4. **Start all services** (Docker Compose recommended, 11 containers):
   ```powershell
   docker compose up -d --build
   ```
   See the "Docker Compose" section; place both model directories at the repo root first, otherwise `ssa-kb` will keep restarting after model-loading failures.
5. **Start a single service locally** (example: workforce; use each service's own `module:app` and port for the others):
   ```powershell
   .venv\Scripts\python -m uvicorn workforce.main:app --host 0.0.0.0 --port 8005
   ```

## Acceptance scripts

```powershell
.venv\Scripts\python scripts\smoke_e2e.py   # constraint review → solve → lock → result review → publish → audit
.venv\Scripts\python scripts\run_eval.py    # 3 templates × multiple sizes × three baselines; reports in artifacts/
```

## Tests

```powershell
.venv\Scripts\python -m pytest -q -W error -m "not llm"
.venv\Scripts\ruff check .
Set-Location frontend; npm run test:unit; npm run build; npx vue-tsc --noEmit; Set-Location ..
```

### AI template wizard tests

`pytest.ini` carries `-m "not llm"` by default, so even if `.env` has a real `DASHSCOPE_API_KEY`, running `pytest` directly will not go online; real-model cases marked `llm` run only when explicitly selected:

    python -m pytest orchestrator/tests/test_assistant_real_llm.py -v -m llm

## Employee portal and schedule publication (Phase 1)

The frontend-facing endpoints of the workforce service live under `/workforce/api/`. The frontend reaches them through nginx (in containers: `/workforce-api/` → `workforce:8005/workforce/api/`) or the Vite dev proxy. The internal service-to-service endpoints `/internal/snapshot` and `/internal/publications` are **not** under `/workforce/api/`; nginx only proxies `/workforce-api/`, so they are not exposed to the frontend and only accept service calls carrying `X-SSA-Service-Token`. Full flow:

1. **Create teams and employees**: after logging in as an admin, go to "Team scheduling" to create a team (e.g. "Store A") and enter employees one by one (employee number `employee_no` + name + skills / hourly rate / weekly hour cap).
2. **Provision accounts**: click "Provision account" on an employee row; the orchestrator creates an account with `employee_no` as the username and returns a **temporary password** (shown only once). Employees must change the password on first login. After a successful change the app does not redirect automatically; the employee clicks "My schedule" (a password change refreshes the session, so the guard no longer blocks).
3. **Maintain availability**: in "Team scheduling", record full-day unavailability or preferred working dates (`unavailable` / `preferred`) for employees, optionally with notes.
4. **Start scheduling**: in the workbench, first select a "Team" (required for admins / supervisors; the dropdown comes from the visible teams returned by `/workforce/api/me/profile`; if there is none, it prompts you to create one in "Team scheduling"), then select a template and start a session. The orchestrator calls `GET /internal/snapshot` (with `X-SSA-Service-Token`) to pull active employees, unavailable dates, and preferences for the team, and passes them to the constraint / solver pipeline; after the review gate passes, a plan is produced. Session details include `team_id`; only team scheduling sessions may be published.
5. **Publish the schedule**: after result review passes, click "Publish schedule". The publish endpoint requires **login** and verifies that the caller is an admin or the team's supervisor (via the workforce profile); otherwise 404, and 401 when not logged in. The orchestrator then writes `problem` + `solution` to workforce via `POST /internal/publications`. Publications are versioned per `(team_id, period_start)`; the same `result_hash` is idempotent (republishing returns the same version), old versions are marked `superseded`, and affected employees receive in-app notifications. Publishing, confirm/decline, and account provisioning all write to `audit_log`.
6. **Employee confirmation**: employees view their shifts in "My schedule" (frontend route `/me`) and click "Confirm schedule"; declining requires a reason (≥4 characters) and notifies the supervisor. When a new version is published, only `confirmed` is inherited: shifts unchanged and confirmed in the previous version stay confirmed; employees who previously `declined`, whose shifts changed, or who were removed from the schedule are reset to `pending` (removed employees receive a "schedule updated" notification).
7. **Supervisor view of confirmations**: "Team scheduling → Schedule publications" lists the team's published versions and shows each shift's employees and confirmation status (pending / confirmed / declined with reason).

### Scheduling to-dos, export, and calendar subscription

- **Scheduling to-dos**: after logging in as an admin/supervisor, open "Scheduling to-dos" to see, per team, the pending/declined counts and items for the latest schedule; click through to the publication detail or the relevant action page. Leave and shift-swap approval counts are shown as separate entries.
- **Bulk reminders**: in the publication detail, "Remind unconfirmed" writes in-app notifications to unconfirmed employees who have accounts and generates reminder copy you can paste into a group chat; confirmed, declined, and account-less employees are not reminded.
- **Export**: "Export CSV" (UTF-8 BOM, opens directly in Excel) and "Print" of the employee × date grid (A4 landscape).
- **Calendar subscription**: employees copy their personal subscription URL from "My schedule" and add it to a system calendar; the subscription includes all published schedules that have not ended, and new publications merge updates automatically. The link contains only the employee's own shifts; if leaked, a supervisor can "reset calendar" on the "Employees" page.
- **Audit**: bulk reminders and calendar-link resets are written to `audit_log` (`publication.remind`, `employee.calendar_reset`).

### Cost and coverage dashboard

- **Cost summary on the to-do page**: each team card shows the labor cost and total hours of the latest schedule; if some employees lack an hourly rate, the count is shown explicitly instead of silently counting them as 0.
- **"Cost and coverage" in publication detail**: shows the labor cost for the period (verifiable as hourly rate × hours), the delta in cost/hours/gap vs. the previous version of the same period, and "date × shift" demand/scheduled/difference (gaps and overstaffing shown separately).
- **Definitions**: hours are computed from `assignment.start_time`/`end_time`, with `end <= start` treated as overnight (e.g. `22:00–06:00` = 8h); cost = hours × `hourly_cost`; demand comes from `problem.shifts` stored at publication time, preferring `demand_by_weekday` and falling back to `demand`.
- **Explicit hints instead of guessing**: employees with a zero hourly rate are listed as "hourly rate not configured"; schedules produced from interval demand (`interval_demand`) do not provide shift-level gaps; unavailable demand declarations or employees exceeding the weekly hour cap are each reported item by item.
- **Weekly hour warnings**: only calendar weeks that fall entirely within the period are checked for overruns; truncated weeks are not flagged.

### Leave lifecycle

- **Employee submission**: fill in start/end dates and a reason in "My schedule → Leave"; the impact is shown immediately (`affects 2 shifts (v2)` or `does not affect published schedules`).
- **Supervisor approval**: "Team scheduling → Leave" shows the team's requests and their impact one by one; approve or reject (rejection requires a reason). The to-do page shows a "Pending leave N" entry.
- **After approval**: unavailable dates are written (future scheduling avoids them automatically); if the employee has matching shifts in a published schedule, a new version is generated and the old one is marked superseded — unaffected employees stay "confirmed" without being disturbed again, and the employee on leave gets no pending item.
- **Validation**: date ranges, past dates, and overlaps with the employee's own open requests are rejected; expired requests cannot be approved; "today" is determined in the team's time zone throughout.
- **Audit**: `leave.submit`, `leave.approve` / `leave.reject`, `publication.leave_revision`.

### Shift swap / transfer lifecycle

- **Employee initiation**: click "Swap/transfer" on each shift in "My schedule" and pick a colleague; a transfer only requires confirming your own shift, while a swap also requires choosing one of the colleague's shifts in the current version, with an optional reason.
- **Counterpart confirmation**: the selected employee accepts or declines in "My schedule → Swap / transfer"; the initiator can withdraw before the counterpart responds.
- **Supervisor approval**: "Team scheduling → Swap" shows both parties, the shifts, and the current validation result; it re-validates before approval and, if it passes, generates a new version (old version superseded), resets both affected employees to pending and notifies them; non-compliant items are shown and approval is disabled.
- **Rules**: shifts exist, are not locked, employees are active, no other shift that day, skills cover `required_skills`, no unavailability that day, and the same ISO week's hours do not exceed the cap after the change. Violations return 422 at submission with reasons item by item; if the schedule version has changed at approval time, it returns 409 `swap_stale` and the request stays pending.
- **Audit**: `swap.submit`, `swap.target_accept` / `swap.target_reject`, `swap.cancel`, `swap.approve` / `swap.reject`, `publication.swap_revision`.

### Gaps and backfilling

- **Gap source**: gaps are not persisted; they are computed in real time as "demand − scheduled" and recalculated automatically after changes such as leave-driven shift removal or employee declines. `interval_demand` versions do not provide shift-level gaps.
- **Candidates**: in "Gaps and backfilling" on the publication detail, click "Backfill" to see team candidates with this week's scheduled hours, post-backfill hours, and cost change; ineligible ones are collapsed to show the first reason (already scheduled that day, on leave, skills mismatch, over hours, inactive, etc.).
- **Backfill**: after confirmation a new version is generated (old version superseded), the employee's confirmation is reset to pending and they are notified; backfilling is rejected once the gap is filled or the version has been superseded.
- **Audit**: `publication.gap_fill`.

### Phase 1 boundaries and limitations

- **`employee_no` is the globally unique login name**: when provisioning accounts, the employee number is used as the orchestrator username, and usernames are globally unique, so different teams cannot use the same employee number; employee numbers are also unique within a team. Cross-team duplicate numbers require a separate login-name mapping in a later version.
- **Only full-day availability participates in scheduling**: `/internal/snapshot` only consumes full-day records where `start_time` is empty (full-day unavailable / full-day preferred); records with a non-empty `start_time` are ignored with a warning (explicit alert, not silently dropped) and do not affect scheduling. Time-window-level scheduling is left for a future version.
- **Service-to-service token required**: `SSA_SERVICE_TOKEN` must match on both orchestrator and workforce. Missing → 503 `service_token_not_configured`; wrong token → 401 `service_token_invalid` on direct internal calls, mapped by upstream business flows to 502 (publish `workforce_publish_failed`, provisioning `orchestrator_upstream_error`) or 503 `workforce_unavailable` (fetching team snapshot). All fail loud, with no degradation.
- **Team metadata is admin-only**: supervisors can maintain employees, preferences, publish, and view confirmations within their authorized teams, but team name / description / time zone / disabled state are changed by admins only; disabled teams do not appear in supervisor lists and do not participate in scheduling (the snapshot returns an empty roster, surfaced by the orchestrator as 422).
- **Workforce also rejects during forced password change**: users with `must_change_password=true` get 403 `password_change_required` from `/workforce/api/**`; the frontend guard is not the only line of defense.
- Publication is versioned append, not in-place modification; publication data lives in the separate workforce DB (`55433`), isolated from the main DB.

## On-call assistant

Supervisors / admins use chat, the daily brief, handover drafts, and confirmation-chasing copy at `/workforce/assistant`; employees are redirected to `/me` by the route guard, and the backend likewise only allows admins or supervisors. The assistant depends on two services: workforce (HTTP 8005, serving page endpoints `/workforce/api/assistant/*`) and kb_service (HTTP 8006, serving SOP retrieval).

1. **Start the knowledge-base service** (locally, install `pip install -e ".[rag]"` and prepare the model directories first):
   ```powershell
   .venv\Scripts\python -m uvicorn kb_service.main:app --host 0.0.0.0 --port 8006
   ```
   Or use the container: `docker compose up -d --build kb` (image `ssa-kb:local`, container `ssa-kb`, index in the named volume `ssa_kb_index`; this also requires the two model directories at the repo root, see the prerequisites in "Docker Compose").
2. **Start workforce and point it at the knowledge base**: set `SSA_KB_URL=http://localhost:8006` in `.env` (in containers `http://kb:8006`), then start workforce:
   ```powershell
   .venv\Scripts\python -m uvicorn workforce.main:app --host 0.0.0.0 --port 8005
   ```
   If `SSA_KB_URL` is missing or empty, the knowledge-base tool `search_sop` explicitly returns `kb_not_configured` (not a silent empty result); kb_service and workforce must share the same `SSA_SERVICE_TOKEN`, otherwise calls return 503 / 401.
3. **Open the page**: go to `/workforce/assistant` (Vite dev at `http://localhost:8080/workforce/assistant`, same 8080 entry under compose), select a team, and start asking questions or generating scenario copy.

**Model directories**: `BAAI--bge-small-zh-v1.5/` (embeddings) and `bge-reranker-v2-m3/` (reranking) live at the repo root; they are large and already ignored in `.gitignore`, so they are not distributed with the repository and must be supplied. `kb_index/` is likewise a local artifact and is not committed. If the directories are entirely missing, kb_service degrades to pure BM25 retrieval and returns `semantic_available` / `rerank_available` explicitly as `false`; in containers `SSA_KB_REQUIRE_MODELS=1` makes a missing model fail at startup rather than silently degrading. Note that "directory exists but is empty" (compose auto-creates empty directories for missing bind mounts) also passes the directory check, but model loading fails, which shows up as `ssa-kb` restarting repeatedly and printing model-loading errors — real model files must be placed there.

**SOP corpus**: put Markdown files under `docs/sop/` (read recursively via `docs/sop/**/*.md`). Sections are split by `#` / `##` / `###` headings, and heading levels are joined into a breadcrumb (e.g. "Complaint handling / Escalation SLA") shown as the citation source; a section over 400 characters is split by paragraph with a 50-character overlap, each chunk prefixed with "[Document title · section]". After changing the corpus, restart kb_service to rebuild the index by corpus hash automatically, or call `POST /internal/kb/reindex` to rebuild manually. When the corpus is empty, retrieval returns no hits (`corpus_version=empty`) and the assistant explicitly states that no relevant policy was found instead of answering from model common sense.

## Docker Compose (containerized)

11 containers: main PostgreSQL (`ssa-postgres`, host port `55432`) + workforce DB PostgreSQL (`ssa-workforce-db`, host port `55433`) + 7 backends + knowledge base `kb` (`ssa-kb`, host port `8006`) + document audit `audit` (`ssa-audit`, host port `8007`) + frontend nginx (`8080`, `/api/` reverse-proxies the orchestrator, `/workforce-api/` reverse-proxies the workforce service). The two modes are equivalent; choose as needed.

```powershell
# 0) Prerequisite: place the two model directories at the repo root (large, not committed, supply them yourself)
#    BAAI--bge-small-zh-v1.5/ and bge-reranker-v2-m3/
#    If missing, compose creates empty directories, kb fails to load models and restarts repeatedly (see below)

# 1) Prepare environment variables: real keys only in .env (ignored), never baked into images
Copy-Item .env.docker.example .env   # skip if you already have a local .env; default SSA_LLM_PROVIDER=mock

# 2) Build and start
docker compose up -d --build

# 3) Check status / health (expect 10 healthy containers; ssa-kb requires a non-empty SSA_SERVICE_TOKEN)
docker compose ps
curl http://localhost:8000/healthz
curl http://localhost:8005/healthz

# 4) Stop (keep data volumes) or clean up including data
docker compose down
docker compose down -v
```

Notes:

- There is a single backend image (`ssa-backend:local`); the 7 services select their entry point via `command` (workforce uses `workforce.main:app`, audit uses `audit_service.main:app`). The knowledge base uses its own image `ssa-kb:local` (bundles `[rag]` dependencies; model directories mounted read-only). The frontend is built with `node:20-alpine` and served by `nginx:alpine`.
- Services connect to each other by container name (`SSA_*_URL=http://<service>:<port>`); the main DB DSN points to `postgres:5432`, the workforce DB DSN to `workforce-db:5432`.
- The workforce container sets `SSA_WORKFORCE_DATABASE_URL` explicitly and calls the orchestrator via `SSA_SERVICE_TOKEN`; each database persists to its own volume (`ssa_pgdata` / `ssa_workforce_pgdata`).
- **kb needs the two model directories**: `BAAI--bge-small-zh-v1.5/` and `bge-reranker-v2-m3/` are mounted read-only into the container, with `SSA_KB_REQUIRE_MODELS=1`. A fresh clone lacks these directories, and Docker auto-creates empty ones — the `is_dir()` check passes, but `SentenceTransformer` / `CrossEncoder` then fail to load, and `ssa-kb` keeps restarting under `restart: unless-stopped`, spamming obscure model-loading errors. Copy both model directories to the repo root before `docker compose up -d --build`.
- **kb's /healthz needs `SSA_SERVICE_TOKEN`**: `ssa-kb`'s health probe carries `X-SSA-Service-Token`; when the token is empty, `/healthz` returns 503 `service_token_not_configured`, so `ssa-kb` shows unhealthy (fail-loud by design). Other containers stay healthy with an empty token, but workforce internal endpoints (`/internal/snapshot`, `/internal/publications`) and account provisioning return 503; set a non-empty `SSA_SERVICE_TOKEN` and run `docker compose up -d` to recreate kb / workforce / orchestrator, then they become healthy again.
- For slow builds on networks in China, switch the PyPI mirror: `docker compose build --build-arg PIP_INDEX_URL=https://mirrors.aliyun.com/pypi/simple`.
- Schema management reuses `init_db` + `create_all` for automatic creation; there are no migration scripts.

### Login and model configuration

- On first startup, an empty table gets an admin created from `SSA_ADMIN_USERNAME` / `SSA_ADMIN_PASSWORD`; log into the frontend with that account (default `admin` / `ssa-admin-dev`; must be changed in production).
- After logging in, go to "API configuration", fill in provider, base_url, model, and api_key; saving takes effect globally without restart.
- Saving requires `SSA_SETTINGS_KEY` (a Fernet key); API keys are encrypted in the database and the API returns only masked values (e.g. `sk-1****cdef`), never plaintext.
- For HTTPS deployments set `SSA_COOKIE_SECURE=1` so the session cookie is sent only over encrypted connections.

## Deployment

This release is accepted in the Docker Compose form (`docker compose up -d --build`, 11 containers, including 8005, 8006, 8007, and 55433). For local debugging, start services individually with uvicorn as shown in Quick start step 5 and "On-call assistant".

## Remote access (sharing with others)

Only forward the frontend port (8080). **Never** expose 8000-8007, 55432, 55433 or other
service / database ports to the public internet.

### Same LAN

Allow the firewall rule, then others can open `http://<your-LAN-IP>:8080`:

```powershell
netsh advfirewall firewall add rule name="ChaoticAgent 8080" dir=in action=allow protocol=TCP localport=8080
```

### From anywhere: Tailscale

```powershell
powershell -ExecutionPolicy Bypass -File scripts\public_access.ps1 -Mode tailscale
```

It prints `https://<machine>.<tailnet>.ts.net/`, reachable only by devices in the same tailnet.
Requires a signed-in Tailscale client and HTTPS (MagicDNS) enabled on the tailnet. Stop with:
`tailscale serve reset`.

### Temporary public link: Cloudflare Quick Tunnel

```powershell
powershell -ExecutionPolicy Bypass -File scripts\public_access.ps1 -Mode cloudflare
```

The script downloads `cloudflared` automatically (using `HTTPS_PROXY`) and prints a temporary
`https://xxx.trycloudflare.com` link; press `Ctrl+C` to stop and the link expires immediately.
Use `-Mode both` to start both at once.

Before a public demo, change the default admin password (`SSA_ADMIN_PASSWORD`), set a real
`SSA_SETTINGS_KEY`, make sure `SSA_SERVICE_TOKEN` is non-empty, and set `SSA_COOKIE_SECURE=1`
when using HTTPS.

## Call-chain tracing (Trace)

Following AllFusion's trace design, every service records HTTP requests, orchestration nodes, and LLM
calls as spans into the `trace_spans` table in `ssa-postgres`, correlated by `trace_id`. Tracing is off
by default; Docker Compose enables it with `SSA_TRACE_ENABLED=1`, while local runs stay clean for tests
and development.

- The middleware assigns a `trace_id` per request and returns `X-Trace-Id`; the orchestrator forwards
  the header to constraints / solver / data, so one scheduling request is grouped under a single
  `trace_id` across services.
- Orchestration nodes (`node.*`) and LLM calls (`llm.complete_json`) emit child spans with duration,
  model, and token usage.
- Prompt / answer bodies are **not** stored by default — only their lengths. Set
  `SSA_TRACE_STORE_PAYLOAD=1` to keep full payloads.
- Sampling is controlled by `SSA_TRACE_SAMPLE` (0–1, default 1.0). Writes use a bounded queue and a
  background batch insert; when the queue is full the oldest rows are dropped without blocking requests.

Query endpoints:

```bash
curl http://localhost:8000/v1/traces/<trace_id>                 # all spans of one trace
curl "http://localhost:8000/v1/sessions/<session_id>/traces"    # recent traces of a session
```

## Security notes

Credentials such as model keys and database passwords must only be injected via environment variables (e.g. `DASHSCOPE_API_KEY`) and must never be written into code, the repository, images, logs, error responses, or frontend artifacts; `.env` is ignored by version control.