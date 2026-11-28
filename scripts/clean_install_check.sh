#!/usr/bin/env bash
# What a user sees on a clean machine: a brand-new venv for each way Ducta is
# installed and the README Quick Start word for word. (The web app and its API are
# ducta-ai's, checked in that repository.)
#
#   scripts/clean_install_check.sh <python> <dist-dir | pypi> <work-dir>
#
#   <dist-dir>  install the wheel built there (ducta-*.whl)
#   pypi        install the published releases, as `pip install` does
#
# Needs a JDK on PATH (the Quick Start runs Spark). Exits 1 if any check
# fails; each check's output is kept in <work-dir>/<check>.log.
#
# Why it exists: `pip install "ducta[all]"` on Python 3.11 once resolved NumPy 1.26
# with pyarrow 26, which needs NumPy 2. Every package installed, `pip check` was
# clean, and `import pyarrow` failed. Only importing and running catches that.
set -uo pipefail

if [ $# -ne 3 ]; then
  sed -n '2,12p' "$0"; exit 2
fi
PY="$1"; SRC="$2"; W="$3"
rm -rf "$W"; mkdir -p "$W"; W="$(cd "$W" && pwd)"

pass=0; fail=0
ok()  { echo "  PASS $*"; pass=$((pass + 1)); }
bad() { echo "  FAIL $*"; fail=$((fail + 1)); }
run() {
  local name="$1"; shift
  if "$@" >"$W/$name.log" 2>&1; then ok "$name"
  else bad "$name (see $W/$name.log)"; tail -5 "$W/$name.log" | sed 's/^/       /'; fi
}

if [ "$SRC" = pypi ]; then
  CLI_SPEC=("ducta[spark]"); ALL_SPEC=("ducta[all]"); FL=()
else
  SRC="$(cd "$SRC" && pwd)"
  ENGINE=$(ls "$SRC"/ducta-[0-9]*.whl)
  CLI_SPEC=("$ENGINE[spark]"); ALL_SPEC=("$ENGINE[all]")
  FL=(--find-links "$SRC")
fi
echo "== $("$PY" -V) — installing from $SRC"

# 1. The CLI alone: README Quick Start.
"$PY" -m venv "$W/cli"; V="$W/cli/bin"
run cli-install "$V/pip" install -q ${FL[@]+"${FL[@]}"} "${CLI_SPEC[@]}"
run cli-version "$V/ducta" --version
cd "$W"
run cli-init "$V/ducta" init project --name my_project
cd "$W/my_project"
run cli-start-dev "$V/ducta" start --env dev --pipeline etl
run cli-start-base "$V/ducta" start --env base --pipeline etl
RUN_ID=$(grep -o 'run_id=[0-9a-f]*' "$W/cli-start-dev.log" | tail -1 | cut -d= -f2)
if [ -n "$RUN_ID" ]; then
  run cli-certify-verify "$V/ducta" certify verify --run-id "${RUN_ID:0:8}"
else
  bad "cli-certify-verify (the run printed no run_id)"
fi
run cli-has-no-ducta-ai "$V/python" -c \
  "import importlib.util, sys; sys.exit(any(importlib.util.find_spec(m) for m in ('ducta_ai', 'ducta_server', 'fastapi')))"

# 2. Every extra: import what each extra brings, run Spark with Arrow.
"$PY" -m venv "$W/all"; V="$W/all/bin"
run all-install "$V/pip" install -q ${FL[@]+"${FL[@]}"} "${ALL_SPEC[@]}"
run all-imports "$V/python" -c "
import ducta, pyspark, pyarrow, numpy, pandas, mlflow, sklearn, scipy
import delta, optuna, xgboost, lightgbm, prometheus_client
print('numpy', numpy.__version__, 'pyarrow', pyarrow.__version__, 'pyspark', pyspark.__version__)"
grep -q "libomp" "$W/all-imports.log" 2>/dev/null &&
  echo "       hint: XGBoost/LightGBM need OpenMP on macOS — brew install libomp (docs/installation.rst)"
run all-pip-check "$V/pip" check
run all-start "$V/ducta" start --env dev --pipeline etl

echo "== $pass passed, $fail failed"
[ "$fail" -eq 0 ]
