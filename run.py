#!/usr/bin/env python3
"""本地 / 容器启动入口：python run.py"""

import os

from app.web import create_app

app = create_app()


if __name__ == "__main__":
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8000"))
    print(f"借贷池份额奖励台启动：http://{host}:{port}")
    app.run(host=host, port=port, threaded=True)
