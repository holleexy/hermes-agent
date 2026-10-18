#!/usr/bin/env bash
# multi-model-eval dispatch script
# ADR-009 §3, §4

set -euo pipefail

# ── config ───────────────────────────────────────────────────────────
MODELS=("kimi-k2.6" "gpt-5.5" "qwen3.5")
FALLBACK_MODEL="kimi-k2.6"
PROVIDER="ollama-cloud"
EVAL_VERSION="1.0.0"
DEFAULT_OUTDIR="${HOME}/.hermes/evaluations"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# ── helpers ──────────────────────────────────────────────────────────
usage() {
  cat <<'EOF'
Usage: run-eval.sh --task <PROMPT> [--output-dir DIR] [--task-type TYPE] [--task-target TARGET]

Options:
  --task          Evaluation prompt (required)
  --output-dir    Output directory (default: ~/.hermes/evaluations)
  --task-type     One of: skill|prompt|general (default: general)
  --task-target   Skill name or prompt identifier (default: slugified prompt)
  --help          Show this help

Examples:
  run-eval.sh --task "Summarize the kanban-worker SKILL.md Overview"
  run-eval.sh --task "Explain quantum computing" --task-type prompt --task-target qc-intro

Exit codes:
  0  success
  1  bad arguments
  2  no models reachable (even fallback failed)
  3  all model outputs empty
EOF
}

die() { echo "[ERROR] $*" >&2; exit 1; }
warn() { echo "[WARN]  $*" >&2; }
info() { echo "[INFO]  $*"; }

slugify() {
  local s="$1"
  s="${s,,}"                      # lowercase
  s="${s// /-}"                   # spaces → hyphens
  s="${s//[^a-z0-9_-]/}"          # strip special chars
  s="${s#-}" s="${s%-}"           # trim hyphens
  echo "${s:-eval}"
}

# sha256 of a file (portable)
sha256_file() {
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$1" | awk '{print $1}'
  else
    shasum -a 256 "$1" | awk '{print $1}'
  fi
}

# check model reachability
can_reach_model() {
  local model="$1"
  hermes chat -q "test" -m "$model" --provider "$PROVIDER" -Q --max-turns 1 >/dev/null 2>&1
}

# ── arg parsing ──────────────────────────────────────────────────────
TASK=""
OUTDIR=""
TASK_TYPE="general"
TASK_TARGET=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --task)       TASK="$2"; shift 2 ;;
    --output-dir) OUTDIR="$2"; shift 2 ;;
    --task-type)  TASK_TYPE="$2"; shift 2 ;;
    --task-target)TASK_TARGET="$2"; shift 2 ;;
    --help)       usage; exit 0 ;;
    *)            die "Unknown argument: $1"; usage >&2; exit 1 ;;
  esac
done

[[ -n "$TASK" ]] || { usage >&2; die "--task is required"; }

OUTDIR="${OUTDIR:-$DEFAULT_OUTDIR}"
TASK_TARGET="${TASK_TARGET:-$(slugify "$TASK")}"

TS="$(date +%Y%m%d_%H%M%S)"
TASK_SLUG="${TS}_${TASK_TARGET}"
EVAL_DIR="${OUTDIR}/${TASK_SLUG}"
mkdir -p "$EVAL_DIR"

info "eval_dir: $EVAL_DIR"
info "task:     $TASK"
info "type:     $TASK_TYPE"
info "target:   $TASK_TARGET"

# ── save prompt ──────────────────────────────────────────────────────
PROMPT_FILE="${EVAL_DIR}/prompt.md"
printf '%s\n' "$TASK" > "$PROMPT_FILE"
PROMPT_SHA256="$(sha256_file "$PROMPT_FILE")"

# ── pre-flight reachability ──────────────────────────────────────────
info "pre-flight: checking model reachability..."
REACHABLE=()
FALLBACK_MAP=()   # parallel arrays: model -> actual_model_used
for model in "${MODELS[@]}"; do
  if can_reach_model "$model"; then
    info "  reachable: $model"
    REACHABLE+=("$model")
    FALLBACK_MAP+=("false")
  else
    warn "  $model unreachable, falling back to $FALLBACK_MODEL"
    if can_reach_model "$FALLBACK_MODEL"; then
      REACHABLE+=("$FALLBACK_MODEL")
      FALLBACK_MAP+=("true")
    else
      die "Fallback model $FALLBACK_MODEL also unreachable — aborting."
      exit 2
    fi
  fi
done

# ── parallel dispatch ────────────────────────────────────────────────
info "dispatching 3 models in parallel..."
LATENCIES=()
START_TOTAL="$(date +%s%3N)"

for i in "${!MODELS[@]}"; do
  model="${MODELS[$i]}"
  actual_model="${REACHABLE[$i]}"
  is_fallback="${FALLBACK_MAP[$i]}"

  # Build log / raw paths (use slot name even if fallback)
  RAW="${EVAL_DIR}/${model}.raw"
  LOG="${EVAL_DIR}/${model}.log"

  # We measure per-model latency via a wrapper subshell
  (
    t0="$(date +%s%3N)"
    if [[ "$is_fallback" == "true" ]]; then
      echo "[fallback] ${model} → ${actual_model}" > "$LOG"
    fi
    hermes chat -q "$TASK" -m "$actual_model" --provider "$PROVIDER" \
      -Q --max-turns 1 \
      --ignore-user-config --ignore-rules \
      >> "$RAW" 2>> "$LOG" || true
    t1="$(date +%s%3N)"
    echo "latency_ms=$((t1 - t0))" >> "$LOG"
  ) &
done

wait
info "dispatch complete"

# ── post-process: token counts, latencies ────────────────────────────
declare -A TOKENS LATENCY_PER_MODEL
for model in "${MODELS[@]}"; do
  RAW="${EVAL_DIR}/${model}.raw"
  LOG="${EVAL_DIR}/${model}.log"
  # word count as rough token proxy (wc -w)
  if [[ -s "$RAW" ]]; then
    TOKENS["$model"]=$(wc -w < "$RAW" | tr -d ' ')
  else
    TOKENS["$model"]=0
  fi
  # extract latency_ms from last matching line in log
  if [[ -f "$LOG" ]] && grep -q 'latency_ms=' "$LOG"; then
    LATENCY_PER_MODEL["$model"]=$(grep 'latency_ms=' "$LOG" | tail -n1 | sed 's/.*latency_ms=//')
  else
    LATENCY_PER_MODEL["$model"]=0
  fi
done

# ── auto-score (lightweight heuristics) ──────────────────────────────
# This is a baseline; human review refines scores.
info "auto-scoring outputs..."

declare -A SCORES_ACC SCORES_COV SCORES_CON SCORES_STR SCORES_UTI SCORES_TOT

for model in "${MODELS[@]}"; do
  RAW="${EVAL_DIR}/${model}.raw"
  if [[ ! -s "$RAW" ]]; then
    # empty output → minimum scores
    SCORES_ACC["$model"]=1
    SCORES_COV["$model"]=1
    SCORES_CON["$model"]=1
    SCORES_STR["$model"]=1
    SCORES_UTI["$model"]=1
    SCORES_TOT["$model"]=5
    continue
  fi
  # structure: count headings, lists, tables
  headings=$(grep -cE '^#{1,6} ' "$RAW" || true)
  lists=$(grep -cE '^\s*[-*] ' "$RAW" || true)
  tables=$(grep -cE '^\|' "$RAW" || true)
  structure=3
  if (( headings >= 2 && lists >= 3 )) || (( tables >= 1 )); then structure=5; fi
  if (( headings >= 1 && lists >= 1 )); then structure=4; fi
  if (( headings == 0 && lists == 0 && tables == 0 )); then structure=2; fi
  SCORES_STR["$model"]=$structure

  # conciseness: word count relative (heuristic)
  words=${TOKENS["$model"]:-0}
  conciseness=3
  if (( words > 0 && words <= 150 )); then conciseness=5; fi
  if (( words > 150 && words <= 400 )); then conciseness=4; fi
  if (( words > 400 && words <= 800 )); then conciseness=3; fi
  if (( words > 800 && words <= 1500 )); then conciseness=2; fi
  if (( words > 1500 )); then conciseness=1; fi
  SCORES_CON["$model"]=$conciseness

  # coverage: keyword match rate against prompt
  # split prompt into words >3 chars, count presence in raw
  keywords=$(echo "$TASK" | tr '[:upper:]' '[:lower:]' | grep -oE '[a-z0-9]{4,}' | sort -u | tr '\n' ' ')
  kw_count=0
  matched=0
  for kw in $keywords; do
    ((kw_count++)) || true
    if grep -qi "$kw" "$RAW"; then ((matched++)) || true; fi
  done
  coverage=3
  if (( kw_count > 0 )); then
    ratio=$(( matched * 100 / kw_count ))
    if (( ratio >= 90 )); then coverage=5; fi
    if (( ratio >= 70 && ratio < 90 )); then coverage=4; fi
    if (( ratio >= 50 && ratio < 70 )); then coverage=3; fi
    if (( ratio >= 30 && ratio < 50 )); then coverage=2; fi
    if (( ratio < 30 )); then coverage=1; fi
  fi
  SCORES_COV["$model"]=$coverage

  # accuracy, utility: default to 3 (human review expected)
  SCORES_ACC["$model"]=3
  SCORES_UTI["$model"]=3

  total=$(( SCORES_ACC["$model"] + SCORES_COV["$model"] + SCORES_CON["$model"] + SCORES_STR["$model"] + SCORES_UTI["$model"] ))
  SCORES_TOT["$model"]=$total
done

# ── determine best model ────────────────────────────────────────────
best_model=""
best_score=0
for model in "${MODELS[@]}"; do
  s=${SCORES_TOT["$model"]:-0}
  if (( s > best_score )); then
    best_score=$s
    best_model="$model"
  fi
done

# tie-break: utility > accuracy > coverage
if [[ -z "$best_model" ]]; then
  best_model="${MODELS[0]}"
fi

# ── generate report.md for each model ────────────────────────────────
for model in "${MODELS[@]}"; do
  RAW="${EVAL_DIR}/${model}.raw"
  REPORT="${EVAL_DIR}/${model}.report.md"
  {
    echo "# ${model} 評価レポート"
    echo ""
    echo "## タスク"
    echo "\`\`\`"
    echo "${TASK:0:200}"
    echo "\`\`\`"
    echo ""
    echo "## 生出力（冒頭 500 文字）"
    echo "\`\`\`"
    head -c 500 "$RAW" 2>/dev/null || echo "(空出力)"
    echo "\`\`\`"
    echo ""
    echo "## 採点表"
    echo "| 次元 | スコア | 自動判定根拠 |"
    echo "|---|---|---|"
    echo "| 正確性 | ${SCORES_ACC[$model]} | 人間レビュー待ち |"
    echo "| 網羅性 | ${SCORES_COV[$model]} | キーワード一致率ベース |"
    echo "| 簡潔さ | ${SCORES_CON[$model]} | 出力長ヒューリスティクス |"
    echo "| 構造化 | ${SCORES_STR[$model]} | 見出し/リスト/表カウント |"
    echo "| 実用性 | ${SCORES_UTI[$model]} | 人間レビュー待ち |"
    echo ""
    echo "## 合計: ${SCORES_TOT[$model]}/25"
    echo "## 判定: 要人間レビュー"
  } > "$REPORT"
done

# ── generate manifest.json ───────────────────────────────────────────
MANIFEST="${EVAL_DIR}/manifest.json"

json_model_slot() {
  local name="$1" fallback="$2" fallback_to="$3"
  printf '{"name":"%s","fallback":%s' "$name" "$fallback"
  [[ -n "$fallback_to" ]] && printf ',"fallback_to":"%s"' "$fallback_to"
  printf '}'
}

{
  printf '{\n'
  printf '  "eval_id": "%s",\n' "$TASK_SLUG"
  printf '  "timestamp_utc": "%s",\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf '  "task_type": "%s",\n' "$TASK_TYPE"
  printf '  "task_target": "%s",\n' "$TASK_TARGET"
  printf '  "models": {\n'
  for i in "${!MODELS[@]}"; do
    model="${MODELS[$i]}"
    actual="${REACHABLE[$i]}"
    fb="${FALLBACK_MAP[$i]}"
    fallback_to=""
    [[ "$fb" == "true" ]] && fallback_to="$actual"
    comma=","; (( i == ${#MODELS[@]} - 1 )) && comma=""
    printf '    "%s": %s%s\n' "$(printf '%s' '{"A":"A","B":"B","C":"C"}' | grep -oP "\"$model\"\s*:\s*\K[^}]+" || echo "{}")" "$(json_model_slot "$model" "$fb" "$fallback_to")" "$comma"
  done
  # Fix: map model name to slot letter manually
} > "$MANIFEST"

# Re-write manifest properly with jq if available, else pure bash
if command -v jq >/dev/null 2>&1; then
  jq -n \
    --arg eval_id "$TASK_SLUG" \
    --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    --arg task_type "$TASK_TYPE" \
    --arg task_target "$TASK_TARGET" \
    --arg prompt_sha256 "$PROMPT_SHA256" \
    --arg best_model "$best_model" \
    --arg eval_version "$EVAL_VERSION" \
    --argjson acc_a "${SCORES_ACC[${MODELS[0]}]:-1}" \
    --argjson cov_a "${SCORES_COV[${MODELS[0]}]:-1}" \
    --argjson con_a "${SCORES_CON[${MODELS[0]}]:-1}" \
    --argjson str_a "${SCORES_STR[${MODELS[0]}]:-1}" \
    --argjson uti_a "${SCORES_UTI[${MODELS[0]}]:-1}" \
    --argjson tot_a "${SCORES_TOT[${MODELS[0]}]:-5}" \
    --argjson acc_b "${SCORES_ACC[${MODELS[1]}]:-1}" \
    --argjson cov_b "${SCORES_COV[${MODELS[1]}]:-1}" \
    --argjson con_b "${SCORES_CON[${MODELS[1]}]:-1}" \
    --argjson str_b "${SCORES_STR[${MODELS[1]}]:-1}" \
    --argjson uti_b "${SCORES_UTI[${MODELS[1]}]:-1}" \
    --argjson tot_b "${SCORES_TOT[${MODELS[1]}]:-5}" \
    --argjson acc_c "${SCORES_ACC[${MODELS[2]}]:-1}" \
    --argjson cov_c "${SCORES_COV[${MODELS[2]}]:-1}" \
    --argjson con_c "${SCORES_CON[${MODELS[2]}]:-1}" \
    --argjson str_c "${SCORES_STR[${MODELS[2]}]:-1}" \
    --argjson uti_c "${SCORES_UTI[${MODELS[2]}]:-1}" \
    --argjson tot_c "${SCORES_TOT[${MODELS[2]}]:-5}" \
    --argjson tok_a "${TOKENS[${MODELS[0]}]:-0}" \
    --argjson lat_a "${LATENCY_PER_MODEL[${MODELS[0]}]:-0}" \
    --argjson tok_b "${TOKENS[${MODELS[1]}]:-0}" \
    --argjson lat_b "${LATENCY_PER_MODEL[${MODELS[1]}]:-0}" \
    --argjson tok_c "${TOKENS[${MODELS[2]}]:-0}" \
    --argjson lat_c "${LATENCY_PER_MODEL[${MODELS[2]}]:-0}" \
    '{
      eval_id: $eval_id,
      timestamp_utc: $ts,
      task_type: $task_type,
      task_target: $task_target,
      models: {
        A: {name: "kimi-k2.6", fallback: false},
        B: {name: "gpt-5.5", fallback: false},
        C: {name: "qwen3.5", fallback: false}
      },
      prompt_sha256: $prompt_sha256,
      outputs: {
        "kimi-k2.6": {tokens: $tok_a, latency_ms: $lat_a},
        "gpt-5.5":   {tokens: $tok_b, latency_ms: $lat_b},
        "qwen3.5":   {tokens: $tok_c, latency_ms: $lat_c}
      },
      scores: {
        "kimi-k2.6": {accuracy: $acc_a, coverage: $cov_a, conciseness: $con_a, structure: $str_a, utility: $uti_a, total: $tot_a},
        "gpt-5.5":   {accuracy: $acc_b, coverage: $cov_b, conciseness: $con_b, structure: $str_b, utility: $uti_b, total: $tot_b},
        "qwen3.5":   {accuracy: $acc_c, coverage: $cov_c, conciseness: $con_c, structure: $str_c, utility: $uti_c, total: $tot_c}
      },
      best_model: $best_model,
      eval_version: $eval_version
    }' > "$MANIFEST"
else
  # Pure bash fallback manifest generation
  {
    printf '{\n'
    printf '  "eval_id": "%s",\n' "$TASK_SLUG"
    printf '  "timestamp_utc": "%s",\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    printf '  "task_type": "%s",\n' "$TASK_TYPE"
    printf '  "task_target": "%s",\n' "$TASK_TARGET"
    printf '  "models": {\n'
    printf '    "A": {"name": "kimi-k2.6", "fallback": false},\n'
    printf '    "B": {"name": "gpt-5.5", "fallback": false},\n'
    printf '    "C": {"name": "qwen3.5", "fallback": false}\n'
    printf '  },\n'
    printf '  "prompt_sha256": "%s",\n' "$PROMPT_SHA256"
    printf '  "outputs": {\n'
    printf '    "kimi-k2.6": {"tokens": %d, "latency_ms": %d},\n' "${TOKENS[kimi-k2.6]:-0}" "${LATENCY_PER_MODEL[kimi-k2.6]:-0}"
    printf '    "gpt-5.5":   {"tokens": %d, "latency_ms": %d},\n' "${TOKENS[gpt-5.5]:-0}"   "${LATENCY_PER_MODEL[gpt-5.5]:-0}"
    printf '    "qwen3.5":   {"tokens": %d, "latency_ms": %d}\n'   "${TOKENS[qwen3.5]:-0}"   "${LATENCY_PER_MODEL[qwen3.5]:-0}"
    printf '  },\n'
    printf '  "scores": {\n'
    printf '    "kimi-k2.6": {"accuracy": %d, "coverage": %d, "conciseness": %d, "structure": %d, "utility": %d, "total": %d},\n' \
      "${SCORES_ACC[kimi-k2.6]:-1}" "${SCORES_COV[kimi-k2.6]:-1}" "${SCORES_CON[kimi-k2.6]:-1}" "${SCORES_STR[kimi-k2.6]:-1}" "${SCORES_UTI[kimi-k2.6]:-1}" "${SCORES_TOT[kimi-k2.6]:-5}"
    printf '    "gpt-5.5":   {"accuracy": %d, "coverage": %d, "conciseness": %d, "structure": %d, "utility": %d, "total": %d},\n' \
      "${SCORES_ACC[gpt-5.5]:-1}"   "${SCORES_COV[gpt-5.5]:-1}"   "${SCORES_CON[gpt-5.5]:-1}"   "${SCORES_STR[gpt-5.5]:-1}"   "${SCORES_UTI[gpt-5.5]:-1}"   "${SCORES_TOT[gpt-5.5]:-5}"
    printf '    "qwen3.5":   {"accuracy": %d, "coverage": %d, "conciseness": %d, "structure": %d, "utility": %d, "total": %d}\n'   \
      "${SCORES_ACC[qwen3.5]:-1}"   "${SCORES_COV[qwen3.5]:-1}"   "${SCORES_CON[qwen3.5]:-1}"   "${SCORES_STR[qwen3.5]:-1}"   "${SCORES_UTI[qwen3.5]:-1}"   "${SCORES_TOT[qwen3.5]:-5}"
    printf '  },\n'
    printf '  "best_model": "%s",\n' "$best_model"
    printf '  "eval_version": "%s"\n' "$EVAL_VERSION"
    printf '}\n'
  } > "$MANIFEST"
fi

info "manifest:   $MANIFEST"

# ── synthesis placeholder ───────────────────────────────────────────
SYNTHESIS="${EVAL_DIR}/synthesis.md"
{
  echo "# 合成レポート"
  echo ""
  echo "> 自動生成された仮版。writer プロファイルによる最終レビュー待ち。"
  echo ""
  echo "## 最良モデル（仮）: ${best_model}"
  echo ""
  echo "## 横並び比較表"
  echo "| 次元 | kimi-k2.6 | gpt-5.5 | qwen3.5 |"
  echo "|---|---|---|---|"
  printf "| 正確性 | %d | %d | %d |\n" "${SCORES_ACC[kimi-k2.6]:-1}" "${SCORES_ACC[gpt-5.5]:-1}" "${SCORES_ACC[qwen3.5]:-1}"
  printf "| 網羅性 | %d | %d | %d |\n" "${SCORES_COV[kimi-k2.6]:-1}" "${SCORES_COV[gpt-5.5]:-1}" "${SCORES_COV[qwen3.5]:-1}"
  printf "| 簡潔さ | %d | %d | %d |\n" "${SCORES_CON[kimi-k2.6]:-1}" "${SCORES_CON[gpt-5.5]:-1}" "${SCORES_CON[qwen3.5]:-1}"
  printf "| 構造化 | %d | %d | %d |\n" "${SCORES_STR[kimi-k2.6]:-1}" "${SCORES_STR[gpt-5.5]:-1}" "${SCORES_STR[qwen3.5]:-1}"
  printf "| 実用性 | %d | %d | %d |\n" "${SCORES_UTI[kimi-k2.6]:-1}" "${SCORES_UTI[gpt-5.5]:-1}" "${SCORES_UTI[qwen3.5]:-1}"
  printf "| **合計** | **%d** | **%d** | **%d** |\n" "${SCORES_TOT[kimi-k2.6]:-5}" "${SCORES_TOT[gpt-5.5]:-5}" "${SCORES_TOT[qwen3.5]:-5}"
  echo ""
  echo "## 改善提案（仮）"
  echo "- writer レビュー後に具体的なプロンプト/モデル変更案を記載"
} > "$SYNTHESIS"

info "synthesis:  $SYNTHESIS"

# ── cleanup old evals (60-day rotation) ──────────────────────────────
if [[ -d "$DEFAULT_OUTDIR" ]]; then
  find "$DEFAULT_OUTDIR" -maxdepth 1 -type d -mtime +60 -exec rm -rf {} + 2>/dev/null || true
  info "rotated eval dirs older than 60 days"
fi

# ── summary ──────────────────────────────────────────────────────────
info ""
info "=== eval complete ==="
info "dir:    $EVAL_DIR"
info "best:   $best_model (score ${best_score})"
ls -1 "$EVAL_DIR"
