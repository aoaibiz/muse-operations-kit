#!/usr/bin/env bash
# said-mark.sh <key> <要約> — 出した直後に台帳へ1行足す。
# 照合（said-check）と記録（said-mark）は対で使う。記録を忘れると次の照合が通ってしまう。
# キーと要約にタブ・改行があれば断る（台帳の行の偽造を防ぐ）。
set -u
LEDGER="${SAID_LEDGER:-$HOME/.muse-ops/said-ledger.tsv}"
key="${1:-}"
summary="${2:-}"
case "$key" in
  "") echo "usage: said-mark.sh <key> <summary>" >&2; exit 2 ;;
esac
case "$key" in
  *$'\t'*|*$'\n'*) echo "NG: tab/newline not allowed in key" >&2; exit 2 ;;
esac
case "$summary" in
  *$'\t'*|*$'\n'*) echo "NG: tab/newline not allowed in summary" >&2; exit 2 ;;
esac
mkdir -p "$(dirname "$LEDGER")"
printf '%s\t%s\t%s\n' "$(date +%Y-%m-%d)" "$key" "$summary" >> "$LEDGER"
echo "marked: $key"
