"""Helpers shared by the VeriFix Alembic revisions.

SQLite has no ``ALTER TABLE ... ADD COLUMN IF NOT EXISTS``, so revisions that
add columns to databases created by an earlier release inspect the table first
and skip columns that already exist.
"""

from __future__ import annotations

import uuid
from typing import Any

import sqlalchemy as sa
from alembic import op


def workspace_id_value(value: uuid.UUID, dialect_name: str) -> object:
    """Bind a workspace id the way the database stores it.

    PostgreSQL keeps UUIDs native, so the UUID object is bound directly.
    SQLite stores them as a 32 character hex string (that is what the ORM's
    ``Uuid`` type writes and reads), so the hex form is bound there.
    """
    if dialect_name == "postgresql":
        return value
    return value.hex


def table_exists(table_name: str) -> bool:
    """True when the table is present in the target database."""
    return sa.inspect(op.get_bind()).has_table(table_name)


def column_names(table_name: str) -> set[str]:
    """Column names of an existing table (empty when the table is absent)."""
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(table_name):
        return set()
    return {column["name"] for column in inspector.get_columns(table_name)}


def add_column_if_missing(table_name: str, column: sa.Column[Any]) -> None:
    """Add a column unless the table already has it."""
    if not table_exists(table_name):
        return
    if column.name in column_names(table_name):
        return
    op.add_column(table_name, _sqlite_safe(column))


def _sqlite_safe(column: sa.Column[Any]) -> sa.Column[Any]:
    """Replace a non-constant default SQLite cannot add to an existing table.

    SQLite refuses ``ALTER TABLE ... ADD COLUMN`` with a non-constant default
    such as ``CURRENT_TIMESTAMP``, so a timestamp column added to a legacy
    table falls back to the epoch there.
    """
    default = column.server_default
    if default is None or op.get_bind().dialect.name != "sqlite":
        return column
    if not isinstance(default, sa.DefaultClause):
        return column
    if not isinstance(default.arg, sa.sql.functions.Function):
        return column
    return sa.Column(
        column.name,
        column.type,
        nullable=column.nullable,
        server_default=sa.text("'1970-01-01 00:00:00'"),
    )


def index_exists(index_name: str) -> bool:
    """True when an index with this name exists in the target database."""
    inspector = sa.inspect(op.get_bind())
    return any(
        index["name"] == index_name
        for table in inspector.get_table_names()
        for index in inspector.get_indexes(table)
    )


def create_index_if_missing(index_name: str, table_name: str, columns: list[str]) -> None:
    """Create an index unless one with this name already exists."""
    if not table_exists(table_name):
        return
    if index_exists(index_name):
        return
    op.create_index(index_name, table_name, columns, unique=False)


def create_index_if_columns_present(
    index_name: str,
    table_name: str,
    columns: list[str],
    unique: bool = False,
) -> None:
    """Create an index only when the table has every indexed column.

    A database created by an earlier release may lack a column entirely, in
    which case the index cannot be created yet. A later revision adds the
    column and creates the index.
    """
    if not table_exists(table_name):
        return
    if index_exists(index_name):
        return
    present = column_names(table_name)
    if not set(columns) <= present:
        return
    op.create_index(index_name, table_name, columns, unique=unique)
