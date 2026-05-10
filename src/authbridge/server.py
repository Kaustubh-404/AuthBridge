"""AuthBridge MCP server.

Registers the seven PA tools, applies SHARP-on-MCP context propagation, and
exposes the server over both stdio (for local IDE integration) and
streamable HTTP/SSE (for Prompt Opinion deployment).

Usage
-----
    python -m authbridge.server                       # stdio (default)
    python -m authbridge.server --transport sse --port 8080
"""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
import sys
from typing import Any

from dotenv import load_dotenv

from . import __version__
from .audit import audit_log
from .sharp_context import (
    SharpContext,
    SharpContextMissing,
    SharpScopeDenied,
    bind_sharp_context,
    reset_sharp_context,
)
from .tools import TOOL_REGISTRY

logger = logging.getLogger("authbridge.server")

SERVER_NAME = "authbridge"
SERVER_VERSION = __version__

# Scope catalog declared on the MCP `initialize` handshake. The Prompt
# Opinion platform reads this and asks the user to authorize the listed
# scopes; only authorized scopes flow through as `X-FHIR-*` headers on
# subsequent tool calls.
#
# Scope syntax follows SMART App Launch v2 (.cruds suffixes):
#   r = read, s = search, c = create, u = update, d = delete
REQUIRED_SCOPES: list[dict[str, Any]] = [
    {"name": "patient/Patient.rs", "required": True},
    {"name": "patient/Condition.rs", "required": True},
    {"name": "patient/Observation.rs", "required": True},
    {"name": "patient/MedicationRequest.rs", "required": True},
    {"name": "patient/Procedure.rs", "required": True},
    {"name": "patient/Coverage.rs", "required": True},
    {"name": "patient/AllergyIntolerance.rs"},
    {"name": "patient/Encounter.rs"},
    {"name": "patient/DocumentReference.rs"},
    {"name": "user/Task.c"},
    {"name": "user/Communication.c"},
    {"name": "user/Claim.c"},
]

# Translate SMART v2 .rs/.c scopes back into the v1 .read/.write shape the
# rest of our codebase uses for `has_scope` checks.
def _expand_smart_scopes(declared: list[dict[str, Any]]) -> list[str]:
    out: list[str] = []
    for entry in declared:
        n = entry["name"]
        try:
            audience, op = n.split("/", 1)
            res, _, suffix = op.partition(".")
        except ValueError:
            continue
        for ch in suffix or "":
            if ch == "r" or ch == "s":
                out.append(f"{audience}/{res}.read")
            elif ch in ("c", "u", "d"):
                out.append(f"{audience}/{res}.write")
    # de-dupe while preserving order
    seen: set[str] = set()
    return [s for s in out if not (s in seen or seen.add(s))]


# --------------------------------------------------------------- tool runner


async def run_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Invoke a registered tool by name. Caller must have bound a SHARP context."""
    if name not in TOOL_REGISTRY:
        raise ValueError(f"Unknown tool: {name}")
    fn, _ = TOOL_REGISTRY[name]

    sig = inspect.signature(fn)
    accepted = set(sig.parameters)
    filtered = {k: v for k, v in (arguments or {}).items() if k in accepted}

    try:
        result = await fn(**filtered)
    except SharpScopeDenied as e:
        return {"error": "scope_denied", "message": str(e)}
    except SharpContextMissing as e:
        return {"error": "sharp_context_missing", "message": str(e)}
    except Exception as e:
        logger.exception("tool %s failed", name)
        return {"error": "tool_error", "message": str(e), "tool": name}

    return result


def list_tools() -> list[dict[str, Any]]:
    return [schema for _, schema in TOOL_REGISTRY.values()]


# ------------------------------------------------------------------ handlers


async def handle_call(
    payload: dict[str, Any],
    *,
    headers: dict[str, str] | object | None = None,
) -> dict[str, Any]:
    """JSON-RPC-style dispatcher used by both transports.

    Payload shape:
      {"method": "initialize" | "tools/list" | "tools/call" | "ping" | "agent/run",
       "params": {...}}

    For tools/call invoked from the Prompt Opinion platform, FHIR context
    arrives via HTTP headers (X-FHIR-Server-URL, X-FHIR-Access-Token,
    X-Patient-ID). For local stdio / direct-MCP callers, the legacy
    `_meta.sharp` envelope on `params` is still accepted.
    """
    method = payload.get("method")
    params = payload.get("params") or {}

    if method == "ping":
        return {"ok": True, "server": SERVER_NAME, "version": SERVER_VERSION}

    if method == "initialize":
        # Prompt Opinion handshake: declare FHIR context support so the
        # platform asks the user to authorize our SMART scopes. Per
        # https://docs.promptopinion.ai/fhir-context/mcp-fhir-context.
        return {
            "protocolVersion": "2024-11-05",
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "capabilities": {
                "tools": {},
                "extensions": {
                    "ai.promptopinion/fhir-context": {
                        "scopes": REQUIRED_SCOPES,
                    }
                },
            },
        }

    if method == "tools/list":
        return {"tools": list_tools()}

    if method == "agent/run":
        # Run the full Claude-driven agent loop for one PA order.
        meta = params.get("_meta") or {}
        sharp_meta = meta.get("sharp")
        order = params.get("order")
        if not sharp_meta or not order:
            return {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": "agent/run requires `_meta.sharp` and `order` parameters.",
                    }
                ],
            }
        try:
            ctx = SharpContext.from_meta(sharp_meta)
        except KeyError as e:
            return {
                "isError": True,
                "content": [
                    {"type": "text", "text": f"Malformed SHARP context: missing {e}"}
                ],
            }
        token = bind_sharp_context(ctx)
        audit_log(
            "mcp.agent.run",
            trace_id=ctx.trace_id,
            patient=ctx.patient_id,
            user=ctx.user.id if ctx.user else None,
        )
        try:
            from .agent_loop import run_agent

            trace = await run_agent(order_description=order)
        finally:
            reset_sharp_context(token)
        return {
            "content": [
                {"type": "text", "text": trace.final_text or "(agent did not produce a summary)"}
            ],
            "structuredContent": {
                "iterations": trace.iterations,
                "tool_calls": trace.tool_calls,
                "final_text": trace.final_text,
                "final_decision": trace.final_decision,
                "tokens": {
                    "input": trace.total_input_tokens,
                    "output": trace.total_output_tokens,
                    "cache_read": trace.cache_read_tokens,
                    "cache_write": trace.cache_write_tokens,
                },
                "elapsed_s": trace.elapsed_s,
                "stop_reason": trace.stop_reason,
            },
            "isError": False,
        }

    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments") or {}
        meta = params.get("_meta") or {}
        sharp_meta = meta.get("sharp")

        # Prompt Opinion path: SHARP context arrives as HTTP headers.
        # Fall back to it whenever `_meta.sharp` is absent.
        if not sharp_meta and headers is not None:
            try:
                ctx = SharpContext.from_headers(
                    headers,
                    granted_scopes=_expand_smart_scopes(REQUIRED_SCOPES),
                )
            except SharpContextMissing as e:
                return {
                    "isError": True,
                    "content": [{"type": "text", "text": str(e)}],
                }
            token = bind_sharp_context(ctx)
            audit_log(
                "mcp.tools.call",
                trace_id=ctx.trace_id,
                patient=ctx.patient_id,
                tool=name,
                source="http_headers",
            )
            try:
                result = await run_tool(name, arguments)
            finally:
                reset_sharp_context(token)
            return {
                "content": [{"type": "text", "text": json.dumps(result, default=str)}],
                "structuredContent": result,
                "isError": isinstance(result, dict) and "error" in result,
            }

        if not sharp_meta:
            return {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "AuthBridge requires a SHARP context. The platform must "
                            "include `_meta.sharp` on every `tools/call`."
                        ),
                    }
                ],
            }
        try:
            ctx = SharpContext.from_meta(sharp_meta)
        except KeyError as e:
            return {
                "isError": True,
                "content": [
                    {"type": "text", "text": f"Malformed SHARP context: missing {e}"}
                ],
            }
        token = bind_sharp_context(ctx)
        audit_log(
            "mcp.tools.call",
            trace_id=ctx.trace_id,
            patient=ctx.patient_id,
            tool=name,
            user=ctx.user.id if ctx.user else None,
        )
        try:
            result = await run_tool(name, arguments)
        finally:
            reset_sharp_context(token)
        return {
            "content": [{"type": "text", "text": json.dumps(result, default=str)}],
            "structuredContent": result,
            "isError": isinstance(result, dict) and "error" in result,
        }

    return {"error": "method_not_supported", "method": method}


# -------------------------------------------------------------- A2A v1 layer


PO_FHIR_CONTEXT_URI = "https://app.promptopinion.ai/schemas/a2a/v1/fhir-context"


def _build_agent_card(*, host_hint: str = "auto") -> dict[str, Any]:
    """Return the A2A v1 agent card describing AuthBridge.

    The card is what the platform fetches from /.well-known/agent-card.json
    when you register us under Agents → External Agents.
    """
    return {
        "protocolVersion": "1.0",
        "name": "AuthBridge",
        "description": (
            "Autonomous prior-authorization agent. Given a clinician order and the "
            "EHR launch context, AuthBridge reads the patient's FHIR record, "
            "interprets payer policy, drafts the clinical justification, submits a "
            "Da Vinci PAS Bundle, monitors the decision, and (on denial) drafts an "
            "appeal — all with a HIPAA-aligned audit trail."
        ),
        "version": SERVER_VERSION,
        "provider": {
            "name": "AuthBridge",
            "url": "https://github.com/kaustubh/authbridge",
        },
        "capabilities": {
            "streaming": False,
            "extensions": [
                {
                    "uri": PO_FHIR_CONTEXT_URI,
                    "description": (
                        "FHIR context allowing AuthBridge to query the patient's "
                        "FHIR record securely and (when authorized) submit Task "
                        "and Communication resources."
                    ),
                    "required": True,
                    "params": {"scopes": REQUIRED_SCOPES},
                }
            ],
        },
        "skills": [
            {
                "id": "prior_authorization_intake",
                "name": "Run prior authorization for an ordered service",
                "description": (
                    "Given a service code (CPT/HCPCS/RxNorm) plus indication ICD-10, "
                    "execute the full PA workflow end-to-end and report the outcome."
                ),
                "tags": ["prior-authorization", "fhir", "da-vinci-pas"],
                "examples": [
                    "Run prior authorization for pembrolizumab 200mg IV q3wk for stage IV NSCLC.",
                    "Submit PA for cardiac MRI (CPT 75561) for suspected myocarditis.",
                    "Get auth for semaglutide 1mg weekly for T2DM with A1c 8.9%.",
                ],
            },
            {
                "id": "appeal_denied_pa",
                "name": "Appeal a denied prior authorization",
                "description": (
                    "Given a denial, draft a structured appeal letter that addresses "
                    "each denial reason with patient evidence and policy citations."
                ),
                "tags": ["appeal", "prior-authorization"],
            },
            {
                "id": "pa_status_check",
                "name": "Check status of a submitted PA",
                "description": (
                    "Poll the payer for a decision and report approval, denial, or "
                    "info request to the ordering provider."
                ),
                "tags": ["prior-authorization", "status"],
            },
        ],
        "supportedInterfaces": [
            {
                "transport": "JSONRPC",
                "uri": "/a2a",
                "description": "A2A v1 JSON-RPC over HTTP",
            }
        ],
        "defaultInputModes": ["text/plain"],
        "defaultOutputModes": ["text/plain", "application/json"],
        "documentationUrl": "https://github.com/kaustubh/authbridge",
    }


async def handle_a2a(payload: dict[str, Any]) -> dict[str, Any]:
    """A2A v1 dispatcher. Supports `message/send`.

    The platform sends:
      {"jsonrpc": "2.0", "method": "message/send",
       "params": {"message": {"role": "user",
                              "parts": [{"kind": "text", "text": "..."}],
                              "metadata": {"<PO_FHIR_CONTEXT_URI>": {...}}}}}
    """
    method = payload.get("method")
    params = payload.get("params") or {}

    if method == "agent/getAuthenticatedExtendedCard" or method == "agent/get":
        return _build_agent_card()

    if method not in {"message/send", "message/stream"}:
        return {"error": "method_not_supported", "method": method}

    message = params.get("message") or {}
    parts = message.get("parts") or []
    user_text = " ".join(
        p.get("text", "")
        for p in parts
        if isinstance(p, dict) and p.get("kind") == "text"
    ).strip()
    if not user_text:
        return {
            "isError": True,
            "message": {
                "role": "agent",
                "parts": [{"kind": "text", "text": "No text part found in message."}],
            },
        }

    metadata = message.get("metadata") or {}
    fhir_meta = metadata.get(PO_FHIR_CONTEXT_URI)
    if not fhir_meta:
        return {
            "isError": True,
            "message": {
                "role": "agent",
                "parts": [
                    {
                        "kind": "text",
                        "text": (
                            "AuthBridge requires FHIR context. The Prompt Opinion "
                            "platform must include the fhir-context extension on "
                            "every message to this agent."
                        ),
                    }
                ],
            },
        }

    # Build SHARP context from the A2A FHIR-context envelope.
    headers_like = {
        "X-FHIR-Server-URL": fhir_meta.get("fhirUrl") or fhir_meta.get("fhirServerUrl"),
        "X-FHIR-Access-Token": fhir_meta.get("fhirToken") or fhir_meta.get("accessToken"),
        "X-Patient-ID": fhir_meta.get("patientId") or fhir_meta.get("patient_id"),
    }
    if r := fhir_meta.get("fhirRefreshToken"):
        headers_like["X-FHIR-Refresh-Token"] = r
    if r := fhir_meta.get("fhirRefreshTokenUrl"):
        headers_like["X-FHIR-Refresh-Url"] = r

    try:
        ctx = SharpContext.from_headers(
            {k: v for k, v in headers_like.items() if v},
            granted_scopes=_expand_smart_scopes(REQUIRED_SCOPES),
        )
    except SharpContextMissing as e:
        return {
            "isError": True,
            "message": {
                "role": "agent",
                "parts": [{"kind": "text", "text": str(e)}],
            },
        }

    token = bind_sharp_context(ctx)
    audit_log(
        "a2a.message.send",
        trace_id=ctx.trace_id,
        patient=ctx.patient_id,
    )
    try:
        from .agent_loop import run_agent

        trace = await run_agent(order_description=user_text)
    finally:
        reset_sharp_context(token)

    return {
        "message": {
            "role": "agent",
            "parts": [
                {
                    "kind": "text",
                    "text": trace.final_text or "(agent did not produce a summary)",
                },
                {
                    "kind": "data",
                    "data": {
                        "iterations": trace.iterations,
                        "tool_calls": trace.tool_calls,
                        "final_decision": trace.final_decision,
                        "tokens": {
                            "input": trace.total_input_tokens,
                            "output": trace.total_output_tokens,
                            "cache_read": trace.cache_read_tokens,
                            "cache_write": trace.cache_write_tokens,
                        },
                        "elapsed_s": trace.elapsed_s,
                    },
                },
            ],
        }
    }


# ---------------------------------------------------------------- transports


async def run_stdio() -> None:
    """Read JSON-RPC frames from stdin, write responses to stdout."""
    loop = asyncio.get_event_loop()
    reader = asyncio.StreamReader()
    protocol = asyncio.StreamReaderProtocol(reader)
    await loop.connect_read_pipe(lambda: protocol, sys.stdin)
    writer_transport, writer_protocol = await loop.connect_write_pipe(
        asyncio.streams.FlowControlMixin, sys.stdout
    )
    writer = asyncio.StreamWriter(writer_transport, writer_protocol, None, loop)

    sys.stderr.write(
        f"[authbridge] MCP server ready on stdio. version={SERVER_VERSION}\n"
    )
    sys.stderr.flush()

    while not reader.at_eof():
        line = await reader.readline()
        if not line:
            break
        line = line.strip()
        if not line:
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as e:
            await _write_stdio(writer, {"error": "invalid_json", "message": str(e)})
            continue
        request_id = payload.get("id")
        try:
            result = await handle_call(payload)
            response: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "result": result}
        except Exception as e:
            logger.exception("stdio request failed")
            response = {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32000, "message": str(e)},
            }
        await _write_stdio(writer, response)


async def _write_stdio(writer: asyncio.StreamWriter, obj: dict[str, Any]) -> None:
    writer.write((json.dumps(obj, default=str) + "\n").encode("utf-8"))
    await writer.drain()


def run_sse(port: int) -> None:
    """Run AuthBridge over HTTP+SSE (the transport Prompt Opinion expects)."""
    try:
        from fastapi import Body, FastAPI, Header
        from fastapi.responses import JSONResponse
        from sse_starlette.sse import EventSourceResponse
        from starlette.requests import Request
        import uvicorn
    except ImportError as e:
        sys.stderr.write(f"HTTP transport requires fastapi+uvicorn+sse-starlette: {e}\n")
        sys.exit(1)

    app = FastAPI(title="AuthBridge MCP", version=SERVER_VERSION)

    @app.get("/")
    async def root() -> dict[str, Any]:
        return {
            "server": SERVER_NAME,
            "version": SERVER_VERSION,
            "tools": [t["name"] for t in list_tools()],
            "transport": "http+sse",
        }

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/.well-known/agent-card.json")
    async def agent_card() -> dict[str, Any]:
        """A2A v1 agent card. Discovered when this server is registered as
        an external agent on Prompt Opinion (Agents → External Agents →
        Add Connection → paste the ngrok URL)."""
        return _build_agent_card(host_hint="auto")

    @app.post("/mcp")
    async def mcp_post(
        payload: dict = Body(...),
        x_fhir_server_url: str | None = Header(None, alias="X-FHIR-Server-URL"),
        x_fhir_access_token: str | None = Header(None, alias="X-FHIR-Access-Token"),
        x_patient_id: str | None = Header(None, alias="X-Patient-ID"),
        x_fhir_refresh_token: str | None = Header(None, alias="X-FHIR-Refresh-Token"),
        x_fhir_refresh_url: str | None = Header(None, alias="X-FHIR-Refresh-Url"),
    ) -> JSONResponse:
        # Re-construct the headers dict for handle_call's adapter.
        headers = {
            k: v
            for k, v in {
                "X-FHIR-Server-URL": x_fhir_server_url,
                "X-FHIR-Access-Token": x_fhir_access_token,
                "X-Patient-ID": x_patient_id,
                "X-FHIR-Refresh-Token": x_fhir_refresh_token,
                "X-FHIR-Refresh-Url": x_fhir_refresh_url,
            }.items()
            if v is not None
        }
        result = await handle_call(payload, headers=headers)
        return JSONResponse(
            {"jsonrpc": "2.0", "id": payload.get("id"), "result": result}
        )

    @app.post("/a2a")
    async def a2a_post(payload: dict = Body(...)) -> JSONResponse:
        """A2A v1 JSON-RPC endpoint. Accepts message/send and message/stream.

        FHIR context arrives in `params.message.metadata` under the URI
        `https://app.promptopinion.ai/schemas/a2a/v1/fhir-context` per
        https://docs.promptopinion.ai/fhir-context/a2a-fhir-context.
        """
        result = await handle_a2a(payload)
        return JSONResponse(
            {"jsonrpc": "2.0", "id": payload.get("id"), "result": result}
        )

    @app.get("/mcp/sse")
    async def mcp_sse(request: Request) -> EventSourceResponse:
        async def stream():
            yield {"event": "ready", "data": json.dumps({"server": SERVER_NAME})}
            while not await request.is_disconnected():
                await asyncio.sleep(15)
                yield {"event": "ping", "data": "{}"}

        return EventSourceResponse(stream())

    sys.stderr.write(
        f"[authbridge] MCP server listening on http://0.0.0.0:{port}\n"
        f"  POST /mcp                          — MCP tool calls (Configuration → MCP Servers)\n"
        f"  POST /a2a                          — A2A v1 messages (Agents → External Agents)\n"
        f"  GET  /.well-known/agent-card.json  — A2A v1 agent card\n"
    )
    uvicorn.run(app, host="0.0.0.0", port=port, log_level="info")


# ----------------------------------------------------------------------- CLI


def main() -> None:
    load_dotenv()
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    )

    parser = argparse.ArgumentParser(prog="authbridge", description=__doc__)
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "http"],
        # Cloud platforms (Railway, Heroku, Cloud Run, Fly.io) all set $PORT
        # at runtime — when present, force SSE since stdio is meaningless on
        # a managed host. Otherwise honor AUTHBRIDGE_TRANSPORT from .env, or
        # default to stdio for local IDE integration.
        default=(
            "sse"
            if os.environ.get("PORT")
            else os.environ.get("AUTHBRIDGE_TRANSPORT", "stdio")
        ),
    )
    parser.add_argument(
        "--port",
        type=int,
        # Railway / Heroku / Cloud Run all set $PORT at runtime.
        # Fall back to AUTHBRIDGE_HTTP_PORT, then to 8080 for local dev.
        default=int(
            os.environ.get("PORT")
            or os.environ.get("AUTHBRIDGE_HTTP_PORT")
            or "8080"
        ),
    )
    parser.add_argument(
        "--list-tools",
        action="store_true",
        help="Print the tool catalog and exit.",
    )
    args = parser.parse_args()

    if args.list_tools:
        print(json.dumps(list_tools(), indent=2))
        return

    if args.transport in {"sse", "http"}:
        run_sse(args.port)
    else:
        asyncio.run(run_stdio())


if __name__ == "__main__":
    main()
