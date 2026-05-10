"""Payer coverage policy store.

In production this would be backed by:
  - The Da Vinci CRD service (CDS Hooks card returned by the payer), and
  - The payer's DTR Questionnaire bundle (Da Vinci Documentation Templates and Rules).

For the hackathon demo we ship JSON snapshots of three real payer policies in
`data/payer_policies/` so the agent can run end-to-end against the public
HAPI test FHIR server (which doesn't host a Da Vinci CRD endpoint).

When deployed against a real payer (Aetna's CRD endpoint, UHC's, Anthem's),
swap `LocalPolicyStore` for `CrdPolicyStore` and the tools call signature
stays identical.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_POLICY_DIR = Path(__file__).resolve().parents[2] / "data" / "payer_policies"


@dataclass
class CoverageRequirement:
    """A single payer's coverage rule for a service or medication."""

    payer: str
    payer_id: str
    service_code: str
    service_system: str
    service_display: str
    pa_required: bool
    criteria_summary: str
    required_evidence: list[str] = field(default_factory=list)
    step_therapy: list[str] = field(default_factory=list)
    typical_turnaround_hours: int = 72
    appeal_success_rate: float = 0.82
    policy_url: str | None = None
    cpt_codes: list[str] = field(default_factory=list)
    icd10_indications: list[str] = field(default_factory=list)


class PolicyStore:
    """In-memory coverage requirements indexed by (payer_id, service_code)."""

    def __init__(self, policy_dir: Path | None = None):
        self._dir = policy_dir or DEFAULT_POLICY_DIR
        self._index: dict[tuple[str, str], CoverageRequirement] = {}
        self._loaded = False

    def _load(self) -> None:
        if self._loaded:
            return
        if not self._dir.exists():
            logger.warning("policy dir %s missing — using bundled defaults", self._dir)
            self._loaded = True
            return
        for p in sorted(self._dir.glob("*.json")):
            try:
                data = json.loads(p.read_text())
                req = CoverageRequirement(**data)
                self._index[(req.payer_id, req.service_code)] = req
            except Exception as e:
                logger.error("failed to load policy %s: %s", p, e)
        self._loaded = True
        logger.info("loaded %d coverage policies", len(self._index))

    def lookup(
        self, *, payer_id: str, service_code: str
    ) -> CoverageRequirement | None:
        """Return the coverage requirement for this payer + service."""
        self._load()
        if hit := self._index.get((payer_id, service_code)):
            return hit
        # Fall back to a permissive default so the agent can still demo the
        # workflow against a payer/code we haven't pre-loaded.
        return CoverageRequirement(
            payer=f"Payer {payer_id}",
            payer_id=payer_id,
            service_code=service_code,
            service_system="http://www.ama-assn.org/go/cpt",
            service_display=f"Service {service_code}",
            pa_required=True,
            criteria_summary=(
                "No specific policy on file. Default to medical necessity attestation "
                "with supporting clinical documentation per the payer's general PA policy."
            ),
            required_evidence=[
                "Diagnosis with ICD-10 code",
                "Clinical history relevant to indication",
                "Prior treatments tried and outcomes",
                "Provider attestation of medical necessity",
            ],
        )

    def all_for_payer(self, payer_id: str) -> list[CoverageRequirement]:
        self._load()
        return [r for (pid, _), r in self._index.items() if pid == payer_id]


_default_store: PolicyStore | None = None


def get_policy_store() -> PolicyStore:
    global _default_store
    if _default_store is None:
        _default_store = PolicyStore()
    return _default_store
