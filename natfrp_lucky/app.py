"""Flask application factory."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from flask import Flask

from .db import Database
from .routes import register_routes
from .sync import (
    NatfrpFactory,
    NatfrpServiceFactory,
    LuckyFactory,
    SyncEngine,
)


def default_db_path() -> str:
    env_path = os.environ.get("APP_DB_PATH")
    if env_path:
        return env_path
    root = Path(__file__).resolve().parent.parent
    return str(root / "data" / "app.db")


def create_app(
    config: dict[str, Any] | None = None,
    *,
    db_path: str | None = None,
    lucky_factory: LuckyFactory | None = None,
    natfrp_factory: NatfrpFactory | None = None,
    natfrp_service_factory: NatfrpServiceFactory | None = None,
) -> Flask:
    config = config or {}
    app = Flask(__name__)
    app.json.ensure_ascii = False
    app.config["MAX_CONTENT_LENGTH"] = 2 * 1024 * 1024

    database_path = db_path or config.get("DB_PATH") or default_db_path()
    db = Database(database_path)
    engine = SyncEngine(
        db,
        lucky_factory=lucky_factory,
        natfrp_factory=natfrp_factory,
        natfrp_service_factory=natfrp_service_factory,
    )
    app.extensions["manager_db"] = db
    app.extensions["sync_engine"] = engine
    register_routes(app, db, engine)
    return app
