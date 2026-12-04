# muse-operations-kit

**Muse を仕事で使うための運用キット。** Muse の「裏側ファイル」（AGENTS.md / MEMORY.md / TOOLS.md など、毎回の会話で必ず読み込まれるファイル群）を、太らせず・矛盾させず・事故を仕組みで防ぐ形に保つための、型と道具と手順の一式です。

## 始め方

Muse に、このリポジトリの URL を渡して「INSTALL.md に従って導入して」と頼む。必要な物は Python 3.9 以上と bash（Windows は Git Bash か WSL）と、導入先への書き込み権限。

## 用語

| 語 | 意味 |
|---|---|
| 本人 | Muse の利用者（決める人） |
| 核 | 常時ファイルに置く、柱と索引だけの部分 |
| 場面ファイル | 場面ごとの詳細を置くファイル（必要時に読む） |
| 柱 | 絶対に守る決まり（1か所に集める） |
| 台帳 | 言った物・未決・閉じた件などの記録 |
| 関門 | 記録が無ければ先へ進めない仕組み（道具） |

## 約束

- 裏側ファイルは静かに太ります。太るほど、決まりは読まれても効かなくなります。このキットは「足す前に測る・柱は1か所・事故は文章でなく仕組みで塞ぐ」を、実際に動く道具と一緒に渡します。
- 中身は実運用で使われた物から一般化したものです。実測で確かめた範囲と、まだ測れていない範囲は、[docs/VERIFICATION.md](docs/VERIFICATION.md) に分けて書いています。

## 向いている相手

- Muse（Meta のパーソナルエージェント）を仕事の相棒として毎日使っている人
- 裏側ファイルが育ってきて、返事のブレ・決まりの食い違い・「前に言ったはず」が増えてきた人
- AI に任せる範囲を広げたいが、事故の歯止めを文章の約束でなく仕組みで持ちたい人

## 人の作業と AI の作業の分担

| 人がやること | AI（Muse）がやること |
|---|---|
| 柱（絶対に守る決まり）の決定と変更 | 導入（INSTALL.md の手順）、分割、道具の設置 |
| 公開・送信・お金など取り返しのつかない操作の承認 | 監査パックの作成、矛盾の洗い出し、実測 |
| キットの導入先と範囲の指定 | 導入後の読み込み確認、四半期の相互監査の運転 |

## 入っている物

- [INSTALL.md](INSTALL.md) — AI が実行する導入手順（取得→適用→確認→復元まで）
- [payload/](payload/) — 導入される本体
  - `AGENTS.md` / `MEMORY.md` / `TOOLS.md` / `PROACTIVE_PREFERENCES.md` — 核ファイルの型（柱カード＋索引の形）
  - `memory/scenes/` / `memory/open-items.md` / `memory/closed-items.md` — 詳細と台帳の置き場の型
  - `skills/cross-family-audit/` — 別系統のモデルに自分のファイルを監査させる手順
  - `skills/core-split-migration/` — 太った常時ファイルを「核＋場面」へ分ける移行手順
  - `tools/` — 言った物台帳・報告の関門・納品チェック・大きさの実測・停滞見張りのスクリプト
- [docs/PRINCIPLES.md](docs/PRINCIPLES.md) — 考え方（なぜ太るか、柱、勝ち順、上限）
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — ファイルの地図と読み込みの仕組み
- [docs/AUDIT-METHOD.md](docs/AUDIT-METHOD.md) — 外部監査のやり方（パックの作り方と衛生ルール）
- [docs/GATES.md](docs/GATES.md) — 関門（台帳・報告・納品）の作り方とデータ形式
- [docs/WATCHERS.md](docs/WATCHERS.md) — 「道具が判定し、異常の時だけ AI を起こす」見張りの型
- [docs/MIGRATION.md](docs/MIGRATION.md) — 分割移行の実施手順と合格線
- [docs/VERIFICATION.md](docs/VERIFICATION.md) — 検証の記録（実測の数字）
- [docs/MAINTAINING.md](docs/MAINTAINING.md) — 維持の回し方（毎朝・毎週・四半期）
- [templates/](templates/) — 柱の棚卸し表・監査パック・事故再生テストの型紙
- [scripts/install.py](scripts/install.py) — 導入・検証・復元の実行スクリプト
- [scripts/check_release.py](scripts/check_release.py) — 公開前の検査（チェックサム・リンク・混入パターン）
- [scripts/make_manifest.py](scripts/make_manifest.py) — manifest.json の生成
- [tests/](tests/) — 自動試験（導入・道具・公開検査）

## 開発・公開

このキットは、実在の Muse 運用（常時ファイルの分割と相互監査を本番で回している環境）から、個人名・顧客名・住所・識別子を除いて一般化したものです。実例の数字は [docs/VERIFICATION.md](docs/VERIFICATION.md) の実測に基づきます。

## 対応と限界

- 対象は Muse のファイル運用の層です。Muse 製品そのものの内部仕様（システムプロンプト等）は含みません。
- 道具は bash と python3 が動く環境を前提にしています。スケジューラやフックの具体的な登録方法は、使う側の実行環境に合わせて読み替えてください（型は docs にあります）。
- 柱の中身は導入する側の仕事と価値観で決めるものです。このキットの柱の例は出発点であり、そのままの採用を推奨するものではありません。

## 出どころと断り

- Muse は Meta のパーソナル AI エージェントです（Meta の発表： https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/ 、2026-12-05 確認）。常時ファイルの名前と置き場のうち、公式の文書で確認できない物は、実運用での観測に基づく形として書いています（docs/ARCHITECTURE.md）。
- このキットは Meta の公式の物ではありません。Muse と Meta は各社の商標です。

## セキュリティとライセンス

- [SECURITY.md](SECURITY.md) / MIT ライセンス（[LICENSE](LICENSE)）
