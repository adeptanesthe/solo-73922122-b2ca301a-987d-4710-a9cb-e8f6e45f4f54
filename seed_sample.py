#!/usr/bin/env python3
"""把内置合成样例写入 SQLite（默认 data/ledger.db，可用 LEDGER_DB 覆盖）。

    python3 seed_sample.py            # 已存在数据则拒绝覆盖
    python3 seed_sample.py --reset    # 强制覆盖为合成样例
"""

import os
import sys

from app.cli import main

if __name__ == "__main__":
    db = os.environ.get("LEDGER_DB", os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "ledger.db"))
    argv = ["seed", "--db", db]
    if "--reset" in sys.argv:
        argv.append("--reset")
    raise SystemExit(main(argv))
