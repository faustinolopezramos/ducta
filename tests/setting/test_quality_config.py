"""Data-quality configuration: checks in their own files (quality/pipelines/), what a
block names must exist, advice about columns, and the effective checks before a run."""

from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
import yaml

from ducta.setting.project.compiler import project_spelling
from ducta.setting.project.inspect import quality_plan
from ducta.setting.project.loader import (
    ProjectConfigError,
    compile_project,
    read_project,
    validate_project,
)
from ducta.setting.project.quality_advice import quality_problems

PROJECT = """\
version: 2
project: q
paths: {input: data, output: out}
settings:
  quality:
    profiles:
      keyed: {checks: {duplicates: {columns: [id]}}}
"""
CATALOG = """\
raw.shop.orders:
  format: csv
  path: data/orders.csv
  quality:
    schema: {expected_columns: [id, amount, day]}
silver.shop.orders: {format: parquet}
gold.shop.daily: {format: parquet}
"""
CHECKS = {
    "profile": "keyed",
    "checks": {"null_rate": {"columns": ["amount"], "threshold": 0.0}},
    "gate": {"max_errors": 0, "required_checks": ["null_rate"]},
}
PIPELINE = {
    "requires_dates": False,
    "nodes": {
        "clean": {
            "run": "pipelines.shop:clean",
            "inputs": {"orders": "raw.shop.orders"},
            "outputs": ["silver.shop.orders"],
            "quality": CHECKS,
        },
        "daily": {
            "run": "pipelines.shop:daily",
            "inputs": {"orders": "silver.shop.orders"},
            "outputs": ["gold.shop.daily"],
            "quality": {"row_count": {"min": 1}},
        },
    },
}


def _project(tmp_path: Path, pipeline=None, project=PROJECT, catalog=CATALOG) -> Path:
    (tmp_path / "pipelines").mkdir(parents=True)
    (tmp_path / "ducta.yaml").write_text(project)
    (tmp_path / "catalog.yaml").write_text(catalog)
    (tmp_path / "pipelines" / "shop.yaml").write_text(
        yaml.safe_dump(pipeline or PIPELINE, sort_keys=False)
    )
    return tmp_path


def _write(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False))


def _without_quality(nodes=("clean", "daily")):
    pipeline = yaml.safe_load(yaml.safe_dump(PIPELINE))
    for n in nodes:
        pipeline["nodes"][n].pop("quality")
    return pipeline


def _problems(root: Path) -> list:
    with pytest.raises(ProjectConfigError) as e:
        validate_project(root)
    return [str(p) for p in e.value.problems]


class TestQualityFiles:
    def test_a_pipeline_file_and_a_node_file_compile_like_inline_checks(self, tmp_path):
        inline = compile_project(validate_project(_project(tmp_path / "a")))
        root = _project(tmp_path / "b", _without_quality())
        _write(root / "quality/pipelines/shop.yaml", {"clean": {"quality": CHECKS}})
        _write(root / "quality/pipelines/shop/daily.yaml", {"quality": {"row_count": {"min": 1}}})
        assert compile_project(validate_project(root)) == inline

    def test_it_remembers_where_each_block_lives(self, tmp_path):
        root = _project(tmp_path, _without_quality())
        _write(root / "quality/pipelines/shop.yaml", {"clean": {"quality": CHECKS}})
        _write(root / "quality/pipelines/shop/daily.yaml", {"quality": {"row_count": {"min": 1}}})
        homes = read_project(root).quality_homes
        assert homes[("shop", "clean")] == (root / "quality/pipelines/shop.yaml", "pipeline")
        assert homes[("shop", "daily")] == (root / "quality/pipelines/shop/daily.yaml", "node")

    def test_errors_inside_a_quality_file_name_its_line(self, tmp_path):
        root = _project(tmp_path, _without_quality(["clean"]))
        bad = {"clean": {"quality": {"null_rate": {"colums": ["amount"]}}}}
        _write(root / "quality/pipelines/shop.yaml", bad)
        problems = _problems(root)
        assert any(
            p.startswith("quality/pipelines/shop.yaml:") and "unknown parameter 'colums'" in p
            for p in problems
        ), problems

    @pytest.mark.parametrize(
        "path, data, expected",
        [
            (
                "shop.yaml",
                {"claen": {"quality": CHECKS}},
                "'claen' is not a node of pipeline 'shop' (did you mean 'clean'?)",
            ),
            (
                "shp.yaml",
                {"clean": {"quality": CHECKS}},
                "'shp' is not a pipeline (did you mean 'shop'?)",
            ),
            ("shop.yaml", {"clean": {"run": "x:y"}}, "'run' cannot live in a quality file"),
            (
                "shop/x/clean.yaml",
                {"quality": CHECKS},
                "quality files are quality/pipelines/<pipeline>",
            ),
        ],
    )
    def test_a_name_that_matches_nothing_is_an_error(self, tmp_path, path, data, expected):
        root = _project(tmp_path, _without_quality(["clean"]))
        _write(root / "quality/pipelines" / path, data)
        assert any(expected in p for p in _problems(root)), _problems(root)

    def test_a_block_in_two_places_is_an_error(self, tmp_path):
        root = _project(tmp_path)  # clean keeps its inline quality
        _write(root / "quality/pipelines/shop.yaml", {"clean": {"quality": CHECKS}})
        assert any("'quality' is also written in pipelines/shop.yaml" in p for p in _problems(root))

    def test_a_node_in_both_quality_files_is_an_error(self, tmp_path):
        root = _project(tmp_path, _without_quality(["daily"]))
        _write(root / "quality/pipelines/shop.yaml", {"daily": {"quality": {"row_count": {}}}})
        _write(root / "quality/pipelines/shop/daily.yaml", {"quality": {"row_count": {}}})
        assert any("keep them in one file" in p for p in _problems(root))

    def test_environment_overrides_reach_checks_kept_in_a_file(self, tmp_path):
        project = PROJECT + (
            "environments:\n  prod:\n    pipelines.shop.nodes.clean.quality.gate.on_fail: stop_all\n"
        )
        root = _project(tmp_path, _without_quality(["clean"]), project=project)
        _write(root / "quality/pipelines/shop.yaml", {"clean": {"quality": CHECKS}})
        gate = compile_project(validate_project(root, "prod"))["nodes_config"]["clean"][
            "data_quality"
        ]["quality_gate"]
        assert gate["behavior"] == "stop_all"

    def test_other_files_in_quality_are_left_alone(self, tmp_path):
        # quality/*.yaml standalone check files (for `ducta quality run -c`) predate this.
        root = _project(tmp_path)
        _write(root / "quality/orders_checks.yaml", {"checks": {"row_count": {"min": 1}}})
        validate_project(root)


class TestWhatABlockNamesMustExist:
    def _with(self, tmp_path, quality):
        pipeline = yaml.safe_load(yaml.safe_dump(PIPELINE))
        pipeline["nodes"]["clean"]["quality"] = quality
        return _problems(_project(tmp_path, pipeline))

    def test_an_unknown_profile(self, tmp_path):
        problems = self._with(tmp_path, {**CHECKS, "profile": "keyd"})
        assert any(
            "'keyd' is not a profile (defined: keyed) (did you mean 'keyed'?)" in p
            for p in problems
        )

    def test_a_required_check_the_block_does_not_have(self, tmp_path):
        problems = self._with(tmp_path, {**CHECKS, "gate": {"required_checks": ["schema"]}})
        assert any(
            "'schema' is not a check of this block" in p and "block every run" in p
            for p in problems
        )

    def test_a_profile_s_checks_count_for_the_gate(self, tmp_path):
        pipeline = yaml.safe_load(yaml.safe_dump(PIPELINE))
        pipeline["nodes"]["clean"]["quality"]["gate"] = {"required_checks": ["duplicates"]}
        validate_project(_project(tmp_path, pipeline))

    def test_a_score_weight_for_a_misspelt_check(self, tmp_path):
        gate = {"score_threshold": 0.8, "score_weights": {"nul_rate": 1.0}}
        problems = self._with(tmp_path, {**CHECKS, "gate": gate})
        assert any(
            "'nul_rate' is not a check of this block (did you mean 'null_rate'?)" in p
            for p in problems
        )

    def test_an_invalid_severity(self, tmp_path):
        checks = {"null_rate": {"columns": ["amount"], "severity": "warn"}}
        problems = self._with(tmp_path, {"checks": checks})
        assert any(
            "severity 'warn' is not one of error, warning (did you mean 'warning'?)" in p
            for p in problems
        )

    def test_severity_in_capitals_is_fine(self, tmp_path):
        pipeline = yaml.safe_load(yaml.safe_dump(PIPELINE))
        pipeline["nodes"]["clean"]["quality"]["checks"]["null_rate"]["severity"] = "WARNING"
        validate_project(_project(tmp_path, pipeline))

    def test_consume_from_is_rejected_with_the_reason(self, tmp_path):
        problems = self._with(tmp_path, {**CHECKS, "gate": {"consume_from": "x"}})
        assert any("gate.consume_from is not read by Ducta" in p for p in problems)


class TestColumnAdvice:
    def test_a_column_the_contract_does_not_declare_is_a_warning(self, tmp_path):
        pipeline = yaml.safe_load(yaml.safe_dump(PIPELINE))
        pipeline["nodes"]["clean"]["input_checks"] = {
            "orders": {"null_rate": {"columns": ["amout", "id"]}}
        }
        (problem,) = quality_problems(validate_project(_project(tmp_path, pipeline)))
        assert problem.severity == "warning" and problem.code == "quality.unknown_column"
        assert problem.dataset == "raw.shop.orders" and problem.node == "clean"
        assert "names column 'amout'" in problem.message
        assert "did you mean 'amount'?" in problem.message

    def test_no_declared_columns_means_no_advice(self, tmp_path):
        assert quality_problems(validate_project(_project(tmp_path))) == []


class TestQualityPlan:
    def test_it_shows_what_each_node_checks_and_where_it_comes_from(self, tmp_path):
        root = _project(tmp_path, _without_quality(["clean"]))
        _write(root / "quality/pipelines/shop.yaml", {"clean": {"quality": CHECKS}})
        plan = quality_plan(root, None)["shop"]
        clean = plan["clean"]
        assert clean["inputs"]["orders (raw.shop.orders)"]["from"].startswith(
            "contract of raw.shop.orders (catalog.yaml:"
        )
        assert clean["output"]["from"].startswith("quality/pipelines/shop.yaml:")
        assert clean["output"]["checks"] == ["duplicates (profile)", "null_rate"]
        assert clean["output"]["gate"]["max_errors"] == 0
        assert plan["daily"]["inputs"]["orders (silver.shop.orders)"] == "not checked"


def test_engine_names_are_shown_as_the_files_spell_them():
    assert (
        project_spelling("data_quality.quality_gate.min_pass_rate") == "quality.gate.min_pass_rate"
    )
    assert project_spelling("sanity_checks.inputs.orders") == "input_checks.orders"
    assert project_spelling("my_data_quality") == "my_data_quality"


def test_the_editor_schemas_cover_both_quality_files():
    from ducta.setting.project.schema import json_schema

    defs = json_schema()["$defs"]
    node = defs["quality_node"]
    assert set(node["properties"]) == {"quality", "input_checks"}
    assert defs["quality_pipeline"]["additionalProperties"]["properties"] == node["properties"]


def test_a_quality_file_is_read_in_toml_too(tmp_path):
    root = _project(tmp_path, _without_quality(["daily"]))
    path = root / "quality/pipelines/shop/daily.toml"
    path.parent.mkdir(parents=True)
    path.write_text(
        textwrap.dedent("""\
        [quality.row_count]
        min = 1
    """)
    )
    nodes = compile_project(validate_project(root))["nodes_config"]
    assert nodes["daily"]["data_quality"]["checks"] == {"row_count": {"min": 1}}


def test_a_profile_defined_only_for_an_environment_is_not_a_typo(tmp_path):
    project = PROJECT + (
        "environments:\n  prod:\n    settings.quality.profiles.release: "
        "{checks: {row_count: {min: 1}}}\n"
    )
    pipeline = yaml.safe_load(yaml.safe_dump(PIPELINE))
    pipeline["nodes"]["daily"]["quality"] = {"profile": "release"}
    root = _project(tmp_path, pipeline, project=project)
    validate_project(root)
    validate_project(root, "prod")
