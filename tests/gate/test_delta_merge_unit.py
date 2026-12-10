"""``write_mode: merge`` without a JVM: what DeltaMerge asks Delta to do, and what it
says when Delta cannot be imported. tests/integration/test_delta_merge.py runs the
same against a real Delta Lake session."""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock

import pytest

from ducta.gate.exceptions import ConfigurationError
from ducta.gate.writers import DeltaMerge


def _frame(columns=("id", "amount", "_deleted")):
    df = MagicMock()
    df.columns = list(columns)
    df.alias.return_value = df
    df.sparkSession.conf.get.return_value = None
    return df


@pytest.fixture
def delta_table(monkeypatch):
    """A fake ``delta.tables.DeltaTable`` with a merge builder that records its calls."""
    table_cls = MagicMock(name="DeltaTable")
    builder = MagicMock(name="builder")
    for step in (
        "whenMatchedDelete",
        "whenMatchedUpdateAll",
        "whenMatchedUpdate",
        "whenNotMatchedInsertAll",
    ):
        getattr(builder, step).return_value = builder
    target = MagicMock(name="target")
    target.alias.return_value.merge.return_value = builder
    table_cls.forPath.return_value = target
    table_cls.forName.return_value = target
    table_cls.isDeltaTable.return_value = True

    delta = types.ModuleType("delta")
    tables = types.ModuleType("delta.tables")
    tables.DeltaTable = table_cls  # type: ignore[attr-defined]
    delta.tables = tables  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "delta", delta)
    monkeypatch.setitem(sys.modules, "delta.tables", tables)
    monkeypatch.setattr(DeltaMerge, "_check_no_duplicate_keys", lambda self: None)
    return types.SimpleNamespace(cls=table_cls, target=target, builder=builder)


def _broken_delta(monkeypatch, error: Exception) -> None:
    class _Finder:
        def find_spec(self, name, path=None, target=None):
            if name == "delta" or name.startswith("delta."):
                raise error
            return None

    for name in [m for m in sys.modules if m == "delta" or m.startswith("delta.")]:
        monkeypatch.delitem(sys.modules, name)
    monkeypatch.setattr(sys, "meta_path", [_Finder(), *sys.meta_path])


class TestImportProblemsAreNamed:
    def test_missing_delta_spark_says_to_install_it(self, monkeypatch):
        _broken_delta(monkeypatch, ModuleNotFoundError("No module named 'delta'"))
        merge = DeltaMerge(_frame(), "data/t", {"merge": {"keys": ["id"]}})
        with pytest.raises(ConfigurationError, match=r"pip install 'ducta\[delta\]'"):
            merge._target(MagicMock())

    def test_an_installed_delta_that_does_not_import_is_not_called_missing(self, monkeypatch):
        _broken_delta(monkeypatch, ImportError("cannot import name '_to_seq'"))
        merge = DeltaMerge(_frame(), "data/t", {"merge": {"keys": ["id"]}})
        with pytest.raises(ConfigurationError) as raised:
            merge._target(MagicMock())
        assert "installed but does not import" in str(raised.value)
        assert "_to_seq" in str(raised.value) and "pip install" not in str(raised.value)


class TestTarget:
    def test_a_path_is_opened_by_path(self, delta_table):
        spark = MagicMock()
        assert DeltaMerge(_frame(), "data/t", {"merge": {"keys": ["id"]}})._target(spark) is (
            delta_table.target
        )
        delta_table.cls.forPath.assert_called_once_with(spark, "data/t")

    def test_a_path_that_is_not_delta_yet_is_created(self, delta_table):
        delta_table.cls.isDeltaTable.return_value = False
        create = MagicMock()
        df = _frame()
        DeltaMerge(df, "s3://b/t", {"merge": {"keys": ["id"]}}).run(create)
        create.assert_called_once_with(df)  # the rows to write
        delta_table.builder.execute.assert_not_called()

    def test_a_table_name_is_opened_by_name(self, delta_table):
        spark = MagicMock()
        spark.catalog.tableExists.return_value = True
        DeltaMerge(_frame(), "db.t", {"merge": {"keys": ["id"]}})._target(spark)
        delta_table.cls.forName.assert_called_once_with(spark, "db.t")

    def test_a_missing_table_name_is_created(self, delta_table):
        df = _frame()
        df.sparkSession.catalog.tableExists.return_value = False
        create = MagicMock()
        DeltaMerge(df, "db.t", {"merge": {"keys": ["id"]}}).run(create)
        create.assert_called_once_with(df)


class TestTheMergeItBuilds:
    def test_defaults_update_all_and_insert_all_on_null_safe_keys(self, delta_table):
        DeltaMerge(_frame(), "data/t", {"merge": {"keys": ["id"]}}).run(MagicMock())
        condition = delta_table.target.alias.return_value.merge.call_args.args[1]
        assert condition == "t.`id` <=> s.`id`"
        delta_table.builder.whenMatchedUpdateAll.assert_called_once_with()
        delta_table.builder.whenNotMatchedInsertAll.assert_called_once_with(condition=None)
        delta_table.builder.execute.assert_called_once_with()

    def test_delete_when_deletes_and_is_not_inserted(self, delta_table):
        spec = {"keys": "id", "delete_when": "s._deleted = true"}
        DeltaMerge(_frame(), "data/t", {"merge": spec}).run(MagicMock())
        delta_table.builder.whenMatchedDelete.assert_called_once_with(condition="s._deleted = true")
        delta_table.builder.whenNotMatchedInsertAll.assert_called_once_with(
            condition="NOT (s._deleted = true)"
        )

    def test_update_lists_only_the_named_columns(self, delta_table):
        spec = {"keys": ["id"], "when_matched": {"update": ["amount"]}}
        DeltaMerge(_frame(), "data/t", {"merge": spec}).run(MagicMock())
        delta_table.builder.whenMatchedUpdate.assert_called_once_with(
            set={"`amount`": "s.`amount`"}
        )
        delta_table.builder.whenMatchedUpdateAll.assert_not_called()

    def test_schema_evolution_is_switched_on_for_the_merge_only(self, delta_table):
        df = _frame()
        spec = {"keys": ["id"], "schema_evolution": True}
        DeltaMerge(df, "data/t", {"merge": spec}).run(MagicMock())
        conf = df.sparkSession.conf
        key = "spark.databricks.delta.schema.autoMerge.enabled"
        conf.set.assert_called_once_with(key, "true")
        conf.unset.assert_called_once_with(key)

    def test_a_key_the_output_lacks_is_refused_before_delta_is_touched(self, delta_table):
        with pytest.raises(ConfigurationError, match="not in the output"):
            DeltaMerge(_frame(("amount",)), "data/t", {"merge": {"keys": ["id"]}}).run(MagicMock())
        delta_table.cls.forPath.assert_not_called()


class TestDedupeOrderBy:
    """``merge.dedupe_order_by``: the latest row per key wins, in batch and in stream."""

    def test_the_input_is_reduced_to_one_row_per_key_before_merging(self, delta_table, monkeypatch):
        from ducta.gate import writers

        calls = []
        reduced = _frame(("id", "amount", "updated_at"))

        def latest(df, keys, order_by):
            calls.append((keys, order_by))
            return reduced

        monkeypatch.setattr(writers, "latest_per_key", latest)
        merge = DeltaMerge(
            _frame(("id", "amount", "updated_at")),
            "data/t",
            {"merge": {"keys": ["id"], "dedupe_order_by": "updated_at"}},
        )
        merge.run(MagicMock())
        assert calls == [(["id"], "updated_at")]
        delta_table.target.alias.return_value.merge.assert_called_once()
        assert delta_table.target.alias.return_value.merge.call_args[0][0] is reduced

    def test_the_table_a_first_merge_creates_holds_the_deduplicated_rows(
        self, delta_table, monkeypatch
    ):
        # The first micro-batch of a stream creates the table: it used to be written
        # whole, repeated keys included.
        from ducta.gate import writers

        reduced = _frame(("id", "updated_at"))
        monkeypatch.setattr(writers, "latest_per_key", lambda df, keys, order_by: reduced)
        delta_table.cls.isDeltaTable.return_value = False
        create = MagicMock()
        spec = {"merge": {"keys": ["id"], "dedupe_order_by": "updated_at"}}
        DeltaMerge(_frame(("id", "updated_at")), "data/t", spec).run(create)
        create.assert_called_once_with(reduced)

    def test_an_order_column_the_output_lacks_is_refused(self, delta_table):
        spec = {"merge": {"keys": ["id"], "dedupe_order_by": "updated_at"}}
        with pytest.raises(ConfigurationError, match="updated_at"):
            DeltaMerge(_frame(("id", "amount")), "data/t", spec).run(MagicMock())

    def test_an_empty_order_column_is_a_config_error(self):
        with pytest.raises(ConfigurationError, match="dedupe_order_by"):
            DeltaMerge(_frame(), "data/t", {"merge": {"keys": ["id"], "dedupe_order_by": " "}})

    def test_the_catalog_accepts_it_and_a_stream_sink_gets_it(self):
        from ducta.setting.project.schema import MergeSpec, StreamMergeSpec

        spec = MergeSpec(keys=["id"], dedupe_order_by="updated_at")
        assert spec.model_dump(exclude_unset=True)["dedupe_order_by"] == "updated_at"
        assert StreamMergeSpec(keys=["id"], dedupe_order_by="ts").dedupe_order_by == "ts"
