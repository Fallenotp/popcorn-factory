#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1
export PYTHONPATH="$PWD/../helper"
ruff check --no-cache .
ruff check --no-cache --select F,E9,B,SIM,C4,PERF,UP,ASYNC tester_watch.py daily.py link_keeper.py dot_alarm.py
shellcheck install.sh verify.sh
python3.11 -B -m pytest -q -p no:cacheprovider ./test_*.py
python3.11 -B -m unittest discover -q -s tests
(cd ../helper && python3.11 -B -m unittest -q test_keeper.SendLockTest)
