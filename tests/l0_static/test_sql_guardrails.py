"""Static structural guardrails over the SUT's SQL.

Each test asserts the CORRECT behaviour. Tests for open defects carry
expect_defect(...) and therefore xfail(strict=True): when Dev lands the fix the
test XPASSes, strict turns that into a failure, and we are forced to flip the
register. The suite keeps itself honest.
"""

from __future__ import annotations

import re

import pytest

from caqh_qa.defects import expect_defect

pytestmark = pytest.mark.layer("L0")


# --------------------------------------------------------------- hygiene (pass)

def test_no_select_star(all_sql):
    offenders = [n for n, a in all_sql.items() if a.has_select_star]
    assert not offenders, f"SELECT * found in: {offenders}"


def test_nolock_hint_applied_consistently(all_sql):
    """Mixed hinting = mixed isolation within one statement. Either all or none."""
    for name, analyzer in all_sql.items():
        table_refs = len(re.findall(r"\b(?:from|join)\s+\w+\s+(?:as\s+)?\w*",
                                    analyzer.lowered))
        nolocks = analyzer.lowered.count("with (nolock)")
        if nolocks == 0:
            continue
        assert nolocks >= table_refs - 1, (
            f"{name}: {nolocks} NOLOCK hints for ~{table_refs} table refs - "
            f"inconsistent isolation within one statement"
        )


def test_business_literals_are_the_expected_inventory(all_sql):
    """Freeze the business-literal surface so any change forces a review.

    These are hardcoded in SQL rather than configured (DEF-038 adjacent). We do
    not assert that is correct - only that the set has not changed silently.
    """
    expected = {
        "CAQH ID", "Awaiting CAQH", "HealthSpring",
        "Initial Credentialing", "Recredentialing", "N", "Y",
    }
    found: set[str] = set()
    for analyzer in all_sql.values():
        found |= {m.group(1) for m in re.finditer(r"'([^']+)'", analyzer.normalised)}
    unexpected = {
        f for f in found
        if not re.fullmatch(r"[\d.\-:/ ]*", f) and f not in expected
    }
    assert not unexpected, (
        f"New business literals in SQL: {sorted(unexpected)}. "
        f"Confirm intent, then add to the expected inventory."
    )


# ------------------------------------------------------------ DEF-008 DISTINCT

@expect_defect("DEF-008")
@pytest.mark.defect("DEF-008")
@pytest.mark.rule("BR-01")
def test_id_list_query_selects_distinct_practitioners(sql):
    """One practitioner must appear once, whatever the entityAssignment fan-out."""
    analyzer = sql("get_practitioner_PR_id_query")
    assert analyzer.has_distinct, (
        "get_practitioner_PR_id_query has no DISTINCT: entityAssignment / "
        "PractitionerProfessionalIDs fan-out yields duplicate practitioner_ids, "
        "so a practitioner is processed N times per run."
    )


@expect_defect("DEF-008")
@pytest.mark.defect("DEF-008")
def test_count_query_counts_distinct_practitioners(sql):
    """count(*) counts joined rows, not practitioners - so logged totals mislead."""
    analyzer = sql("get_practitioner_count_query")
    args = [a.lower() for a in analyzer.count_arguments]
    assert args, "no COUNT(...) found"
    assert all("distinct" in a for a in args), (
        f"COUNT arguments {analyzer.count_arguments} count joined rows. "
        f"Expected COUNT(DISTINCT p.PractitionerID)."
    )


# ---------------------------------------------------------- DEF-009 watermark

@expect_defect("DEF-009")
@pytest.mark.defect("DEF-009")
def test_detail_query_is_constrained_to_the_same_window(sql):
    """The ID-list query filters on ea.ChangedOn; the detail query does not.

    Consequence: the detail query re-reads current state and can attach a
    DIFFERENT entityAssignment row, so credentialing_type is non-deterministic
    against the row that qualified for selection.
    """
    analyzer = sql("get_practitioner_query")
    assert "changedon" in analyzer.lowered, (
        "Detail query has no ChangedOn constraint. It selects by practitioner_id "
        "only, so credentialing_type / dates may derive from a different "
        "entityAssignment row than the one that satisfied selection."
    )


# ------------------------------------------------ DEF-005 ParentRecID ambiguity

@expect_defect("DEF-005")
@pytest.mark.defect("DEF-005")
@pytest.mark.requires_ba_decision("Q6")
def test_entity_assignment_join_has_parent_type_discriminator(sql):
    """`ea.ParentRecID = p.PractitionerID` with no type column is a value-space
    collision risk if entityAssignments serves multiple parent entity types."""
    analyzer = sql("get_practitioner_count_query")
    ea_joins = [j for j in analyzer.joins if j.alias == "ea"]
    assert ea_joins, "no entityAssignments join found"
    on_clause = ea_joins[0].on_sql.lower()
    discriminators = ("parentrectype", "parenttype", "recordtype", "parententitytype")
    assert any(d in on_clause for d in discriminators), (
        f"entityAssignments joined on ParentRecID with no parent-type "
        f"discriminator: {ea_joins[0].on_sql}"
    )


# ------------------------------------------------------------ DEF-037 dead joins

@expect_defect("DEF-037")
@pytest.mark.defect("DEF-037")
def test_no_functionally_dead_joins(sql):
    """A join whose only surviving references are Archived guards contributes
    nothing but row multiplication and query cost."""
    analyzer = sql("get_practitioner_count_query")
    dead = analyzer.functionally_dead_aliases
    assert not dead, (
        f"Functionally dead joins {sorted(dead)}: referenced only by Archived "
        f"guards. They add fan-out risk and cost without affecting the result."
    )


# --------------------------------------------------- DEF-036 archived predicate

@expect_defect("DEF-036")
@pytest.mark.defect("DEF-036")
def test_archived_predicates_use_a_consistent_form(all_sql):
    """Main queries use (X.Archived = 'N' OR X.Archived IS NULL);
    provider_type_query uses Archived = 'N' only, silently excluding NULLs."""
    strict, lenient = [], []
    for name, analyzer in all_sql.items():
        for predicate in analyzer.archived_predicates:
            (lenient if "is null" in predicate.lower() else strict).append(
                f"{name}: {predicate}"
            )
    assert not (strict and lenient), (
        "Inconsistent Archived semantics across queries.\n"
        f"  NULL-tolerant ({len(lenient)}): {lenient[:3]}\n"
        f"  NULL-excluding ({len(strict)}): {strict[:3]}\n"
        "A NULL Archived value is included by one form and excluded by the other."
    )


# ------------------------------------------------ DEF-004 / DEF-010 address rank

@expect_defect("DEF-004")
@pytest.mark.defect("DEF-004")
@pytest.mark.rule("BR-04")
def test_service_address_filter_is_inside_the_ranked_subquery(sql):
    """ROW_NUMBER() ranks ALL address types, then the outer query keeps only
    'Service'. A practitioner whose newest address is Mail therefore yields zero
    rows and falls out, despite having a valid Service address."""
    analyzer = sql("add_practitioner_query")
    ranked = analyzer.window_selects
    assert ranked, "no ROW_NUMBER()/window function found - review this guardrail"
    assert any(
        analyzer.select_contains_predicate(sel, "'service'") for sel in ranked
    ), (
        "AddressTypeName='Service' is not constrained inside the ranked SELECT. "
        "Ranking must be applied to Service addresses only, not filtered after."
    )


@expect_defect("DEF-010")
@pytest.mark.defect("DEF-010")
@pytest.mark.outcome(28)
def test_retry_address_query_restricts_to_service_addresses(sql):
    """The Glue 2 variant omits the Service filter entirely, so a Mail or
    Billing address can be transmitted to CAQH as a practice location."""
    analyzer = sql("retry_status_address_query")
    assert "'service'" in analyzer.lowered, (
        "retry_status_address_query has no AddressTypeName='Service' predicate: "
        "non-Service addresses can be published to CAQH."
    )


# ------------------------------------------------------- DEF-031 IN-clause types

@pytest.mark.defect("DEF-031")
def test_in_clause_does_not_quote_integer_ids(all_sql):
    """Glue 1 emits `in (56571190)` - correct. Glue 2 builds
    `",".join(f"'{pid}'")`, forcing an implicit VARCHAR->INT conversion that
    can defeat index seeks. Guard both."""
    offenders = []
    for name, analyzer in all_sql.items():
        for literal in analyzer.in_clause_literals:
            items = [i.strip() for i in literal.split(",") if i.strip()]
            quoted_ints = [i for i in items if re.fullmatch(r"'\d+'", i)]
            if quoted_ints:
                offenders.append(f"{name}: {quoted_ints[:3]}")
    assert not offenders, (
        f"Integer IDs quoted as strings in IN clauses: {offenders}. "
        f"Causes implicit conversion against an INT column."
    )


# ------------------------------------------------------- LOG-04 explicit casting

@expect_defect("LOG-04")
@pytest.mark.defect("LOG-04")
def test_text_columns_are_explicitly_cast(sql):
    """practitioner_id is CAST to varchar; npi / names are not. Their Python
    type therefore depends on per-chunk pandas dtype inference, which can crash
    normalize_text_value (.lower on int) or lxml (.text = int)."""
    analyzer = sql("get_practitioner_query")
    required = ["npi", "first_name", "last_name"]
    uncast = [
        alias for alias in required
        if not re.search(
            rf"cast\s*\([^)]*\)\s*as\s+{alias}\b", analyzer.lowered
        )
        and not re.search(rf"coalesce\s*\([^)]*\)\s*as\s+{alias}\b", analyzer.lowered)
    ]
    assert not uncast, (
        f"Columns not explicitly CAST/COALESCEd to varchar: {uncast}. "
        f"practitioner_id is cast; these are not, so dtype varies by chunk."
    )


# ----------------------------------------------------------------- completeness

def test_every_expected_sql_constant_has_a_captured_file(settings):
    from caqh_qa.sql_analysis import TODO_MARKER

    sql_dir = settings.paths.abs("captured_sql")
    missing = [
        name for name in settings.sut.sql_constants
        if not (sql_dir / f"{name}.sql").exists()
    ]
    assert not missing, (
        f"No captured baseline for: {missing}. "
        f"Create resources/sql/captured/<name>.sql (a file containing "
        f"{TODO_MARKER} is acceptable as a placeholder)."
    )