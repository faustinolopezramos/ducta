# Contributing to Ducta

Welcome! This guide takes you from **zero** to **making and testing a change**,
on Linux, macOS or Windows, assuming you know nothing about the project yet. Read
the first two sections, then pick **one** of the three setup paths.

> Using Ducta (not changing it)? You don't need this repo — `pip install ducta`.
> This guide is for **contributors** working on Ducta's source.

---

## 1. What Ducta is (30 seconds)

Ducta is a Python framework for building and running data pipelines (batch,
streaming, ML). A contributor typically touches:

- **`src/ducta/`** — the `ducta` package: the pipeline engine and the CLI.
- **`tests/`** — the test suite.

The web app, its API and the AI tools (drafting with a model, Architect, Sentinel)
are a separate repository and package since 0.4.0, **ducta-server**, which uses Ducta
as its engine. ducta-server accepts any patch release of one Ducta minor version and still
imports some Ducta modules that are not public API (its
`tests/ducta_internal_imports.txt`): a patch release changes none of them.

Dependencies are managed with **Poetry** (`pyproject.toml` + `poetry.lock` are
the source of truth — there is no hand-maintained `requirements.txt`).

---

## 2. Choose your setup

Ducta is developed on Linux, macOS and Windows. Pick **one** row:

|  | Install on your machine | Spark tests | Best when |
|---|---|---|---|
| **A — Docker** | Docker Desktop | ✅ on every OS | You want zero local setup, or a native install fails |
| **B — Poetry** | Python, Poetry (Java for Spark) | ✅ Linux, macOS, WSL2 | You want the fastest edit loop |
| **C — Your own venv or conda env** | Python or conda, Poetry (Java for Spark) | ✅ Linux, macOS, WSL2 | You already keep your environments with `venv` or conda |

B and C install exactly the same thing (the versions in `poetry.lock`, the ones CI
tests); they differ only in *where* the environment lives. **If unsure, use A.**

**Windows:** the engine, the CLI and the pandas engine run on plain Windows. Spark on
plain Windows needs Hadoop's `winutils.exe`, so for Spark work use **WSL2** (install
Ubuntu from the Microsoft Store, clone the repo *inside* WSL, not under `C:\`, and
follow B or C there as on Linux) or **Docker**. Commands below are given for
bash/zsh (Linux, macOS, WSL2) and PowerShell where they differ.

---

## Path A — Docker (nothing to install but Docker)

**1. Install Docker Desktop** (once): <https://www.docker.com/products/docker-desktop/>
(macOS: `brew install --cask docker`, then open it once). No Python, Java or
Node needed — they all live inside the container.

**2. Get the code and build the dev environment:**
```bash
git clone <repo-url> && cd ducta
docker build --target dev -t ducta-dev .
```

**3. Run tests / a shell in it, with your checkout mounted** (edits apply at once):
```bash
# bash / zsh
docker run --rm -it -v "$PWD:/workspace" ducta-dev pytest
docker run --rm -it -v "$PWD:/workspace" ducta-dev bash   # a shell with everything installed
```
```powershell
# PowerShell
docker run --rm -it -v "${PWD}:/workspace" ducta-dev pytest
docker run --rm -it -v "${PWD}:/workspace" ducta-dev bash
```
On Windows, a checkout inside WSL2 mounts much faster than one under `C:\`.

**4. Clean up completely when you're done:**
```bash
docker image rm ducta-dev
```

---

## Paths B and C — native

### Install the tools (once)

| Tool | Needed for | macOS | Linux / WSL2 | Windows (PowerShell) |
|---|---|---|---|---|
| **Python 3.11–3.15** | everything | `brew install python@3.13` | your distribution's package | `winget install Python.Python.3.13` |
| **Poetry** | installing the locked dependencies | `brew install pipx && pipx ensurepath && pipx install poetry` | `pipx install poetry` | `py -m pip install --user pipx; py -m pipx ensurepath; pipx install poetry` |
| **Java 17 or 21** | Spark pipelines and tests (optional) | `brew install openjdk@17` | `apt install openjdk-17-jdk` | use WSL2 or Docker |
| **OpenMP** | the XGBoost tests (optional) | `brew install libomp` | already there | already there |

With conda, Python and Java can come from conda instead
(`conda create -n ducta python=3.13 openjdk=17 -c conda-forge`), and on macOS OpenMP too
(`conda install -c conda-forge llvm-openmp`). Poetry still installs every Python
package: do not `conda install` pandas, pyspark or pyarrow into the same env, as
two package managers writing the same env end in mismatched binaries.

### Path B — Poetry manages the environment

Tell Poetry to keep the virtual environment **inside the project**, then install:
```bash
poetry config virtualenvs.in-project true   # once, global: each project gets its own ./.venv
git clone <repo-url> && cd ducta
poetry install --extras all                 # creates ./.venv: deps + dev tools, editable
```
Run everything through Poetry (`poetry run pytest`, `poetry run ducta --help`), or
activate the env once: `source .venv/bin/activate` (PowerShell:
`.venv\Scripts\Activate.ps1`) and drop the prefix.

### Path C — your own venv or conda env

Create and **activate** your environment first; `poetry install` then installs into
it instead of creating one (it uses the active `VIRTUAL_ENV` or `CONDA_PREFIX`):
```bash
# venv (bash / zsh)
python3 -m venv ~/venvs/ducta && source ~/venvs/ducta/bin/activate
# or conda
conda create -n ducta python=3.13 -c conda-forge && conda activate ducta

git clone <repo-url> && cd ducta
poetry env info -p          # must print YOUR env's path; if not, it is not activated
poetry install --extras all
```
```powershell
# venv (PowerShell)
py -3.13 -m venv $HOME\venvs\ducta; & $HOME\venvs\ducta\Scripts\Activate.ps1
```
With the env active, the commands need no prefix: `pytest`, `ducta --help`,
`ruff check .`.

### Which extras

| Command | Installs | Use it on |
|---|---|---|
| `poetry install --extras all` | Everything CI tests: Spark, Delta, MLOps, pandas I/O… | Linux, macOS, WSL2 (needs Java for the Spark tests) |
| `poetry install --extras "local excel steps signing mlops"` | Everything but Spark: Spark tests skip | plain Windows, or no Java |

Use `--extras all`, **not** `--all-extras`: the latter adds the `databricks` extra,
whose `databricks-connect` replaces pyspark and breaks every Spark test. A bare
`poetry install` leaves out pyarrow, so a hundred-odd tests that write Parquet fail.

---

## 3. Make a change → verify → propose it

The loop is the same whichever path you chose. Commands are shown with
`poetry run`: drop it when your env is active (Path C, or an activated `.venv`); in
Docker, prefix each with `docker run --rm -v "$PWD:/workspace" ducta-dev` instead.

```bash
git checkout -b my-change          # 1. branch off

# 2. edit code under src/ … then verify:
poetry run pytest                  #    tests pass
poetry run ruff format .           #    auto-format
poetry run ruff check .            #    lint
poetry run mypy src/ducta          #    type-check

git add -A && git commit -m "Describe your change"
git push origin my-change          # 3. open a Pull Request on GitHub
```

Keep changes focused, add or update tests for what you touch, and make sure the
four checks above are green before opening the PR.

ruff also runs bugbear (`B`) and blind-except (`BLE`): a new `except Exception:` needs
`# noqa: BLE001 — <why it may catch everything>`, or a narrower exception. Tests go in
a file named after the behaviour they check (`test_stream_restarts.py`), never after a
date or a review; see `tests/README.md`.

**Document what you change, everywhere it is described** — `docs/`, the module's
`README.md`, the AI skill (`src/ducta/console/skills/ducta/`) and `CHANGELOG.md` (one short line
per change, under the version's *Upgrade notes*, *Added*, *Changed* or *Fixed*) — so the docs
say what the code does. Three checks keep them honest (the tests run all three):

```bash
python scripts/check_cli_docs.py                     # every `ducta …` the docs quote exists, flags included
python scripts/gen_skill_cli_reference.py            # regenerate the skill's CLI reference after a parser change
poetry run pytest tests/setting/test_doc_snippets_format2.py   # every config example validates
```

`pre-commit install` (once) runs most of them for you: ruff, file hygiene, secret
detection, the skill's CLI reference and `poetry.lock` on every commit, and mypy on
every push. The hooks use the `python` and `poetry` on your PATH, so commit from the
environment where you installed Ducta (activated, or through `poetry run git …`).
Formatting is `ruff format` only — do not add Black next to it.

---

## 4. Keeping your machine clean

| Path | Remove everything |
|---|---|
| Docker | `docker image rm ducta-dev` (and `docker system prune -a` for the rest) |
| Poetry (B) | delete the project folder (deps live in `./.venv`) |
| Your env (C) | `conda env remove -n ducta`, or delete the venv folder |

Poetry's download cache is shared across projects and safe to clear anytime:
`poetry cache clear --all pypi`.

---

## 5. Where to look next

- **Docs:** `docs/` (build with `poetry run sphinx-build docs docs/_build`).
- **Per-module guides:** `src/ducta/<module>/README.md`.
- **Changelog / status:** `CHANGELOG.md` (project is in alpha — things move).

Questions or stuck? Open an issue describing your OS, the command you ran, and
the full error.

---

## 6. Dependency updates

Users never get `poetry.lock`: `pip install ducta` takes the newest release inside each
range in `pyproject.toml`. So the ranges are the product, and the lock is only what CI
tests.

| What | Who | When |
|---|---|---|
| A new minor or patch release, inside a range | Dependabot (`.github/dependabot.yml`) | One PR a week that refreshes `poetry.lock`. Merge it when CI is green. |
| What users install today | `compat.yml`, *Latest in range* (blocking) | Every Monday, on every push to a `release/**` branch and on every PR that touches `pyproject.toml`. Red means a user is already broken: fix it, or cap the dependency that broke it. |
| A new major release, past a cap | `compat.yml`, *Next majors* (advisory) | At the same times. A red leg is a forecast, not a broken build. |

The rules for changing a range:

- **A cap (`<X`) needs a reason**: a failure that was seen, written next to it in
  `pyproject.toml`. No cap "just in case".
- **Lift a cap** when its advisory leg is green, in its own PR with one line in the
  CHANGELOG.
- **Add a Python version** once every dependency ships a build for it (a wheel, not a
  source build) and the *python-next* leg is green. Then: `python` in `pyproject.toml`,
  the classifiers, the CI matrices, `scripts/constraints.py` in `release.yml` and the
  docs that list the versions (README, `docs/installation.rst`, the skill).
- **Drop a Python version** in the first minor release after its end of life, under
  *Changed (breaking)* in the CHANGELOG.
- **ducta-server** keeps the ranges it shares with Ducta identical
  (its `tests/test_shared_ranges.py`): change them in both repositories together.

---

## 7. License

Ducta is licensed under [Apache-2.0](LICENSE). By submitting a pull request,
you agree that your contribution is licensed under those same terms — this is
what Apache-2.0 itself already says in §5 ("Submission of Contributions"), so
there is no separate CLA to sign.
