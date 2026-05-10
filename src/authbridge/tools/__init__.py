"""The seven AuthBridge MCP tools.

Each tool is a single async function and a JSON schema. They are registered
on the MCP server in `authbridge.server`.

Tool index
----------
1. get_patient_pa_context        — pull the relevant slice of the FHIR record
2. check_coverage_requirements   — does this order need PA? what evidence?
3. gather_clinical_evidence      — collect prior treatments, labs, imaging
4. generate_pa_justification     — Claude writes the clinical narrative
5. submit_pa_request             — build & POST the Da Vinci PAS Bundle
6. check_pa_status               — poll the payer for the decision
7. generate_appeal_letter        — Claude writes the appeal on denial
"""

from .patient_context import get_patient_pa_context, GET_PATIENT_PA_CONTEXT_SCHEMA
from .coverage import check_coverage_requirements, CHECK_COVERAGE_REQUIREMENTS_SCHEMA
from .evidence import gather_clinical_evidence, GATHER_CLINICAL_EVIDENCE_SCHEMA
from .justification import (
    generate_pa_justification,
    GENERATE_PA_JUSTIFICATION_SCHEMA,
)
from .submission import submit_pa_request, SUBMIT_PA_REQUEST_SCHEMA
from .status import check_pa_status, CHECK_PA_STATUS_SCHEMA
from .appeal import generate_appeal_letter, GENERATE_APPEAL_LETTER_SCHEMA


TOOL_REGISTRY = {
    "get_patient_pa_context": (
        get_patient_pa_context,
        GET_PATIENT_PA_CONTEXT_SCHEMA,
    ),
    "check_coverage_requirements": (
        check_coverage_requirements,
        CHECK_COVERAGE_REQUIREMENTS_SCHEMA,
    ),
    "gather_clinical_evidence": (
        gather_clinical_evidence,
        GATHER_CLINICAL_EVIDENCE_SCHEMA,
    ),
    "generate_pa_justification": (
        generate_pa_justification,
        GENERATE_PA_JUSTIFICATION_SCHEMA,
    ),
    "submit_pa_request": (submit_pa_request, SUBMIT_PA_REQUEST_SCHEMA),
    "check_pa_status": (check_pa_status, CHECK_PA_STATUS_SCHEMA),
    "generate_appeal_letter": (
        generate_appeal_letter,
        GENERATE_APPEAL_LETTER_SCHEMA,
    ),
}

__all__ = [
    "TOOL_REGISTRY",
    "get_patient_pa_context",
    "check_coverage_requirements",
    "gather_clinical_evidence",
    "generate_pa_justification",
    "submit_pa_request",
    "check_pa_status",
    "generate_appeal_letter",
]
