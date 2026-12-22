"""``function_source_hash`` (from a file's text) equals what a run records (imported).

ducta-server computed the hash on its own and disagreed for a function ending in a
comment, so such a node looked changed after every run.
"""

from __future__ import annotations

import importlib
import sys
import textwrap

import pytest

from ducta.core.code_fingerprint import clear_cache, fingerprint_callable, function_source_hash

SOURCE = textwrap.dedent(
    '''
    import functools


    def plain(df):
        return df


    def trailing_comment(df):
        x = df
        return x
        # TODO: drop this

    def one_liner(df): return df  # short


    def deco(fn):
        @functools.wraps(fn)
        def inner(*a, **k):
            return fn(*a, **k)
        return inner


    @deco
    def decorated(df):
        """Docstring."""
        return df


    async def later(df):
        return df


    def twice(df):
        return 1


    def twice(df):  # noqa: F811 — the last one is the one imported
        return 2
    '''
)

NAMES = ["plain", "trailing_comment", "one_liner", "decorated", "later", "twice"]


@pytest.fixture
def module(tmp_path, monkeypatch):
    (tmp_path / "fsh_sample.py").write_text(SOURCE)
    monkeypatch.syspath_prepend(str(tmp_path))
    sys.modules.pop("fsh_sample", None)
    clear_cache()
    yield importlib.import_module("fsh_sample")
    sys.modules.pop("fsh_sample", None)
    clear_cache()


@pytest.mark.parametrize("name", NAMES)
def test_equals_the_hash_a_run_records(module, name):
    recorded = fingerprint_callable(getattr(module, name))["source_hash"]
    assert recorded is not None
    assert function_source_hash(SOURCE, name) == recorded


def test_unknown_function_or_broken_file_is_none():
    assert function_source_hash(SOURCE, "missing") is None
    assert function_source_hash("def broken(:\n", "broken") is None
