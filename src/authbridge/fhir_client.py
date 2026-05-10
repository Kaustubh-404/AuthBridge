"""FHIR R4 client for AuthBridge.

A minimal, async FHIR client built on httpx. Reads the active FHIR base URL
and OAuth token from the bound SHARP context — so a single client instance
can serve any EHR (Epic, Cerner, Oracle Health, MeldRx, HAPI test).

The client is deliberately small. It is not a fhir.resources replacement — it
just performs typed reads and writes against R4 endpoints with retry, scope
enforcement, and audit logging baked in.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import httpx

from .audit import audit_log
from .sharp_context import (
    SharpContext,
    current_sharp_context,
    require_scope,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
SEARCH_PAGE_SIZE = 50
MAX_PAGES = 10  # ~500 resources cap per search to bound LLM context


class FhirError(RuntimeError):
    """A FHIR call returned an OperationOutcome or an HTTP error."""

    def __init__(self, status: int, message: str, outcome: dict[str, Any] | None = None):
        super().__init__(f"FHIR error {status}: {message}")
        self.status = status
        self.outcome = outcome


class FhirClient:
    """Async FHIR R4 client that draws auth context from SHARP."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None):
        self._transport = transport
        self._client: httpx.AsyncClient | None = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self._transport,
                timeout=DEFAULT_TIMEOUT,
                headers={"Accept": "application/fhir+json"},
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "FhirClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    # ------------------------------------------------------------------ core

    async def read(self, resource_type: str, resource_id: str) -> dict[str, Any]:
        """GET [base]/[type]/[id]"""
        ctx = require_scope(f"patient/{resource_type}.read")
        url = f"{ctx.fhir_base_url.rstrip('/')}/{resource_type}/{resource_id}"
        return await self._request("GET", url, ctx)

    async def search(
        self,
        resource_type: str,
        params: dict[str, str | list[str]] | None = None,
        *,
        max_pages: int = MAX_PAGES,
        page_size: int = SEARCH_PAGE_SIZE,
    ) -> list[dict[str, Any]]:
        """GET [base]/[type]?... — follows `next` links up to max_pages."""
        ctx = require_scope(f"patient/{resource_type}.read")
        params = dict(params or {})
        params.setdefault("_count", str(page_size))
        url = f"{ctx.fhir_base_url.rstrip('/')}/{resource_type}"

        results: list[dict[str, Any]] = []
        next_url: str | None = url
        next_params: dict[str, str | list[str]] | None = params
        for _ in range(max_pages):
            if next_url is None:
                break
            bundle = await self._request("GET", next_url, ctx, params=next_params)
            for entry in bundle.get("entry", []):
                if (resource := entry.get("resource")) is not None:
                    results.append(resource)
            next_url = _next_link(bundle)
            next_params = None  # next link already includes query string
        return results

    async def create(self, resource: dict[str, Any]) -> dict[str, Any]:
        """POST [base]/[type] — creates a new resource."""
        rtype = resource.get("resourceType")
        if not rtype:
            raise ValueError("resource missing resourceType")
        ctx = require_scope(f"user/{rtype}.write")
        url = f"{ctx.fhir_base_url.rstrip('/')}/{rtype}"
        return await self._request("POST", url, ctx, json=resource)

    async def transaction(self, bundle: dict[str, Any]) -> dict[str, Any]:
        """POST [base]/ — submit a transaction or batch Bundle."""
        if bundle.get("resourceType") != "Bundle":
            raise ValueError("transaction expects a Bundle")
        ctx = current_sharp_context()
        url = ctx.fhir_base_url.rstrip("/") + "/"
        return await self._request("POST", url, ctx, json=bundle)

    # ----------------------------------------------------- patient shortcuts

    async def patient_record(
        self,
        *,
        include: tuple[str, ...] = (
            "Condition",
            "MedicationRequest",
            "AllergyIntolerance",
            "Observation",
            "Procedure",
            "Encounter",
            "Coverage",
            "DocumentReference",
        ),
    ) -> dict[str, list[dict[str, Any]]]:
        """Bulk-fetch the major resources for the SHARP-bound patient.

        Resources are fetched in parallel and indexed by resource type.
        """
        ctx = current_sharp_context()
        patient_ref = (
            ctx.patient_id
            if ctx.patient_id.startswith("Patient/")
            else f"Patient/{ctx.patient_id}"
        )
        patient_id = patient_ref.split("/", 1)[1]

        async def fetch(rtype: str) -> tuple[str, list[dict[str, Any]]]:
            try:
                if rtype == "Coverage":
                    items = await self.search("Coverage", {"beneficiary": patient_ref})
                elif rtype == "Encounter":
                    items = await self.search(
                        "Encounter", {"patient": patient_id, "_sort": "-date"}
                    )
                elif rtype == "DocumentReference":
                    items = await self.search(
                        "DocumentReference", {"patient": patient_id, "_sort": "-date"}
                    )
                elif rtype == "Observation":
                    items = await self.search(
                        "Observation",
                        {"patient": patient_id, "_sort": "-date", "_count": "100"},
                    )
                else:
                    items = await self.search(rtype, {"patient": patient_id})
                return rtype, items
            except FhirError as e:
                logger.warning("fhir search failed for %s: %s", rtype, e)
                return rtype, []

        patient_task = asyncio.create_task(self.read("Patient", patient_id))
        searches = await asyncio.gather(*(fetch(r) for r in include))
        record: dict[str, list[dict[str, Any]]] = dict(searches)
        record["Patient"] = [await patient_task]
        return record

    # ------------------------------------------------------------- internals

    async def _request(
        self,
        method: str,
        url: str,
        ctx: SharpContext,
        *,
        params: dict[str, Any] | None = None,
        json: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        client = await self._get_client()
        headers = {
            "Authorization": f"Bearer {ctx.access_token}" if ctx.access_token else "",
            "Accept": "application/fhir+json",
        }
        if json is not None:
            headers["Content-Type"] = "application/fhir+json"
        # Open test servers (HAPI) reject empty Authorization — drop it.
        if not ctx.access_token:
            headers.pop("Authorization", None)

        backoff = 0.5
        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                resp = await client.request(
                    method, url, params=params, json=json, headers=headers
                )
            except httpx.HTTPError as e:  # network / timeout
                last_exc = e
                logger.warning("fhir %s %s attempt %d failed: %s", method, url, attempt, e)
                await asyncio.sleep(backoff)
                backoff *= 2
                continue

            audit_log(
                "fhir.request",
                trace_id=ctx.trace_id,
                method=method,
                url=url,
                status=resp.status_code,
                user=ctx.user.id if ctx.user else None,
            )

            if resp.status_code in (429, 502, 503, 504) and attempt < 2:
                await asyncio.sleep(backoff)
                backoff *= 2
                continue

            if resp.status_code >= 400:
                outcome: dict[str, Any] | None = None
                try:
                    outcome = resp.json()
                except Exception:
                    outcome = None
                msg = _outcome_message(outcome) or resp.text[:200]
                raise FhirError(resp.status_code, msg, outcome)

            if resp.status_code == 204 or not resp.content:
                return {}
            return resp.json()

        raise FhirError(0, f"network error after retries: {last_exc}")


def _next_link(bundle: dict[str, Any]) -> str | None:
    for link in bundle.get("link", []) or []:
        if link.get("relation") == "next":
            return link.get("url")
    return None


def _outcome_message(outcome: dict[str, Any] | None) -> str | None:
    if not outcome or outcome.get("resourceType") != "OperationOutcome":
        return None
    issues = outcome.get("issue") or []
    if not issues:
        return None
    parts = []
    for issue in issues:
        d = issue.get("diagnostics") or issue.get("details", {}).get("text")
        if d:
            parts.append(d)
    return "; ".join(parts) or None
