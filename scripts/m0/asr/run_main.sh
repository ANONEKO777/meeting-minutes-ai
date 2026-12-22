#!/bin/sh
# Every quality run, one model program at a time. From the repository root, in Git Bash.
set -e
export PYTHONUTF8=1
slot() { python scripts/model_slot.py --need-gb 3 -- uv run python scripts/m0/asr/recognise.py "$@"; }
corpus=${1:-alimeeting}
for config in whisper qwen qwen-align qwen-pause whisper-pause whisper-whole qwen-whole; do
  slot "$config" --corpora "$corpus" --name "$corpus-$config"
done
