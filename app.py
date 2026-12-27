"""Development / production entry point.

Run with:
    python app.py

Environment variables:
    APP_HOST     bind address (default 127.0.0.1)
    APP_PORT     bind port (default 5000)
    APP_DB_PATH  SQLite database path (default ./data/app.db)
"""

from __future__ import annotations

import os

from natfrp_lucky import create_app

app = create_app()

if __name__ == "__main__":
    host = os.environ.get("APP_HOST", "127.0.0.1")
    port = int(os.environ.get("APP_PORT", "5000"))
    debug = os.environ.get("APP_DEBUG", "0") == "1"
    app.run(host=host, port=port, debug=debug)
