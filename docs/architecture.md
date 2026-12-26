# Architecture

```
STRATEGY → RULE → CRAWL → FINDING → TASK → ACTION → RE-CHECK → VERIFICATION → IMPACT → HISTORY
```

DevKubbe is one Python core that runs in two modes, plus a Windows shell and a React UI that talk to it over HTTP.

## Components

| Component | Technology | Location |
|---|---|---|
| Desktop shell | Tauri 2 (Rust): windows, tray, widget, global shortcuts, single instance, sidecar lifecycle, signed updates, connection profile | `apps/desktop/src-tauri` |
| UI | React 19, TypeScript, Vite, Tailwind v4, TanStack Query, three.js (lazy-loaded) | `apps/desktop/src` |
| Core | Python 3.13, FastAPI/uvicorn; PyInstaller `pcc-core.exe` on desktop, Docker image on server | `core/src/pcc` |
| Database | SQLite (WAL, STRICT tables, FTS5), numbered SQL migrations + baseline | `core/src/pcc/db` |
| Update server | Separate small FastAPI service, no user data | `update-server/` |

### Inside the core

- **API** (`pcc/api/`): REST + Server-Sent Events. One SSE stream pushes events; the UI maps each event to the queries
  it must refresh (`apps/desktop/src/api/liveEvents.ts`).
- **Jobs** (`pcc/jobs/`): a persistent job queue in SQLite, workers, and a scheduler that ticks every 15 s and owns
  recurring work (night crawl, uptime, SSL, GSC sync, calendar scan, radar, backups). Jobs have dedupe keys so the same
  work is not queued twice. Long tasks report progress; results and errors are stored with the job.
- **Crawler** (`pcc/crawl/`): GET-only, robots.txt-aware, honest User-Agent
  (`ProjectControlCenter/<version>`), per-host budget (2 concurrent requests, ≥1000 ms between request starts; projects
  on the same host share one budget). Change detection hashes meaningful extracted fields, not raw HTML. Also Git
  watching (own blobless bare mirrors) and uptime/SSL monitors.
- **Strategies and rules** (`pcc/strategy/`, `pcc/rules/`): strategies are YAML documents (built-ins such as general
  SEO and blog article) that assign rules to page types. Each rule uses a **detector** (`pcc/rules/detectors/`): a pure
  function `(page, validated params, context) → outcome` that reads time, network and AI only from the context. Every
  detector ships a test suite (`pcc/rules/suite/*.yaml`); rules get a reliability grade from those tests, and
  unreliable or unverifiable rules are never used for automation. No network → SKIPPED, never PASSED.
- **Findings and tasks** (`pcc/findings/`, `pcc/tasks/`): rule failures become findings, findings become tasks; a task
  is closed only after re-checking (commit `PCC-<id>` → live → verified).
- **Integrations**: `pcc/gsc/`, `pcc/indexing/` (Google, Bing, Yandex, Chrome), `pcc/coolify.py`, `pcc/hosting.py`,
  `pcc/appstore/`, `pcc/inbox/`, `pcc/radar/` (News Radar), `pcc/blog/` (Blog Center source adapters),
  `pcc/growth/` (growth experiments), `pcc/agenda/` (Check Calendar), `pcc/terminal/` (ConPTY and Unix pty terminals).
- **Claude** (`pcc/claude/`): builds prompts, launches the Claude Code CLI with tool restrictions, records before/after
  Git state, stores diffs for review and revert.
- **Agents** (`pcc/agents/`, `pcc/agent_client.py`): in server mode, work that needs a specific PC (Git working copy,
  Claude CLI, Chrome, UI tests, Ollama) is sent to a connected desktop's agent through a hub. Business logic, audit and
  notifications stay on the server.
- **Cross-cutting**: `pcc.credentials` (secrets), `AuditLog.record` (every user/system action), `pcc.logsetup`
  (redaction), `pcc.egress` (SSRF guard on server), `pcc.server_guard` (auth/roles middleware), `pcc.settings`
  (typed defaults + profile + DB overrides).

## Modes

| | Desktop mode | Server mode |
|---|---|---|
| Started by | Tauri shell (sidecar) | Docker `pcc-core` (`PCC_MODE=server`) |
| Listens | `127.0.0.1`, random port, per-launch token | `0.0.0.0:8080` behind a TLS proxy |
| Users | Single local user | Accounts with roles and mandatory TOTP |
| Secrets | DPAPI | AES-256-GCM with `PCC_SECRET_KEY` |
| Project files | Local working copies | Snapshot of GitHub default branch (read-only) |
| PC-bound work | Runs locally | Sent to local agents (capabilities) |
| Outbound to private IPs | Allowed (local Ollama, LAN sites) | Blocked by egress guard |

The UI is the same bundle in both cases. In remote mode the desktop UI talks to the server for shared data and still
uses its local core for desktop-only features (terminals, folder pickers, local agent).

## Data flow examples

**Nightly crawl.** Scheduler opens the night window → crawl job fetches sitemaps and pages within the host budget →
extractor stores snapshots and a field hash → rules engine evaluates assigned rules → findings are opened/closed →
SSE event → UI refreshes. A transient 5xx or bot-protection page never marks a page as removed.

**A fix.** User presses **Fix issue** → task package and prompt → Claude Code runs in the project's working copy (local
or on the user's agent) with an allowlist → DevKubbe compares HEAD/status, stores the diff → user reviews → user
commits and pushes from **Commit & Push & Deploy** → Git watcher sees the commit → Coolify deploy is tracked → page
re-check → verified or reopened.

**Calendar.** Claude sessions in project repos write `.claude/takvim.json` → DevKubbe scans every 15 min → due items
notify → **Run task** starts a restricted Claude session → result lines are parsed into DevKubbe's database (the file
is never written by DevKubbe). See [calendar-files.md](calendar-files.md).

## Internationalisation

- **UI dictionaries.** Every UI string lives in a dictionary: Turkish `apps/desktop/src/i18n/locales/tr.ts` and English
  `apps/desktop/src/i18n/locales/en/g*.ts`. A `Messages` type derived from the Turkish dictionary forces the
  English one to have exactly the same keys, function signatures and list lengths. JSX must not contain literal text
  (ESLint `react/jsx-no-literals`). Only the selected language is loaded; it is stored in `localStorage` (`pcc.dil`)
  and defaults to the system language.
- **Core messages.** The core produces Turkish user-facing text. Every API request carries `Accept-Language`; when it
  is English, the JSON response's user-facing fields (`detail`, `problems`, `*_tr`) are translated through the pattern
  catalog `core/src/pcc/locales/en.json` (Turkish pattern → English pattern, `{}` placeholders filled in order).
  `scripts/extract_core_messages.py --check` fails CI when a new Turkish message has no translation.
- **AI output.** The `app.language` setting adds an instruction so Claude/Ollama write user-facing text in English,
  keeping machine-read markers unchanged.
- **Project file contracts** (`takvim.json`, etc.) and some identifiers keep Turkish names on purpose.

## Historical names

The project was called Project Control Center (PCC). Code names (`pcc`), the data folder
(`%LOCALAPPDATA%\ProjectControlCenter`), the app id `com.kubilaytinmaz.pcc`, DPAPI entropy, `PCC_*` environment
variables, the `X-PCC-Request` header, the crawler UA token and `PCC-<id>` task codes keep the old name because changing
them would break existing installs, stored secrets or robots.txt rules.

## Quality gates

`scripts\check.ps1` runs version sync, ruff, pytest, migration numbering, baseline check, a personal-data trace scan,
the core English catalog check, the update server's ruff/pytest, tsc, ESLint, vitest and cargo check/test. CI (`.github/workflows/ci.yml`) also rejects edited or duplicate
migrations. Packaged builds self-test with `pcc-core.exe --rules-selftest` and `--crawl-selftest`.
