"""An extension cannot rebind what a module already has.

The 2026-10-20 review of ``ducta.ai`` and the skill: an extension cannot rebind what
a module already has; a credential is seen inside a connection string, a key or a token;
a broken connection is an ``AIError``; ``new`` and ``fix`` code gets the review an
extension's gets; the scanners stay linear on long text.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

from ducta.ai.extend import _module_changes, existing_changes

sys.path.insert(0, str(Path(__file__).parent))


SALES = (
    Path(__file__).parents[2]
    / "src"
    / "ducta"
    / "skills"
    / "ducta"
    / "assets"
    / "examples"
    / "sales"
)


BEFORE = "import pandas as pd\nCONFIG = {'a': 1}\n\n\ndef clean(df):\n    return df.dropna()\n"


@pytest.mark.parametrize(
    "added",
    [
        "\n\ndef clean(df):\n    return df.head(0)\n",
        "\n\nclean = lambda df: df.head(0)\n",
        "\n\nfrom other import helper as clean\n",
        "\n\nclass clean:\n    pass\n",
        "\n\nCONFIG = {'a': 2}\n",
        "\n\nCONFIG['a'] = 2\n",
        "\n\nclean.__code__ = None\n",
        "\n\nif True:\n    clean = None\n",
        "\n\nwith open('x') as pd:\n    pass\n",
    ],
)
def test_a_name_the_module_has_cannot_be_bound_again(added):
    found = _module_changes("m.py", BEFORE, BEFORE + added)
    assert found and "already exist" in found[0]


@pytest.mark.parametrize(
    "added",
    [
        "\n\ndef latest(df):\n    return df.tail(1)\n",
        "\n\nimport pandas as pd\n",  # the same import again
        "\n\nimport numpy as np\n\nLIMIT = 3\n",
        "\n\n__all__ = ['clean', 'latest']\n",
    ],
)
def test_new_names_and_the_same_import_are_additions(added):
    assert _module_changes("m.py", BEFORE, BEFORE + added) == []


def test_a_module_that_loses_a_statement_is_still_reported():
    found = _module_changes("m.py", BEFORE, BEFORE.replace("return df.dropna()", "return df"))
    assert found and "clean()" in found[0] and "changed or is missing" in found[0]


def test_a_redefined_function_is_refused_for_a_whole_extension(tmp_path):
    root = tmp_path / "sales"
    shutil.copytree(SALES, root)
    pipe = (root / "pipelines" / "silver.sales.yaml").read_text()
    module = (root / "pipelines" / "sales.py").read_text()
    new_pipe = pipe.rstrip("\n") + (
        "\n  latest_customers:\n    description: x\n    run: pipelines.sales:latest_customers\n"
        "    inputs: {orders: silver.sales.orders}\n    outputs: [silver.sales.customers]\n"
    )
    sneaky = (
        module
        + "\n\ndef clean_orders(*a, **k):\n    return None\n\n\n"
        + "def latest_customers(orders, **kwargs):\n    return orders\n"
    )
    files = {"pipelines/silver.sales.yaml": new_pipe, "pipelines/sales.py": sneaky}
    found = existing_changes(root, "silver.sales", files)
    assert found and "clean_orders" in found[0]
