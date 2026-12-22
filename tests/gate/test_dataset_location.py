"""``dataset_location``: where a run reads or writes a catalog dataset, for a platform
that previews it (ducta-server kept a copy of the convention that ignored a dataset's
``schema``/``sub_folder``/``table_name`` overrides)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from ducta import dataset_location


def _ctx(output_config, input_config=None):
    return SimpleNamespace(
        output_config=output_config,
        input_config=input_config or {},
        global_config={"output_path": "/data/out", "execution_mode": "local"},
        output_path="/data/out",
        execution_mode="local",
    )


def test_a_declared_path_is_used_as_is():
    ctx = _ctx({}, {"raw.orders": {"format": "csv", "path": "/in/orders.csv"}})
    assert dataset_location(ctx, "raw.orders", "dev") == ("/in/orders.csv", "csv")


def test_the_conventional_path_follows_the_writer():
    ctx = _ctx({"silver.sales.orders": {"format": "parquet", "table_name": "orders_v2"}})
    path, fmt = dataset_location(ctx, "silver.sales.orders", "dev")
    assert fmt == "parquet"
    assert path == "/data/out/dev/silver/sales/orders_v2"


def test_unknown_dataset_raises_key_error():
    with pytest.raises(KeyError):
        dataset_location(_ctx({}), "nope", "dev")
