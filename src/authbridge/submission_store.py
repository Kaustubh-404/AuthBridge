"""In-memory store for in-flight prior-authorization submissions.

The PA workflow spans three tools (`submit_pa_request` → `check_pa_status` →
`generate_appeal_letter`). The shadow payer needs to read what was
submitted in order to render a verdict, and the appeal tool needs to
reference the original justification. We keep that state in a tiny
process-local dict keyed by submission_id.

In production this is replaced by a durable store (Postgres / DynamoDB / a
FHIR Task with extension fields). For the hackathon, ephemeral is fine —
each agent run is a single Python process.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from typing import Any

_lock = threading.Lock()
_store: dict[str, "SubmissionRecord"] = {}


@dataclass
class SubmissionRecord:
    submission_id: str
    payer_id: str
    service_code: str
    service_display: str
    indication_icd10: list[str]
    payer_policy_summary: str = ""
    evidence_packet: dict[str, Any] = field(default_factory=dict)
    justification_letter: str = ""
    bundle: dict[str, Any] = field(default_factory=dict)
    decision: dict[str, Any] | None = None  # populated by shadow payer


def put(record: SubmissionRecord) -> None:
    with _lock:
        _store[record.submission_id] = record


def get(submission_id: str) -> SubmissionRecord | None:
    with _lock:
        return _store.get(submission_id)


def update_decision(submission_id: str, decision: dict[str, Any]) -> None:
    with _lock:
        if (rec := _store.get(submission_id)) is not None:
            rec.decision = decision


def clear() -> None:
    with _lock:
        _store.clear()
