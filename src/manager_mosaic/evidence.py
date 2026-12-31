"""Evidence-object/v1 validation for the manager mosaic package."""

from __future__ import annotations

from datetime import date
from typing import Any

from jsonschema import Draft202012Validator

from manager_mosaic.model import load_schema


def load_evidence_schema() -> dict[str, Any]:
    """Load the packaged evidence-object/v1 JSON Schema.

    The schema ships inside the package (``manager_mosaic/schemas``) and is read
    through package resources, so validation works from an installed wheel and
    not only from a source checkout.
    """
    return load_schema("evidence-object-v1")


def validate_evidence_object(payload: Any) -> list[str]:
    """Return all schema and document-identity violations for an evidence object.

    ``payload`` is any parsed-JSON value (for example the result of
    ``json.load``), not only a mapping. An empty list means the payload is
    valid. A non-object root (``null``, an array, a number, a boolean or a
    string) is reported as the schema's root type violation rather than
    raising. For object roots, the ``excerpt`` key must be present even when
    its value is ``null``; a wholly absent key is rejected.
    """
    violations: list[str] = []
    is_object = isinstance(payload, dict)
    if is_object and "excerpt" not in payload:
        violations.append(
            "excerpt key must be present (string or explicit null); positional anchors alone are insufficient"
        )
    if is_object:
        evidence_id = payload.get("evidence_id")
        if isinstance(evidence_id, str) and not evidence_id.strip():
            violations.append(f"evidence_id must be a non-blank string, got {evidence_id!r}")

    validator = Draft202012Validator(load_evidence_schema())
    for error in sorted(validator.iter_errors(payload), key=lambda item: list(item.path)):
        violations.append(error.message)
    if is_object:
        violations.extend(_check_document_identity(payload))
    return violations


def _check_document_identity(payload: dict[str, Any]) -> list[str]:
    """Check identity relationships beyond the individual schema fields."""
    document = payload.get("document_ref")
    if not isinstance(document, dict):
        return []
    violations = []
    locator = payload.get("locator")
    if (
        isinstance(locator, dict)
        and "page" in document
        and "page" in locator
        and document["page"] != locator["page"]
    ):
        violations.append("document_ref.page conflicts with locator.page")
    key = document.get("doc_key")
    if isinstance(key, str):
        as_of = key.rsplit("/", 1)[-1]
        if as_of != "unknown":
            try:
                if date.fromisoformat(as_of).isoformat() != as_of:
                    raise ValueError("non-canonical date")
            except ValueError:
                violations.append(
                    "document_ref.doc_key as_of must be an ISO calendar date or unknown"
                )
    supersedes = document.get("supersedes")
    if isinstance(supersedes, str) and supersedes == document.get("sha256"):
        violations.append("document_ref.supersedes must name an earlier byte version")
    return violations
