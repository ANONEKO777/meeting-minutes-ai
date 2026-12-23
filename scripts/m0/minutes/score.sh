#!/bin/sh
# Score a model in one turn of the queue. Each further argument names one run: clean, noise<n> or
# seed<n> on the test meetings, dev or dev-noise<n> on the two that prompts are tuned on, and
# anything before the last "-" as a remark, as in think-clean.
#   python scripts/model_slot.py --need-gb 2 -- sh scripts/m0/minutes/score.sh <name> clean noise7
# LLAMA is the llama-server, GGUF the model, OPTIONS more options for the evaluation. The results
# are in $RUNS/<name>/<run>.
set -u
name=$1
shift
for run in "$@"; do
  out=${RUNS:-.work/runs}/$name/$run
  case $run in
    *dev*noise*) options="--set dev --noise ${run##*noise}" ;;
    *noise*) options="--set test --noise ${run##*noise}" ;;
    *dev*) options="--set dev" ;;
    *seed*) options="--set all --seed ${run##*seed}" ;;
    *) options="--set all" ;;
  esac
  mkdir -p "$out"
  # shellcheck disable=SC2086
  "${PYTHON:-.venv/Scripts/python.exe}" -m tests.minutes.eval.run --exe "$LLAMA" --gguf "$GGUF" \
    --out "$out" --details $options ${OPTIONS:-} > "$out/run.txt" 2>&1 || echo "$name $run failed"
done
