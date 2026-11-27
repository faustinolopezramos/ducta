# `ducta ai`: drafting pipelines with a model

Ducta can draft a new pipeline, or a fix for one, with a local model (Ollama, LM
Studio, vLLM…) or a remote one (Anthropic, OpenAI, any OpenAI-compatible endpoint).
A draft is validated, shown as a diff, and written only when accepted; nothing is run
or committed. Needs `pip install "ducta[ai]"`.

## Set up the model (per machine: `~/.ducta/ai.toml`)

```bash
ducta ai setup --provider ollama --model qwen2.5-coder:14b      # local
ducta ai setup --provider anthropic                             # claude-opus-5-5 by default
ducta ai setup --provider openai_compatible --base-url http://gpu:8000/v1 --model my-model
ducta ai login            # stores an API key in the system keychain (hidden prompt)
ducta ai doctor           # shows provider, endpoint, key source (masked), and lists models
```

Running `setup` again changes only what is passed. Keys come from the provider's
variable (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, or `--api-key-env NAME`) or the
keychain. A key only goes to its own endpoint: with `--base-url` pointing elsewhere,
the provider's variable is not used — set `--api-key-env NAME` or `ducta ai login`. `ducta ai login`
needs a terminal: ask the user to run it, and never ask for the key in the chat.

Local models: use a code model of ~7B+ (`qwen2.5-coder:7b`/`:14b`); 3B models rarely
produce a valid draft. For Ollama, raise `context_tokens` in `ai.toml` if the request
"fills the context window".

`ducta ai eval` measures the configured model on Ducta's own template (fixed
cases: intents, fixes, an extension, a revision, a blueprint, a review, an
explanation, and stream and quality-file configurations) and reports pass rate, attempts, tokens and time; nothing of the
user's is read. `--repeat N` runs each case N times and names the *flaky* ones.
Reports are kept in `~/.ducta/ai/evals/`: `ducta ai eval --list` and
`--compare A [B]` read them without a model. With a remote model it sends the
template there and asks first — do not pass `--yes` without the user's OK.

A project can restrict this in its `ducta.*` file (YAML, TOML or JSON): `ai: {enabled: false}` turns every AI
feature off; `ai: {remote: false}` allows only a local model. Respect it — never
suggest removing it to get a draft.

## Draft, review, apply

```bash
ducta ai new "paid amount per store; cancelled orders do not count"   # drafts an INTENT, no code
ducta compile store_totals -e dev                     # after applying it and checking its examples
ducta ai fix silver.clean                             # its validation problems
ducta ai fix silver.clean --error-file failure.log    # a failed run's traceback
ducta ai fix silver.clean --note "amounts come in cents"
ducta ai extend silver.clean "one row per customer, latest order wins"   # new nodes; existing ones untouched
ducta ai revise DRAFT_ID --note "group by store too"  # ask for changes
ducta ai drafts                                       # every draft, newest first
ducta ai apply DRAFT_ID                               # review, confirm, write
ducta ai quality etl transform --env dev              # a node's checks, proven on its data
ducta ai document                                     # missing descriptions and metadata.pii
ducta ai explain --error-file failure.log             # why a run failed; changes nothing
ducta ai review etl load [--no-ai] [--fail-on high]   # a node's code and settings reviewed
ducta ai review etl [--no-ai]                         # the whole pipeline, plus ideas for new nodes
```

`quality` sends column statistics only (never rows), and Ducta runs the proposed checks
on the measured data before the draft is shown: it passes on today's data. `quality` and
`document` drafts only add — a node's `quality` block, or a missing `description` /
`metadata.pii` — and keep the file's comments. A node's checks are written where they
already live: inline, or the `quality/pipelines/` file that holds them (a node with none
yet goes to its pipeline's quality file when there is one).

A draft is judged by what `ducta check` reports — the same preflight, run without
importing the draft's code — so a draft Ducta accepts also passes `ducta check`. A
warning the draft adds that is usually a mistake (a dataset nothing writes, a required
parameter no input fills) goes back to the model once; the draft is kept either way and
the warning is shown with it. A `fix` or `extend` of a streaming, hybrid or ML pipeline
is told that pipeline type's format.

Drafts are kept in `.ducta/ai/drafts/`. `ai new` drafts an intent (kind `intent_spec`):
the intent file and, for a new output, its catalog entry (description; format from the
defaults) — never code. Its examples were proposed by the model: have the user check
every row before `ducta compile`, since the code is proved against them. An older `new`
draft (pipeline + code) only adds (one pipeline file, new modules, new catalog entries); a `fix` may rewrite that pipeline's file, the modules
its nodes run (stream transforms' modules included) and the catalog entries of the datasets
the pipeline writes — never an entry it only reads; an `extend` only adds to them — Ducta refuses (also at `apply`, even
forced) a draft that changes an existing node, key, function or import. To grow a
pipeline, prefer `extend` over a `fix` with a note. A pipeline review's ideas are the
model's, unchecked: each is a request for `extend`. `apply` refuses if a file changed since, and re-validates against the
current project (`--force` overrides; only if the user asks). After applying: validate
every environment, run in `dev`, and let the user commit.

With a remote provider the project's configuration and code are sent to it (never data
rows, `.env` or connection settings); credentials written in settings (an ingest's
`options`, `spark_config`) go as `***`. A fix — or a revision of one — whose files
contain a credential (a quoted or unquoted password or key, one inside a connection
string such as `jdbc:…;password=…`, a private key, a JWT) is refused for remote providers.
The code a `new`, `fix` or `extend` draft adds is reviewed (commands, network, file or
table I/O, `collect()`); it is a net for the obvious, not a sandbox. Say where the
request goes before running it.

For several pipelines at once, designed first and built after, use Ducta Architect;
for failed and late runs, Ducta Sentinel — see [agents](agents.md).

## In the web app

**Review pipeline** and **Add nodes with AI** (at the top of a pipeline), **Build with AI** (next to *New pipeline*), **Fix with AI** (on a pipeline's problems
and on a failed run), **Explain with AI** (on a failed run), **Propose with AI** (a node's
*Quality* tab), the node's **Review** tab, **Document with AI** (while something has no description), and
**Settings → AI** (admins choose the model and key).

## Common problems

| Symptom | Fix |
|---|---|
| "No AI provider is configured" | `ducta ai setup --provider …` |
| "needs an API key" | set the provider's variable, or `ducta ai login` |
| "Cannot reach … Is the local server running" | start it (`ollama serve`) or fix `--base-url` |
| "does not serve model" | `ducta ai doctor` lists the models; `ollama pull NAME` |
| "fills Ollama's context window" / "does not fit the model's context window" | raise `context_tokens` in `~/.ducta/ai.toml` |
| "cut off by its output limit" (a review or explanation) | raise `max_output_tokens` in `~/.ducta/ai.toml` (e.g. `16384`) |
| draft "still invalid after N attempts" | a bigger model, a more precise request, or `ducta ai revise` |
| "The project does not validate now" | fix the project first (`ducta ai fix PIPELINE` can help) |
| "This project turns Ducta AI off" / "allows only a local model" | the project's `ai:` block in `ducta.yaml` decides; use a local model, or ask its owner |
| "is limiting requests (HTTP 429)" | Ducta already retried; wait a minute or use a plan/model with higher limits |
