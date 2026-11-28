# Intents: say what a dataset must be, compile it once, prove it

An intent (`intents/<name>.intent.yaml`) is the source of truth for one dataset:
its inputs, typed columns, grain, rules and examples (rows in → the exact rows
out). A model writes the code **once** (`ducta compile`); Ducta proves it with no
model and keeps the proof in `intents/<name>.lock.json`. Runs never call a model.

## The file

```yaml
# intents/daily_store_sales.intent.yaml
intent: 1
want: >
  Net sales per store and calendar day of the sale. A return subtracts from the
  day of its original sale. Cancelled orders do not count.
from: [raw_sales, raw_returns]        # catalog datasets; the function's parameters
produces: gold.sales.daily_store_sales # a catalog dataset nobody else writes
grain: [store_id, sale_date]           # → duplicates check, none allowed
columns:
  store_id:   {type: string, not_null: true}       # not_null → null_rate 0
  sale_date:  {type: date, not_null: true}
  net_amount: {type: "decimal(12,2)", min: 0, tolerance: 0.01}  # min/max → range
  orders:     {type: bigint, min: 0}
rules:                                 # any Ducta check, quality.checks syntax
  row_count: {min: 1}
examples:
  - name: a return subtracts from its sale day
    given:
      raw_sales:   [{order_id: o1, store_id: s1, ts: "2026-11-18 10:00:00", amount: 100.0, status: paid}]
      raw_returns: [{order_id: o1, ts: "2026-11-19 09:00:00", amount: 20.0}]
    expect:
      - {store_id: s1, sale_date: 2026-11-18, net_amount: 80.00, orders: 1}
```

- `produces` and every `from` must already be in the catalog (format, path live there).
- Only `want` is free text. Examples compare without row order, only on the
  columns an expected row names; types are checked against `columns`.
- Clock-bound rules (`freshness`, `anomaly_detection`…) only run with the pipeline.

## Commands

| Goal | Command |
|---|---|
| create an intent to fill in | `ducta intent new <name> --from <ds> [<ds>…] --produces <ds>` |
| compile with a model (draft → review → apply → lock) | `ducta-ai compile <name> -e dev` (`--yes` in CI; needs `pip install ducta-ai`) |
| let a model draft the intent (no code) | `ducta-ai new "<description>"`, check every example row, `ducta-ai apply <draft>` |
| write the function yourself | `ducta compile <name> --stub`, then `ducta compile --verify <name>` |
| prove code again after an edit (no model) | `ducta compile --verify <name>` |
| only the intent's checks changed (rules, min/max, not_null, grain) | `ducta compile --verify <name>`: rewrites the pipeline YAML from the intent, keeps the function |
| see which intents are stale | `ducta intent status` (`--deep` reads real schemas) |

`--verify` exits 3 when the code is not proved and leaves the lock alone.

A `requires_dates: true` intent needs `start_date`/`end_date` on every example; the real
sample is computed on `--start-date/--end-date` (default: the span of the examples).

An intent owns `pipelines/<name>.yaml` and its module: `ducta-ai fix`, `ducta-ai extend`
and quality proposals refuse them and point at `ducta-ai compile <name>` — add a rule or an
example to the intent instead.

## Streaming, ML and hybrid

- `type: streaming`: the first `from` is the stream (json/csv/parquet with a catalog
  `schema`, or delta), the rest are lookups. The function is `def <name>(df, params)`;
  lookups are read with `read_lookup(df.sparkSession, params["<name>"])`; Ducta registers
  it. Each example runs as a real micro-batch (`availableNow`, memory sink): an
  aggregation needs a watermark and only closed windows come out. No `requires_dates`.
  `stream: {output_mode, trigger}` is optional. `grain` is checked per micro-batch:
  a row repeated in a later batch is not caught — dedupe in the transform if it matters.
- `type: ml`: feature engineering only (`ml_stage: feature_engineering`), proved like
  batch. Training/evaluation nodes are written by hand (see [mlops](mlops.md)).
- Hybrid = a batch intent producing a table + a streaming intent that lists it in `from`
  after its stream; Ducta writes `depends_on`. `type: hybrid` is refused.

## What the files are

- `pipelines/<name>.yaml`: written by Ducta (one node — a transform, a stream or an
  ML feature node — and the checks the intent implies). Change the intent and compile again rather than editing it.
- `<code folder>/<name>.py`: the function. The model's, or yours: editable; prove
  it again with `--verify` (the lock then says `edited_by: human`).
- `intents/<name>.lock.json`: intent hash, model, prompt version, attempts, file
  hashes, what was proved. Commit it with the code.

## Runs

`ducta start` compares the lock with the project before the first node: a
stale intent (intent changed, code edited, source changed) **fails with exit 2
in a protected environment** and warns elsewhere. The certificate gets
`compiled_from` (schema 1.12).

## As an assistant

- Prefer writing or improving the intent (columns, examples) over editing the
  generated YAML. Add an example for every rule that is not obvious.
- After editing the function, always run `ducta compile --verify <name>`.
- Never send real rows to a model: only the intent (examples are written by the
  engineer) is sent.
