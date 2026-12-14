"""Opt-in projections of configuration documents. Source columns remain authoritative."""
from __future__ import annotations

import json
import logging

from sqlalchemy import case, func, literal_column, text
from sqlalchemy.dialects.postgresql import JSONB

from app.config import settings
from app.core.database_domains import TABLE_DOMAINS, domains_enabled, fixed_table_sql

logger = logging.getLogger(__name__)

# Frozen for migration 0062. No business record, submitted payload or secret store.
# table -> (independent rollout group, authoritative column)
DOCUMENTS_V1 = {
    "workflow_defs": ("workflow", "config"),
    "workflow_def_versions": ("workflow", "config"),
    "workflow_instances": ("workflow", "workflow_state"),
    "forms": ("form", "config"),
    "form_versions": ("form", "snapshot"),
    "component_pages": ("page", "draft"),
    "component_page_versions": ("page", "definition"),
}
GROUPS = ("workflow", "form", "page")
DOCUMENT_REVISION = "0062_config_documents"


def document_read_mode(group: str) -> str:
    if not domains_enabled():
        return "legacy"
    return {
        "workflow": settings.WORKFLOW_CONFIG_READ,
        "form": settings.FORM_CONFIG_READ,
        "page": settings.PAGE_CONFIG_READ,
    }[group]


def shadow_column(attribute):
    """Migration-owned columns must never appear in legacy ORM loads or INSERT RETURNING."""
    table = attribute.class_.__tablename__
    _, name = DOCUMENTS_V1[table]
    if attribute.key != name or not domains_enabled():
        raise ValueError("Unsupported configuration projection")
    return literal_column(f'{fixed_table_sql(table)}."{name}_jsonb"', type_=JSONB())


def array_length(document, key):
    value = document[key]
    return case((func.jsonb_typeof(value) == "array", func.jsonb_array_length(value)), else_=0)


def same_document(left, right) -> bool:
    """Ignore object key order only. In particular False, 0, 1 and 1.0 must stay distinct."""
    def canonical(value):
        return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))

    try:
        return canonical(left) == canonical(right)
    except (RecursionError, TypeError, ValueError):
        return False


def verified_document(original, shadow, mode, *, table, row_id, tenant_id):
    """For sensitive workflow projections, retain the old decision even on unexpected drift."""
    if mode == "legacy" or shadow is None:
        return original
    if not same_document(original, shadow):
        logger.warning("Configuration mismatch table=%s tenant=%s id=%s", table, tenant_id, row_id)
        return original
    return shadow if mode == "jsonb" else original


async def verify_document_storage(db, groups):
    """Validate opted-in groups at startup, never on ordinary record reads."""
    expected = {
        (TABLE_DOMAINS[table], table, name + "_jsonb")
        for table, (group, name) in DOCUMENTS_V1.items() if group in groups
    }
    if not expected:
        return
    rows = await db.execute(text("""
        SELECT n.nspname, c.relname, a.attname
        FROM pg_catalog.pg_namespace n
        JOIN pg_catalog.pg_class c ON c.relnamespace = n.oid
        JOIN pg_catalog.pg_attribute a ON a.attrelid = c.oid
        JOIN pg_catalog.pg_trigger t ON t.tgrelid = c.oid
        JOIN pg_catalog.pg_proc f ON f.oid=t.tgfoid AND f.pronamespace=n.oid
        WHERE f.proname::text='sync_' || c.relname::text || '_document_v1'
          AND n.nspname IN ('studio', 'workflow') AND NOT a.attisdropped
          AND a.atttypid = 'jsonb'::regtype AND t.tgname = 'sync_config_document_v1'
          AND NOT t.tgisinternal AND t.tgenabled IN ('O','A')
    """))
    if expected - set(rows.tuples()):
        raise RuntimeError("Missing 0062 configuration columns or triggers. Check the migration or use legacy reads.")


def history_columns(attribute, mode):
    """Read only list summaries when possible, returning a source document for legacy rows."""
    if mode == "legacy":
        return attribute.label("original"), literal_column("NULL").label("summary")
    shadow = shadow_column(attribute)
    valid = shadow.is_not(None)
    if attribute.key == "snapshot":
        summary = func.jsonb_build_object(
            literal_column("'field_count'"), array_length(shadow, "fields"),
            literal_column("'layout_count'"), array_length(shadow, "layouts"),
        )
    elif attribute.key == "definition":
        # Use the source for unexpected legacy shapes, preserving list behavior.
        title = shadow["title"]
        widgets = shadow["widgets"]
        valid = valid & (title.is_(None) | func.jsonb_typeof(title).in_(["null", "string"]))
        valid = valid & (widgets.is_(None) | func.jsonb_typeof(widgets).in_(["null", "array"]))
        summary = func.jsonb_build_object(
            literal_column("'title'"), func.coalesce(title.astext, ""),
            literal_column("'widgetCount'"), array_length(shadow, "widgets"),
        )
    else:
        raise ValueError("Unsupported history summary")
    original = attribute if mode == "compare" else case((~valid, attribute))
    return original.label("original"), case((valid, summary)).label("summary")
