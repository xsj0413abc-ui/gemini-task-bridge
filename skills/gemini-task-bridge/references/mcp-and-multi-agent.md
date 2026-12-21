# Multi-Agent & Stdio MCP Guide (Claude Code / Codex / Antigravity)

`gemini-task-bridge mcp` provides a zero-dependency Python 3.9+ stdlib MCP stdio server (`2025-06-18`, `2025-03-26`, and `2024-11-05`) so **Claude Code**, **Codex**, and **Antigravity** can create dedicated `Gemini.app` Task conversations, dispatch tasks, and read verified replies—without installing T3 Code, without granting Accessibility to the AI host, and without touching existing T3 production pairs.

---

## 1. Security Model, `--scope` Isolation & Quota

- **Default adapter filter**: `--adapter-filter local` (T3 pairs are hidden by default; set `--adapter-filter all` or `t3` only when explicitly intended).
- **Per-host `--scope <name>`** (env `GEMINI_TASK_BRIDGE_MCP_SCOPE`, compat `T3_GEMINI_BRIDGE_MCP_SCOPE`):
  - Must match `^[a-z0-9][a-z0-9_-]{0,31}$` (e.g., `claude-code`, `codex`, `antigravity`). Invalid scopes fail closed at startup (`invalid_mcp_scope`, exit `2`).
  - **Visibility rule**:
    - When `--scope` is **set**: visible pairs = `{pair | pair.ownerScope == scope} ∪ --allow-pairs` (still filtered by `--adapter-filter`). Scope A cannot see or read tasks belonging to Scope B.
    - When `--scope` is **unset**: keeps legacy visibility (`--allow-pairs` if provided, otherwise all enabled pairs matching `--adapter-filter`).
- **Explicit pair allowlist (`--allow-pairs`)**:
  - Pass `--allow-pairs pair_a,pair_b` (or `GEMINI_TASK_BRIDGE_MCP_ALLOW_PAIRS`, compat `T3_GEMINI_BRIDGE_MCP_ALLOW_PAIRS`). Any empty string, whitespace, empty segment (`"a,"`), or invalid identifier **fails closed at startup** (`exit 2`).
- **AI pair-creation quota**:
  - Each scope may own at most **10 enabled pairs** (`ownerScope == scope`). Attempting to create an 11th pair via `gemini_pair_init` fails with `pair_limit_reached`.
- **Zero Accessibility in MCP**:
  - `gemini_list_chats` and `gemini_pair_init` exclusively submit requests to the daemon control queue (`control/inbox/`). The MCP server process **never** calls macOS Accessibility APIs directly.
- **3-Lane Concurrency**:
  - Control frames (`initialize`, `notifications/initialized`, `notifications/cancelled`, `ping`, `tools/list`) run directly on the reader thread with zero queue delay.
  - Non-blocking tools (`gemini_health`, `gemini_pairs`, `gemini_read`, `gemini_send(wait=false)`) run in a bounded fast pool (overflow returns `mcp_server_busy`).
  - Blocking waits (`gemini_wait`, `gemini_send(wait=true)`, `direct_t3`, control waits) are capped by a non-blocking semaphore (`max_concurrent_waits = 8`; a 9th concurrent wait fails fast with `too_many_concurrent_waits`).
- **OS Boundary Note**: Scope isolation enforces access boundaries at this MCP server protocol interface; it is not OS-level filesystem sandboxing between processes running under the same macOS user account.

---

## 2. MCP Tool Reference

All tool schemas declare snake_case parameter names; the server also accepts camelCase aliases (`pair_id`/`pairId`, `task_id`/`taskId`, `idempotency_key`/`idempotencyKey`). Every tool error payload includes `error`, plus localized `message` and `fix`.

| Tool | Purpose | Parameters | Key Behavior |
| --- | --- | --- | --- |
| `gemini_health` | Check LaunchAgent liveness, `daemonHealth.axTrusted`, screen lock, `Gemini.app`, and scoped counts | *(none)* | Reports only scoped counts and attention list; never leaks global pairs or counts. |
| `gemini_pairs` | List enabled pairs visible to this MCP scope | *(none)* | Respects `--scope`, `--allow-pairs`, and `--adapter-filter`. |
| `gemini_list_chats` | List `Gemini.app` sidebar conversation titles via daemon control queue | *(none)* | Marks each title as bound/unbound and whether it is visible to this scope; **never exposes `pairId` of pairs outside this scope**. |
| `gemini_pair_init` | Create a new `Gemini.app` Task conversation and bind a `local` pair via daemon control queue | `title` *(required)*, `pair_id`, `label`, `workspace`, `idempotency_key`, `timeout_seconds` (`<= 300`, default `150`) | Always creates `adapter=local` with `ownerScope` set to this scope (`"default"` if `--scope` unset). When omitted, `pair_id` is auto-generated (`<scope>-<ascii-slug-or-6hex>`) and `idempotency_key` defaults to first 32 hex chars of `sha256(scope\|title)`. Max 10 enabled pairs per scope (`pair_limit_reached`). Wait timeout returns `completed: false` + `requestId` — repeat the same call to resume checking. |
| `gemini_image_generate` | Generate or edit an image with Gemini's chat-mode Create image tool via the daemon control queue; saves the originals into `out_dir` | `prompt`, `out_dir` *(required)*, `refs` (≤ 6 absolute paths), `aspect` (`1:1`/`9:16`/`3:4`/`4:3`/`16:9`), `name`, `max_draw_seconds` (30–900, default 300), `idempotency_key`, `timeout_seconds` (`<= 300`, default 240) | Returns `files`, `chatTitle`, `reply`, `seconds`. Not done within `timeout_seconds` → `completed: false` + `requestId`; continue with `gemini_image_wait`. Without `idempotency_key` every call is a new job. Starts only while no task is running in Gemini. |
| `gemini_image_wait` | Wait for an image job | `request_id` *(required)*, `timeout_seconds` (`<= 300`, default 240) | Same result shape as `gemini_image_generate`. |
| `gemini_send` | Submit a task to a visible pair | `pair_id` *(required)*, `message` *(required)*, `wait` (default `false`), `timeout_seconds` (`1..300`), `return_on_attention`, `idempotency_key` | Non-blocking by default, returning durable `taskId`. Bounded wait returns `isError: false, completed: false` on chunk expiry or `needs_attention`. |
| `gemini_wait` | Wait in bounded chunks for a scoped `taskId` | `task_id` *(required)*, `timeout_seconds` (`1..300`), `return_on_attention` | Re-entrant; respects per-request `notifications/cancelled` without disrupting the session or peer waits. |
| `gemini_read` | Read verified reply payload and receipt for a completed scoped `taskId` | `task_id` *(required)* | Verifies `pairUid` continuity and SHA-256 payload integrity (`sent/payloads/<taskId>.json`, or `sent/<taskId>.json` for `t3` when allowed). |

---

## 3. Host-Native Configurations

> Your AI agent can run these registration commands itself. Afterwards, **open a new session** in the host so the new tools load.

> Replace `<ABS_PATH_TO_BIN>` with the actual resolved directory from `dirname "$(command -v gemini-task-bridge)"` (never write literal unexpanded `$HOME` inside static JSON or TOML fields). Omit `GEMINI_TASK_BRIDGE_ROOT` when using the default root.

### Standard Scoped Setup (Recommended — Enables AI Self-Service `gemini_pair_init`)

#### Claude Code

**CLI registration (shell expands `"$HOME"`):**

```bash
claude mcp add --transport stdio --scope user gemini-task-bridge -- \
  "$HOME/.local/bin/gemini-task-bridge" mcp --scope claude-code
```

**Or project `.mcp.json`:**

```json
{
  "mcpServers": {
    "gemini-task-bridge": {
      "command": "<ABS_PATH_TO_BIN>/gemini-task-bridge",
      "args": ["mcp", "--scope", "claude-code"]
    }
  }
}
```

#### Codex

**CLI registration (shell expands `"$HOME"`):**

```bash
codex mcp add gemini-task-bridge -- \
  "$HOME/.local/bin/gemini-task-bridge" mcp --scope codex
```

**Or native `~/.codex/config.toml`:**

```toml
[mcp_servers.gemini_task_bridge]
command = "<ABS_PATH_TO_BIN>/gemini-task-bridge"
args = ["mcp", "--scope", "codex"]
```

#### Antigravity (CLI / IDE / 2.0)

**`~/.gemini/config/mcp_config.json`:**

```json
{
  "mcpServers": {
    "gemini-task-bridge": {
      "command": "<ABS_PATH_TO_BIN>/gemini-task-bridge",
      "args": ["mcp", "--scope", "antigravity"]
    }
  }
}
```

#### Multi-Host Skill Symlinks (Single Source of Truth)

When running multiple AI hosts or an orchestrator (such as Orca driving Antigravity, Codex, and Claude Code side by side) on the same Mac, point each host's skills directory to one canonical `skills/gemini-task-bridge` checkout via symlinks so skill updates propagate automatically:

```bash
REPO_SKILL="/abs/path/to/gemini-task-bridge/skills/gemini-task-bridge"
mkdir -p ~/.agents/skills ~/.claude/skills ~/.codex/skills ~/.gemini/config/skills
ln -sfn "$REPO_SKILL" ~/.agents/skills/gemini-task-bridge
ln -sfn ../../.agents/skills/gemini-task-bridge ~/.claude/skills/gemini-task-bridge
ln -sfn ../../.agents/skills/gemini-task-bridge ~/.codex/skills/gemini-task-bridge
ln -sfn ../../../.agents/skills/gemini-task-bridge ~/.gemini/config/skills/gemini-task-bridge
```

Start a new session in each host after symlinking so the updated `SKILL.md` is discovered.

### Advanced: Least-Privilege Pinning (`--allow-pairs`)

To pin an agent strictly to pre-created pair IDs (without `--scope` auto-visibility of other pairs):

```bash
# Claude Code (pinned to one pre-created local pair)
claude mcp add --transport stdio gemini-task-bridge -- \
  "$HOME/.local/bin/gemini-task-bridge" mcp --adapter-filter local --allow-pairs my_pair

# Codex (pinned to one pre-created local pair)
codex mcp add gemini-task-bridge -- \
  "$HOME/.local/bin/gemini-task-bridge" mcp --adapter-filter local --allow-pairs my_pair
```

Or combine `--scope <host>` with `--allow-pairs shared_pair` so the host can access both its own scope-created pairs and the explicitly shared pair.

**CLI usage & background completion:**
- Where your host explicitly supports background command completion notifications, you may run `gemini-task-bridge send --pair <id> --wait --return-on-attention --json --message "..."` in the background.
- Across all other hosts/versions and MCP workflows, prefer non-blocking `gemini_send(wait=false)` followed by bounded `gemini_wait` / `task wait`.

---

## 4. Two-Stage Acceptance Checklist

### Stage A — Offline Automated Verification (Repo & CI)
1. `python3 -B -m unittest discover -s tests -v` on both **Python 3.9 (zero pip dependencies)** and **Python 3.12**.
2. `bash -n skills/gemini-task-bridge/scripts/install.sh` and CI YAML/JSON/path-hygiene checks.
3. Offline control-plane, error-catalog, doctor-stage, quota (10-pair limit), scope-isolation, crash-recovery, and stdio MCP protocol suites (`2024-11-05`, `2025-03-26`, `2025-06-18`, camelCase aliases, 8-slot wait saturation, instant `ping`, per-request `notifications/cancelled`, `EOF` shutdown, stdout purity).

### Stage B — Clean-User Real-Host Verification (Separate from Static Review)
1. **Unprivileged host control plane**: From a host process **without** macOS Accessibility trust, confirm `gemini_list_chats` and `gemini_pair_init` succeed via the background LaunchAgent.
2. **CLI path**: On an isolated test `--root`, run `gemini-task-bridge doctor`, `pair init --adapter local ...`, `send --wait --return-on-attention`, `task status`, `task wait`, and `task read`.
3. **Real host MCP smoke**: Launch `gemini-task-bridge mcp --scope <host>` from **Claude Code**, **Codex**, and **Antigravity** in a clean user environment and confirm `initialize`, `tools/list`, `gemini_health`, `gemini_pair_init`, and a `gemini_send -> gemini_wait -> gemini_read` roundtrip succeed end-to-end without affecting existing T3 pairs.

---

## 5. Multi-Agent & Multi-Session Orchestration (Queued Fan-Out)

All pairs share one `Gemini.app` window and one background LaunchAgent (`max_parallel_tasks: 1` by default). Isolate conversation contexts via separate `pair_id`s so multiple agents or tracks can queue work concurrently without contaminating each other's Gemini conversation.

- **Long-task wait tip**: On AI hosts that enforce shorter MCP tool-call timeouts (e.g., 3 minutes), submit with `gemini_send(wait=false)` / `gemini-task-bridge send` and wait via a background CLI `gemini-task-bridge task wait <taskId> --timeout 600 --return-on-attention --json` (never resend on `wait_timeout` or `needs_attention`). Set `--max-task-minutes` (default 30) higher for very large multi-file refactors.

### 5.1 Agent-to-Session Topologies

| Pattern | Agent : Gemini Session | How It Works | When to Use |
| --- | --- | --- | --- |
| **Single-Agent Multi-Session Fan-Out** | `1 : N` | One agent submits `gemini_send(wait=false)` to `N` distinct `pair_id`s, then awaits all `taskId`s via `gemini_wait` (up to `max_concurrent_waits = 8` per MCP server process) and synthesizes the replies. | One coordinator wants `N` uncontaminated Gemini perspectives (e.g., architecture, security, performance) without spawning subagents. |
| **Multi-Agent Dedicated-Session Pool** | `N : N` *(typically `1 : 1` per worker)* | A coordinator spawns `N` parallel subagents/workers; each worker binds to its own dedicated `pair_id`, queues work concurrently, and waits for its own `taskId`. | Parallel workers read/edit separate modules while each maintains an isolated Gemini review/analysis thread. |
| **Shared-Session Relay** *(optional)* | `N : 1` | Multiple workers in the same `--scope` (or via `--allow-pairs`) take turns submitting to the same `pair_id`. Tasks still serialize FIFO in `inbox/`. | Sequential handoffs where later workers intentionally need earlier Gemini conversation context. |

> Regardless of `1 : N` or `N : N`, execution against `Gemini.app` is always **M : 1 FIFO serial**. Time spent in `queued` status does **not** count toward `max_task_minutes` (which starts only when the task is dispatched to Gemini).

### 5.2 Choosing `--scope`: Isolated vs. Shared vs. `--allow-pairs`

Different hosts or orchestrator engines (e.g., Antigravity sessions using `~/.gemini/config/mcp_config.json` with `--scope antigravity`, versus an orchestrator's Codex/Claude runner using `--scope orca`) share the same LaunchAgent queue regardless of scope. Changing `--scope` never changes throughput—it controls **visibility** and the **10-pair-per-scope quota**:

| Strategy | Pair Quota | Cross-Engine Visibility | Context Isolation | Recommendation |
| --- | --- | --- | --- | --- |
| **Separate `--scope` per host/engine** *(e.g., `antigravity`, `orca`, `codex`, `claude-code`)* | 10 per scope *(higher total capacity)* | Isolated (`pair_not_accessible_in_scope` across scopes) | Strong — ad-hoc worker runs cannot touch long-lived project pairs | **Recommended default** for same-engine orchestration and long-lived setups. |
| **Separate `--scope` + `--allow-pairs <ids>`** | 10 per scope | Selective — only explicitly allowlisted pairs are shared | Strong — default isolated, opt-in sharing | Best when another engine occasionally needs access to 1–2 vetted long-lived pairs. |
| **Single shared `--scope`** | 10 total shared by all hosts | Full — every host sees every pair and task | Weak — higher risk of hitting `pair_limit_reached` or posting to the wrong chat | Use only when Engine A frequently creates dynamic pairs that Engine B must immediately consume. |

### 5.3 Standard 4-Step Queued Fan-Out Workflow

1. **Pre-allocate or reuse `pair_id`s before fanning out (coordinator only)**
   `gemini_pair_init` stays `pending` whenever any Gemini task is running, and parallel workers racing `gemini_pair_init` contend on the same `Gemini.app` UI. Before spawning concurrent workers, inspect `gemini_pairs` and sequentially create (or assign from a fixed role pool such as `pool-arch`, `pool-sec`, `pool-perf`) one `pair_id` per track:
   ```json
   {
     "tool": "gemini_pair_init",
     "arguments": {
       "pair_id": "pool-arch",
       "title": "Review Pool - Architecture",
       "workspace": "/abs/path/to/repo"
     }
   }
   ```
2. **Submit non-blocking concurrently (`wait: false`)**
   Each worker (or the single fan-out agent) calls `gemini_send` with `wait: false` and a unique `idempotency_key` on its assigned `pair_id`, receiving a durable `taskId` (`status: "queued"`) immediately:
   ```json
   {
     "tool": "gemini_send",
     "arguments": {
       "pair_id": "pool-arch",
       "idempotency_key": "pr42-arch-v1",
       "wait": false,
       "max_task_minutes": 30,
       "message": "Review /abs/path/to/repo/src for module boundary and circular dependency issues."
     }
   }
   ```
3. **Wait in bounded chunks until `completed: true` (never resend)**
   Loop `gemini_wait` with the exact `taskId`. Because queued tasks wait behind earlier tasks in the FIFO queue, seeing `completed: false` on a 180–300 s wait chunk is normal:
   ```json
   {
     "tool": "gemini_wait",
     "arguments": {
       "task_id": "<taskId>",
       "timeout_seconds": 240,
       "return_on_attention": true
     }
   }
   ```
   - `completed: false` (`queued` / `running`) → call `gemini_wait` again with the **same** `task_id`. **Never** re-call `gemini_send`.
   - `status: "needs_attention"` → notify the user to confirm the card in `Gemini.app`, then resume `gemini_wait` with the same `task_id`.
   - `completed: true` (`status: "sent"`) → consume the reply (or re-fetch anytime via `gemini_read(task_id="<taskId>")`).
4. **Manage the 10-pair-per-scope quota**
   Prefer reusing 3–4 fixed role pairs per scope. For temporary one-off pairs, reclaim quota after completion without deleting Gemini chat history:
   ```bash
   gemini-task-bridge pair remove <pair_id>
   ```

### 5.4 Common Pitfalls & Guardrails

- **Keep `Gemini.app` open in the background:** Leave the main window open, but keep OS focus in your IDE, terminal, or orchestrator. Clicking or focusing `Gemini.app` during automation triggers foreground protection (`gemini_in_use` on `gemini_pair_init`/image jobs, or deferred task dispatch).
- **Do not create pairs across isolated scopes:** If your coordinator runs under `--scope antigravity` and workers run under `--scope orca`, the coordinator's newly created pairs will not be visible to those workers. Keep coordinator and workers on the same engine/scope, or bind workers to pre-created `--allow-pairs`.
- **Resume pending `gemini_pair_init` with identical arguments:** If `gemini_pair_init` returns `completed: false` with a `requestId`, repeat the call with the exact same parameters (`title`, `idempotency_key`) instead of inventing a new title.
- **Bookmark workspaces once & pass absolute paths:** Always use absolute paths in prompts and `workspace`; on `workspace_not_bookmarked_in_gemini`, add the folder once in `Gemini.app` (**Folders → Add new folder...**) and retry.
