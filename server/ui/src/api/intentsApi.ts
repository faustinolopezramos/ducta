/**
 * Intents (ADR-0002) — API hooks.
 *
 * An intent says what one dataset must be; a model writes its code once and
 * Ducta proves that code without a model. These hooks list a project's intents
 * with their state, read one, and prove its code again (`compile --verify`).
 * Compiling with a model is an AI job: `useStartAIJob` with `kind: "intent_compile"`.
 */
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { executionClient } from "./client";
import { qk } from "./queryKeys";

/** Mirrors `ducta.intent.lock` states. */
export type IntentStateName =
  | "in_sync"
  | "intent_changed"
  | "code_edited"
  | "source_changed"
  | "not_compiled"
  | "invalid";

/** What a lock keeps of a proof (`VerifyResult.summary()`). */
export interface IntentVerified {
  ok?: boolean;
  examples?: string;
  rules?: string[];
  rules_failed?: string[];
  runtime_only?: string[];
  sample?: "checked" | "skipped" | "failed";
  sample_rows?: number;
  columns_covered?: string;
}

/** The pipeline type an intent compiles into. */
export type IntentType = "batch" | "streaming" | "ml";

export interface IntentSummary {
  name: string;
  state: IntentStateName;
  details: string[];
  next_step: string;
  edited_by: "model" | "human" | null;
  verified: IntentVerified;
  type: IntentType;
}

export interface IntentColumn {
  name: string;
  type: string | null;
  not_null: boolean;
  min: number | null;
  max: number | null;
  tolerance: number | null;
  in_grain: boolean;
}

export interface IntentLock {
  intent_sha256: string;
  compiled_at: string;
  verified_at: string;
  compiler: { provider?: string; model?: string; prompt_version?: string; attempts?: number; draft?: string } | null;
  edited_by: "model" | "human";
  files: Record<string, string>;
  verified: IntentVerified;
}

export interface IntentDetail extends IntentSummary {
  want: string;
  inputs: Record<string, string>;
  /** A streaming intent: the stream it reads, the tables it looks up, its output mode. */
  stream_source: string | null;
  lookups: Record<string, string>;
  output_mode: string | null;
  ml_stage: string | null;
  /** Input dataset → the intent that produces it. */
  input_intents: Record<string, string>;
  produces: string;
  columns: IntentColumn[];
  rules: Record<string, unknown>;
  examples: { name: string; rows_in: number; rows_out: number }[];
  problems: string[];
  text: string;
  lock: IntentLock | null;
  files: string[];
}

/** `ducta.intent.verify.VerifyResult`, as the verify route returns it. */
export interface IntentVerifyResult {
  intent: string;
  ok: boolean;
  static_errors: string[];
  examples: { name: string; ok: boolean; problem: string; missing: Record<string, unknown>[]; unexpected: Record<string, unknown>[] }[];
  type_problems: string[];
  sample_status: "checked" | "skipped" | "failed";
  sample_reason: string;
  sample_rows_in: Record<string, number>;
  sample_rows_out: number | null;
  rules: { check: string; passed: boolean; severity: string; message: string }[];
  runtime_only: string[];
  columns_covered: string[];
  columns_uncovered: string[];
}

export const useIntents = (projectId: string | null) =>
  useQuery<IntentSummary[]>({
    queryKey: qk.intents.list(projectId ?? ""),
    queryFn: async () => {
      const { data } = await executionClient.get(`/projects/${projectId}/intents`);
      return data;
    },
    enabled: !!projectId,
  });

export const useIntent = (projectId: string | null, name: string | null) =>
  useQuery<IntentDetail>({
    queryKey: qk.intents.detail(projectId ?? "", name ?? ""),
    queryFn: async () => {
      const { data } = await executionClient.get(
        `/projects/${projectId}/intents/${encodeURIComponent(name ?? "")}`,
      );
      return data;
    },
    enabled: !!projectId && !!name,
  });

/** Prove the code on disk again, with no model; the lock is updated when it passes. */
export const useVerifyIntent = (projectId: string) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ name, env }: { name: string; env?: string }) => {
      const { data } = await executionClient.post<{ result: IntentVerifyResult; locked: boolean }>(
        `/projects/${projectId}/intents/${encodeURIComponent(name)}/verify`,
        undefined,
        { params: env ? { env } : undefined },
      );
      return data;
    },
    onSettled: () => qc.invalidateQueries({ queryKey: qk.intents.list(projectId) }),
  });
};
