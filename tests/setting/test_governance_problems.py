"""The governance warnings ``ducta check`` sums up: missing owners and contracts, and PII.

Each code is produced by a project written to disk and validated as ``ducta check`` does
(``validate_project``), so the test sees what the user would.
"""

from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from ducta.setting.governance import governance_problems, known_columns
from ducta.setting.project.loader import validate_project
from ducta.setting.project.schema import CatalogEntry

PROJECT = "version: 2\nproject: g\npaths: {input: data, output: out}\n"

OWNED = "metadata: {owner: data-team}\n"

#: bronze writes shop.orders; silver reads it and writes shop.totals.
BRONZE = """\
requires_dates: false
nodes:
  load:
    run: pipelines.shop:load
    inputs: {df: raw.shop.customers}
    outputs: [bronze.shop.orders]
"""

SILVER = """\
requires_dates: false
nodes:
  total:
    run: pipelines.shop:total
    inputs: {df: bronze.shop.orders}
    outputs: [silver.shop.totals]
"""

#: Every dataset owned, the shared one with a contract and every PII list consistent.
CLEAN_CATALOG = """\
raw.shop.customers:
  format: csv
  path: data/customers
  schema: "id INT, email STRING"
  metadata: {owner: data-team, pii: [email]}
bronze.shop.orders:
  format: parquet
  metadata: {owner: data-team, pii: [email]}
  quality: {checks: {row_count: {min: 1}}}
silver.shop.totals:
  format: parquet
  metadata: {owner: data-team, pii: []}
"""


def _project(tmp_path: Path, catalog: str = CLEAN_CATALOG, owned: bool = True, extra: str = ""):
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "ducta.yaml").write_text(PROJECT + extra)
    (tmp_path / "catalog.yaml").write_text(catalog)
    head = OWNED if owned else ""
    (tmp_path / "pipelines" / "bronze.yaml").write_text(head + BRONZE)
    (tmp_path / "pipelines" / "silver.yaml").write_text(head + SILVER)
    return validate_project(tmp_path)


def _codes(problems) -> Dict[str, List[str]]:
    out: Dict[str, List[str]] = {}
    for p in problems:
        out.setdefault(p.code, []).append(p.dataset or p.pipeline)
    return out


def test_a_governed_project_has_nothing_to_say(tmp_path):
    assert governance_problems(_project(tmp_path)) == []


class TestOwnersAndContracts:
    def test_a_pipeline_without_an_owner(self, tmp_path):
        codes = _codes(governance_problems(_project(tmp_path, owned=False)))
        assert sorted(codes["governance.missing_owner"]) == ["bronze", "silver"]

    def test_a_shared_dataset_without_owner_or_contract(self, tmp_path):
        catalog = CLEAN_CATALOG.replace(
            "  metadata: {owner: data-team, pii: [email]}\n  quality: {checks: {row_count: {min: 1}}}\n",
            "  metadata: {pii: [email]}\n",
        )
        problems = governance_problems(_project(tmp_path, catalog))
        codes = _codes(problems)
        assert codes["governance.missing_owner"] == ["bronze.shop.orders"]
        assert codes["governance.missing_contract"] == ["bronze.shop.orders"]
        owner = next(p for p in problems if p.code == "governance.missing_owner")
        assert "read by silver" in owner.message

    def test_a_final_output_without_owner_is_said_to_leave_the_project(self, tmp_path):
        catalog = CLEAN_CATALOG.replace(
            "  metadata: {owner: data-team, pii: []}\n", "  metadata: {pii: []}\n"
        )
        problems = governance_problems(_project(tmp_path, catalog))
        (owner,) = [p for p in problems if p.code == "governance.missing_owner"]
        assert owner.dataset == "silver.shop.totals"
        assert "leaves the project" in owner.message
        # Nobody else reads it, so no contract is asked of it.
        assert "governance.missing_contract" not in _codes(problems)


class TestPii:
    def test_a_pii_column_the_dataset_does_not_state(self, tmp_path):
        catalog = CLEAN_CATALOG.replace("pii: [email]}\n", "pii: [emial]}\n", 1)
        problems = governance_problems(_project(tmp_path, catalog))
        (unknown,) = [p for p in problems if p.code == "governance.pii_unknown_column"]
        assert unknown.dataset == "raw.shop.customers"
        assert unknown.severity == "warning"
        assert "emial" in unknown.message

    def test_a_dataset_built_from_personal_data_that_says_nothing(self, tmp_path):
        catalog = CLEAN_CATALOG.replace(
            "  metadata: {owner: data-team, pii: []}\n", "  metadata: {owner: data-team}\n"
        )
        codes = _codes(governance_problems(_project(tmp_path, catalog)))
        assert codes["governance.pii_downstream"] == ["silver.shop.totals"]

    def test_an_explicit_empty_pii_list_is_an_answer(self, tmp_path):
        codes = _codes(governance_problems(_project(tmp_path)))
        assert "governance.pii_downstream" not in codes


class TestSwitches:
    def test_each_warning_can_be_turned_off(self, tmp_path):
        catalog = (
            CLEAN_CATALOG.replace("owner: data-team, ", "")
            .replace("  quality: {checks: {row_count: {min: 1}}}\n", "")
            .replace("pii: []", "tags: [x]")
        )
        off = (
            "governance:\n"
            "  warnings: {missing_owner: false, missing_contract: false, pii: false}\n"
        )
        assert governance_problems(_project(tmp_path, catalog, owned=False, extra=off)) == []


class TestKnownColumns:
    def test_a_ddl_with_nested_types_and_quoted_names(self):
        entry = CatalogEntry.model_validate(
            {
                "format": "parquet",
                "schema": 'id INT, attrs MAP<STRING, INT>, `full name` STRING, "e-mail" STRING',
            }
        )
        assert known_columns(entry) == ["id", "attrs", "full name", "e-mail"]

    def test_the_contract_schema_check_adds_its_columns(self):
        entry = CatalogEntry.model_validate(
            {
                "format": "parquet",
                "schema": "id INT",
                "quality": {"checks": {"schema": {"expected_columns": ["id", "amount"]}}},
            }
        )
        assert known_columns(entry) == ["id", "amount"]

    def test_an_entry_that_states_nothing(self):
        assert known_columns(CatalogEntry.model_validate({"format": "parquet"})) == []
