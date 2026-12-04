# GATES — 関門（台帳・報告・納品）

関門は「文章で気をつける」を「道具が止める」に変える仕組み。3種類ある。

## 1. 言った物台帳（said-ledger）

同じ報告・依頼・確認を二度出さないための台帳。

- 形式：TSV、1行 = `日付<TAB>キー<TAB>要約`。キーは件ごとの短い識別子（例：`release-2026-01`）。
- 道具：`tools/said-check.sh <key>`（既出なら exit 1）／`tools/said-mark.sh <key> <要約>`（出した直後に記録）。
- 運用：本人へ完了報告・依頼・判断を求める前に照合する。決めた件を「判断が必要」として再び聞く前にも照合する（台帳と closed-items の両方）。
- 注意：照合と記録は対。記録を忘れると、次の照合がすり抜ける。

入出力の例：

```
$ said-check.sh release-2026-01        # 未出 → exit 0（何も出ない）
$ said-mark.sh release-2026-01 "公開完了の報告"
marked: release-2026-01
$ said-check.sh release-2026-01        # 既出 → exit 1
ALREADY TOLD: 2026-01-15	release-2026-01	公開完了の報告
```

## 2. 報告の関門（report-gate）

「確かめていない完了」を止める関門。完了の報告を出すには、本番で確かめた証拠の記録が先に要る。

- 記録：`tools/report-gate.sh record <key> <証拠> [money:<課金・決済の道の実測>]`
- 照合：`tools/report-gate.sh check <key> [--money]`
- お金が絡む件は `--money` を付け、「課金・決済の道が本番で通った実測」の記録も必須にする。画面が見えるだけでは通らない。
- 記録の形式：TSV、1行 = `キー<TAB>記録時刻<TAB>証拠<TAB>money記録`。

## 3. 納品チェック（delivery-check）

成果物（アプリ・ページ・文書）の完了条件を、フィールドの有無で判定する関門。

- 記録：`tools/delivery-check.sh record <slug> design=done widths=both tapped=all overflow=none verified_at=<日時> definition=<完了の定義> evidence=<本番の証拠>`
- 照合：`tools/delivery-check.sh check <slug>` — 必須フィールドが欠ければ exit 1。
- 必須フィールドは環境変数 `DELIVERY_FIELDS` で差し替えられる。
- 考え方：「作った側のできた」と「使う側の実物で最後まで通った」は別物。定義（definition）と本番の証拠（evidence）を必須にすることで、作った側の自己申告だけの完了を止める。

## 関門の置き場所

関門の記録（台帳ファイル）は、常時ファイルとは別の場所（既定 `~/.muse-ops/`）に置く。記録自体は毎ターン読み込まない。読むのは照合の道具だけ。
