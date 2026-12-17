"""Alembic-driven schema migrations.

The backend runs ``alembic upgrade head`` on startup so the database schema is
owned by the revision chain in ``backend/migrations/versions`` instead of
hand-written migration code.
"""

from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
BACKEND_ROOT = MIGRATIONS_DIR.parent


def alembic_config(database_url: str | None = None) -> Config:
    """Build the Alembic config for the bundled migration scripts."""
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    # The revision files import from ``migrations.helpers``, so the backend
    # root has to be importable no matter the working directory.
    config.set_main_option("prepend_sys_path", str(BACKEND_ROOT))
    if database_url:
        config.set_main_option("sqlalchemy.url", database_url)
    return config


def upgrade_to_head(connection: Connection, database_url: str | None = None) -> None:
    """Apply every pending revision on the given connection."""
    config = alembic_config(database_url)
    script = ScriptDirectory.from_config(config)
    head = script.get_current_head()
    current = MigrationContext.configure(connection).get_current_revision()
    if current == head:
        logger.info("Database schema is already at revision %s", head)
        return

    config.attributes["connection"] = connection
    command.upgrade(config, "head")
    logger.info("Applied database migrations from %s to %s", current, head)
