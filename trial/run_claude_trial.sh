#!/usr/bin/env bash
# Runs one headless Claude Code trial on a clean copy of the task.
# usage: run_claude_trial.sh WORK_DIR PYTHON_BIN_DIR
# WORK_DIR must not exist yet. PYTHON_BIN_DIR holds Python 3.11 with pytest 8.3.4.
# The agent sees only instruction.md and the original code. Customizations are
# off (--safe-mode) and shell commands are limited to python and ls.
set -euo pipefail

WORK="$1"
PYBIN="$2"
MODEL="${MODEL:-claude-sonnet-5-6}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
TASK="$HERE/../ml-framework-serving-isolation"

mkdir -p "$(dirname "$WORK")"
mkdir "$WORK"
cp -r "$TASK/environment/app" "$WORK/app"
{
    cat "$TASK/instruction.md"
    printf '\n---\n\nEnvironment note: in this session `/app` is your current working directory. `python` is Python 3.11 with pytest and can import `servelane`. Shell commands are limited to `python` and `ls`. Finish the whole task without asking questions.\n'
} > "$WORK/prompt.md"

# Drop variables of a surrounding Claude session.
for v in $(compgen -e | grep -E '^(CLAUDE|ANTHROPIC_BASE_URL)' || true); do unset "$v"; done
export PATH="$PYBIN:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUTF8=1 PYTHONPATH=.

cd "$WORK/app"
start=$(date +%s)
set +e
timeout "${LIMIT:-1800}" claude -p --safe-mode --strict-mcp-config --no-session-persistence \
    --model "$MODEL" --max-budget-usd "${BUDGET:-5}" \
    --tools "Read,Edit,Write,Glob,Grep,Bash" --permission-mode dontAsk \
    --allowedTools "Read(./**)" "Edit(./**)" "Write(./**)" "Glob" "Grep" "Bash(python *)" "Bash(ls *)" \
    --output-format stream-json --verbose \
    < "$WORK/prompt.md" > "$WORK/transcript.jsonl" 2> "$WORK/stderr.txt"
code=$?
echo "exit=$code seconds=$(( $(date +%s) - start ))" | tee "$WORK/status.txt"
