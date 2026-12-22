#!/bin/sh
# Do every run that is missing, most decisive first, then update the tables of docs/m0/asr.md.
# Safe to stop and start again: what is done is skipped. From the repository root, in Git Bash.
#   sh scripts/m0/asr/resume.sh
# Memory asked for: 2.7 GB is the measured host peak of Qwen3-ASR and 0.7 GB covers whisper's 0.5.
# The 3.5 GB of the CPU runs is an estimate, because nobody has measured them.
failed=""
do_run() {
  sh scripts/m0/asr/run.sh "$@" || failed="$failed
  exit $?: $*"
}
do_run 2.7 recognise.py alimeeting qwen
do_run 2.7 recognise.py alimeeting tea
do_run 2.7 recognise.py alimeeting qwen-align
do_run 2.7 recognise.py alimeeting qwen-pause
for corpus in synthetic alimeeting; do
  do_run 0.7 recognise.py $corpus whisper-served
  do_run 0.7 recognise.py $corpus whisper-served --terms own
  do_run 2.7 recognise.py $corpus qwen
  do_run 2.7 recognise.py $corpus qwen --terms own
done
for terms in own-tw other; do
  do_run 0.7 recognise.py synthetic whisper-served --terms $terms
  do_run 2.7 recognise.py synthetic qwen --terms $terms
done
do_run 2.7 recognise.py synthetic tea
do_run 2.7 recognise.py synthetic tea --terms own-tw
do_run 0.7 recognise.py aishell4 whisper
do_run 2.7 recognise.py aishell4 qwen
do_run 2.7 recognise.py aishell4 tea
do_run 2.7 speed.py whisper qwen qwen-align
do_run 3.5 speed.py --rounds 1 --minutes 2 whisper-cpu qwen-cpu
do_run 0.7 recognise.py alimeeting whisper-pause
PYTHONUTF8=1 uv run python scripts/m0/asr/report.py || exit 1
[ -z "$failed" ] || { echo "not finished:$failed"; exit 1; }
