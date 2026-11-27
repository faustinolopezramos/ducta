import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { IntentDetail, IntentSummary } from "../../api/intentsApi";

const inSync: IntentSummary = {
  name: "daily_store_sales",
  state: "in_sync",
  details: [],
  next_step: "",
  edited_by: "model",
  verified: { ok: true, examples: "3/3" },
  type: "batch",
};
const changed: IntentSummary = {
  name: "customer_ltv",
  state: "intent_changed",
  details: ["want, examples"],
  next_step: "ducta compile customer_ltv",
  edited_by: "model",
  verified: {},
  type: "batch",
};
const stream: IntentSummary = {
  name: "events_clean",
  state: "in_sync",
  details: [],
  next_step: "",
  edited_by: "model",
  verified: { ok: true, examples: "1/1" },
  type: "streaming",
};

const detail: IntentDetail = {
  ...inSync,
  want: "Net sales per store and calendar day of the sale.",
  inputs: { raw_sales: "raw_sales", raw_returns: "raw_returns" },
  stream_source: null,
  lookups: {},
  output_mode: null,
  ml_stage: null,
  input_intents: {},
  produces: "gold.sales.daily_store_sales",
  columns: [
    { name: "store_id", type: "string", not_null: true, min: null, max: null, tolerance: null, in_grain: true },
    { name: "net_amount", type: "decimal(12,2)", not_null: false, min: 0, max: null, tolerance: 0.01, in_grain: false },
  ],
  rules: { row_count: { min: 1 } },
  examples: [{ name: "a return subtracts from its sale day", rows_in: 2, rows_out: 1 }],
  problems: [],
  text: "intent: 1\n",
  lock: {
    intent_sha256: "x",
    compiled_at: "2026-11-20T18:42:07Z",
    verified_at: "2026-11-20T18:42:07Z",
    compiler: { provider: "ollama", model: "qwen2.5-coder:14b", prompt_version: "abc", attempts: 2 },
    edited_by: "model",
    files: { "pipelines/daily_store_sales.yaml": "a", "pipelines/daily_store_sales.py": "b" },
    verified: {
      ok: true,
      examples: "3/3",
      rules: ["schema", "duplicates", "null_rate", "range_net_amount", "row_count"],
      rules_failed: [],
      runtime_only: ["freshness"],
      sample: "checked",
      sample_rows: 5000,
      columns_covered: "2/2",
    },
  },
  files: ["pipelines/daily_store_sales.yaml", "pipelines/daily_store_sales.py"],
};

const streamDetail: IntentDetail = {
  ...detail,
  ...stream,
  want: "Valid events with the segment of their customer.",
  inputs: { events: "raw.shop.events", customers: "silver.crm.customers" },
  stream_source: "raw.shop.events",
  lookups: { customers: "silver.crm.customers" },
  output_mode: "append",
  input_intents: { "silver.crm.customers": "customers_dim" },
  produces: "bronze.shop.events_clean",
  lock: { ...detail.lock!, verified: { ...detail.lock!.verified, examples: "1/1" } },
};

const calls: { method: string; url: string }[] = [];
let permissions: string[] = ["*"];

vi.mock("../../api/client", () => {
  const client = {
    get: (url: string) => {
      calls.push({ method: "get", url });
      if (url === "/auth/me") return Promise.resolve({ data: { id: "u", username: "u", permissions } });
      if (url.endsWith("/intents")) return Promise.resolve({ data: [inSync, changed, stream] });
      if (url.endsWith("/intents/events_clean")) return Promise.resolve({ data: streamDetail });
      if (url.endsWith("/intents/store_features"))
        return Promise.resolve({
          data: {
            ...detail,
            name: "store_features",
            type: "ml",
            ml_stage: "feature_engineering",
            inputs: { raw_sales: "raw_sales" },
          },
        });
      if (url.endsWith("/intents/daily_store_sales")) return Promise.resolve({ data: detail });
      if (url.endsWith("/intents/customer_ltv"))
        return Promise.resolve({ data: { ...detail, ...changed, lock: null, files: [] } });
      if (url.includes("environments")) return Promise.resolve({ data: { environments: ["dev", "prod"] } });
      if (url === "/ai/settings") return Promise.resolve({ data: { configured: true, model: "qwen", is_local: true } });
      return Promise.resolve({ data: {} });
    },
    post: (url: string) => {
      calls.push({ method: "post", url });
      if (url.endsWith("/verify"))
        return Promise.resolve({ data: { locked: true, result: { ok: true, static_errors: [], examples: [], type_problems: [] } } });
      return Promise.resolve({ data: {} });
    },
  };
  return { default: client, executionClient: client };
});

const { IntentsPage } = await import("./index");

const renderAt = (path = "/p/demo/intents") =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/p/:projectId/intents" element={<IntentsPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );

beforeEach(() => {
  calls.length = 0;
  permissions = ["*"];
});

describe("IntentsPage", () => {
  it("lists every intent with its state and opens the first", async () => {
    renderAt();
    const list = await screen.findByRole("list", { name: "Intents" });
    expect(await within(list).findByText("daily_store_sales")).toBeTruthy();
    expect(within(list).getByText("● Intent changed")).toBeTruthy();
    const pane = await screen.findByRole("region", { name: "Intent daily_store_sales" });
    expect(within(pane).getByText("Examples 3/3")).toBeTruthy();
    expect(within(pane).getByText("Rules 5/5 on 5,000 sample rows")).toBeTruthy();
    expect(within(pane).getByText("freshness: checked when the pipeline runs")).toBeTruthy();
    expect(within(pane).getByText("ollama/qwen2.5-coder:14b")).toBeTruthy();
  });

  it("tags the intents that are not batch, in the list and in the header", async () => {
    renderAt("/p/demo/intents?intent=events_clean");
    const list = await screen.findByRole("list", { name: "Intents" });
    expect(await within(list).findByText("stream")).toBeTruthy();
    expect(within(list).getAllByText(/^(stream|ml)$/)).toHaveLength(1); // batch carries no tag
    const pane = await screen.findByRole("region", { name: "Intent events_clean" });
    expect(within(pane).getByText("stream")).toBeTruthy();
  });

  it("shows what a stream reads, links the intent behind a lookup, and how it was proved", async () => {
    renderAt("/p/demo/intents?intent=events_clean");
    const pane = await screen.findByRole("region", { name: "Intent events_clean" });
    expect(await within(pane).findByText("raw.shop.events")).toBeTruthy();
    expect(within(pane).getByText("Looks up")).toBeTruthy();
    const link = within(pane).getByRole("link", { name: "← customers_dim" });
    expect(link.getAttribute("href")).toBe("/p/demo/intents?intent=customers_dim");
    expect(within(pane).getByText("append")).toBeTruthy();
    expect(within(pane).getByText("Static check + preflight + stream plan")).toBeTruthy();
    expect(within(pane).getByText("Examples 1/1 — each a real micro-batch (append)")).toBeTruthy();
  });

  it("shows a batch intent's inputs", async () => {
    renderAt();
    const pane = await screen.findByRole("region", { name: "Intent daily_store_sales" });
    expect(within(pane).getByText("From")).toBeTruthy();
    expect(within(pane).getByText("raw_returns")).toBeTruthy();
    expect(within(pane).queryByText("ML stage")).toBeNull();
  });

  it("shows an ML intent's stage", async () => {
    renderAt("/p/demo/intents?intent=store_features");
    const pane = await screen.findByRole("region", { name: "Intent store_features" });
    expect(await within(pane).findByText("ML stage")).toBeTruthy();
    expect(within(pane).getByText(/feature engineering/)).toBeTruthy();
    expect(within(pane).getByText("ml")).toBeTruthy();
  });

  it("says why a stale intent is stale, and offers to compile one never compiled", async () => {
    renderAt("/p/demo/intents?intent=customer_ltv");
    const pane = await screen.findByRole("region", { name: "Intent customer_ltv" });
    expect(within(pane).getByText("want, examples")).toBeTruthy();
    expect(within(pane).getByText("Not compiled yet")).toBeTruthy();
  });

  it("verifies the code again without a model", async () => {
    renderAt();
    const pane = await screen.findByRole("region", { name: "Intent daily_store_sales" });
    fireEvent.click(await within(pane).findByRole("button", { name: "Verify" }));
    await waitFor(() =>
      expect(calls.some((c) => c.method === "post" && c.url.endsWith("/intents/daily_store_sales/verify"))).toBe(true),
    );
  });

  it("keeps Verify from someone who cannot write pipelines", async () => {
    permissions = ["execution.read", "ai.use"];
    renderAt();
    const pane = await screen.findByRole("region", { name: "Intent daily_store_sales" });
    const verify = await within(pane).findByRole("button", { name: "Verify" });
    await waitFor(() => expect((verify as HTMLButtonElement).disabled).toBe(true));
  });
});
