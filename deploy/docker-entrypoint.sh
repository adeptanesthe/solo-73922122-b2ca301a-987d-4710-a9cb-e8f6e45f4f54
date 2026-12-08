#!/bin/sh
set -e

# 数据库为空时自动备好合成样例；已有数据则原样保留。
python -m app.cli ensure-sample --db "${LEDGER_DB:-/data/ledger.db}"

exec "$@"
