"""One-off generator for ``migrations/schema_columns.py``.

Run from ``backend/``:  ``uv run python tools/generate_schema_columns.py``
"""

from __future__ import annotations

import datetime
import uuid
from pathlib import Path
from typing import Any

import sqlalchemy as sa

from app import models  # noqa: F401 - register ORM mappings
from app.db import Base

TARGET = Path(__file__).resolve().parent.parent / "migrations" / "schema_columns.py"

# Columns that are never added to an existing table: they are primary keys or
# foreign keys whose values have to come from the rows already stored.
SKIP = {
    "users": {"id"},
    "workspaces": {"id", "owner_id"},
    "workspace_members": {"id", "workspace_id", "user_id"},
    "projects": {"id"},
    "incidents": {"incident_id"},
    "remediation_runs": {"run_id"},
    "remediation_events": {"event_id"},
    "sandbox_profiles": {"id"},
    "vcs_integrations": {"id"},
    "observability_integrations": {"id"},
    "llm_integrations": {"id"},
    "notification_integrations": {"id"},
}

# ``workspace_id`` is added separately: its type depends on the dialect and
# legacy rows have to be backfilled before it can become mandatory.
SKIP_ALL = {"workspace_id"}


def sql_literal(value: str) -> str:
    """Render a string as a SQL literal with single quotes."""
    return "'" + value.replace("'", "''") + "'"


def server_default(column: sa.Column) -> str | None:
    """Render the ORM's Python-side default as a server default.

    A NOT NULL column without a default cannot be added to a table that holds
    rows, so every NOT NULL column gets a type-appropriate fallback.
    """
    default = column.default
    arg: Any = getattr(default, "arg", None)
    if isinstance(arg, bool):
        return "sa.true()" if arg else "sa.false()"
    if isinstance(arg, (int, float)) and not isinstance(arg, bool):
        return f"sa.text({sql_literal(str(arg))!r})"
    if isinstance(arg, str):
        return f"sa.text({sql_literal(arg)!r})"
    if arg is list:
        return f"sa.text({sql_literal('[]')!r})"
    if arg is dict:
        return f"sa.text({sql_literal('{}')!r})"
    if arg is uuid.uuid4:
        return None
    if callable(arg) and arg.__name__ == "utcnow":
        return "sa.func.now()"
    if isinstance(arg, (datetime.datetime, datetime.date)):
        return "sa.func.now()"

    if column.nullable:
        return None

    column_type = column.type
    if isinstance(column_type, (sa.String, sa.Text)):
        return f"sa.text({sql_literal('')!r})"
    if isinstance(column_type, sa.Boolean):
        return "sa.false()"
    if isinstance(column_type, sa.Integer):
        return f"sa.text({sql_literal('0')!r})"
    if isinstance(column_type, sa.Float):
        return f"sa.text({sql_literal('0.0')!r})"
    if isinstance(column_type, sa.DateTime):
        return "sa.func.now()"
    if isinstance(column_type, sa.JSON):
        return f"sa.text({sql_literal('{}')!r})"
    if isinstance(column_type, sa.Uuid):
        return None
    return None


def render(column: sa.Column) -> str:
    column_type = column.type
    type_name = f"sa.{type(column_type).__name__}"
    length = getattr(column_type, "length", None)
    if length is not None:
        type_name += f"({length})"

    parts = [f'"{column.name}"', type_name, f"nullable={column.nullable}"]
    default = server_default(column)
    if default is not None:
        parts.append(f"server_default={default}")
    return f"        sa.Column({', '.join(parts)}),"


def main() -> None:
    lines = [
        "# ruff: noqa: E501 - generated file, the column definitions read better on one line",
        '"""Column definitions for every table the application owns.',
        "",
        "Revision 0002 uses this to bring a database created by an earlier release",
        "up to the current schema: any column that is missing is added. The",
        "definitions are a static snapshot, so an old revision keeps behaving the",
        "same way after the models change.",
        "",
        "``workspace_id`` is deliberately left out: its type depends on the dialect",
        "and legacy rows have to be backfilled before it can become mandatory.",
        '"""',
        "",
        "from __future__ import annotations",
        "",
        "import sqlalchemy as sa",
        "from typing import Any",
        "",
        "TABLE_COLUMNS: dict[str, list[sa.Column[Any]]] = {",
    ]
    for name in sorted(Base.metadata.tables):
        table = Base.metadata.tables[name]
        lines.append(f'    "{name}": [')
        for column in table.columns:
            if column.name in SKIP.get(name, set()) or column.name in SKIP_ALL:
                continue
            lines.append(render(column))
        lines.append("    ],")
    lines.append("}")
    TARGET.write_text("\n".join(lines) + "\n")
    print(f"wrote {TARGET}")


if __name__ == "__main__":
    main()
