"""Configuration format 2: schema (phase 0) and loader/compiler (phase 2)."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from ducta.setting.project.loader import (
    ProjectConfigError,
    compile_project,
    find_project_root,
    validate_project,
)
from ducta.setting.project.schema import PipelineFile, json_schema

PROJECT = """\
version: 2
project: demo
paths: {input: data, output: out}
settings:
  max_parallel_nodes: 4
environments:
  prod:
    settings: {max_parallel_nodes: 8}
    paths: {output: s3://lake/prod}
    catalog.silver.etl.orders.write.mode: append
    pipelines.etl.nodes.clean.quality.gate.max_errors: 1
"""

CATALOG = """\
raw_orders:
  format: csv
  path: ${paths.input}/orders.csv
  options: {header: true}
  quality: {not_empty: true}
silver.etl.orders:
  format: delta
  write: {mode: overwrite}
gold.sales.totals:
  format: delta
  path: ${paths.output}/${env}/gold/totals
  write:
    mode: merge
    merge: {keys: [order_date]}
"""

PIPELINE = """\
description: demo
requires_dates: false
nodes:
  clean:
    run: pipelines.etl:clean
    inputs: {raw: raw_orders}
    outputs: [silver.etl.orders]
    quality:
      checks: {row_count: {min: 1}}
      gate: {max_errors: 0, on_fail: skip_downstream}
  totals:
    run: pipelines.etl:totals
    inputs: [silver.etl.orders]
    outputs: [gold.sales.totals]
    timeout_seconds: 60
  pull:
    kind: ingest
    ingest: {source: crm, table: customers}
    outputs: [bronze.crm.customers]
    after: [clean]
"""


def _project(
    tmp_path: Path, project=PROJECT, catalog=CATALOG, pipeline=PIPELINE, extra_catalog=""
) -> Path:
    (tmp_path / "pipelines").mkdir()
    (tmp_path / "ducta.yaml").write_text(project)
    (tmp_path / "catalog.yaml").write_text(
        catalog + extra_catalog + "bronze.crm.customers:\n  format: parquet\n"
    )
    (tmp_path / "pipelines" / "etl.yaml").write_text(pipeline)
    return tmp_path


def _compile(root: Path, env=None):
    return compile_project(validate_project(root, env))


class TestCompile:
    def test_the_five_engine_documents(self, tmp_path):
        docs = _compile(_project(tmp_path), "dev")

        g = docs["global_config"]
        assert (g["input_path"], g["output_path"], g["project_name"]) == ("data", "out", "demo")
        assert docs["pipelines_config"]["etl"]["nodes"] == ["clean", "totals", "pull"]

        clean = docs["nodes_config"]["clean"]
        assert (clean["module"], clean["function"]) == ("pipelines.etl", "clean")
        assert clean["input"] == {"raw": "raw_orders"}
        assert clean["data_quality"]["quality_gate"] == {
            "max_errors": 0,
            "behavior": "skip_downstream",
        }
        # The catalog contract of what the node reads becomes its input check.
        assert clean["sanity_checks"]["inputs"]["raw_orders"]["checks"] == {"not_empty": {}}
        assert docs["nodes_config"]["totals"]["timeout"] == 60

    def test_placeholders_become_the_engine_names(self, tmp_path):
        docs = _compile(_project(tmp_path))
        assert docs["input_config"]["raw_orders"]["filepath"] == "${input_path}/orders.csv"
        assert (
            docs["output_config"]["gold.sales.totals"]["filepath"]
            == "${output_path}/${environment}/gold/totals"
        )

    def test_a_dataset_without_path_is_read_where_its_writer_puts_it(self, tmp_path):
        docs = _compile(_project(tmp_path))
        assert "filepath" not in docs["output_config"]["silver.etl.orders"]
        assert (
            docs["input_config"]["silver.etl.orders"]["filepath"]
            == "${output_path}/${environment}/silver/etl/orders"
        )

    def test_a_pathless_dataset_whose_name_gives_no_path_is_an_error(self, tmp_path):
        bad = CATALOG.replace("silver.etl.orders:", "silver_orders:")
        pipeline = PIPELINE.replace("silver.etl.orders", "silver_orders")
        with pytest.raises(ProjectConfigError, match="has no 'path'"):
            validate_project(_project(tmp_path, catalog=bad, pipeline=pipeline))

    def test_write_spec_compiles_to_writer_keys_on_the_output_side_only(self, tmp_path):
        docs = _compile(_project(tmp_path))
        out = docs["output_config"]["gold.sales.totals"]
        assert (out["write_mode"], out["merge"]["keys"]) == ("merge", ["order_date"])
        assert "write_mode" not in docs["input_config"].get("gold.sales.totals", {})

    def test_kinds(self, tmp_path):
        nodes = _compile(_project(tmp_path))["nodes_config"]
        assert nodes["pull"]["type"] == "ingestion"
        assert (nodes["pull"]["source"], nodes["pull"]["table"]) == ("crm", "customers")
        assert nodes["pull"]["dependencies"] == ["clean"]


class TestEnvironments:
    def test_overrides_reach_every_section(self, tmp_path):
        root = _project(tmp_path)
        base, prod = _compile(root, "dev"), _compile(root, "prod")

        assert base["global_config"]["max_parallel_nodes"] == 4
        assert prod["global_config"]["max_parallel_nodes"] == 8
        assert prod["global_config"]["output_path"] == "s3://lake/prod"
        # dotted keys resolve dataset names that contain dots
        assert prod["output_config"]["silver.etl.orders"]["write_mode"] == "append"
        assert base["output_config"]["silver.etl.orders"]["write_mode"] == "overwrite"
        assert prod["nodes_config"]["clean"]["data_quality"]["quality_gate"]["max_errors"] == 1

    def test_sandbox_falls_back_to_its_base_environment(self, tmp_path):
        root = _project(tmp_path, project=PROJECT.replace("  prod:", "  sandbox:"))
        assert _compile(root, "sandbox_ana")["global_config"]["max_parallel_nodes"] == 8

    def test_an_override_is_validated_like_the_base(self, tmp_path):
        root = _project(tmp_path, project=PROJECT + "    settings.max_paralel_nodes: 2\n")
        with pytest.raises(ProjectConfigError, match="did you mean 'max_parallel_nodes'"):
            validate_project(root, "prod")

    def test_a_base_typo_is_located_in_the_base_not_in_the_environment_block(self, tmp_path):
        """With an environment that also has a `settings:` block, a typo in the project's
        own `settings:` was reported at the environment's line."""
        root = _project(
            tmp_path,
            project=PROJECT.replace("  max_parallel_nodes: 4", "  max_paralel_nodes: 4"),
        )
        with pytest.raises(ProjectConfigError) as exc:
            validate_project(root, "prod")
        # `settings:` is on line 4 of the file; the environment's, on line 25.
        assert "ducta.yaml:4" in str(exc.value) and "ducta.yaml:25" not in str(exc.value)


class TestErrorsSayWhere:
    def test_unknown_node_key_names_file_and_line(self, tmp_path):
        bad = PIPELINE.replace("    timeout_seconds: 60\n", "    timeout: 60\n")
        with pytest.raises(ProjectConfigError) as exc:
            validate_project(_project(tmp_path, pipeline=bad))
        assert "pipelines/etl.yaml:" in str(exc.value)
        assert "unknown key 'timeout' — did you mean 'timeout_seconds'?" in str(exc.value)

    def test_a_catalog_typo_gets_a_suggestion_too(self, tmp_path):
        root = _project(tmp_path, extra_catalog="typo.set.data:\n  format: csv\n  pth: x.csv\n")
        with pytest.raises(
            ProjectConfigError, match="unknown dataset key 'pth' — did you mean 'path'"
        ):
            validate_project(root)

    def test_unknown_dataset_is_reported_with_a_suggestion(self, tmp_path):
        bad = PIPELINE.replace("inputs: [silver.etl.orders]", "inputs: [silver.order]")
        with pytest.raises(ProjectConfigError, match="did you mean 'silver.etl.orders'"):
            validate_project(_project(tmp_path, pipeline=bad))

    def test_every_problem_is_reported_not_just_the_first(self, tmp_path):
        bad = PIPELINE.replace("inputs: [silver.etl.orders]", "inputs: [nope]").replace(
            "after: [clean]", "after: [clen]"
        )
        with pytest.raises(ProjectConfigError) as exc:
            validate_project(_project(tmp_path, pipeline=bad))
        assert len(exc.value.problems) == 2

    def test_node_names_are_unique_across_pipelines(self, tmp_path):
        root = _project(tmp_path)
        (root / "pipelines" / "other.yaml").write_text(
            "nodes:\n  clean:\n    run: m:f\n    outputs: []\n"
        )
        with pytest.raises(ProjectConfigError, match="also defined in pipeline"):
            validate_project(root)

    def test_two_writers_of_one_dataset_are_rejected(self, tmp_path):
        bad = PIPELINE.replace("outputs: [gold.sales.totals]", "outputs: [silver.etl.orders]")
        with pytest.raises(ProjectConfigError, match="written by both"):
            validate_project(_project(tmp_path, pipeline=bad))


class TestDetection:
    def test_root_is_found_directly_or_under_config(self, tmp_path):
        root = _project(tmp_path)
        assert find_project_root(root) == root
        nested = tmp_path / "wrapper"
        (nested / "config").mkdir(parents=True)
        (nested / "config" / "ducta.yaml").write_text(PROJECT)
        assert find_project_root(nested) == nested / "config"

    def test_a_manifest_without_version_2_is_not_a_project(self, tmp_path):
        (tmp_path / "ducta.yaml").write_text("project: {type: layered}\nlayers: {}\n")
        assert find_project_root(tmp_path) is None


def test_kind_defaults_to_transform_and_other_kinds_forbid_transform_keys():
    ok = PipelineFile.model_validate({"nodes": {"a": {"run": "m:f"}}})
    assert ok.nodes["a"].kind == "transform"
    with pytest.raises(ValidationError):
        PipelineFile.model_validate(
            {"nodes": {"a": {"kind": "ingest", "run": "m:f", "ingest": {}}}}
        )


def test_json_schema_covers_every_file_kind():
    schema = json_schema()
    assert set(schema["$defs"]) == {
        "project",
        "catalog",
        "pipeline",
        "hyperparams",
        "quality_node",
        "quality_pipeline",
        "profiles",
        "node_template",
        "pipeline_template",
    }


class TestLoadProject:
    """`ducta.load_project`: the public way to get a project's Context from Python."""

    def test_finds_the_project_from_a_directory_inside_it(self, tmp_path):
        import ducta

        root = _project(tmp_path)
        ctx = ducta.load_project(root / "pipelines", env="prod")
        assert ctx.global_config["output_path"] == "s3://lake/prod"
        assert "etl" in ctx.pipelines_config

    def test_no_project_names_the_directory_and_the_way_to_create_one(self, tmp_path):
        import ducta
        from ducta.setting.exceptions import ConfigurationError

        with pytest.raises(ConfigurationError, match="ducta init project"):
            ducta.load_project(tmp_path)


class TestWriteModeDefault:
    """A dataset without `write:` is overwritten, not appended to.

    The Context validates the engine documents with `OutputSchema`, whose
    `write_mode` defaulted to APPEND and was written back into the document —
    so every format-2 output without an explicit mode appended on each run,
    and re-running a pipeline duplicated its data. The writer, the format-2
    schema and the docs all say the default is overwrite.
    """

    def test_an_unset_mode_reaches_the_writer_unset(self, tmp_path):
        import ducta
        from ducta.gate.writers import BaseSparkWriter

        ctx = ducta.load_project(_project(tmp_path), env="dev")
        unset = [n for n, cfg in ctx.output_config.items() if "write_mode" not in cfg]
        assert unset, "the fixture needs an output without write:"
        writer = BaseSparkWriter({})
        assert writer._determine_write_mode(ctx.output_config[unset[0]]) == "overwrite"

    def test_an_explicit_mode_is_kept(self, tmp_path):
        import ducta

        ctx = ducta.load_project(_project(tmp_path), env="prod")
        assert ctx.output_config["silver.etl.orders"]["write_mode"] == "append"


class TestStreamNodes:
    """`stream:` is closed: run settings live in `streaming:`, and typos are errors."""

    @staticmethod
    def _stream_project(tmp_path, stream_yaml: str):
        (tmp_path / "pipelines").mkdir(parents=True, exist_ok=True)
        (tmp_path / "ducta.yaml").write_text(PROJECT)
        (tmp_path / "catalog.yaml").write_text("{}\n")
        (tmp_path / "pipelines" / "s.yaml").write_text(
            "type: streaming\nrequires_dates: false\nnodes:\n  n:\n    kind: stream\n"
            "    stream:\n" + "".join(f"      {line}\n" for line in stream_yaml.splitlines())
        )
        return tmp_path

    def test_streaming_settings_reach_the_block_the_engine_reads(self, tmp_path):
        root = self._stream_project(
            tmp_path,
            "input: {format: kafka, options: {subscribe: t}}\n"
            "output: {format: delta, path: out}\n"
            "streaming: {checkpoint_location: ck, trigger: 10s, output_mode: append}\n",
        )
        node = compile_project(validate_project(root, None))["nodes_config"]["n"]
        assert node["streaming"] == {
            "checkpoint_location": "ck",
            "trigger": {"type": "processing_time", "interval": "10 seconds"},
            "output_mode": "append",
        }
        assert "trigger" not in node and "checkpoint_location" not in node

    @pytest.mark.parametrize(
        "text, interval",
        [("5 minutes", "5 minutes"), ("2h", "2 hours"), ("30sec", "30 seconds")],
    )
    def test_trigger_shorthand(self, tmp_path, text, interval):
        root = self._stream_project(tmp_path, f"streaming: {{trigger: '{text}'}}\n")
        node = compile_project(validate_project(root, None))["nodes_config"]["n"]
        assert node["streaming"]["trigger"] == {"type": "processing_time", "interval": interval}

    def test_terminating_triggers_need_no_interval(self, tmp_path):
        root = self._stream_project(tmp_path, "streaming: {trigger: available_now}\n")
        node = compile_project(validate_project(root, None))["nodes_config"]["n"]
        assert node["streaming"]["trigger"] == {"type": "available_now"}

    def test_a_flat_run_setting_points_at_the_streaming_block(self, tmp_path):
        root = self._stream_project(tmp_path, "checkpoint_location: ck\n")
        with pytest.raises(ProjectConfigError, match="belongs in the node's 'streaming:' block"):
            validate_project(root, None)

    def test_a_run_setting_under_output_points_at_the_streaming_block(self, tmp_path):
        root = self._stream_project(tmp_path, "output: {format: delta, trigger: 5s}\n")
        with pytest.raises(ProjectConfigError, match="'streaming:' block"):
            validate_project(root, None)

    def test_a_typo_in_the_streaming_block_is_an_error_with_a_suggestion(self, tmp_path):
        root = self._stream_project(tmp_path, "streaming: {checkpoint_locaton: ck}\n")
        with pytest.raises(ProjectConfigError, match="did you mean 'checkpoint_location'"):
            validate_project(root, None)

    def test_a_bad_trigger_says_what_is_accepted(self, tmp_path):
        root = self._stream_project(tmp_path, "streaming: {trigger: soon}\n")
        with pytest.raises(ProjectConfigError, match="not an interval"):
            validate_project(root, None)
        root2 = self._stream_project(tmp_path / "b", "streaming: {trigger: {type: continuous}}\n")
        with pytest.raises(ProjectConfigError, match="needs an 'interval'"):
            validate_project(root2, None)

    def test_the_file_stream_schema_keeps_its_name_in_the_engine_document(self, tmp_path):
        root = self._stream_project(
            tmp_path,
            "input: {format: file_stream, file_format: json, schema: 'a STRING', "
            "options: {path: p}}\n",
        )
        node = compile_project(validate_project(root, None))["nodes_config"]["n"]
        assert node["input"]["schema"] == "a STRING"
        assert "schema_def" not in node["input"]

    def test_the_transform_is_a_name_or_key_module_params(self, tmp_path):
        root = self._stream_project(
            tmp_path, "transform: {key: clean, module: m, params: {x: 1}}\n"
        )
        node = compile_project(validate_project(root, None))["nodes_config"]["n"]
        assert node["function"] == {"key": "clean", "module": "m", "params": {"x": 1}}


class TestEnvironmentBlockNames:
    """A block is found by its normalized name, however it was spelled."""

    @pytest.mark.parametrize("spelling", ["production", "Prod", "PROD"])
    def test_an_alias_or_cased_block_serves_the_normalized_environment(self, tmp_path, spelling):
        root = _project(tmp_path, project=PROJECT.replace("  prod:", f"  {spelling}:"))
        assert _compile(root, "prod")["global_config"]["max_parallel_nodes"] == 8
        assert _compile(root, "production")["global_config"]["max_parallel_nodes"] == 8

    def test_two_blocks_for_one_environment_are_an_error(self, tmp_path):
        root = _project(
            tmp_path, project=PROJECT + "  production:\n    settings: {max_parallel_nodes: 2}\n"
        )
        with pytest.raises(ProjectConfigError, match="both mean 'prod'"):
            validate_project(root, "prod")

    def test_an_override_error_still_points_at_the_block(self, tmp_path):
        root = _project(
            tmp_path,
            project=PROJECT.replace("  prod:", "  production:")
            + "    settings.max_paralel_nodes: 2\n",
        )
        with pytest.raises(ProjectConfigError, match="did you mean 'max_parallel_nodes'"):
            validate_project(root, "prod")


class TestQualityExtensionsMustLoad:
    def test_a_module_that_fails_to_import_stops_the_load(self, monkeypatch):
        from types import SimpleNamespace

        from ducta.setting.project.loader import load_context_quality_extensions

        def boom(_modules):
            raise ImportError("No module named 'my_checks'")

        monkeypatch.setattr("ducta.check.core.load_quality_extensions", boom)
        ctx = SimpleNamespace(global_config={"quality": {"extensions": ["my_checks"]}})
        with pytest.raises(ProjectConfigError, match="quality.extensions.*my_checks"):
            load_context_quality_extensions(ctx, allow_python_config=True)

    def test_not_allowed_still_only_warns(self):
        from types import SimpleNamespace

        from ducta.setting.project.loader import load_context_quality_extensions

        ctx = SimpleNamespace(global_config={"quality": {"extensions": ["my_checks"]}})
        load_context_quality_extensions(ctx, allow_python_config=False)  # no raise


class TestOtherProjectFormat:
    """A ``ducta.yaml`` written for another format is named, not reported as absent."""

    def _write(self, root: Path, version: str) -> Path:
        (root / "ducta.yaml").write_text(PROJECT.replace("version: 2", f"version: {version}"))
        return root

    def test_a_newer_format_says_to_upgrade(self, tmp_path):
        from ducta.setting.project.reader import other_format

        message = other_format(self._write(tmp_path, "3") / "sub")
        assert message and "project format 3" in message and "pip install -U ducta" in message

    def test_another_declared_version_is_named(self, tmp_path):
        from ducta.setting.project.reader import other_format

        message = other_format(self._write(tmp_path, "'beta'"))
        assert message and "`version: beta`" in message

    def test_a_format_2_project_or_none_says_nothing(self, tmp_path):
        from ducta.setting.project.reader import other_format

        assert other_format(tmp_path) is None
        assert other_format(self._write(tmp_path, "2")) is None

    def test_loading_reports_it(self, tmp_path):
        from ducta.setting.exceptions import ConfigurationError
        from ducta.setting.project.loader import load_project

        with pytest.raises(ConfigurationError, match="upgrade Ducta"):
            load_project(self._write(tmp_path, "3"))

    def test_the_cli_reports_it(self, tmp_path):
        from ducta.console.config import ConfigManager
        from ducta.console.core import ConfigurationError

        with pytest.raises(ConfigurationError, match="upgrade Ducta"):
            ConfigManager(self._write(tmp_path, "3"))


class TestUnreadableProjectFile:
    """A ``ducta.*`` that does not parse is reported as what it is, with its line.

    It used to be dropped and the CLI said "No Ducta project here" — about a file
    that was in the folder.
    """

    def test_a_yaml_error_is_named(self, tmp_path):
        from ducta.setting.project.reader import other_format

        (tmp_path / "ducta.yaml").write_text(PROJECT + "foo: [unclosed\n")
        message = other_format(tmp_path)
        assert message and "ducta.yaml" in message and "not valid YAML" in message

    def test_a_key_written_twice_is_named_with_its_lines(self, tmp_path):
        from ducta.setting.project.reader import other_format

        (tmp_path / "ducta.yaml").write_text(PROJECT + "environments: {}\nenvironments: {}\n")
        message = other_format(tmp_path)
        assert message and "duplicate key 'environments'" in message and "line" in message

    def test_the_cli_reports_it_instead_of_no_project(self, tmp_path):
        from ducta.console.config import ConfigManager
        from ducta.console.core import ConfigurationError

        (tmp_path / "ducta.yaml").write_text("version: 2\nfoo: [unclosed\n")
        with pytest.raises(ConfigurationError, match="not valid YAML"):
            ConfigManager(tmp_path)

    def test_no_file_at_all_is_still_no_project(self, tmp_path):
        from ducta.setting.project.reader import other_format

        assert other_format(tmp_path) is None


class TestYamlErrorsNameTheLine:
    """A YAML error read `in "<unicode string>", line 3` twice (the text is parsed
    from memory)."""

    def test_line_and_column_without_unicode_string(self):
        from ducta.setting.project import files as pf

        with pytest.raises(ValueError) as exc:
            pf.parse(Path("p.yaml"), "nodes:\n  a:\n    run: x\n   bad: [1\n")
        message = str(exc.value)
        assert "<unicode string>" not in message
        assert message.startswith("not valid YAML at line ")


class TestMlopsBlock:
    """`settings.mlops` used to accept any key and ignore what nothing reads."""

    def _load(self, tmp_path, mlops):
        project = PROJECT.replace("settings:\n", f"settings:\n  mlops: {mlops}\n", 1)
        return validate_project(_project(tmp_path, project=project))

    def test_enabled_required_and_path_become_the_settings_the_engine_reads(self, tmp_path):
        from ducta.setting.project.compiler import compile_project

        project = self._load(tmp_path, "{enabled: true, required: true, path: models}")
        settings = compile_project(project)["global_config"]
        assert settings["mlops_enabled"] is True
        assert settings["mlops_required"] is True
        assert settings["mlops_path"] == "models"

    def test_the_block_and_a_flat_key_that_disagree_are_an_error(self, tmp_path):
        from ducta.core.errors import ConfigurationError
        from ducta.setting.project.compiler import compile_project

        project = PROJECT.replace(
            "settings:\n", "settings:\n  mlops: {path: a}\n  mlops_path: b\n", 1
        )
        with pytest.raises(ConfigurationError, match="disagree"):
            compile_project(validate_project(_project(tmp_path, project=project)))

    def test_the_keys_it_reads_pass(self, tmp_path):
        self._load(
            tmp_path, "{enabled: true, storage_path: m, promotion_policy: {metric: val_auc}}"
        )

    @pytest.mark.parametrize(
        "mlops, message",
        [
            ("{backend_type: local}", "unknown settings.mlops key 'backend_type'"),
            ("{promotion_polcy: {metric: f1}}", "did you mean 'promotion_policy'?"),
        ],
    )
    def test_any_other_key_is_an_error_that_says_where_it_goes(self, tmp_path, mlops, message):
        with pytest.raises(ProjectConfigError) as e:
            self._load(tmp_path, mlops)
        assert any(message in str(p) for p in e.value.problems), e.value.problems
