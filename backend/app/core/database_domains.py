"""PostgreSQL namespace routing. SQLite keeps flat names.

0061 depends on the V1 inventory. Extend TABLE_DOMAINS in a new revision,
never change the membership of a previously released migration.
"""
from __future__ import annotations

import re

from fastapi import HTTPException
from sqlalchemy import ForeignKey

from app.config import settings

DOMAIN_TABLES_V1: dict[str, tuple[str, ...]] = {
    "iam": (
        "tenants", "tenant_domains", "tenant_invites", "tenant_exports", "users", "user_sessions",
        "org_units", "user_org_memberships", "roles", "user_roles", "role_permissions",
        "password_history", "password_reset_tokens", "oidc_states",
    ),
    "system": (
        "system_settings", "scheduled_jobs", "rules", "notifications",
    ),
    "studio": (
        "applications", "application_roles", "application_menus", "application_menu_nodes",
        "application_forms", "component_pages", "component_page_versions", "forms", "form_fields",
        "form_layouts", "form_actions", "form_permissions", "form_versions", "meta_models",
        "meta_fields", "meta_relations", "menu_items", "model_versions", "page_configs",
        "form_physical_tables", "form_physical_fields", "form_physical_migrations",
    ),
    "business": (
        "dynamic_records", "form_code_sequences", "factories", "workshops", "production_lines",
        "equipment", "sensors", "sensor_readings", "products", "materials", "bom", "process_routes",
        "sales_orders", "work_orders", "operations", "suppliers", "customers", "warehouses",
        "inventory", "shipments", "inspections", "defects", "spc_points", "capa", "workers",
    ),
    "workflow": (
        "workflow_bindings", "workflow_defs", "workflow_def_versions", "workflow_instances",
        "workflow_approvals",
    ),
    "ontology": (
        "ontology_objects", "ontology_fields", "ontology_relations", "ontology_object_sources",
        "ontology_source_properties", "ontology_record_metadata", "ontology_relation_rules",
        "ontology_links", "ontology_mappings", "ontology_mapping_layouts", "ontology_candidates",
        "ontology_versions", "ontology_publish_logs",
    ),
    "integration": (
        "data_sources", "data_source_metadata", "data_source_sync_status", "mapped_form_sync_bindings",
        "mapped_form_sync_runs", "pipelines", "pipeline_runs", "data_quality_rules",
    ),
    "analytics": (
        "analytics_shared_metrics", "analytics_shared_metric_versions", "reports", "report_snapshots",
    ),
    "knowledge": (
        "knowledge_documents", "knowledge_chunks", "knowledge_ingestion_jobs",
        "knowledge_extraction_results", "knowledge_object_links",
    ),
    "ai": (
        "ai_agent_skill_definitions", "ai_agent_tool_definitions", "ai_conversations", "ai_messages",
        "ai_agent_runs", "ai_drafts", "ai_tool_calls", "ai_memory_entries", "ai_confirmation_tokens",
    ),
    "audit": (
        "audit_logs",
    ),
}

TABLE_DOMAINS = {table: schema for schema, tables in DOMAIN_TABLES_V1.items() for table in tables}
# pg_catalog has implicit priority. No fallback to stale tables or backups in public.
DOMAIN_SEARCH_PATH = ", ".join([*(d for d in DOMAIN_TABLES_V1 if d != "business"), "business", "pg_temp"])


def domains_enabled() -> bool:
    return settings.DATABASE_BACKEND.lower() != "sqlite" and settings.DATABASE_SCHEMA_MODE == "domains"


def business_schema() -> str:
    return "business" if domains_enabled() else "public"


def fixed_table_sql(raw_name: str) -> str:
    """For trusted SQL templates only. Reject names outside our fixed registry."""
    schema = TABLE_DOMAINS[raw_name]
    return f'"{schema}"."{raw_name}"' if domains_enabled() else raw_name


def physical_table_sql(raw_name: str) -> str:
    """Accept only a single validated identifier, never a user-selected namespace."""
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,62}", raw_name):
        raise ValueError("Invalid physical table identifier")
    return f'"business"."{raw_name}"' if domains_enabled() else raw_name


def mapped_foreign_key(reference: str, *args, **kwargs) -> ForeignKey:
    if domains_enabled():
        table, column = reference.split(".")
        reference = f"{TABLE_DOMAINS[table]}.{table}.{column}"
    return ForeignKey(reference, *args, **kwargs)


def require_form_ddl() -> None:
    if settings.DATABASE_BACKEND.lower() == "sqlite":
        return
    enabled = settings.FORM_DDL_ENABLED
    if enabled is False or (enabled == "auto" and domains_enabled()):
        raise HTTPException(status_code=409, detail="表单结构尚未就绪，请联系管理员在设计服务完成建表或字段发布。")
