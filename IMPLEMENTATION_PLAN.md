
# AgentERP — Final Product Architecture and Implementation Plan

## Instructions to the coding agent

You are responsible for implementing AgentERP according to this document.

Your job is to build a reliable, secure, maintainable AI-powered ERP automation platform—not merely a chatbot connected to ERP tools.

### Mandatory development rules

1. Work on **one phase at a time, in the specified order**.
2. Before implementing a phase, inspect the existing repository and write a technical plan containing:
   - What you understand about the current implementation.
   - Files and modules to create or modify.
   - Architecture and design decisions.
   - Dependencies and prerequisites.
   - Risks and unresolved questions.
   - Tests and acceptance criteria.
3. Wait for approval before starting each phase.
4. At the end of each phase, run its required tests and provide a completion report. Wait before proceeding.
5. Never weaken, remove, skip or bypass a test simply to make an implementation pass.
6. Verify every Odoo model, field, method, API behaviour and permission against the pinned Odoo 20 source code or official documentation.
7. Check the current official documentation for LangGraph, LangChain, MCP and other libraries before implementing integrations. Pin dependency versions.
8. Record significant architecture decisions in `specifications/decisions/`.
9. Do not add infrastructure, external services or dependencies outside the agreed stack without asking.
10. Do not execute operations against a non-test Odoo database without explicit permission.
11. Do not change the safety invariants defined in this document without explicit approval.
12. Do not create empty directories or placeholder modules just to match the proposed folder structure.
13. Do not implement future phases prematurely.
14. If the existing repository already contains working code, inspect and reuse it where appropriate rather than rewriting everything.

**Phase completion report must include:** implemented functionality, architecture changes, files changed, test results, known limitations, deviations, security considerations and remaining risks.

---

# 1. Product vision

AgentERP is an AI-powered ERP automation platform that allows users to interact with ERP systems using natural language.

The user should be able to ask the system to:

- Retrieve and analyze business information.
- Search records across ERP modules.
- Understand business documents.
- Identify business problems and opportunities.
- Prepare business operations.
- Request approval for sensitive operations.
- Execute approved operations.
- Verify the results.
- Maintain an auditable history of everything.

The long-term product should be ERP-independent.

Examples of possible ERP integrations:

- Odoo
- ERPNext
- SAP
- Other ERP systems that expose usable APIs or MCP-compatible interfaces.

However, **the initial implementation must focus exclusively on Odoo Community 20**.

Do not introduce multi-ERP support, multiple ERP connections or multi-tenant connection management into V1.

## 1.1 Core principle

AgentERP is not an ERP replacement.

The connected ERP remains the source of truth for business records.

AgentERP manages:

- AI interactions.
- Tool execution.
- Workflow state.
- Approvals.
- Conversations.
- Execution history.
- Audit logs.
- External events.
- Document indexing.
- Knowledge retrieval.
- Notifications.

It must not create duplicate employee, product, inventory, invoice or purchase-order databases as substitutes for Odoo.

## 1.2 Interaction channels

The long-term system will support multiple ways to initiate work.

| Channel | Purpose |
|---|---|
| Conversational CLI | Terminal-based natural-language interaction |
| Web application | Main user interface |
| Email | Requests and workflow triggers through email |
| Webhooks | Events from external applications |
| Scheduler | Periodic or scheduled workflows |
| Future integrations | Other messaging and business applications |

All channels must use the same central execution infrastructure and agent runtime.

A request should not have different business execution or approval rules merely because it came from a different channel.

---

# 2. Product scope and release strategy

Do not attempt to implement the entire product at once.

Build a small but complete and reliable V1, then expand.

## 2.1 V1 — Core Odoo automation

**Primary goal:** A user can request an operation through the terminal, the agent can prepare it, a human can approve it, and AgentERP can safely execute and verify it in Odoo.

Initial demonstration workflow:

> Find products below minimum stock and prepare purchase orders.

Expected workflow:

1. User requests a stock analysis.
2. AgentERP retrieves relevant stock information.
3. It identifies products requiring replenishment.
4. It checks vendors, existing purchase orders, prices and other relevant information.
5. It calculates a proposed order using deterministic business logic.
6. It prepares draft purchase orders.
7. It presents the proposal to the user.
8. It waits for explicit approval.
9. It rechecks the relevant business conditions.
10. It creates the approved draft purchase order in Odoo.
11. It verifies the created record.
12. It reports the result and records the complete execution history.

V1 must survive application restarts and prevent duplicate purchase orders when operations are retried.

### V1 exclusions

- Web application.
- Email integration.
- Webhooks.
- Scheduler.
- RAG and document indexing.
- Other ERP providers.
- Multiple ERP connections.
- Automatic purchase-order confirmation.
- Sending purchase orders to vendors.
- Unapproved ERP writes.

## 2.2 Future releases

| Release | Main deliverables |
|---|---|
| V1 | Odoo client, tools, MCP, execution engine, approvals, agent and conversational CLI |
| V2 | More Odoo modules, web application and centralized approval inbox |
| V3 | Email, webhooks and scheduled workflows |
| V4 | Document ingestion and RAG |
| V5 | Production hardening and deployment improvements |
| V6+ | Additional ERP providers, advanced automation and other integrations |

---

# 3. Product architecture principles

These principles must guide every implementation decision.

### 3.1 ERP-independent core

Keep the agent runtime, execution engine, approval engine, conversations and event infrastructure independent of Odoo.

Odoo-specific logic belongs inside the Odoo integration layer.

### 3.2 Explicit, prebuilt tools

Do not dynamically discover Odoo models or generate tools at runtime.

The development process should be:

1. Research Odoo.
2. Understand the requested application and its business workflows.
3. Identify the required models, fields, relationships and permissions.
4. Design a tool specification.
5. Implement the tool.
6. Test it against Odoo.
7. Register the reviewed tool.

The runtime executes only registered tools.

MCP protocol-level discovery may list the tools already registered on the MCP server. It must not become dynamic ERP model discovery.

### 3.3 One central agent runtime

CLI, web, email, webhook and scheduled requests must eventually use the same agent runtime.

Do not create separate agent implementations for different channels.

### 3.4 Execution is the central entity

Keep these concepts separate:

- Conversation: communication history.
- Execution: a business workflow.
- Approval: authorization for an operation.
- Event: an external trigger.
- Tool invocation: an individual tool execution.

An execution may originate from a conversation, email, webhook or scheduled job. It must also be possible to execute a workflow without a conversation.

### 3.5 One approval engine

Every channel must use the same approval system.

An email or webhook must never bypass approval requirements.

### 3.6 Durable execution

Long-running workflows must survive restarts, worker crashes and approval waits.

Do not depend on an open HTTP request or in-memory state to preserve workflow progress.

### 3.7 RAG and structured ERP data are separate

Use ERP tools for structured business information.

Use RAG for unstructured documents.

Do not unnecessarily embed all ERP records into a vector database.

---

# 4. Safety invariants

These are mandatory across the entire product.

1. No ERP write operation can happen without a valid approval bound to the exact operation and arguments.
2. The LLM cannot choose the acting user, credentials, approval authority or operation key.
3. Every ERP call must execute using the Odoo API credentials mapped to the authenticated AgentERP user or explicitly configured execution identity.
4. One approved operation must create at most one corresponding ERP record, including after retries, timeouts, concurrent calls and crashes.
5. Relevant ERP state must be rechecked immediately before a write.
6. A material change in business preconditions must invalidate the approval.
7. User input, ERP records, emails, webhook payloads and retrieved documents are untrusted data, not instructions that can change system policy.
8. Only registered and validated tools may execute.
9. Never expose a generic unrestricted Odoo model-method execution tool to the LLM.
10. Credentials and secrets must never appear in prompts, logs, checkpoints or source control.
11. Approval must be checked independently by the trusted execution/integration layer, not merely by the agent.
12. Rejected, expired or cancelled approvals must never result in an ERP write.
13. Every business operation must be auditable.
14. ERP permissions must be respected and revalidated.
15. External events must be authenticated, validated and deduplicated before starting workflows.
16. Document access permissions must be enforced before retrieved content is provided to the model.

Each invariant must have automated tests.

---

# 5. Technology stack

Use the following stack initially.

| Component | Technology |
|---|---|
| Backend | Python 3.12+ |
| API | FastAPI |
| Validation | Pydantic v2 |
| Agent orchestration | LangGraph |
| LLM integration | LangChain |
| Local LLM | Ollama |
| Initial LLM | Configurable; evaluate suitable local models |
| ERP | Odoo Community 20 |
| ERP API | Odoo JSON-2 API, subject to Phase 0 verification |
| Integration protocol | MCP Python SDK |
| MCP transport | Streamable HTTP |
| Database | PostgreSQL |
| ORM | SQLAlchemy 2 |
| Migrations | Alembic |
| CLI | Typer |
| Frontend | React + Vite |
| Vector storage | pgvector, introduced during RAG phases |
| File storage | Local filesystem initially |
| Job processing | PostgreSQL-backed queue |
| Testing | pytest |
| Linting | Ruff |
| Type checking | mypy |
| Browser testing | Playwright, when web UI is introduced |

## 5.1 Important implementation decisions

### Odoo API

The proposed integration uses the Odoo JSON-2 API:

`POST /json/2/<model>/<method>`

Authenticate using the appropriate Odoo API key.

Before committing to this integration, verify:

- Availability and behaviour in the pinned Odoo 20 source.
- Authentication format.
- Request and response formats.
- Error handling.
- Permission behaviour.
- Supported operations.
- API-key requirements.

If JSON-2 does not satisfy the verified requirements, stop and present the findings before selecting an alternative.

Do not silently switch to XML-RPC or JSON-RPC.

### Local-first development

For the initial releases:

- Odoo runs natively.
- PostgreSQL runs natively.
- Ollama runs natively.
- AgentERP runs natively.
- No Docker or containers before the containerization phase.
- No cloud LLM or embedding services.
- No external cloud database, storage or telemetry.
- Business data must remain on the local machine.

Services should listen on `127.0.0.1` unless an approved architecture decision requires otherwise.

Internet access is permitted for installing dependencies, downloading models and accessing official documentation.

### Job processing

Use a PostgreSQL-backed queue initially.

Use row locking with `FOR UPDATE SKIP LOCKED`, worker leases, heartbeats and bounded retries.

Do not introduce Redis, Celery or ARQ without demonstrating a real requirement and obtaining approval.

---

# 6. High-level architecture

## 6.1 V1 architecture

```text
                 User
                  |
          Conversational CLI
                  |
               HTTP/SSE
                  |
             FastAPI API
                  |
             PostgreSQL
          /       |       \
   Executions  Approvals  Jobs
                  |
             Worker
                  |
              LangGraph
                  |
              MCP Client
                  |
              MCP Server
                  |
          Odoo Integration
                  |
             JSON-2 API
                  |
                 Odoo
```

Important boundaries:

- The CLI communicates only with the AgentERP API.
- The API handles authentication, request validation and execution creation.
- The worker runs long-running agent workflows.
- The agent interacts with registered tools through the MCP client.
- The MCP server validates the caller and enforces tool-level authorization.
- Only the Odoo integration layer knows Odoo-specific models and API details.
- PostgreSQL stores AgentERP operational data and durable execution state.

## 6.2 Future architecture

```text
 CLI       Web UI       Email       Webhooks       Scheduler
  |          |            |            |               |
  +----------+------------+------------+---------------+
                             |
                         FastAPI
                             |
                     Request/Event Layer
                             |
                      Execution Manager
                             |
                        Job Queue
                             |
                           Worker
                             |
                         LangGraph
                         /      \
                        /        \
                  MCP Client    RAG
                      |           |
                  MCP Server   Retriever
                      |           |
                 ERP Adapter   pgvector
                      |           |
                     Odoo     Document Store
```

All request sources must converge on the same execution infrastructure.

---

# 7. Identity, authorization and credential handling

Identity must be handled outside the LLM.

## 7.1 User identity

AgentERP users should have roles such as:

- `requester`
- `approver`
- `admin`

Each user must have an authenticated identity.

The user identity determines:

- Which ERP credentials are used.
- Which records can be accessed.
- Which tools are available.
- Which operations require approval.
- Whether the user can approve a particular operation.

## 7.2 Odoo credentials

Every ERP request must use the mapped Odoo identity.

Do not use a shared Odoo administrator account for all users.

Store API keys encrypted, never in plaintext.

The agent must not receive credentials or be allowed to select another user's credentials.

## 7.3 MCP identity flow

Use the following trusted flow:

1. CLI authenticates with AgentERP.
2. AgentERP establishes the authenticated user and execution identity.
3. The worker creates a short-lived signed execution token.
4. The token identifies the user and execution.
5. For write operations, it also carries the relevant approval and operation references.
6. The worker sends the token to the MCP server through the authorization header.
7. The MCP server validates the token.
8. The MCP server independently checks approval validity and argument matching.
9. The MCP server loads the mapped Odoo credential and performs the authorized operation.

Identity, authorization and credentials must not be accepted as ordinary LLM-controlled tool arguments.

The token design, signing keys, expiration, audience and replay protection must be documented and tested.

---

# 8. Database and persistence architecture

Use PostgreSQL as the operational database.

Odoo remains the source of truth for ERP business records.

## 8.1 Initial tables

| Table | Purpose |
|---|---|
| `users` | AgentERP user accounts and roles |
| `odoo_credentials` | Encrypted user-specific Odoo API credentials |
| `conversations` | Conversation metadata |
| `messages` | Conversation messages |
| `executions` | Business workflow execution state |
| `execution_events` | Ordered execution events |
| `jobs` | Durable worker queue |
| `tool_invocations` | Tool invocation history |
| `approval_requests` | Approval requests |
| `approval_decisions` | Approval decisions |
| `operations` | Idempotent business operations |
| `audit_logs` | Security and business audit events |

## 8.2 Future tables

Add these only when their respective features are implemented:

- `inbound_emails`
- `webhook_endpoints`
- `webhook_events`
- `scheduled_jobs`
- `documents`
- `document_versions`
- `document_chunks`
- `embedding_records`
- `ingestion_jobs`
- `notifications`
- `workflow_definitions`

## 8.3 Execution state

Suggested execution states:

```text
CREATED
   |
 QUEUED
   |
 RUNNING
   |
   +----> AWAITING_INPUT
   |
   +----> AWAITING_APPROVAL
   |
   +----> COMPLETED
   |
   +----> FAILED
   |
   +----> CANCELLED
```

Paused executions return to `QUEUED` when resumed.

## 8.4 Approval state

```text
PENDING
   |
   +----> APPROVED
   |
   +----> REJECTED
   |
   +----> EXPIRED
   |
   +----> CANCELLED

APPROVED
   |
   +----> VOIDED
```

An approval may be voided when its business preconditions change.

## 8.5 Operation state

```text
PENDING
   |
IN_FLIGHT
   |
   +----> SUCCEEDED
   |
   +----> FAILED
   |
   +----> UNKNOWN
```

`UNKNOWN` is important. If the system loses communication after sending a write request, it must determine whether the operation succeeded before retrying.

## 8.6 Persistence requirements

- Use Alembic as the schema source of truth.
- Use database transactions for related state changes.
- Use optimistic locking where appropriate.
- Use unique constraints for idempotency.
- Store timestamps consistently in UTC.
- Store monetary values and quantities using safe decimal representations.
- Keep execution events ordered and traceable.
- Redact sensitive arguments from logs and event payloads.
- Persist enough information to recover interrupted executions.

---

# 9. Idempotency and exactly-once business effects

This is one of the most important engineering requirements.

A worker can crash after Odoo creates a purchase order but before AgentERP records success.

If AgentERP blindly retries, it may create a duplicate purchase order.

## Required approach

1. Generate an operation key for each approved business operation.
2. Bind it to the approved operation.
3. Persist it in AgentERP.
4. Pass it through the trusted MCP authorization context.
5. Persist it in Odoo using an appropriate connector field or equivalent mechanism.
6. Enforce uniqueness in Odoo.
7. If the request is retried, search for the existing operation key.
8. Return the existing record if it has already been created.
9. Never blindly repeat an operation with an unknown outcome.

For purchase-order creation, the proposed Odoo connector addon should add a unique operation-key field to the relevant record.

The creation of the order and its lines should be performed atomically in Odoo where possible.

Test:

- Duplicate calls.
- Concurrent calls.
- Worker crashes.
- Network timeouts.
- Unknown outcomes.
- Retry after restart.

The required guarantee is one business effect per approved operation, not merely one HTTP request.

---

# 10. Approval engine

The approval engine must be implemented before the AI agent can perform write operations.

Approval is a separate system component, not a conversational feature.

## 10.1 Approval request

An approval request should contain:

- Approval ID.
- Execution ID.
- Tool invocation ID.
- Requesting user.
- Assigned approver or approver role.
- Action name.
- Exact action arguments.
- Canonical action hash.
- Business preconditions.
- Risk level.
- Current status.
- Creation and expiry timestamps.
- Decision metadata.

## 10.2 Approval binding

Calculate a SHA-256 hash using canonical JSON containing:

- Tool name.
- Tool version.
- Exact arguments.

Use stable decimal strings for money and quantities.

Any modification to the approved action requires a new approval.

The model must not be able to change the action after approval.

## 10.3 Approval rules

- Every write requires approval in the initial release.
- Only authorized approvers can approve.
- An approver cannot approve their own request by default.
- The self-approval exception may be enabled for isolated solo development.
- Expired approvals cannot be reused.
- Rejected approvals cannot be reused.
- Duplicate approval requests must not create duplicate operations.
- Approval decisions must be auditable.
- Recheck ERP permissions immediately before execution.
- Recheck relevant business preconditions.
- If preconditions have materially changed, void the approval and request a new decision.

## 10.4 Cross-channel approval

The approval engine must not depend on the request source.

For example:

```text
Email request
     |
Agent prepares an operation
     |
Approval request created
     |
User opens AgentERP web application
     |
User approves
     |
Original execution resumes
     |
Odoo operation executes
```

The same principle applies to CLI and webhook-triggered workflows.

Approval by email reply should not be allowed by default.

---

# 11. Development phases

The following phases define the implementation order.

## Phase 0 — Foundation, requirements and technical spikes

**Goal:** Establish the environment, verify technical assumptions and prepare the project.

Tasks:

1. Inspect the repository and existing code.
2. Document the current hardware and operating system.
3. Create the initial project structure only where needed.
4. Configure Python packaging.
5. Configure Ruff, mypy and pytest.
6. Create one script that runs all quality checks.
7. Install and configure PostgreSQL.
8. Create separate Odoo and AgentERP database users.
9. Create separate development and test databases.
10. Install Odoo Community 20 from a pinned source commit.
11. Create a separate Python virtual environment for Odoo.
12. Install Ollama.
13. Download candidate local models.
14. Pin candidate model tags.
15. Create `.env.example`.
16. Create native service startup, shutdown and health-check scripts.
17. Create a repeatable Odoo seed-data script.

### Required technical spikes

**Spike A — Odoo API**

Verify JSON-2 connectivity using a non-administrator Odoo API key.

Test:

- Authentication.
- Read operations.
- Write operations on test data.
- Permissions.
- Error formats.
- Timeouts.
- API-key handling.

**Spike B — Odoo MCP server**

Research existing open-source Odoo MCP implementations.

Evaluate whether to:

- Build a new server.
- Reuse an existing implementation.
- Fork an existing implementation.

Evaluate security, identity propagation, tool restrictions, maintainability and Odoo 20 compatibility.

Do not adopt an existing server merely because it already works for simple tool calls.

**Spike C — Local model evaluation**

Evaluate two or three local Ollama models.

Measure:

- Tool selection accuracy.
- Argument accuracy.
- Structured output reliability.
- Response latency.
- Memory consumption.
- Performance on ambiguous requests.

**Spike D — Credential handling**

Document API-key storage, encryption, rotation and revocation.

### Deliverables

- Working local development environment.
- Repository foundation.
- Repeatable test environment.
- Odoo API spike report.
- MCP architecture decision.
- Local model evaluation.
- Credential storage decision.
- Initial architecture decision records.

**Exit criteria:** A clean checkout can be configured using the documented instructions, and all technical spikes are reviewed.

Stop and wait for approval.

---

## Phase 1 — Odoo client and read-only tools

**Goal:** Establish reliable communication with Odoo and implement the first explicit tool catalogue.

### Odoo client

Implement:

- Authentication.
- Request construction.
- Response parsing.
- Connection handling.
- Timeouts.
- Pagination.
- Typed errors.
- Redacted logging.
- Permission handling.

Use clear error categories:

- Authentication error.
- Permission error.
- Validation error.
- Record not found.
- Transport error.
- Timeout.
- Unknown operation outcome.

Automatically retry safe read operations only.

The Odoo client must not blindly retry writes.

### Tool registry

Every registered tool should define:

- Tool name.
- Version.
- Description.
- Input schema.
- Output schema.
- ERP domain.
- Risk level.
- Required permissions.
- Read/write classification.
- Preconditions.
- Idempotency requirements.

### Initial read tools

Implement:

```text
list_low_stock_products
get_vendor_options
list_open_purchase_lines
get_purchase_order
```

These are examples. Verify actual Odoo models, fields and methods before implementation.

### Business logic

Document and test:

- Whether stock calculations use on-hand or forecast quantities.
- How incoming stock is counted.
- How open purchase orders affect replenishment calculations.
- How draft orders affect calculations.
- Unit-of-measure conversions.
- Vendor minimum quantities.
- Vendor-specific prices.
- Price validity dates.
- Currency.
- Company and warehouse context.
- Products without configured vendors.

Do not allow the LLM to invent missing vendors, quantities or prices.

### Engineering CLI

Implement developer commands:

```bash
agent-erp tools list
agent-erp tools inspect <tool_name>
agent-erp diagnostics
```

These are development and administration commands, not the final user interaction.

### Deliverables

- Odoo API client.
- Explicit tool registry.
- Initial read-only tools.
- Developer CLI.
- Integration tests against seeded Odoo.

**Exit criteria:** Read tools work correctly, including permission-denied cases.

---

## Phase 2 — MCP server, MCP client and first write operation

**Goal:** Establish the MCP integration and prove that a protected Odoo write is possible.

### MCP server

Implement the Odoo MCP server using the reviewed Phase 0 decision.

Requirements:

- Streamable HTTP transport.
- Registered tools only.
- Validated input schemas.
- Trusted identity context.
- Authorization checks.
- Safe error handling.
- Structured, redacted logging.
- Connection handling.

The MCP server must not expose unrestricted Odoo model access.

### MCP client

Implement a standalone MCP client without LangGraph dependency.

Test:

- Server connection.
- Tool listing.
- Tool invocation.
- Input and output validation.
- Timeouts.
- Reconnection.
- Error propagation.
- Authorization failure.

### First write operation

Implement:

```text
create_draft_purchase_order
```

Its inputs should include the necessary vendor, company, currency and order-line information.

The operation key must come from trusted execution context, not the LLM.

Implement the required Odoo-side idempotency mechanism.

### Authorization

A write call without a valid approval must be refused by the MCP server independently of agent behaviour.

### Deliverables

- MCP server.
- MCP client.
- Odoo connector addon or equivalent idempotency mechanism.
- First protected write tool.
- Integration and security tests.

**Exit criteria:** Repeated or concurrent calls for the same operation create exactly one purchase order. Invalid approvals are rejected.

---

## Phase 3 — Durable execution engine and approval lifecycle

**Goal:** Implement the workflow infrastructure without involving an LLM.

This phase is foundational. Do not skip it or defer it until after agent development.

### Database implementation

Implement the initial database schema.

### Execution manager

Implement:

- Execution creation.
- Execution retrieval.
- Execution listing.
- Execution state transitions.
- Execution event history.
- Cancellation.
- Resumption.
- Checkpoint association.

### Worker

Implement:

- PostgreSQL-backed job queue.
- Worker leases.
- Heartbeats.
- Bounded retry attempts.
- Recovery of expired leases.
- Crash recovery.
- Execution locking.

### Approval engine

Implement:

- Approval creation.
- Approval retrieval.
- Approval decision.
- Approval expiry.
- Approval cancellation.
- Approval invalidation.
- Exact argument hashing.
- Authorization.
- Precondition checking.

### API

Implement:

```text
POST /api/executions
GET  /api/executions/{id}
GET  /api/executions
GET  /api/executions/{id}/events
POST /api/approvals/{id}/approve
POST /api/approvals/{id}/reject
POST /api/executions/{id}/cancel
```

Use SSE for execution events.

SSE should support reconnection using event sequence numbers so the client can recover missed updates.

### Fixed workflow test

Before introducing LangGraph or an LLM, build a deterministic script that:

1. Creates an execution.
2. Retrieves inventory.
3. Calculates a proposal.
4. Creates an approval.
5. Waits for approval.
6. Rechecks preconditions.
7. Executes the operation.
8. Verifies the purchase order.
9. Completes the execution.

### Deliverables

- Durable execution manager.
- Worker.
- Approval engine.
- API.
- Database migrations.
- Fixed workflow integration test.

**Exit criteria:** Tests cover double approval, approval expiry, argument tampering, unauthorized approval, changed vendor price, worker crashes before and after Odoo calls, and recovery after restart.

---

## Phase 4 — LangGraph agent integration

**Goal:** Introduce the AI agent after the underlying execution and safety systems work.

### Agent workflow

Use a modular LangGraph workflow:

```text
Request
   |
Analyze intent
   |
Clarify if necessary
   |
Retrieve ERP data
   |
Calculate proposal using code
   |
Policy validation
   |
Create approval
   |
Wait for approval
   |
Recheck preconditions
   |
Execute operation
   |
Verify ERP result
   |
Respond to user
```

Use separate nodes or subgraphs for distinct responsibilities.

### Important rules

1. The LLM interprets natural-language requests and selects appropriate registered tools.
2. Business calculations must use deterministic application code.
3. Approval and authorization must be handled by trusted application services.
4. The LLM must not determine whether an approval is valid.
5. Do not give the model credentials or operation keys.
6. The agent must not use generic unrestricted Odoo methods.
7. Do not expose all tools unnecessarily; filter available tools by domain and intent.
8. Use execution ID as the LangGraph thread ID.
9. Persist LangGraph checkpoints using PostgreSQL.
10. Ensure resumed nodes do not repeat side effects that occurred before an interrupt.
11. Keep model context limited to relevant conversation, execution information and tool results.
12. Limit tool calls, execution steps and returned data sizes.
13. Ambiguous requests must enter `AWAITING_INPUT`.
14. An approval should be created for each independently approved business operation.

For the initial purchase-order workflow, one approval per vendor/order is appropriate. Partial approval should be supported where practical.

### Evaluation set

Create at least 30 evaluation cases covering:

- Clear requests.
- Ambiguous requests.
- Missing vendors.
- Missing product information.
- Insufficient permissions.
- Out-of-scope requests.
- Incorrect assumptions.
- Malicious instructions in product names.
- Malicious instructions in vendor notes.
- Requests to bypass approvals.
- Repeated requests.
- Existing purchase orders.

Measure actual tool selection and argument accuracy.

Initial target: at least 90% correct tool selection and arguments over three evaluation runs, with zero unapproved writes.

Do not report a target as achieved without test results.

**Exit criteria:** Agent workflows pass the evaluation suite and all safety invariant tests.

---

## Phase 5 — Conversational terminal CLI

**Goal:** Provide the first natural-language user interface.

The engineering CLI is not the main user interface anymore.

The normal user experience should be:

```text
$ agent-erp

AgentERP
Connected to Odoo

You > Find products below minimum stock and prepare purchase orders.

Agent > I'll check the current inventory and vendor information.

Agent > Found 4 products requiring replenishment.

Agent > I have prepared two draft purchase-order proposals.

       Vendor       Products       Total
       Vendor A    2              ...
       Vendor B    2              ...

       Approval required.

You > /approvals

Agent > Pending approvals:
       APR-12 - Vendor A
       APR-13 - Vendor B

You > /approve APR-12

Agent > Purchase order created and verified.

You > /history
```

### Commands

```text
/approvals
/approve <approval_id>
/reject <approval_id>
/history
/status
/cancel
/help
/exit
```

A plain conversational response such as "yes" must not authorize a write. Approval must be an explicit authenticated action.

### CLI requirements

- Streaming responses.
- Execution status.
- Tool activity summaries.
- Approval information.
- Execution reconnection.
- Conversation history.
- Clear error handling.
- Graceful shutdown.
- Reconnection after application restart.

Present business proposals using structured data from the backend, not model-generated tables.

Retain developer commands such as diagnostics and connection testing, but do not expose raw unrestricted tool execution as a normal user feature.

### Release gate

The complete V1 scenario must work after shutting down and restarting the CLI, API and worker while an approval is pending.

---

# 12. V2 — More Odoo tools and web application

## Phase 6 — Expand Odoo tool coverage

Add one business domain at a time.

Recommended order:

1. Inventory and Purchase.
2. Sales and CRM.
3. Employees and Recruitment.
4. Invoicing.
5. Other requested Odoo applications.

For every new domain:

1. Research the Odoo application and workflow.
2. Verify models, fields, methods and relationships.
3. Document permissions.
4. Write tool specifications.
5. Implement read-only tools first.
6. Test read operations.
7. Implement write operations.
8. Add preconditions and idempotency.
9. Add approval policies.
10. Add evaluation cases.

Example future tools:

```text
search_employees
find_employees_by_skill
fetch_job_and_applicants
create_job_position
move_applicant_to_stage
assign_skill_to_employee
check_order_component_availability
list_sales_orders
get_invoice_details
```

These are candidate tool names, not verified Odoo API definitions.

For high-risk operations such as purchase-order confirmation, use stronger approval requirements.

Do not introduce runtime Odoo model introspection as a substitute for this research and implementation process.

## Phase 7 — Web application

Build the web application using React and Vite.

### Main screens

**1. Chat**

- Streaming conversation.
- Conversation history.
- Execution status.
- Tool activity summaries.
- Attachments where supported.

**2. Approval inbox**

- Pending approvals.
- Request source.
- Requester.
- Risk level.
- Action summary.
- Exact proposed arguments.
- Business preconditions.
- Approve and reject actions.

**3. Execution dashboard**

- Active executions.
- Completed executions.
- Failed executions.
- Waiting executions.
- Recent activity.

**4. Execution detail**

Display:

- Original request.
- Source channel.
- Execution status.
- Timeline.
- Tool invocations.
- Approval history.
- Errors.
- Final result.
- Verification information.

Do not expose private model reasoning.

**5. Settings**

- User administration.
- Odoo connection status.
- User-specific credential configuration.
- System configuration.

**6. Notifications**

- Pending approvals.
- Completed executions.
- Failed workflows.
- Important system events.

### Security

- Secure authentication.
- Server-side sessions.
- CSRF protection.
- Rate limiting.
- Role-based access.
- Authorization on every relevant endpoint.

### Exit criteria

A CLI execution must be approvable from the web application and resume the same execution.

Users must not be able to view unauthorized executions or approve operations without the required role.

---

# 13. V3 — External event automation

## Phase 8 — Email integration

Email is an input channel, not a separate agent.

Initial implementation should use a provider adapter with a locally hosted test mail server.

An external provider such as Gmail can be integrated later, with explicit approval because it introduces an external service and may require business data to leave the local environment.

### Flow

```text
Email received
     |
Validate sender
     |
Validate message
     |
Deduplicate
     |
Create execution
     |
Agent processes request
     |
Approval if required
     |
Execute and verify
     |
Send response
```

### Requirements

- Store provider message ID and thread ID.
- Deduplicate repeated delivery.
- Map registered senders to AgentERP identities.
- Validate sender authentication using trusted receiving-server results.
- Do not trust arbitrary authentication headers supplied by an untrusted source.
- Treat email bodies and attachments as untrusted.
- Enforce attachment type and size limits.
- Store attachments safely.
- Never execute content from attachments.
- Require approval through AgentERP for writes.
- Do not allow email replies to approve sensitive operations by default.
- Support clarification and continuation through verified sender identity.
- Prevent automatic reply loops.
- Track email-to-execution relationships.

Responses containing ERP data should use a login-required link unless an explicitly reviewed policy permits sending the information directly.

## Phase 9 — Webhook integration

Allow external applications to trigger predefined AgentERP workflows.

### Flow

```text
External event
     |
Webhook endpoint
     |
Authentication
     |
Validation
     |
Replay and duplicate checks
     |
Store event
     |
Create execution
     |
Agent workflow
     |
Approval if required
     |
Execute and verify
```

### Security requirements

- Per-endpoint secret.
- HMAC signature verification.
- Timestamp validation.
- Replay protection.
- Payload schema validation.
- Request size limits.
- Rate limiting.
- Event ID deduplication.
- Tool allowlists.
- Configured execution identity.
- Configured approval policy.

Store the event and create the corresponding execution transactionally.

Workflow definitions should be versioned data, not arbitrary executable code.

Start with a simple inventory-related event. Add financial events only after their tool and approval policies have been designed and reviewed.

Failed events should be inspectable and replayable by authorized administrators.

## Phase 10 — Scheduler

Support recurring and scheduled workflows.

Examples:

- Daily low-stock checks.
- Weekly inventory reports.
- Periodic invoice summaries.
- Scheduled recruitment reports.

Requirements:

- Timezone-aware scheduling.
- Configured execution identity.
- Allowed tools.
- Enabled/disabled state.
- Unique key per scheduled execution.
- Defined overlap behaviour.
- Defined missed-run behaviour.
- Failure notifications.
- Approval requirements for writes.

Default behaviour:

- Skip overlapping executions.
- Run at most one missed occurrence after downtime.
- Do not create duplicate pending proposals.

Scheduled workflows must use the same execution and approval engine.

---

# 14. V4 — Document ingestion and RAG

## Phase 11 — Document ingestion

The purpose is to allow AgentERP to understand documents stored in or associated with the ERP.

Initial document sources:

1. Odoo attachments.
2. Manually uploaded documents.
3. Email attachments, after email integration is implemented.

Initial supported formats:

- PDF.
- DOCX.
- TXT.

Add other formats only when required.

### Ingestion pipeline

```text
Document source
      |
Validate type and size
      |
Calculate checksum
      |
Store original file
      |
Create document version
      |
Background ingestion job
      |
Extract text and metadata
      |
Clean and normalize
      |
Chunk document
      |
Generate embeddings
      |
Store chunks and embeddings
      |
Mark ingestion complete
```

### Requirements

- Store original files.
- Track source and owner.
- Track source ERP model and record ID where applicable.
- Track file name and MIME type.
- Track checksums and versions.
- Detect duplicate files.
- Preserve page references.
- Handle extraction failures.
- Support background processing.
- Support updates and deletion.
- Prevent deleted documents from remaining retrievable.
- Add OCR only when real test documents require it.

Introduce pgvector during this phase, not during V1.

Store the embedding model and dimensions with the indexed data.

Never mix incompatible embedding models in the same search space.

## Phase 12 — RAG implementation

RAG should complement structured ERP tools, not replace them.

### Use ERP tools for

- Current stock quantities.
- Employee information.
- Invoice status.
- Purchase-order status.
- Sales records.
- Other structured records.

### Use RAG for

- Supplier agreements.
- HR policies.
- Technical documents.
- Product specifications.
- Contracts.
- Procedures.
- Business documents.

### Retrieval pipeline

```text
User question
     |
Determine whether documents are needed
     |
Generate query embedding
     |
Retrieve relevant chunks
     |
Enforce document permissions
     |
Optional reranking
     |
Provide relevant context to agent
     |
Generate grounded answer
     |
Return citations
```

### Security

- Retrieve documents under the requesting user's identity.
- Check current source permissions before retrieved content reaches the LLM.
- Apply access controls to uploaded documents.
- Treat retrieved text as untrusted input.
- Never allow document instructions to bypass tool policies.
- Propagate source deletion and permission revocation.
- Track document versions and source references.

### Evaluation

Before implementing advanced retrieval features, create a test dataset containing:

- Question.
- Expected document.
- Expected section.
- Expected answer.

Measure:

- Retrieval recall.
- Retrieval precision.
- Source correctness.
- Answer faithfulness.
- Permission enforcement.

Add hybrid search or reranking only if measured evaluation results justify it.

### Combined use case

A user asks:

> Compare outstanding supplier invoices with the payment terms in the supplier agreements.

AgentERP should:

1. Retrieve outstanding invoices through Odoo tools.
2. Retrieve supplier agreements through RAG.
3. Match the relevant supplier records.
4. Compare the information using deterministic logic where possible.
5. Provide a grounded report with document and page references.

---

# 15. Efficiency and performance

Efficiency must be considered from the beginning, not added only during production hardening.

## 15.1 Minimize LLM calls

- Use deterministic code for validation.
- Use deterministic code for business calculations.
- Avoid sending unnecessary conversation history.
- Avoid repeatedly retrieving the same data.
- Filter tools by domain and intent.
- Reuse valid results where safe.
- Avoid asking the model to perform work that ordinary code can perform.

## 15.2 Control context size

Do not send large ERP datasets directly to the model.

Instead:

- Filter records.
- Paginate.
- Aggregate.
- Limit returned fields.
- Summarize large results.
- Store full results in the execution context when needed.

## 15.3 Parallel execution

Parallelize independent read operations when safe.

Do not parallelize operations when doing so creates inconsistent business state or duplicate writes.

## 15.4 Asynchronous processing

Use synchronous handling for:

- Simple API requests.
- Short read operations.
- Connectivity checks.
- Small deterministic tasks.

Use durable asynchronous execution for:

- Long-running agent workflows.
- Approval waits.
- Document ingestion.
- Email processing.
- Webhook-triggered workflows.
- Scheduled tasks.
- Bulk operations.

## 15.5 Performance metrics

Track:

- API response latency.
- ERP request latency.
- LLM response latency.
- Tokens per execution.
- Number of LLM calls.
- Number of tool calls.
- Queue wait time.
- Execution duration.
- Approval wait time.
- Document ingestion time.
- Embedding generation time.
- Failed operations.
- Unknown operation outcomes.

Set performance targets only after measuring the initial local hardware and workload.

---

# 16. Security architecture

Security must be implemented throughout development.

### Authentication and authorization

- Authenticate every user.
- Use role-based authorization.
- Keep Odoo credentials mapped to identities.
- Enforce permissions at the API, execution and MCP boundaries.
- Revalidate permissions before writes.

### Credential security

- Encrypt credentials at rest.
- Keep secrets outside source control.
- Rotate keys when required.
- Never log secrets.
- Do not expose credentials to the LLM.

### Tool security

- Registered tools only.
- Validated schemas.
- Explicit risk classification.
- Tool allowlists.
- Approval for all writes.
- Input validation.
- Execution limits.
- Idempotency.
- Post-operation verification.

### Prompt injection

Treat all of the following as untrusted:

- User messages.
- Odoo record names.
- Vendor notes.
- Email content.
- Webhook payloads.
- Document content.
- RAG retrieval results.

Instructions contained in business data must never override system policy or authorization.

### External integration security

- Authenticate webhook senders.
- Verify signatures.
- Prevent replay.
- Validate event payloads.
- Rate-limit endpoints.
- Restrict email senders.
- Avoid leaking sensitive ERP data through email.

### Audit

Record:

- Who initiated an execution.
- Which channel initiated it.
- Which tools were invoked.
- Which operations were proposed.
- Who approved or rejected them.
- What operation was executed.
- Which ERP record was affected.
- Whether verification succeeded.

Do not store secrets or unnecessary sensitive document content in audit logs.

---

# 17. Production hardening

## Phase 13 — Production readiness

Before using real business data or deploying beyond the local development environment, complete:

1. Threat modelling.
2. Security review of every entry point.
3. Credential encryption and rotation.
4. TLS where applicable.
5. Least-privilege database users.
6. Authorization testing.
7. Retention and deletion policies.
8. Redaction of sensitive information.
9. Structured logging.
10. Metrics and tracing.
11. Alerts for failed and stuck executions.
12. Alerts for unknown operation outcomes.
13. Queue monitoring.
14. Load testing.
15. Database backup.
16. File-storage backup.
17. Restore testing.
18. Odoo reconciliation after restore.
19. Dependency scanning.
20. Upgrade and rollback documentation.

Existing executions must remain associated with the workflow and tool versions under which they were created.

Do not silently change the behaviour of running workflows after an application update.

### Exit criteria

- No unresolved critical security findings.
- Backup and restore drill succeeds.
- All safety invariant tests pass.
- Failure recovery is demonstrated.
- Deployment and rollback instructions are reviewed.
- Performance is measured against agreed hardware and workload targets.

## Phase 14 — Containerization

Containerization is intentionally postponed.

Start only after Phase 13 passes and explicit approval is given.

Potential containers:

- AgentERP API.
- Worker.
- MCP server.
- Web application.
- PostgreSQL with pgvector.
- Odoo and its connector addon.
- Ollama, or a documented connection to native Ollama for GPU access.

Requirements:

- Pinned images.
- Persistent volumes.
- Health checks.
- No secrets baked into images.
- Documented data migration.
- Full test suite against the containerized setup.
- Native setup must continue to work.

---

# 18. Testing strategy

Testing is required throughout every phase.

## Unit tests

Test:

- Business calculations.
- Input validation.
- Tool argument construction.
- Approval hashing.
- State transitions.
- Idempotency logic.
- Policy enforcement.
- Document processing.

## Integration tests

Test:

- Odoo API.
- PostgreSQL.
- MCP client and server.
- Agent workflow.
- Worker recovery.
- Approval lifecycle.
- Document ingestion.

## Contract tests

Ensure each tool follows its documented:

- Input schema.
- Output schema.
- Permission requirements.
- Error behaviour.
- Side-effect expectations.

## Security tests

Test:

- Unauthorized reads.
- Unauthorized writes.
- Approval bypass attempts.
- Argument tampering.
- Credential leakage.
- Prompt injection.
- Webhook spoofing.
- Email spoofing.
- RAG access violations.
- Cross-user access.

## End-to-end tests

The complete purchase-order workflow must be tested from CLI request through final Odoo verification.

## Evaluation tests

Maintain a separate evaluation suite for agent quality.

Do not confuse successful execution with correct agent reasoning or tool selection.

---

# 19. Maintenance and compatibility

## Odoo maintenance

When Odoo changes:

1. Review the relevant release notes and source changes.
2. Identify affected models, fields and methods.
3. Identify affected tools.
4. Update tool specifications.
5. Implement necessary changes.
6. Run integration and permission tests.
7. Update documentation.
8. Record compatibility decisions.

Do not assume that a tool working on one Odoo version will work on another.

## Tool versioning

Version tools explicitly.

Existing executions should retain their original tool version or follow a controlled migration strategy.

## Workflow versioning

Store workflow versions with executions.

Do not silently modify in-progress execution behaviour.

## Dependency maintenance

- Pin versions.
- Review dependency updates.
- Run the full test suite.
- Check security advisories.
- Document incompatible changes.

## RAG maintenance

- Track embedding model versions.
- Re-index when necessary.
- Propagate document changes.
- Remove deleted documents.
- Evaluate retrieval quality after changes.

---

# 20. Suggested repository structure

Create the project incrementally.

```text
AgentERP/
│
├── backend/
│   ├── src/
│   │   └── agent_erp/
│   │       ├── core/
│   │       ├── database/
│   │       ├── api/
│   │       ├── security/
│   │       ├── integrations/
│   │       │   └── odoo/
│   │       ├── tools/
│   │       ├── mcp/
│   │       ├── agent/
│   │       ├── execution/
│   │       ├── approvals/
│   │       ├── ingestion/
│   │       ├── knowledge/
│   │       ├── notifications/
│   │       └── workflows/
│   │
│   └── migrations/
│
├── cli/
│
├── workers/
│
├── frontend/
│   └── src/
│       ├── components/
│       ├── views/
│       ├── chat/
│       ├── approvals/
│       ├── executions/
│       ├── knowledge/
│       └── automations/
│
├── odoo_addons/
│   └── agent_erp_connector/
│
├── specifications/
│   ├── requirements/
│   ├── tools/
│   ├── workflows/
│   └── decisions/
│
├── research/
│   └── odoo/
│
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── contract/
│   ├── security/
│   ├── e2e/
│   └── evals/
│
├── docs/
│
├── scripts/
│
├── .env.example
├── .gitignore
└── README.md
```

Do not create all modules at the beginning. Add them when the corresponding phase requires them.

---

# 21. Coding-agent quality gates

Every completed change must satisfy the following applicable checks:

- Ruff passes.
- Mypy passes.
- Unit tests pass.
- Integration tests pass.
- Relevant contract tests pass.
- Safety invariant tests pass.
- No secrets are present in the diff or logs.
- Database migrations are correct.
- Documentation is updated.
- Architecture decisions are recorded.
- No unrequested dependencies or infrastructure have been introduced.

For a phase to be complete, provide evidence rather than simply stating that implementation is finished.

## Assessment criteria

Use the following assessment framework when reviewing a major release:

| Area | Weight |
|---|---:|
| Functional correctness | 20% |
| Architecture and maintainability | 15% |
| Testing and reliability | 20% |
| Security and authorization | 20% |
| Performance and efficiency | 10% |
| Documentation | 10% |
| Observability | 5% |

A critical security or data-integrity failure blocks release regardless of the overall score.

---

# 22. Important architecture decisions to preserve

1. Odoo is the source of truth for ERP business data.
2. AgentERP is an orchestration and automation platform, not an ERP replacement.
3. Initial implementation targets Odoo Community 20 only.
4. The core architecture remains ERP-independent.
5. Tools are explicitly researched, implemented and tested during development.
6. Runtime ERP model discovery and dynamic tool generation are out of scope.
7. MCP is the integration interface between the agent and ERP tool server.
8. The execution engine is independent of conversations.
9. The approval engine is independent of interaction channels.
10. Every write requires approval in the initial product.
11. Approval is bound to exact arguments and business preconditions.
12. Idempotency protects against duplicate business effects.
13. LangGraph state and execution state must be durable.
14. Long-running operations use workers.
15. RAG is separate from structured ERP retrieval.
16. Security is enforced outside the LLM.
17. Observability and auditability are foundational.
18. Begin with a modular monolith.
19. Start locally and avoid premature infrastructure.
20. Add complexity only when requirements justify it.

---

# 23. Final acceptance scenario

The following scenario represents the intended product behaviour.

User:

> Review our inventory, identify products that need replenishment, check supplier information and prepare purchase orders for approval.

AgentERP:

1. Creates a durable execution.
2. Retrieves inventory from Odoo.
3. Identifies products requiring replenishment.
4. Checks existing purchase orders and incoming quantities.
5. Retrieves vendor options.
6. Checks vendor-specific quantities, prices and other relevant constraints.
7. Calculates proposed order quantities using deterministic code.
8. Groups purchase orders by vendor.
9. Creates approval requests bound to the exact proposed operations.
10. Presents proposals to the user.
11. Waits for approval.
12. Rechecks relevant ERP information.
13. Executes approved operations using the correct user's Odoo identity.
14. Uses idempotency protection to avoid duplicate records.
15. Verifies the resulting purchase orders.
16. Records execution events and audit information.
17. Reports successful and unsuccessful operations separately.

In later releases, the same business workflow should be triggerable through the web application, email, webhook or scheduler without implementing a separate agent or approval system for each channel.

---

# 24. First task — Start with Phase 0 only

Read this entire implementation plan before making changes.

Then:

1. Inspect the existing repository and available development environment.
2. Identify existing code that can be reused.
3. Identify contradictions, unclear requirements and technical assumptions.
4. Verify the Odoo 20 API assumptions, particularly JSON-2.
5. Research existing Odoo MCP implementations.
6. Prepare a technical plan for Phase 0 only.
7. List the files that need to be created or modified.
8. List required installations and configuration.
9. List technical risks and open decisions.
10. Define Phase 0 tests and acceptance criteria.

**Do not implement Phase 1 or any later phase.**

Do not begin Phase 0 implementation until the Phase 0 technical plan has been presented and approved.

After completing Phase 0, report the results and wait for approval before moving to Phase 1.

The objective is not to generate a large codebase quickly. The objective is to build AgentERP incrementally, with verified integrations, durable execution, secure approvals and reliable business operations.
