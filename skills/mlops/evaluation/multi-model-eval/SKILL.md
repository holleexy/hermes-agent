---
name: multi-model-eval
description: "Use when comparing LLM outputs across multiple models on the same task. Dispatches the same prompt to 3 models (kimi-k2.6 / gpt-5.5 / qwen3.5 via Ollama Cloud) in parallel, scores each output on a 5-dimension rubric (accuracy, coverage, conciseness, structure, utility), and produces individual reports plus a synthesis with best-model identification and improvement patches."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [llm-evaluation, model-comparison, rubric-scoring, parallel-dispatch, ollama-cloud, skill-quality]
    related_skills: [evaluating-llms-harness, spike, writing-plans, hermes-agent-skill-authoring]
---

> _Passive skill: caller decides execution order. This file documents WHAT to do, not WHEN._

## Trigger

Use when any of the following occur:
- "この skill の品質を複数モデルで比較して"
- "新モデルが出たので受入判定して"
- "プロンプト改善前後で A/B したい"
- "月次 skill 品質監視を実行"
- 既存 skill の改訂前に回帰テストを実施したい

## Overview

multi-model-eval は、同一タスクを 3 モデルに並列 dispatch し、構造化ルーブリックで採点する評価スキル。
OSS-first 原則により自前コードは adapter・schema・ルーブリック・レポート・グルーのみ。
実際の LLM 呼出しは既存 `hermes chat` CLI を利用する。

### 3モデル構成

| スロット | モデル | 役割 | フォールバック |
|---|---|---|---|
| A | kimi-k2.6 | 基準モデル（現行 default） | なし |
| B | gpt-5.5 | 対照モデル（OpenAI 系） | なし |
| C | qwen3.5 | 対照モデル（Alibaba 系） | 未提供時は A で代替 |

## When to Use

- skill 改訂前の回帰テスト
- 新モデルリリース時の受入判定
- プロンプト変更の A/B 比較
- 月次品質監視（cron 化対象）

**Don't use for:**
- 学術ベンチマーク（MMLU / GSM8K 等）→ lm-eval-harness skill を使う
- 画像・音声・マルチモーダル評価 → 本 skill はテキスト入出力のみ対応
- 10+ モデルの大規模 A/B → Weights & Biases 導入を検討

## Workflow

### Step 1 — タスク定義とプロンプト準備

1. 評価対象を特定:
   - skill 評価 → skill_view で SKILL.md を読み込み、該当セクションを抽出
   - 汎用タスク → ユーザーが直接プロンプトを指定
2. プロンプトを `prompt.md` に保存（後述のディレクトリ構成）
3. タスク slug を生成: `{date}_{time}_{task_name}`（例: `20260512_071030_kanban-worker-design`）

### Step 2 — 並列 dispatch

```bash
MODELS="kimi-k2.6 gpt-5.5 qwen3.5"
OUTDIR="$EVAL_ROOT/$TASK_SLUG"
mkdir -p "$OUTDIR"

for model in $MODELS; do
  if hermes chat -q "test" -m "$model" --provider ollama-cloud -Q --max-turns 1 >/dev/null 2>&1; then
    hermes chat -q "$PROMPT" -m "$model" --provider ollama-cloud \
      -Q --max-turns 1 \
      --ignore-user-config --ignore-rules \
      > "$OUTDIR/$model.raw" 2> "$OUTDIR/$model.log" &
    echo "  dispatched: $model"
  else
    echo "  FALLBACK: $model → kimi-k2.6"
    hermes chat -q "$PROMPT" -m "kimi-k2.6" --provider ollama-cloud \
      -Q --max-turns 1 \
      --ignore-user-config --ignore-rules \
      > "$OUTDIR/$model.raw" 2> "$OUTDIR/$model.log" &
  fi
done
wait
```

**ポイント:**
- `--max-turns 1` で強制 1 ターン（tool call 禁止、純粋なテキスト生成評価）
- `--ignore-user-config --ignore-rules` で環境差分を排除
- 事前に `hermes chat -q "test"` でモデル到達性を検証し、到達不能ならフォールバック

### Step 3 — 個別採点（自動 + 人間ハイブリッド）

各モデルの `.raw` 出力に対し、5 次元ルーブリックでスコアリングする。

自動採点の仕組み（軽量版）:
- 構造化スコア: 見出し・表・箇条書きの有無を正規表現でカウント
- 簡潔さスコア: 出力長（トークン数）の相対比較
- 網羅性スコア: プロンプト内のキーワード出現率

人間採点の仕組み:
- 自動スコアを下書きとして、planner/reviewer/writer がレビュー・修正
- 評価者間一致性（inter-rater reliability）を `references/rubric-calibration.md` で管理

採点結果は `$model.report.md` に出力:

```markdown
# kimi-k2.6 評価レポート

## タスク
{prompt 冒頭 200 文字}

## 生出力
{raw 全文または要約}

## 採点表
| 次元 | スコア | 基準該当箇所 | コメント |
|---|---|---|---|
| 正確性 | 4 | ... | 事実誤りなし、1 点の主張に出典不足あり |
| 網羅性 | 5 | ... | 全要求事項を網羅 |
| 簡潔さ | 3 | ... | BLUF はあるが、中盤に重複説明 |
| 構造化 | 5 | ... | 見出し・表・箇条書きが最適 |
| 実用性 | 4 | ... | ほぼそのまま使えるが、1 箇所要手動補完 |

## 合計: 21/25
## 判定: 採用可（基準 18/25 以上）
```

### Step 4 — 合成レポート生成

writer プロファイルが以下のプロンプトテンプレート（`templates/synthesis.md.j2`）を使い、3 モデルの report を統合して `synthesis.md` を生成する。

```
以下は同一タスクに対する 3 モデルの出力と採点結果です。
最良モデルを特定し、各次元で劣っているモデルの改善案を簡潔に述べてください。

[モデルA: {{ model_a.name }}]
出力: {{ model_a.raw_excerpt }}
採点: {{ model_a.scores }}

[モデルB: {{ model_b.name }}]
出力: {{ model_b.raw_excerpt }}
採点: {{ model_b.scores }}

[モデルC: {{ model_c.name }}]
出力: {{ model_c.raw_excerpt }}
採点: {{ model_c.scores }}

横並び比較表:
| 次元 | {{ model_a.name }} | {{ model_b.name }} | {{ model_c.name }} |
...
```

合成レポートの構成:
1. **最良モデル特定** — 合計スコア上位 + タイブレーク（実用性 > 正確性 > 網羅性）
2. **横並び比較表** — 5 次元 × 3 モデル
3. **次元別深掘り** — 各次元で最も差が出た箇所の解説
4. **改善提案** — スコア低いモデルのプロンプト・パラメータ・モデル変更案
5. **即 action 可能なパッチ**（skill 対象時のみ）— `improvement.patch`

### Step 5 — 結果保存と後続タスク生成

出力ディレクトリ構成:

```
.hermes/evaluations/
└── {date}_{time}_{task_slug}/
    ├── manifest.json          # メタデータ
    ├── prompt.md              # 投下プロンプト
    ├── kimi-k2.6.raw
    ├── kimi-k2.6.report.md
    ├── kimi-k2.6.log          # stderr
    ├── gpt-5.5.raw
    ├── gpt-5.5.report.md
    ├── gpt-5.5.log
    ├── qwen3.5.raw
    ├── qwen3.5.report.md
    ├── qwen3.5.log
    ├── synthesis.md           # 合成レポート
    └── improvement.patch      # 改善案（任意）
```

`manifest.json` スキーマ:

```json
{
  "eval_id": "20260512_071030_kanban-worker-design",
  "timestamp_utc": "2026-05-12T07:10:30Z",
  "task_type": "skill",
  "task_target": "kanban-worker",
  "models": {
    "A": {"name": "kimi-k2.6", "fallback": false},
    "B": {"name": "gpt-5.5", "fallback": false},
    "C": {"name": "qwen3.5", "fallback": true, "fallback_to": "kimi-k2.6"}
  },
  "prompt_sha256": "abc123...",
  "outputs": {
    "kimi-k2.6": {"tokens": 850, "latency_ms": 4200},
    "gpt-5.5": {"tokens": 920, "latency_ms": 3100},
    "qwen3.5": {"tokens": 780, "latency_ms": 3800}
  },
  "scores": {
    "kimi-k2.6": {"accuracy": 4, "coverage": 5, "conciseness": 3, "structure": 5, "utility": 4, "total": 21},
    "gpt-5.5": {"accuracy": 3, "coverage": 4, "conciseness": 4, "structure": 4, "utility": 3, "total": 18},
    "qwen3.5": {"accuracy": 4, "coverage": 4, "conciseness": 5, "structure": 3, "utility": 4, "total": 20}
  },
  "best_model": "kimi-k2.6",
  "eval_version": "1.0.0"
}
```

## Directory Structure (in-repo)

```
skills/mlops/evaluation/multi-model-eval/
├── SKILL.md                          # 本ファイル
├── references/
│   ├── rubric.md                     # 5 次元ルーブリック詳細
│   ├── rubric-calibration.md         # 評価者間一致性データ
│   └── manifest-schema.json          # manifest.json JSON Schema
├── templates/
│   ├── synthesis.md.j2               # 合成レポート Jinja2 テンプレート
│   └── report.md.j2                  # 個別評価レポート Jinja2 テンプレート
└── scripts/
    └── run-eval.sh                   # メイン実行スクリプト
```

## Common Pitfalls

1. **モデル到達性を事前に検証しない**
   - `hermes chat -q "test"` を skip して即 dispatch すると、404 で空の `.raw` が生成され eval が無駄になる。

2. **`.raw` ファイルに API キーが混入する**
   - `--provider ollama-cloud` の場合は `Authorization: Bearer` がヘッダに入るが、hermes chat の `-Q` モードは応答本文のみ出力するため混入リスクは低い。ただし `--verbose` 使用時はログにヘッダが出るので注意。

3. **評価者間でスコアがブレる**
   - ルーブリックの定義が主観的（「簡潔」など）。`references/rubric-calibration.md` で複数人の評価結果を蓄積し、ばらつきの大きい次元を特定して定義を磨く。

4. **max-turns=1 でも tool call が起きる**
   - `--max-turns 1` は「最大 1 ターン」であり、モデルが tool call を出して終了する可能性がある。`model.raw` の先頭が JSON（tool call）なら判別可能。手動で再実行するか、`--no-tools` 相当の方法を builder で検討。

5. **出力ディレクトリが無制限に増大**
   - eval は頻繁に実行される。`find .hermes/evaluations/ -type d -mtime +60 -exec rm -rf {} +` を cron または `run-eval.sh` の後処理に含める。

## Verification Checklist

- [ ] `hermes chat -q "test" -m <model>` が 3 モデルとも成功する（フォールバック動作確認）
- [ ] `run-eval.sh` が `--help` で使い方を表示する
- [ ] サンプル eval 実行後、`manifest.json` の JSON Schema が通過する
- [ ] 合成レポートに「最良モデル」「横並び比較表」「改善提案」の 3 要素が含まれる
- [ ] `improvement.patch` が `patch` ツールで適用可能な形式
- [ ] 60 日以上経過した eval ディレクトリが自動削除される
- [ ] eval 結果に API キー・個人情報が含まれない（`grep -i "bearer\\|key\\|token" .hermes/evaluations/*/*.raw` が 0 件）

## One-Shot Recipe: Skill 改訂前回帰テスト

```bash
# 1. 対象 skill を確認
skill_view(name="kanban-worker")

# 2. eval 実行
bash skills/mlops/evaluation/multi-model-eval/scripts/run-eval.sh \
  --task "kanban-worker SKILL.md の Overview セクションを要約せよ" \
  --output-dir .hermes/evaluations/

# 3. 結果確認
ls .hermes/evaluations/$(date +%Y%m%d)_*/
# manifest.json / *.raw / *.report.md / synthesis.md を確認

# 4. 改善提案を確認
cat .hermes/evaluations/$(date +%Y%m%d)_*/synthesis.md
```
