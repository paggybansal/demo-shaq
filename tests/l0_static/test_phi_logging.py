"""LOG-01 - PHI/PII written to CloudWatch.

Observed in production: full name, NPI, DOB and CAQH ID on one line, plus the
entire CAQH profile XML logged twice per record.
"""

from __future__ import annotations

import ast

import pytest

from caqh_qa.defects import expect_defect

pytestmark = [pytest.mark.layer("L0"), pytest.mark.requires_sut]

SENSITIVE = {
    "payload", "request_payload", "status_response", "info_response", "response",
    "final_xml_data", "xml_data", "xml_message", "row", "record", "practitioner",
    "first_name", "last_name", "birth_date", "npi", "caqh_id", "secret",
    "credentials", "password", "token",
}
NON_DEBUG = {"info", "warning", "warn", "error", "critical", "exception"}


def _interpolated_names(node: ast.AST) -> set[str]:
    """Names interpolated into an f-string or %/.format expression."""
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Name):
            names.add(child.id)
        elif isinstance(child, ast.Attribute):
            names.add(child.attr)
        elif isinstance(child, ast.Subscript) and isinstance(child.slice, ast.Constant):
            if isinstance(child.slice.value, str):
                names.add(child.slice.value)
    return names


def _findings() -> list[str]:
    from caqh_qa.sut import sut_source_files

    out: list[str] = []
    for path in sut_source_files():
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if not (isinstance(fn, ast.Attribute) and fn.attr in NON_DEBUG):
                continue
            owner = getattr(fn.value, "id", "") or getattr(fn.value, "attr", "")
            if "log" not in owner.lower():
                continue
            for arg in node.args:
                hits = _interpolated_names(arg) & SENSITIVE
                if hits:
                    out.append(
                        f"{path.name}:{node.lineno} logger.{fn.attr}(...) "
                        f"interpolates {sorted(hits)}"
                    )
    return out


@expect_defect("LOG-01")
@pytest.mark.defect("LOG-01")
def test_no_sensitive_values_logged_at_info_or_above():
    findings = _findings()
    assert not findings, (
        f"{len(findings)} log statements interpolate sensitive values at "
        f"INFO or above:\n  " + "\n  ".join(findings[:25]) +
        "\n\nMove to DEBUG (disabled in prod) or redact."
    )