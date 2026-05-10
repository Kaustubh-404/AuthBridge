"""HIPAA-aligned audit logging.

Every PHI access, FHIR call, and PA submission is journaled to a
JSON-Lines audit log. The log includes the SHARP trace ID, the SMART user
identity (if available), and the action — but never the PHI itself. This
gives the calling organization an auditable record sufficient for the
HIPAA Security Rule §164.312(b) audit controls requirement and the
ASTP/ONC §170.315(d) certification criteria.

In production, replace the file sink with the org's SIEM (Splunk, Datadog,
or a HEALTHIX-aware audit pipeline).
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_path: Path | None = None


def _resolve_path() -> Path:
    global _path
    if _path is None:
        raw = os.environ.get("AUDIT_LOG_PATH", "./logs/audit.jsonl")
        p = Path(raw).expanduser()
        p.parent.mkdir(parents=True, exist_ok=True)
        _path = p
    return _path


def audit_log(event: str, **fields: Any) -> None:
    """Append a single audit event.

    Never include PHI in `fields`. Use resource references (e.g. `Patient/123`)
    rather than names, dates of birth, or clinical content.
    """
    record: dict[str, Any] = {
        "ts": time.time(),
        "event": event,
        **fields,
    }
    line = json.dumps(record, separators=(",", ":"), default=str)
    try:
        with _lock:
            with _resolve_path().open("a", encoding="utf-8") as f:
                f.write(line + "\n")
    except Exception as e:  # never let audit failure break the request
        logger.error("audit_log write failed: %s | event=%s", e, line)
