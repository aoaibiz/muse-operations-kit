#!/usr/bin/env bash
# said-check.sh <key> — 本人へ既に言った物かを台帳で照合する。
# 既出ならその行を表示して exit 1（＝出すな）。未出なら exit 0。
# 台帳の場所: $SAID_LEDGER（既定 ~/.muse-ops/said-ledger.tsv）
set -u
LEDGER="${SAID_LEDGER:-$HOME/.muse-ops/said-ledger.tsv}"
key="${1:-}"
case "$key" in
  "") echo "usage: said-check.sh <key>" >&2; exit 2 ;;
esac
test -f "$LEDGER" || exit 0
hit=$(K="$key" awk -F '\t' '($2 "") == (ENVIRON["K"] "") {print; exit}' "$LEDGER")
case "$hit" in
  "") exit 0 ;;
  *) echo "ALREADY TOLD: $hit"; exit 1 ;;
esac
