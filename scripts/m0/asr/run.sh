#!/bin/sh
# One measuring script in short holds of the model slot, until nothing is left. What is done
# already never asks for the slot. From the repository root, in Git Bash.
#   sh scripts/m0/asr/run.sh <GB of host memory> recognise.py alimeeting qwen
#   sh scripts/m0/asr/run.sh <GB of host memory> speed.py whisper qwen
need=$1
script=scripts/m0/asr/$2
shift 2
export PYTHONUTF8=1
slot=${MODEL_SLOT:-D:/WebProject/meeting-minutes-ai/scripts/model_slot.py}
idle=0
while true; do
  uv run python "$script" "$@" --left
  left=$?
  [ $left -eq 10 ] || exit $left
  python "$slot" --wait-s "${WAIT_S:-20000}" --need-gb "$need" -- uv run python "$script" "$@"
  code=$?
  # 10: some are left. 75: the slot or the memory never came. 76: stopped because memory ran low.
  # Both go back in the queue, up to 20 times in a row, and nothing that was kept is done again.
  case $code in
    0 | 10) idle=0 ;;
    75 | 76)
      idle=$((idle + 1))
      [ $idle -lt 20 ] || exit $code
      ;;
    *) exit $code ;;
  esac
done
