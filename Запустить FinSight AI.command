#!/bin/bash
set -euo pipefail

cd -- "$(dirname -- "$0")"
if [[ ! -x .venv/bin/python ]]; then
    export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"
    python_bin="$(command -v python3.12 || true)"
    if [[ -z "$python_bin" ]] && command -v uv >/dev/null 2>&1; then
        python_bin="$(uv --no-cache python find 3.12 2>/dev/null || true)"
    fi
    if [[ -z "$python_bin" ]]; then
        printf '%s\n' 'Для запуска нужен Python 3.12. Инструкция находится в README.md.' >&2
        exit 1
    fi
    "$python_bin" -m venv .venv
fi

if [[ ! -f .venv/finsight-requirements.txt ]] || ! cmp -s requirements.txt .venv/finsight-requirements.txt; then
    .venv/bin/python -m pip install -r requirements.txt
    cp requirements.txt .venv/finsight-requirements.txt
fi

exec .venv/bin/python -m streamlit run app.py --server.address 127.0.0.1
