# Data quality: checks, contracts, gates

## Where checks go

The same block — checks plus an optional `gate` — goes in three places:

| Place | Runs |
|---|---|
| a dataset's `quality` in the catalog | before **every** node that reads it — its **contract** |
| a node's `input_checks: {dataset: {checks: …}}` | before that node only; replaces the contract for it |
| a node's `quality` | after the node, on what it wrote |

```yaml
# catalog.yaml — a contract on data another team produces
orders_raw:
  format: csv
  path: ${paths.input}/orders.csv
  options: {header: true}
  quality:
    fail_fast: true
    empty_dataset: true
    schema: {expected_columns: [order_id, amount, order_date]}
    row_count: {min: 1000}
```

```yaml
# pipelines/etl.yaml — checks on a node's output
nodes:
  clean:
    run: pipelines.etl:clean
    inputs: {raw: orders_raw}
    outputs: [silver.sales.orders]
    quality:
      checks:
        null_rate: {columns: [order_id], threshold: 0}
        duplicates: {columns: [order_id]}
        range: {column: amount, min: 0, max: 1000000}
      gate:
        max_errors: 0
        on_fail: stop_all
```

Checks may also be written directly next to `gate` without `checks:`. `name: true`
enables a check with defaults; `false` disables one (e.g. from a profile). The checks
run on what the node returns, which every output receives; `dataset_name` only names
the reports (default: the node's name).

## Built-in checks

`ducta quality list` prints every registered check, including custom ones.

| Category | Checks |
|---|---|
| Structural | `schema` (`expected_columns`, `strict`), `row_count` (`min`, `max`), `null_rate` (`columns`, `threshold`), `empty_dataset`, `duplicates` (`columns`, `max_duplicate_rate`), `range` (`column`, `min`, `max`), `referential_integrity`, `schema_drift` |
| Temporal | `freshness`, `incremental_volume`, `anomaly_detection` (a column's mean vs. its baseline); `freshness` fails on a value over 1h in the future |
| Distribution | `drift_detection`, `statistical` |
| Cross-table | `cross_table_referential`, `dataset_completeness` |
| Business | `business_rules` — SQL predicates every row must satisfy (`rule_type: python`: lambdas on the driver, refused above `max_rows`, default 5,000,000) |
| Model output | `prediction_contract`, `prediction_rate`, `prediction_drift` |

A `${...}` in a SQL rule is refused: Spark would replace it with an environment
variable or a session setting. Write the value, or use `${params.<name>}`.

Parameters are validated when the project loads (unknown parameter, wrong type, out of
range, near-miss names). `threshold` for `null_rate` is a share between 0 and 1. A
check naming a column the data does not have **fails**. `range` and
`prediction_contract` measure numbers stored as text (`"100"`) as numbers, and fail on a
column holding values that are not numbers; on an all-null column `range` passes with
"nothing to check". Checks that compare with
another dataset (`reference_dataset`, `reference`) need it in the catalog.

## Gates

| Key | Blocks when |
|---|---|
| `max_errors` | more ERROR-severity checks fail (default 0: any failing ERROR check blocks; WARNING ones never do) |
| `max_warnings` | never blocks; logs when exceeded |
| `min_pass_rate` | the share of passing checks is lower (0.95 = 95 %) |
| `required_checks` | one of these fails or is missing |
| `score_threshold` + `score_weights` | the weighted score (0–1) is lower |

`on_fail`: `skip_downstream` (default — dependants skipped, the run does not fail),
`stop_all` (the run fails), `warn_only`.

What fails the node:

- With a gate, the gate decides — `fail_fast: true` does not abort before it is
  evaluated (a `warn_only` gate lets the node continue with failed checks).
  A gate with `enabled: false` decides nothing: ERROR failures fail the node.
- Without a gate, any failed ERROR check fails the node.
- A quality block that cannot run fails the node whatever `fail_fast` says: a
  misspelled `severity`, an unknown profile, a gate whose values are not numbers, an
  output the checks cannot read. Nothing was checked, so it is not a pass.
  `ducta check` catches the first two before the run (with file:line), and a gate's
  `required_checks`/`score_weights` naming a check the block lacks.
- Checks may live in their own files: `quality/pipelines/<pipeline>.yaml` (node →
  `{quality, input_checks}`) or `quality/pipelines/<pipeline>/<node>.yaml` (one node).
  Same blocks; an unknown pipeline/node or a block in two places is an error.
  `ducta config show --quality` lists, per node, what runs on each input (input_checks,
  contract or ML default) and on the output, with the gate and the file of each.

Stricter only in production:

```yaml
environments:
  prod:
    pipelines.etl.nodes.clean.quality.gate.on_fail: stop_all
```

## Profiles

Named, reusable check sets in `settings.quality.profiles` or `quality/profiles.yaml`
(not both for the same name). Use with `profile: NAME`; the block's own checks merge on
top. An unknown profile name is an error. `auto_tune: true` on a profile proposes
the gate's `score_threshold` from the runs that passed — only where no `score_threshold`
is written on the node's or the global gate.

```yaml
# quality/profiles.yaml
keyed:
  checks:
    empty_dataset: {enabled: true}
    duplicates: {columns: [id]}
```

## Starting a contract from real data

```bash
ducta profile --input data/orders.parquet --strictness balanced --output checks.yaml
ducta quality validate-config --node clean --env dev     # check a node's quality block, no data
ducta quality run --input data.parquet --config checks.yaml   # a checks file on a data file
```

`profile` reads the file (parquet, csv, json; no project, no Spark) and proposes the
checks it already satisfies — review before adopting.

## Custom checks

```python
# pipelines/quality_checks.py
from ducta.check import BaseQualityCheck, register_check

@register_check("positive_amounts")
class PositiveAmounts(BaseQualityCheck):
    def __init__(self):
        super().__init__("positive_amounts")

    def _run_impl(self, df, config, adapter, context_datasets=None):
        negatives = adapter.filter_where("amount < 0")   # same SQL on Spark and pandas
        return self._create_result(passed=negatives == 0,
                                   message=f"{negatives} negative amount(s)",
                                   details={"negative_rows": negatives})
```

```yaml
# ducta.yaml
settings:
  quality:
    extensions: [pipelines.quality_checks]
```

The CLI imports extensions; the web server does not (it never runs workspace code).

## Reports

Each run writes `<paths.output>/<env>/quality/<pipeline>/<node>/` (`reports/`,
`gate_results/`, `history.json`, `baseline.json`). Read them with:

```bash
ducta quality report --dataset silver.sales.orders --env dev --pipeline etl   # --all lists run ids
ducta quality trend --dataset silver.sales.orders --env dev --pipeline etl --last 20
ducta quality score --run-id ID --env dev
```

Pass `--pipeline` (the pipeline the node belongs to): reports are scoped per pipeline.
A dataset name with a `/` gets its own folder (`raw/orders` → `raw__orders`). The history
keeps the last 1,000 runs.

`baseline.json` (what `anomaly_detection` and `drift_detection` compare with) is saved
from the first run that **passes** and then kept; a first load that fails does not become
the reference. A baseline or history that cannot be read is reported in the report's
`persistence_warnings`, not overwritten. `anomaly_detection` measures in the baseline's
row-level standard deviations: `z_score_threshold: 3` catches gross shifts (a unit change,
a column filled with a default), not a few percent.
Without `--env`, these commands read the standalone `--workspace` store (`.quality/` of
`ducta quality run`) instead of the project's.

## Good practice

Contracts on inputs you do not control; checks + a gate on outputs others depend on;
choose `on_fail` on purpose; reuse sets through profiles; start from `ducta profile`.
