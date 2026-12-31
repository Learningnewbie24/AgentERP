# AgentERP

AgentERP is a local CLI assistant for **Odoo Community 20** powered by **Ollama**, **LangGraph**, **MCP**, and **PostgreSQL**. It discovers **67 explicit Odoo 20 tools** (39 read + 28 safe/draft-only write) across 11 domains, keeps conversation history and approval waits in PostgreSQL, pauses every write behind a human approval card bound to the exact arguments, and calls Odoo over a loopback-only, bearer-authenticated MCP server. **Status: single-user MVP, not for shared use.** The FastAPI service under `src/agent_erp/api/` is **experimental and unsupported**.

## What It Can and Cannot Do

**Can do:**
- Read records across `calendar`, `contacts`, `expenses`, `hr`, `inventory`, `invoicing`, `manufacturing`, `projects`, `purchasing`, `recruitment`, and `sales`.
- Create or update draft/safe records (`create_*`, `update_*`, including explicit optional field clearing with `""`) after explicit human approval (`yes`).
- Persist conversations, approval requests, single-use MCP token records, and LangGraph checkpoints in PostgreSQL.
- Pause writes with argument provenance, warnings, resolved record names, product names on order lines, and `old -> new` / `old -> (empty)` diffs.

**Cannot do:**
- Delete records, confirm sales/purchase/manufacturing orders, post invoices or payments, reconcile payments, or transmit orders to vendors.
- Run safely as a multi-user or network-exposed service (MCP refuses non-loopback hosts).
- Auto-retry writes whose outcome is `UNKNOWN` (timeouts, dropped connections after send, or verification mismatches require checking Odoo first).

## Architecture

```text
CLI (agent_erp.cli)
  -> ConversationalAgent (Ollama + LangGraph checkpoints in PostgreSQL)
  -> Human Approval Card (HS256 approval_token issued in memory on "yes")
  -> MCP Server (127.0.0.1:8765/mcp, Bearer secret + durable single-use token ledger)
  -> Odoo Community 20 (JSON-2 API, 67 explicit tools)
```

See [docs/architecture.md](docs/architecture.md) for the full tool catalog, migrations, and Odoo 20 schema notes.

## Quick Start

**Prerequisites:** Python 3.12+, PostgreSQL, Odoo Community 20 (JSON-2 API), and Ollama with a local model (e.g. `qwen3.5:4b`).

1. **Install** *(verified in `.venv`)*:
   ```powershell
   py -3.12 -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -e ".[dev]"
   ```
2. **Configure `.env`** *(copy step verified; generate fresh secrets)*:
   ```powershell
   Copy-Item .env.example .env
   .\.venv\Scripts\python.exe -c "import secrets; print('AGENTERP_MCP_SIGNING_KEY=' + secrets.token_hex(32)); print('AGENTERP_MCP_AUTH_SECRET=' + secrets.token_hex(32))"
   ```
   Set `AGENTERP_DATABASE_URL`, `ODOO_URL`, `ODOO_API_KEY`, `ODOO_DATABASE`, `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `AGENTERP_MCP_SIGNING_KEY`, `AGENTERP_MCP_AUTH_SECRET`, and `AGENTERP_USE_MCP=true` in `.env`.
3. **Create DB & run migrations** *(`alembic upgrade head` verified through `20261231_004` on local PostgreSQL)*:
   ```powershell
   createdb -U postgres -h 127.0.0.1 agent_erp
   .\.venv\Scripts\python.exe -m alembic upgrade head
   ```
4. **Install optional Odoo addon** *(not yet installed on local Odoo 20; concurrent DB test still pending)*:
   Copy `odoo_addons/agent_erp_idempotency/` into your Odoo addons path and install it to enforce unique `x_agent_erp_operation_key` values on `purchase.order` via Odoo 20 `models.Constraint`.
5. **Create a limited Odoo user:**
   Do **not** use the Odoo admin account. Create a dedicated Odoo user granted only read/create/write access needed for the apps you use (no delete, no accounting posting, no admin rights) and put its API key in `ODOO_API_KEY`.
6. **Start MCP server** *(Terminal 1; live HTTP 401/200 + 67 tools + Odoo read verified)*:
   ```powershell
   .\.venv\Scripts\python.exe -m agent_erp.mcp.server
   ```
7. **Start CLI in MCP mode** *(Terminal 2; requires `AGENTERP_MCP_AUTH_SECRET` in `.env`)*:
   ```powershell
   .\.venv\Scripts\python.exe -m agent_erp.cli agent --via-mcp
   ```

Useful offline CLI commands *(verified)*:
```powershell
.\.venv\Scripts\python.exe -m agent_erp.cli tools list --domain purchasing
.\.venv\Scripts\python.exe -m agent_erp.cli diagnostics
```

## Example Session *(illustrative)*

```text
You> remove the phone number from contact 5
  ⚙ Calling get_contact({"contact_id": 5})
  ✓ get_contact finished in 0.42s (ok)

┌──────────────────────────────────────────────────────────────────┐
│ APPROVAL REQUIRED — Update contact                               │
├──────────────────────────────────────────────────────────────────┤
│ Tool      : update_contact                                       │
│ Execution : 1f6881eb-...                                         │
│ Approval  : 8fa09a1e-...                                         │
├──────────────────────────────────────────────────────────────────┤
│ Field      | Proposed value                                      │
│ Contact id | 5 (Acme Corp)                                       │
│            | [tool result (get_contact #5)]                      │
│ Phone      | 555-0100 -> (empty)                                 │
├──────────────────────────────────────────────────────────────────┤
│ Draft / safe write only — will not confirm, post, or send.       │
└──────────────────────────────────────────────────────────────────┘
Approve this exact write? [yes/no]: yes
AgentERP> Done — `update_contact` updated (ID 5, Acme Corp).
```

## Safety

**Enforced in code:**
- Loopback-only MCP binding (`127.0.0.1`, `::1`, `localhost`) and mandatory `Authorization: Bearer <AGENTERP_MCP_AUTH_SECRET>` on every HTTP request (reads and writes).
- Every write requires human approval, a short-lived HS256 `approval_token` bound to exact canonical arguments/tool/version, and a durable single-use `operation_key` insert into `mcp_used_tokens` **before** calling Odoo.
- Approval tokens are never written to LangGraph checkpoints (`agent_checkpoints` / `agent_checkpoint_writes`).
- Approval card IDs resolve by `(record_type, id)` (never ID alone), wrap long values without truncation, strip ANSI/control characters, label provenance, and warn on suspicious retrieved text.
- Precondition rechecks void stale updates (draft-state change or concurrent field edit) and PO drafts (stock threshold recovered or vendor list price changed).
- Timeouts, post-send disconnects, and verification mismatches surface as structured `UNKNOWN` outcomes and are never auto-retried.
- `user_request` injection regex blocks writes; retrieved-record matches warn on the approval card.

**Known limitations:**
- Single shared `ODOO_API_KEY` inside the MCP server; no per-user login, RBAC, or multi-tenant isolation.
- Prompt-injection safety relies on human review of the approval card — the local LLM can still be tricked into proposing a bad draft.
- `update_*` tools clear optional fields cleanly only where Odoo accepts `""`/`False`; live Odoo 20 write and addon concurrency tests are not yet run in CI.
- FastAPI (`src/agent_erp/api/`) is experimental and unsupported.

## Configuration

| Variable | Default | Purpose |
|---|---|---|
| `ODOO_URL`, `ODOO_API_KEY`, `ODOO_DATABASE` | required | Odoo 20 JSON-2 endpoint, limited user API key, DB name |
| `OLLAMA_BASE_URL`, `OLLAMA_MODEL`, `OLLAMA_NUM_CTX` | required / `8192` | Local Ollama endpoint, model tag, context length |
| `AGENTERP_DATABASE_URL` | required | PostgreSQL SQLAlchemy URL |
| `AGENTERP_MCP_HOST`, `AGENTERP_MCP_PORT`, `AGENTERP_MCP_URL` | `127.0.0.1:8765/mcp` | Loopback-only MCP listen address and URL |
| `AGENTERP_MCP_SIGNING_KEY` | required | HS256 secret signing/verifying write `approval_token`s |
| `AGENTERP_MCP_AUTH_SECRET` | required for MCP | Bearer secret required on every MCP HTTP request |
| `AGENTERP_USE_MCP` | `false` | Set `true` to default CLI to MCP mode |
| `AGENTERP_USER_ID`, `AGENTERP_APPROVER_ID` | `cli-user` / `cli-approver` | Local CLI actor IDs |
| `AGENTERP_API_*` | `127.0.0.1:8776` | Experimental, unsupported FastAPI settings |

See [.env.example](.env.example) for the full template.

## Tests & Quality Checks

Verified in this repo:
```powershell
.\scripts\quality_check.ps1
```
Runs `pip check`, `ruff check .`, `ruff format --check .`, `mypy src/agent_erp scripts`, and `pytest -v` (**104 passed, 18 subtests passed**).

## Troubleshooting

- **MCP refuses to start:** Set both `AGENTERP_MCP_SIGNING_KEY` and `AGENTERP_MCP_AUTH_SECRET`, and set `AGENTERP_MCP_HOST` to `127.0.0.1`, `::1`, or `localhost`.
- **HTTP 401 from MCP server:** Ensure `AGENTERP_MCP_AUTH_SECRET` matches in both the MCP server and CLI environments.
- **Database table missing:** Run `alembic upgrade head` (make sure the PostgreSQL database itself exists first).
- **Write outcome is `UNKNOWN`:** Do **not** retry blindly. Inspect Odoo for the record first; the single-use `operation_key` blocks replaying the same token.
- **Approval voided before write:** A tracked field, draft state, stock threshold, or vendor list price changed after approval. Re-read the record and start a new approval.

## License

No license file has been added yet; all rights are reserved until one is chosen.
