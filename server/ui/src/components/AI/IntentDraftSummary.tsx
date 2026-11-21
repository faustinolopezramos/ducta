import { parse } from "yaml";
import type { AIDraft } from "../../api/aiApi";

type Row = Record<string, unknown>;

interface DraftedIntent {
  name: string;
  want: string;
  from: string[];
  produces: string;
  grain: string[];
  columns: [string, string][];
  examples: { name: string; given: [string, Row[]][]; expect: Row[] }[];
}

/** The drafted intent, read from the draft's intent file (null when it does not parse). */
export function readDraftedIntent(draft: AIDraft): DraftedIntent | null {
  const file = draft.file_contents.find((f) => /^intents\/[^/]+\.intent\.yaml$/.test(f.path));
  if (!file) return null;
  let data: Record<string, unknown>;
  try {
    data = parse(file.content) as Record<string, unknown>;
  } catch {
    return null;
  }
  if (!data || typeof data !== "object") return null;
  const list = (v: unknown): string[] => (Array.isArray(v) ? v.map(String) : typeof v === "string" ? [v] : []);
  const columns = Object.entries((data.columns as Record<string, Record<string, unknown>>) ?? {}).map(
    ([name, spec]) => [name, String(spec?.type ?? "")] as [string, string],
  );
  const examples = (Array.isArray(data.examples) ? data.examples : []).map((raw: Record<string, unknown>, i) => ({
    name: String(raw?.name ?? `example ${i + 1}`),
    given: Object.entries((raw?.given as Record<string, Row[]>) ?? {}).map(
      ([ds, rows]) => [ds, Array.isArray(rows) ? rows : []] as [string, Row[]],
    ),
    expect: Array.isArray(raw?.expect) ? (raw.expect as Row[]) : [],
  }));
  return {
    name: file.path.replace(/^intents\//, "").replace(/\.intent\.yaml$/, ""),
    want: String(data.want ?? "").trim(),
    from: list(data.from),
    produces: String(data.produces ?? ""),
    grain: list(data.grain),
    columns,
    examples,
  };
}

const cell = (v: unknown) => (v === null || v === undefined ? "null" : String(v));

function Rows({ rows }: { rows: Row[] }) {
  if (!rows.length) return <div className="ai-dim">no row</div>;
  return (
    <>
      {rows.map((row, i) => (
        <div key={i} className="intent-draft__row">
          {Object.values(row).map(cell).join(" · ")}
        </div>
      ))}
    </>
  );
}

/**
 * A drafted intent (`ducta ai new`): what it says, and its examples — the
 * contract a model proposed, which a person checks before compiling it.
 */
export function IntentDraftSummary({ draft }: { draft: AIDraft }) {
  const intent = readDraftedIntent(draft);
  if (!intent) return null;
  const isNew = draft.new_datasets.includes(intent.produces);
  return (
    <div className="intent-draft">
      <section className="intent-draft__card" aria-label="The intent">
        <div className="intent-draft__eyebrow">Intent · {intent.name}</div>
        <p className="intent-draft__want">{intent.want}</p>
        <p className="ai-dim">
          from <b>{intent.from.join(", ")}</b> → <b>{intent.produces}</b>
          {isNew && <span className="intent-draft__chip">new</span>}
        </p>
        {intent.grain.length > 0 && (
          <p className="ai-dim">
            grain <b>{intent.grain.join(", ")}</b>
          </p>
        )}
        <p className="ai-dim">
          columns{" "}
          {intent.columns.map(([name, type], i) => (
            <span key={name}>
              {i > 0 && " · "}
              <b>{name}</b> {type}
            </span>
          ))}
        </p>
      </section>
      <section className="intent-draft__card intent-draft__card--examples" aria-label="Examples to check">
        <div className="intent-draft__eyebrow intent-draft__eyebrow--warn">
          Examples · proposed by the model — check every row
        </div>
        {intent.examples.map((ex) => (
          <div key={ex.name} className="intent-draft__example">
            <div className="intent-draft__example-name">{ex.name}</div>
            {ex.given.map(([ds, rows]) => (
              <div key={ds}>
                <div className="ai-dim">given {ds}</div>
                <Rows rows={rows} />
              </div>
            ))}
            <div className="ai-dim">expect</div>
            <Rows rows={ex.expect} />
          </div>
        ))}
        <p className="ai-dim">
          They are the contract: <code>ducta compile</code> writes code until these rows come out.
        </p>
      </section>
    </div>
  );
}
