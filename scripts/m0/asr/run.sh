#!/bin/sh
# One run, in short holds of the model slot. From the repository root, in Git Bash.
#   sh scripts/m0/asr/run.sh <GB of host memory> <corpus> <config> [--terms own|own-tw|other]
need=$1
shift
export PYTHONUTF8=1
slot=${MODEL_SLOT:-D:/WebProject/meeting-minutes-ai/scripts/model_slot.py}
code=10
# 10: more inputs are left. 76: stopped because memory ran low, so wait for memory again.
while [ $code -eq 10 ] || [ $code -eq 76 ]; do
  python "$slot" --wait-s 7000 --need-gb "$need" -- uv run python scripts/m0/asr/recognise.py "$@"
  code=$?
done
exit $code
