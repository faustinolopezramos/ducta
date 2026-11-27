import { useState, type ReactNode } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { IconTarget } from "@tabler/icons-react";
import { PageContainer, PageHeader } from "../../components/ui";
import { EmptyState } from "../../components/ui/EmptyState";
import { PermittedButton } from "../../components/ui/PermittedButton";
import { AIDraftDialog } from "../../components/AI/AIDraftDialog";
import {
  useIntent,
  useIntents,
  useVerifyIntent,
  type IntentDetail,
  type IntentStateName,
  type IntentSummary,
  type IntentType,
} from "../../api/intentsApi";
import { useEnvironments } from "../../api/queries/source";
import { apiErrorMessage } from "../../api/mutations/errors";
import { toastStore } from "../../hooks/useModalStack";
import { routes } from "../../utils/routes";
import "./intents.css";

/** How each state reads, and its tone (the chip's colour). */
export const STATE_LABEL: Record<IntentStateName, [string, "ok" | "warn" | "err" | "dim"]> = {
  in_sync: ["In sync", "ok"],
  intent_changed: ["Intent changed", "warn"],
  code_edited: ["Code edited", "warn"],
  source_changed: ["Source changed", "err"],
  not_compiled: ["Not compiled", "dim"],
  invalid: ["Invalid lock", "err"],
};

/** The tag of a type other than batch (batch, the usual case, carries none). */
const TYPE_TAG: Partial<Record<IntentType, string>> = { streaming: "stream", ml: "ml" };

function TypeTag({ type }: { type?: IntentType }) {
  const tag = type ? TYPE_TAG[type] : undefined;
  if (!tag) return null;
  return (
    <span className={`intent-type intent-type--${type}`} title={`Compiles into a ${type} pipeline`}>
      {tag}
    </span>
  );
}

function StateChip({ state }: { state: IntentStateName }) {
  const [label, tone] = STATE_LABEL[state] ?? [state, "dim"];
  return <span className={`intent-chip intent-chip--${tone}`}>● {label}</span>;
}

/**
 * Intents (ADR-0002): what each dataset must be, and whether the code on disk
 * still answers it. The left list is every intent with its state; the right
 * pane is one intent — what it asks for, and what Ducta proved about its code.
 * Compile asks the model (the usual AI draft dialog); Verify proves the code
 * again with no model, after a hand edit.
 */
export function IntentsPage() {
  const { projectId = "" } = useParams<{ projectId: string }>();
  const [params, setParams] = useSearchParams();
  const { data: intents = [], isLoading } = useIntents(projectId);
  const selected = params.get("intent") ?? intents[0]?.name ?? null;

  return (
    <PageContainer>
      <PageHeader
        title="Intents"
        description="What each dataset must be. A model writes the code once; Ducta proves it against the examples, types and rules, with no model."
      />
      {!isLoading && intents.length === 0 ? (
        <EmptyState
          icon={IconTarget}
          title="No intents yet"
          description="Create one with `ducta intent new <name>`, fill in its columns and examples, then compile it."
        />
      ) : (
        <div className="intents">
          <IntentList
            intents={intents}
            selected={selected}
            onSelect={(name) => setParams({ intent: name }, { replace: true })}
          />
          {selected && <IntentPane projectId={projectId} name={selected} />}
        </div>
      )}
    </PageContainer>
  );
}

function IntentList({
  intents,
  selected,
  onSelect,
}: {
  intents: IntentSummary[];
  selected: string | null;
  onSelect: (name: string) => void;
}) {
  return (
    <ul className="intents__list" aria-label="Intents">
      {intents.map((it) => (
        <li key={it.name}>
          <button
            type="button"
            className={`intents__item${it.name === selected ? " is-selected" : ""}`}
            aria-current={it.name === selected ? "true" : undefined}
            onClick={() => onSelect(it.name)}
          >
            <span className="intents__line">
              <span className="intents__name">{it.name}</span>
              <TypeTag type={it.type} />
            </span>
            <StateChip state={it.state} />
          </button>
        </li>
      ))}
    </ul>
  );
}

function IntentPane({ projectId, name }: { projectId: string; name: string }) {
  const { data: intent, isLoading, error } = useIntent(projectId, name);
  const verify = useVerifyIntent(projectId);
  const [compiling, setCompiling] = useState(false);
  const { data: envData } = useEnvironments(projectId);
  const envs: string[] = envData?.environments ?? [];
  const env = envs.includes("dev") ? "dev" : envs[0] ?? "dev";

  if (isLoading) return <section className="intent intent--loading" aria-busy="true" />;
  if (error || !intent) return <section className="intent">Couldn’t read this intent.</section>;

  const runVerify = () =>
    verify.mutate(
      { name, env },
      {
        onSuccess: ({ result, locked }) =>
          toastStore
            .getState()
            .show(
              locked ? "Proved. The lock is up to date." : `Not proved: ${firstProblem(result)}`,
              locked ? "success" : "error",
              locked ? 4000 : 8000,
            ),
        onError: (err) => toastStore.getState().error(apiErrorMessage(err, "Couldn’t verify the intent.")),
      },
    );
  const module = intent.files.find((f) => f.endsWith(".py"));

  return (
    <section className="intent" aria-label={`Intent ${name}`}>
      <header className="intent__bar">
        <div className="intent__title">
          <h2>{name}</h2>
          <TypeTag type={intent.type} />
          <StateChip state={intent.state} />
          {!["in_sync", "not_compiled"].includes(intent.state) && intent.details.length > 0 && (
            <span className="intent__why">{intent.details.join("; ")}</span>
          )}
        </div>
        <div className="intent__actions">
          <PermittedButton
            permission="pipeline.write"
            variant="secondary"
            size="sm"
            loading={verify.isPending}
            disabled={intent.state === "not_compiled"}
            title="Prove the code on disk again, with no model"
            onClick={runVerify}
          >
            Verify
          </PermittedButton>
          {module && (
            <Link className="tui-btn tui-btn--secondary tui-btn--sm" to={routes.code(projectId, module)}>
              Open code
            </Link>
          )}
          <PermittedButton permission="ai.use" variant="primary" size="sm" onClick={() => setCompiling(true)}>
            Compile
          </PermittedButton>
        </div>
      </header>

      {intent.problems.length > 0 && (
        <ul className="intent__problems" role="alert">
          {intent.problems.map((p) => (
            <li key={p}>{p}</li>
          ))}
        </ul>
      )}

      <div className="intent__cols">
        <WhatItAsks projectId={projectId} intent={intent} />
        <WhatWasProved intent={intent} />
      </div>

      {compiling && (
        <AIDraftDialog
          projectId={projectId}
          mode={{ kind: "intent", intent: name, env }}
          onClose={() => setCompiling(false)}
        />
      )}
    </section>
  );
}

function firstProblem(result: { static_errors: string[]; examples: { ok: boolean; name: string; problem: string }[]; type_problems: string[] }) {
  const failed = result.examples.find((e) => !e.ok);
  return (
    result.static_errors[0] ??
    (failed ? `example “${failed.name}”: ${failed.problem}` : undefined) ??
    result.type_problems[0] ??
    "a rule failed on the sample"
  );
}

function WhatItAsks({ projectId, intent }: { projectId: string; intent: IntentDetail }) {
  return (
    <div className="intent__pane">
      <h3>Want</h3>
      <p className="intent__want">{intent.want}</p>
      <Reads projectId={projectId} intent={intent} />
      <h3>
        Produces · <code>{intent.produces}</code>
      </h3>
      <div className="intent__table">
        <table>
          <thead>
            <tr>
              <th>Column</th>
              <th>Type</th>
              <th>Limits</th>
            </tr>
          </thead>
          <tbody>
            {intent.columns.map((c) => (
              <tr key={c.name}>
                <td className="mono">{c.name}</td>
                <td className="mono">{c.type ?? "—"}</td>
                <td>{limits(c).join(" · ") || "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <h3>Examples · {intent.examples.length}</h3>
      <div className="intent__table">
        <table>
          <thead>
            <tr>
              <th>Example</th>
              <th className="num">Rows in</th>
              <th className="num">Rows out</th>
            </tr>
          </thead>
          <tbody>
            {intent.examples.map((e) => (
              <tr key={e.name}>
                <td>{e.name}</td>
                <td className="num">{e.rows_in}</td>
                <td className="num">{e.rows_out}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}

/** What the intent reads: its stream and lookups, its ML stage, or its inputs. */
function Reads({ projectId, intent }: { projectId: string; intent: IntentDetail }) {
  const dataset = (ds: string) => {
    const producer = intent.input_intents?.[ds];
    return (
      <span className="mono">
        {ds}
        {producer && (
          <>
            {" "}
            <Link to={`${routes.section(projectId, "intents")}?intent=${encodeURIComponent(producer)}`}>
              ← {producer}
            </Link>
          </>
        )}
      </span>
    );
  };
  const rows: [string, ReactNode][] = [];
  if (intent.type === "streaming" && intent.stream_source) {
    rows.push(["Stream", dataset(intent.stream_source)]);
    Object.values(intent.lookups ?? {}).forEach((ds, i) =>
      rows.push([i === 0 ? "Looks up" : "", dataset(ds)]),
    );
    rows.push(["Output mode", <span className="mono">{intent.output_mode ?? "append"}</span>]);
  } else {
    Object.values(intent.inputs).forEach((ds, i) => rows.push([i === 0 ? "From" : "", dataset(ds)]));
    if (intent.ml_stage) {
      rows.push([
        "ML stage",
        <span>
          {intent.ml_stage.replace(/_/g, " ")} <span className="intent__dim">· deterministic, no training</span>
        </span>,
      ]);
    }
  }
  return (
    <>
      <h3>Reads</h3>
      <dl className="intent__reads">
        {rows.map(([label, value], i) => (
          <div key={i}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </>
  );
}

function limits(c: IntentDetail["columns"][number]): string[] {
  const out: string[] = [];
  if (c.not_null) out.push("not null");
  if (c.in_grain) out.push("grain");
  if (c.min != null) out.push(`≥ ${c.min}`);
  if (c.max != null) out.push(`≤ ${c.max}`);
  if (c.tolerance != null) out.push(`± ${c.tolerance}`);
  return out;
}

function WhatWasProved({ intent }: { intent: IntentDetail }) {
  const lock = intent.lock;
  if (!lock) {
    return (
      <div className="intent__pane">
        <h3>Not compiled yet</h3>
        <p className="intent__dim">
          Compile asks the model for the code and proves it here. Or write the function yourself
          (<code>ducta compile --stub {intent.name}</code>) and verify it.
        </p>
      </div>
    );
  }
  const v = lock.verified ?? {};
  const stream = intent.type === "streaming";
  const [covered, total] = (v.columns_covered ?? "0/0").split("/").map(Number);
  const rules = v.rules ?? [];
  return (
    <div className="intent__pane">
      <h3>Verified · {formatWhen(lock.verified_at)}</h3>
      <ul className="intent__proof">
        <ProofRow ok label={stream ? "Static check + preflight + stream plan" : "Static check + preflight"} />
        <ProofRow
          ok={v.examples?.split("/")[0] === v.examples?.split("/")[1]}
          label={`Examples ${v.examples ?? "—"}${stream ? ` — each a real micro-batch (${intent.output_mode ?? "append"})` : ""}`}
        />
        {v.sample === "checked" ? (
          <ProofRow
            ok={(v.rules_failed ?? []).length === 0}
            label={`Rules ${rules.length}/${rules.length + (v.rules_failed ?? []).length} on ${(v.sample_rows ?? 0).toLocaleString()} sample rows`}
          />
        ) : (
          <ProofRow warn label="Rules not checked on real data (no local sample)" />
        )}
        {stream && (
          <ProofRow dim label="When it runs, the rules check every micro-batch; a blocked batch is quarantined" />
        )}
        {(v.runtime_only ?? []).length > 0 && (
          <ProofRow dim label={`${(v.runtime_only ?? []).join(", ")}: checked when the pipeline runs`} />
        )}
        {covered < total && <ProofRow warn label={`${total - covered} column(s) no example checks`} />}
      </ul>
      <h3>
        Column coverage · {covered}/{total}
      </h3>
      <div className="intent__meter" role="meter" aria-valuemin={0} aria-valuemax={total} aria-valuenow={covered}>
        <div style={{ width: total ? `${(covered / total) * 100}%` : "0%" }} />
      </div>
      <h3>Compiled by</h3>
      <div className="intent__table intent__table--kv">
        <table>
          <tbody>
            <tr>
              <td>Model</td>
              <td className="mono">
                {lock.compiler?.model ? `${lock.compiler.provider ?? ""}/${lock.compiler.model}` : "— (written by hand)"}
              </td>
            </tr>
            {lock.compiler?.attempts != null && (
              <tr>
                <td>Attempts</td>
                <td className="mono">{lock.compiler.attempts}</td>
              </tr>
            )}
            <tr>
              <td>Edited by</td>
              <td className="mono">{lock.edited_by}</td>
            </tr>
            <tr>
              <td>Files</td>
              <td className="mono">{Object.keys(lock.files).join(", ")}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>
  );
}

function ProofRow({ label, ok, warn, dim }: { label: string; ok?: boolean; warn?: boolean; dim?: boolean }) {
  const tone = dim ? "dim" : warn ? "warn" : ok ? "ok" : "err";
  const mark = dim ? "·" : warn ? "!" : ok ? "✓" : "✗";
  return (
    <li className={`intent__proofrow intent__proofrow--${tone}`}>
      <span aria-hidden="true">{mark}</span>
      <span>{label}</span>
    </li>
  );
}

function formatWhen(iso: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return Number.isNaN(d.getTime())
    ? iso
    : d.toLocaleString(undefined, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}
