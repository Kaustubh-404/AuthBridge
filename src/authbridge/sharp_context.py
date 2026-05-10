"""SHARP-on-MCP context propagation.

Implements the Standardized Healthcare Agent Remote Protocol (SHARP) extension
for MCP. SHARP carries the SMART-on-FHIR launch context (patient ID, encounter
ID, FHIR access token, scopes, user identity) through every downstream A2A
call so that no individual MCP tool needs to re-authenticate.

Spec reference: https://sharponmcp.com

Wire format
-----------
SHARP context travels as a `_meta.sharp` object on every MCP request:

    {
      "method": "tools/call",
      "params": {
        "name": "get_patient_pa_context",
        "arguments": {...},
        "_meta": {
          "sharp": {
            "version": "0.1",
            "patient_id": "Patient/example-123",
            "encounter_id": "Encounter/visit-456",
            "fhir_base_url": "https://fhir.epic.com/.../api/FHIR/R4",
            "access_token": "<JWT>",
            "scopes": ["patient/*.read", "user/Coverage.read"],
            "user": {
              "id": "Practitioner/dr-smith",
              "name": "Dr. Jane Smith",
              "npi": "1234567890"
            },
            "intent": "prior-authorization",
            "trace_id": "01HZX...K"
          }
        }
      }
    }

Tools fetch the active context via `current_sharp_context()`. Subagents the
orchestrator spawns inherit the same context automatically.
"""

from __future__ import annotations

import contextvars
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SharpUser:
    """SMART-on-FHIR user identity extracted from the launch context."""

    id: str
    name: str | None = None
    npi: str | None = None
    role: str | None = None


@dataclass
class SharpContext:
    """Active SHARP context for a single MCP request chain.

    A SharpContext is created from the SMART-on-FHIR launch token (or a Prompt
    Opinion EHR session) and propagates through every downstream tool call and
    A2A handoff via the contextvar set by `bind_sharp_context`.
    """

    version: str
    patient_id: str
    fhir_base_url: str
    access_token: str
    scopes: list[str]
    encounter_id: str | None = None
    user: SharpUser | None = None
    intent: str = "prior-authorization"
    trace_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    issued_at: float = field(default_factory=time.time)
    expires_at: float | None = None
    extras: dict[str, Any] = field(default_factory=dict)

    def to_meta(self) -> dict[str, Any]:
        """Serialize as the `_meta.sharp` envelope used on the wire."""
        out: dict[str, Any] = {
            "version": self.version,
            "patient_id": self.patient_id,
            "fhir_base_url": self.fhir_base_url,
            "access_token": self.access_token,
            "scopes": list(self.scopes),
            "intent": self.intent,
            "trace_id": self.trace_id,
            "issued_at": self.issued_at,
        }
        if self.encounter_id:
            out["encounter_id"] = self.encounter_id
        if self.user:
            out["user"] = {
                k: v
                for k, v in {
                    "id": self.user.id,
                    "name": self.user.name,
                    "npi": self.user.npi,
                    "role": self.user.role,
                }.items()
                if v is not None
            }
        if self.expires_at:
            out["expires_at"] = self.expires_at
        if self.extras:
            out["extras"] = self.extras
        return out

    @classmethod
    def from_meta(cls, meta: dict[str, Any]) -> "SharpContext":
        """Deserialize from the `_meta.sharp` envelope (legacy / internal use).

        Kept for compatibility with the in-process demo runner and any non-Po
        platform that uses the original SHARP-on-MCP envelope. The Prompt
        Opinion platform itself uses HTTP headers — see `from_headers`.
        """
        user = None
        if u := meta.get("user"):
            user = SharpUser(
                id=u["id"],
                name=u.get("name"),
                npi=u.get("npi"),
                role=u.get("role"),
            )
        return cls(
            version=meta.get("version", "0.1"),
            patient_id=meta["patient_id"],
            fhir_base_url=meta["fhir_base_url"],
            access_token=meta["access_token"],
            scopes=list(meta.get("scopes", [])),
            encounter_id=meta.get("encounter_id"),
            user=user,
            intent=meta.get("intent", "prior-authorization"),
            trace_id=meta.get("trace_id", uuid.uuid4().hex),
            issued_at=meta.get("issued_at", time.time()),
            expires_at=meta.get("expires_at"),
            extras=meta.get("extras", {}),
        )

    @classmethod
    def from_headers(
        cls,
        headers: dict[str, str] | object,
        *,
        granted_scopes: list[str] | None = None,
        intent: str = "prior-authorization",
    ) -> "SharpContext":
        """Build a SharpContext from the Prompt Opinion FHIR-context HTTP headers.

        Per https://docs.promptopinion.ai/fhir-context/mcp-fhir-context, the
        platform attaches these headers to every authorized MCP tool call:

          X-FHIR-Server-URL         (always present)
          X-FHIR-Access-Token       (optional — some FHIR servers don't auth)
          X-Patient-ID              (present when the agent has patient scope)
          X-FHIR-Refresh-Token      (when offline_access scope is granted)
          X-FHIR-Refresh-Url        (paired with the refresh token)

        Headers are case-insensitive; we accept either dict-of-lower-keys or
        a Starlette/FastAPI `Headers` object.
        """
        h = _HeaderAdapter(headers)
        fhir_base_url = h.get("X-FHIR-Server-URL") or h.get("X-FHIR-Server-Url")
        if not fhir_base_url:
            raise SharpContextMissing(
                "Missing X-FHIR-Server-URL header — the Prompt Opinion platform "
                "must send this on every tool call. Did you enable FHIR context "
                "on the MCP server in Configuration → MCP Servers?"
            )
        access_token = h.get("X-FHIR-Access-Token") or ""
        patient_id = h.get("X-Patient-ID") or ""
        refresh_token = h.get("X-FHIR-Refresh-Token")
        refresh_url = h.get("X-FHIR-Refresh-Url") or h.get("X-FHIR-Refresh-URL")

        extras: dict[str, Any] = {}
        if refresh_token:
            extras["refresh_token"] = refresh_token
        if refresh_url:
            extras["refresh_url"] = refresh_url

        return cls(
            version="po/1.0",
            patient_id=patient_id,
            fhir_base_url=fhir_base_url,
            access_token=access_token,
            scopes=list(granted_scopes or []),
            intent=intent,
            extras=extras,
        )

    def has_scope(self, required: str) -> bool:
        """Check whether the launch token grants the required SMART scope.

        Implements the wildcard semantics from SMART App Launch v2:
        `patient/*.read` covers `patient/Condition.read`, etc.
        """
        for granted in self.scopes:
            if granted == required or granted == "*":
                return True
            if "/" in granted and "/" in required:
                g_aud, g_op = granted.split("/", 1)
                r_aud, r_op = required.split("/", 1)
                if g_aud != r_aud and g_aud != "*":
                    continue
                if g_op == "*.*" or g_op == "*":
                    return True
                g_res, _, g_act = g_op.partition(".")
                r_res, _, r_act = r_op.partition(".")
                if (g_res in ("*", r_res)) and (g_act in ("*", r_act)):
                    return True
        return False

    def is_expired(self) -> bool:
        return self.expires_at is not None and time.time() >= self.expires_at


_current: contextvars.ContextVar[SharpContext | None] = contextvars.ContextVar(
    "sharp_context", default=None
)


def current_sharp_context() -> SharpContext:
    """Return the active SHARP context. Raises if none is bound."""
    ctx = _current.get()
    if ctx is None:
        raise SharpContextMissing(
            "No SHARP context is bound. Tools must be invoked through a SHARP-aware "
            "MCP request — the EHR must perform a SMART launch and the platform must "
            "propagate the `_meta.sharp` envelope."
        )
    if ctx.is_expired():
        raise SharpContextExpired(
            f"SHARP context (trace {ctx.trace_id}) expired at {ctx.expires_at}."
        )
    return ctx


def bind_sharp_context(ctx: SharpContext) -> contextvars.Token:
    """Bind a SHARP context for the current async task.

    Returns the token so the caller can later restore the previous value via
    `_current.reset(token)`.
    """
    logger.debug(
        "SHARP context bound",
        extra={"trace_id": ctx.trace_id, "patient": ctx.patient_id},
    )
    return _current.set(ctx)


def reset_sharp_context(token: contextvars.Token) -> None:
    _current.reset(token)


class SharpContextMissing(RuntimeError):
    """Raised when a tool runs without a bound SHARP context."""


class SharpContextExpired(RuntimeError):
    """Raised when the bound SHARP context's access token has expired."""


class SharpScopeDenied(PermissionError):
    """Raised when a tool requires a SMART scope the launch did not grant."""


def require_scope(scope: str) -> SharpContext:
    """Convenience helper for tools: assert and return the context."""
    ctx = current_sharp_context()
    if not ctx.has_scope(scope):
        raise SharpScopeDenied(
            f"SHARP context for trace {ctx.trace_id} lacks required scope '{scope}'. "
            f"Granted scopes: {ctx.scopes}"
        )
    return ctx


class _HeaderAdapter:
    """Case-insensitive header accessor that works with dict, Mapping, or
    Starlette/FastAPI Headers without needing those imports."""

    def __init__(self, raw: object):
        self._raw = raw
        # Best-effort: build a lower-cased dict for quick lookup.
        items: list[tuple[str, str]] = []
        if hasattr(raw, "items"):
            try:
                for k, v in raw.items():  # type: ignore[union-attr]
                    items.append((str(k), str(v)))
            except Exception:
                pass
        elif hasattr(raw, "raw"):
            try:
                items = [(k.decode(), v.decode()) for k, v in raw.raw]  # type: ignore[union-attr]
            except Exception:
                pass
        self._lower: dict[str, str] = {k.lower(): v for k, v in items}

    def get(self, name: str) -> str | None:
        v = self._lower.get(name.lower())
        if v is None and hasattr(self._raw, "get"):
            try:
                v = self._raw.get(name) or self._raw.get(name.lower())  # type: ignore[union-attr]
            except Exception:
                pass
        return v
