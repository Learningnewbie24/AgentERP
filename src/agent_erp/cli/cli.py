"""Hermes-style unified conversational CLI for AgentERP (PostgreSQL + LangGraph + Odoo 20)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from langchain_ollama import ChatOllama
from sqlalchemy import select, text

from agent_erp import config
from agent_erp.agent.assistant import ConversationalAgent
from agent_erp.agent.conversations import ConversationStore
from agent_erp.database.database import get_engine, get_session_factory
from agent_erp.database.models import ApprovalRequest, Base, Execution, User
from agent_erp.integrations.odoo.client import CliError, OdooClient, discover_catalog
from agent_erp.mcp.manager import MCPConnection, MCPConnectionManager
from agent_erp.tools.registry import TOOL_REGISTRY, list_domains, list_tools

from .ui import THEME, print_approval_card, print_banner, print_step, render_observation_table


def _env_present(name: str) -> bool:
    return bool(os.environ.get(name, "").strip())


def _configured_client() -> OdooClient:
    try:
        return OdooClient(config.odoo_url(), config.odoo_api_key(), config.odoo_database())
    except RuntimeError as error:
        raise CliError(str(error)) from error


def _write_catalog(catalog: dict[str, Any], output: str | None) -> None:
    rendered = json.dumps(catalog, ensure_ascii=False, indent=2)
    if output:
        path = Path(output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rendered + "\n", encoding="utf-8")
        print(f"Discovery catalog written to {path}")
    else:
        print(rendered)


def make_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AgentERP — Hermes-style local Odoo 20 AI agent CLI.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    agent_parser = subparsers.add_parser("agent", help="Start the interactive conversational agent loop.")
    agent_parser.add_argument("--model", default=None, help="Override OLLAMA_MODEL.")
    agent_parser.add_argument("--ollama-base-url", default=None, help="Override OLLAMA_BASE_URL.")
    agent_parser.add_argument("--user-id", default=None, help="Override AGENTERP_USER_ID.")
    agent_parser.add_argument("--approver-id", default=None, help="Override AGENTERP_APPROVER_ID.")
    agent_parser.add_argument("--session", default=None, help="Resume an existing conversation ID.")
    agent_parser.add_argument("--via-mcp", action="store_true", help="Route all tool calls through AGENTERP_MCP_URL.")
    agent_parser.add_argument("--debug", action="store_true", help="Show thinking/timing step traces.")

    run_parser = subparsers.add_parser("run", help="Run a single natural-language request and exit.")
    run_parser.add_argument("prompt", help="Natural-language request for Odoo.")
    run_parser.add_argument("--model", default=None)
    run_parser.add_argument("--ollama-base-url", default=None)
    run_parser.add_argument("--user-id", default=None)
    run_parser.add_argument("--approver-id", default=None)
    run_parser.add_argument("--via-mcp", action="store_true")
    run_parser.add_argument("--debug", action="store_true")

    tools_parser = subparsers.add_parser("tools", help="Inspect registered Odoo tools.")
    tools_subparsers = tools_parser.add_subparsers(dest="tools_action", required=True)
    list_parser = tools_subparsers.add_parser("list", help="List registered AgentERP tools.")
    list_parser.add_argument("--domain", help="Filter tools by ERP domain.")
    list_parser.add_argument("--risk", choices=["read", "write"], help="Filter tools by risk level.")
    inspect_parser = tools_subparsers.add_parser("inspect", help="Inspect one registered tool.")
    inspect_parser.add_argument("tool_name")

    discover_parser = subparsers.add_parser("discover", help="Developer metadata snapshot helper for Odoo.")
    discover_parser.add_argument("--output", default=None)

    subparsers.add_parser("diagnostics", help="Print non-secret environment configuration diagnostics.")
    return parser


def _ensure_users(session_factory, user_id: str, approver_id: str) -> None:
    with session_factory() as session:
        if session.get(User, user_id) is None:
            session.add(User(id=user_id, username=user_id, role="requester", active=True))
        if session.get(User, approver_id) is None:
            session.add(User(id=approver_id, username=approver_id, role="approver", active=True))
        session.commit()


def _print_help() -> None:
    print(THEME.bold("\nSlash commands:"))
    commands = [
        ("/help", "Show this help message"),
        ("/tools [domain]", "List registered/discovered tools (optionally filter by domain)"),
        ("/inspect <tool>", "Show full schema & permissions for one tool"),
        ("/connections", "Show MCP server connection status and discovered tool count"),
        ("/refresh", "Re-discover tools dynamically from connected MCP server"),
        ("/sessions", "List saved conversations in PostgreSQL"),
        ("/resume <id>", "Switch to a saved conversation"),
        ("/new", "Start a new conversation"),
        ("/history", "Show messages in the active conversation"),
        ("/approvals", "Show recent approval requests"),
        ("/executions", "Show recent executions"),
        ("/status", "Check PostgreSQL, Odoo, Ollama, and MCP status"),
        ("/debug", "Toggle live thinking/step trace"),
        ("/clear", "Clear the terminal screen"),
        ("/exit", "Exit the CLI"),
    ]
    for cmd, desc in commands:
        print(f"  {THEME.cyan(cmd.ljust(18))} {desc}")
    print(THEME.dim("\nExamples: 'hello', 'list all items in inven', 'show open POs', 'create contact Beta Corp'"))


def _print_tools(domain: str | None = None, risk: str | None = None) -> None:
    items = sorted(list_tools(domain=domain, risk_level=risk), key=lambda c: (c.erp_domain, c.risk_level, c.name))
    if not items:
        print(THEME.yellow(f"No tools found for domain '{domain}'. Available: {', '.join(list_domains())}"))
        return
    current_domain = ""
    for item in items:
        if item.erp_domain != current_domain:
            current_domain = item.erp_domain
            print(f"\n{THEME.bold(current_domain.upper())}")
        badge = THEME.yellow("WRITE") if item.risk_level == "write" else THEME.green("READ ")
        print(f"  [{badge}] {item.name:<34} {THEME.dim(item.description[:52])}")


def _print_status(session_factory, odoo_client: OdooClient | None, via_mcp: bool) -> None:
    import urllib.request

    # PostgreSQL
    try:
        with session_factory() as session:
            session.execute(text("SELECT 1"))
        pg_status = THEME.green("healthy")
    except Exception as error:
        pg_status = THEME.red(f"error ({type(error).__name__})")

    # Odoo
    try:
        if odoo_client is not None:
            odoo_client.call("res.company", "search_count", {"domain": []})
        odoo_status = THEME.green("healthy") if odoo_client else THEME.dim("via MCP")
    except Exception as error:
        odoo_status = THEME.red(f"error ({type(error).__name__})")

    # Ollama
    try:
        with urllib.request.urlopen(f"{config.ollama_base_url().rstrip('/')}/api/tags", timeout=3) as resp:
            ollama_status = THEME.green("healthy") if resp.status == 200 else THEME.yellow(f"HTTP {resp.status}")
    except Exception as error:
        ollama_status = THEME.red(f"error ({type(error).__name__})")

    mcp_label = THEME.cyan(config.mcp_url()) if via_mcp else THEME.dim("disabled (direct mode)")
    print(f"\n  PostgreSQL : {pg_status}")
    print(f"  Odoo       : {odoo_status}")
    print(f"  Ollama     : {ollama_status} ({config.ollama_model()})")
    print(f"  MCP        : {mcp_label}")


def _handle_slash(
    line: str,
    *,
    session_factory,
    store: ConversationStore,
    conversation_id: str,
    user_id: str,
    odoo_client: OdooClient | None,
    mcp_manager: MCPConnectionManager | None,
    via_mcp: bool,
    debug: bool,
) -> tuple[bool, str, bool]:
    """Handle one /command. Returns (should_exit, conversation_id, debug)."""
    parts = line.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in {"/exit", "/quit"}:
        return True, conversation_id, debug
    if cmd == "/help":
        _print_help()
    elif cmd == "/clear":
        os.system("cls" if os.name == "nt" else "clear")
    elif cmd == "/debug":
        debug = not debug
        print(f"  Debug trace: {'ON' if debug else 'OFF'}")
    elif cmd == "/tools":
        if mcp_manager is None:
            _print_tools(arg or None)
        else:
            discovered = mcp_manager.get_available_tools()
            filtered = (
                [t for t in discovered if arg.lower() in f"{t.title} {t.description} {t.name}".lower()]
                if arg
                else discovered
            )
            if not filtered:
                print(THEME.yellow(f"  No discovered MCP tools matching '{arg}'."))
            for t in sorted(filtered, key=lambda item: (item.connection_name, item.risk_level, item.name)):
                badge = THEME.green("READ ") if t.is_read_only else THEME.yellow("WRITE")
                print(f"  [{badge}] {t.name:<34} {THEME.dim(t.description[:56])}")
    elif cmd == "/inspect":
        if mcp_manager is None:
            contract = TOOL_REGISTRY.get(arg)
            if contract is None:
                print(THEME.yellow(f"  Unknown tool: {arg}"))
            else:
                print(json.dumps(contract.to_dict(), ensure_ascii=False, indent=2))
        else:
            tool = mcp_manager.get_tool(arg)
            if tool is None:
                print(THEME.yellow(f"  Unknown discovered MCP tool: {arg}"))
            else:
                print(
                    json.dumps(
                        {
                            "name": tool.name,
                            "title": tool.title,
                            "connection": tool.connection_name,
                            "risk_level": tool.risk_level,
                            "description": tool.description,
                            "input_schema": tool.llm_input_schema,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
    elif cmd == "/new":
        conv = store.create(user_id)
        conversation_id = conv.id
        print(THEME.green(f"  Started new session: {conversation_id}"))
    elif cmd == "/sessions":
        rows = store.list_for_user(user_id, limit=15)
        if not rows:
            print("  No saved sessions.")
        for row in rows:
            marker = "*" if row.id == conversation_id else " "
            print(f"  {marker} {row.id}  {THEME.bold(row.title)}")
    elif cmd == "/resume":
        resumed_conv = store.get(arg, user_id=user_id)
        if resumed_conv is None:
            print(THEME.yellow(f"  Session not found: {arg}"))
        else:
            conversation_id = resumed_conv.id
            print(THEME.green(f"  Resumed session: {resumed_conv.id} ({resumed_conv.title})"))
    elif cmd == "/history":
        msgs = store.recent_messages(conversation_id, limit=20)
        if not msgs:
            print("  (empty conversation)")
        for msg in msgs:
            role_color = THEME.cyan if msg.role == "user" else THEME.green if msg.role == "assistant" else THEME.dim
            print(f"  {role_color(msg.role.upper())}: {msg.content[:200]}")
    elif cmd == "/approvals":
        with session_factory() as session:
            rows = list(
                session.execute(select(ApprovalRequest).order_by(ApprovalRequest.created_at.desc()).limit(10)).scalars()
            )
        if not rows:
            print("  No approval requests.")
        for r in rows:
            print(f"  {r.id[:8]}  [{r.status:<8}]  {r.action_name}  exec={r.execution_id[:8]}")
    elif cmd == "/executions":
        with session_factory() as session:
            rows = list(
                session.execute(
                    select(Execution)
                    .where(Execution.requesting_user_id == user_id)
                    .order_by(Execution.created_at.desc())
                    .limit(10)
                ).scalars()
            )
        if not rows:
            print("  No executions yet.")
        for ex in rows:
            print(f"  {ex.id[:8]}  [{ex.state:<17}]  {ex.workflow_name}")
    elif cmd == "/status":
        _print_status(session_factory, odoo_client, via_mcp)
    elif cmd == "/connections":
        if mcp_manager is None:
            print(f"  local  [direct]  target={config.odoo_url()}  tools={len(TOOL_REGISTRY)}")
        else:
            for conn in mcp_manager.list_connections():
                print(f"  {conn['name']}  [{conn['status']}]  target={conn['target']}  tools={conn['tool_count']}")
    elif cmd == "/refresh":
        if mcp_manager is None:
            print("  Direct mode uses local tool definitions (no MCP refresh needed).")
        else:
            tools = mcp_manager.discover_tools(force_refresh=True)
            print(THEME.green(f"  Refreshed MCP discovery: {len(tools)} tools loaded."))
    else:
        print(THEME.yellow(f"  Unknown command '{cmd}'. Type /help for options."))
    return False, conversation_id, debug


def _build_runtime(args: argparse.Namespace):
    via_mcp = bool(getattr(args, "via_mcp", False) or config.use_mcp())
    signing_key = config.mcp_signing_key()
    if not signing_key:
        raise CliError("Set AGENTERP_MCP_SIGNING_KEY in .env before starting the agent CLI.")
    # Require explicit database URL (PostgreSQL)
    config.database_url()
    Base.metadata.create_all(get_engine())
    session_factory = get_session_factory()
    user_id = getattr(args, "user_id", None) or config.cli_user_id()
    approver_id = getattr(args, "approver_id", None) or config.cli_approver_id()
    _ensure_users(session_factory, user_id, approver_id)

    odoo_client = None if via_mcp else _configured_client()
    mcp_auth_secret = config.mcp_auth_secret() if via_mcp else ""
    if via_mcp and not mcp_auth_secret:
        raise CliError("Set AGENTERP_MCP_AUTH_SECRET in .env before starting the CLI in MCP mode.")
    mcp_manager = (
        MCPConnectionManager([MCPConnection(name="odoo", target=config.mcp_url(), auth_secret=mcp_auth_secret)])
        if via_mcp
        else None
    )
    if mcp_manager is not None:
        mcp_manager.discover_tools(force_refresh=True)
    model_name = getattr(args, "model", None) or config.ollama_model()
    base_url = getattr(args, "ollama_base_url", None) or config.ollama_base_url()
    llm = ChatOllama(model=model_name, base_url=base_url, temperature=0, num_ctx=config.ollama_num_ctx())
    agent = ConversationalAgent(
        session_factory,
        llm=llm,
        odoo_client=odoo_client,
        mcp_manager=mcp_manager,
        signing_key=signing_key,
    )
    return agent, session_factory, odoo_client, mcp_manager, via_mcp, user_id, approver_id, model_name


def _execute_turn(
    agent: ConversationalAgent,
    *,
    conversation_id: str,
    user_id: str,
    approver_id: str,
    question: str,
    debug: bool,
) -> None:
    outcome = agent.handle_turn(
        conversation_id=conversation_id,
        user_id=user_id,
        user_request=question,
        on_step=lambda kind, text: print_step(kind, text, debug=debug),
    )
    if outcome["status"] == "AWAITING_APPROVAL":
        print_approval_card(outcome["execution_id"], outcome["approval"])
        try:
            choice = input(THEME.bold("Approve this exact write? [yes/no]: ")).strip()
        except (EOFError, KeyboardInterrupt):
            choice = "no"
        decision = "APPROVED" if choice == "yes" else "REJECTED"
        outcome = agent.resume_write(
            conversation_id=conversation_id,
            execution_id=outcome["execution_id"],
            approval_id=outcome["approval"]["approval_id"],
            decision=decision,
            approver_user_id=approver_id,
            user_request=question,
        )

    table = render_observation_table(outcome.get("observations") or [])
    if table:
        print(f"\n{table}")
    print(f"\n{THEME.bold('AgentERP>')} {outcome.get('response', '')}")


def main(argv: list[str] | None = None) -> int:
    parser = make_parser()
    arguments = sys.argv[1:] if argv is None else argv
    if not arguments:
        arguments = ["agent"]
    args = parser.parse_args(arguments)

    try:
        if args.command == "tools":
            if args.tools_action == "list":
                _print_tools(args.domain, args.risk)
                return 0
            contract = TOOL_REGISTRY.get(args.tool_name)
            if contract is None:
                raise CliError(f"Unknown registered tool: {args.tool_name}")
            print(json.dumps(contract.to_dict(), ensure_ascii=False, indent=2))
            return 0

        if args.command == "diagnostics":
            print(
                json.dumps(
                    {
                        "odoo_url": config.odoo_url() if _env_present("ODOO_URL") else None,
                        "odoo_database_configured": config.odoo_database() is not None,
                        "odoo_api_key_configured": _env_present("ODOO_API_KEY"),
                        "ollama_url": config.ollama_base_url() if _env_present("OLLAMA_BASE_URL") else None,
                        "ollama_model": config.ollama_model() if _env_present("OLLAMA_MODEL") else None,
                        "database_url_configured": _env_present("AGENTERP_DATABASE_URL"),
                        "api_url": config.api_url(),
                        "api_key_configured": bool(config.api_key()),
                        "mcp_url": config.mcp_url(),
                        "mcp_signing_key_configured": bool(config.mcp_signing_key()),
                        "mcp_auth_secret_configured": bool(config.mcp_auth_secret()),
                        "use_mcp": config.use_mcp(),
                        "registered_tool_count": len(TOOL_REGISTRY),
                    },
                    indent=2,
                )
            )
            return 0

        if args.command == "discover":
            client = _configured_client()
            catalog = discover_catalog(client)
            output = args.output or str(config.catalog_path())
            _write_catalog(catalog, output)
            return 0

        agent, session_factory, odoo_client, mcp_manager, via_mcp, user_id, approver_id, model_name = _build_runtime(
            args
        )
        store = agent.conversations
        debug = bool(getattr(args, "debug", False))

        if args.command == "run":
            conv = store.create(user_id)
            _execute_turn(
                agent,
                conversation_id=conv.id,
                user_id=user_id,
                approver_id=approver_id,
                question=args.prompt,
                debug=debug,
            )
            return 0

        session_id = getattr(args, "session", None)
        if session_id:
            existing = store.get(session_id, user_id=user_id)
            if existing is None:
                raise CliError(f"Conversation session not found: {session_id}")
            conversation_id = existing.id
        else:
            conversation_id = store.create(user_id).id

        discovered_count = len(agent.available_tools())
        print_banner(
            model=model_name,
            odoo_url=config.mcp_url() if via_mcp else config.odoo_url(),
            tool_count=discovered_count,
            domain_count=len(list_domains()),
            mode="MCP" if via_mcp else "direct",
            session_id=conversation_id,
        )

        while True:
            try:
                question = input(f"\n{THEME.cyan('You>')} ").strip()
            except (EOFError, KeyboardInterrupt):
                print("\nGoodbye.")
                break
            if not question:
                continue
            if question.casefold() in {"exit", "quit"}:
                print("Goodbye.")
                break
            if question.startswith("/"):
                should_exit, conversation_id, debug = _handle_slash(
                    question,
                    session_factory=session_factory,
                    store=store,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    odoo_client=odoo_client,
                    mcp_manager=mcp_manager,
                    via_mcp=via_mcp,
                    debug=debug,
                )
                if should_exit:
                    print("Goodbye.")
                    break
                continue
            try:
                _execute_turn(
                    agent,
                    conversation_id=conversation_id,
                    user_id=user_id,
                    approver_id=approver_id,
                    question=question,
                    debug=debug,
                )
            except KeyboardInterrupt:
                print(THEME.yellow("\nTurn cancelled."))
            except Exception as error:
                print(THEME.red(f"\nError: {error}"), file=sys.stderr)
        return 0
    except (CliError, RuntimeError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
