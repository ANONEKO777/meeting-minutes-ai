#!/bin/sh
# Repeats infer.py until nothing is left, giving the model slot back in between. A run that got no
# slot (75) or was stopped for memory (76) goes back into the queue.
#   PYTHON=<python> SLOT=<model_slot.py> NEED_GB=<n> sh infer_all.sh ENGINE CORPUS...
cd "$(dirname "$0")" || exit 1
while :; do
  python "$SLOT" --need-gb "$NEED_GB" -- "$PYTHON" infer.py "$@"
  code=$?
  case $code in 3) ;; 75 | 76) sleep 20 ;; *) exit $code ;; esac
done
