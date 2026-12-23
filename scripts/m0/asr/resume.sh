#!/bin/sh
# Do every run that is missing, then update the tables of docs/m0/asr.md. Safe to stop and start
# again: what is done is skipped. From the repository root, in Git Bash.
#   sh scripts/m0/asr/resume.sh
# Small and large programs queue side by side, so a large one that waits for memory does not hold
# up a small one. Host memory asked for: whisper peaks at 0.5 GB. Qwen3-ASR and
# TEA-ASR are capped at 1 GB (engines.py), because they map the whole model file while they load.
# The 3.5 GB of the CPU runs is an estimate, because nobody has measured them.
note=$(mktemp)
run() {
  sh scripts/m0/asr/run.sh "$@" || echo "  exit $?: $*" >> "$note"
}
small() {
  for terms in "" "--terms own" "--terms own-tw" "--terms other"; do
    run 0.7 recognise.py synthetic whisper-served $terms
  done
  run 0.7 recognise.py aishell4 whisper
  run 0.7 recognise.py alimeeting whisper-served
  run 0.7 recognise.py alimeeting whisper-served --terms own
  run 0.7 recognise.py alimeeting whisper-pause
}
large() {
  run 1.0 recognise.py alimeeting qwen
  run 1.0 recognise.py alimeeting tea
  for terms in "" "--terms own" "--terms own-tw" "--terms other"; do
    run 1.0 recognise.py synthetic qwen $terms
  done
  run 1.0 recognise.py synthetic tea
  run 1.0 recognise.py synthetic tea --terms own-tw
  run 1.0 speed.py whisper qwen qwen-align tea
  run 1.0 recognise.py alimeeting qwen-align
  run 1.0 recognise.py aishell4 qwen
  run 1.0 recognise.py aishell4 tea
  run 1.0 recognise.py alimeeting qwen --terms own
  run 1.0 recognise.py alimeeting qwen-pause
  run 3.5 speed.py --rounds 1 --minutes 2 whisper-cpu qwen-cpu
}
small &
large
wait
PYTHONUTF8=1 uv run python scripts/m0/asr/report.py || exit 1
if [ -s "$note" ]; then
  echo "not finished:"
  cat "$note"
  exit 1
fi
