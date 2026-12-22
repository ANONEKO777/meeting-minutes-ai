#!/bin/sh
# Repeats `merge.py recognise ENGINE CORPUS ID...` until nothing is left, like infer_all.sh.
cd "$(dirname "$0")" || exit 1
while :; do
  python "$SLOT" --need-gb "$NEED_GB" -- "$PYTHON" merge.py recognise "$@"
  code=$?
  case $code in 3) ;; 75 | 76) sleep 20 ;; *) exit $code ;; esac
done
