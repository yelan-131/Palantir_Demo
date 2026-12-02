"""Copy JSON record sources and relation matching rules into their tables.

PostgreSQL does this once in migration ``0052_ontology_sources_rules``. SQLite
demo databases are built by ``init_db`` without Alembic, so startup runs this
copy instead. Each object or relation is marked after it is processed, so a
source an administrator later removes is not restored from the stale JSON.
"""

import json

import sqlalchemy as sa

from app.models.relational import (
    Form, OntologyField, OntologyObject, OntologyObjectSource, OntologyRelation, OntologyRelationRule,
    OntologySourceProperty,
)

SOURCE_MARK = "record_binding_migrated"
RULE_MARK = "record_link_migrated"


def _metadata(value) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _copy_source(conn: sa.Connection, obj, binding: dict, fields: dict, forms: dict) -> list[str]:
    sources, properties = OntologyObjectSource.__table__, OntologySourceProperty.__table__
    form_id, key_field, mapped = binding.get("form_id"), binding.get("key_field"), binding.get("property_fields")
    if forms.get(form_id) != obj.tenant_id or not key_field or not isinstance(mapped, dict):
        return [f"对象 {obj.code}：记录来源表单 {form_id} 不存在或配置不完整"]
    existing = conn.execute(sa.select(sources.c.object_id, sources.c.form_id).where(sources.c.object_id == obj.id)).all()
    if any(row.form_id == form_id for row in existing):
        return []
    source_id = conn.execute(sources.insert().values(
        tenant_id=obj.tenant_id, object_id=obj.id, form_id=form_id, key_field=key_field, position=len(existing),
    )).inserted_primary_key[0]
    rows = [{"source_id": source_id, "field_id": fields[(obj.id, code)], "form_field": form_field}
            for code, form_field in mapped.items() if (obj.id, code) in fields and isinstance(form_field, str)]
    if rows:
        conn.execute(properties.insert(), rows)
    missing = sorted(code for code in mapped if (obj.id, code) not in fields)
    return [f"对象 {obj.code}：属性 {', '.join(missing)} 不存在，未迁移这些属性映射"] if missing else []


def _copy_rule(conn: sa.Connection, rel, link: dict, fields: dict, object_ids: dict) -> list[str]:
    rules = OntologyRelationRule.__table__
    source_field = fields.get((object_ids.get((rel.tenant_id, rel.source_object_code)), link.get("source_field")))
    target_field = fields.get((object_ids.get((rel.tenant_id, rel.target_object_code)), link.get("target_field")))
    if source_field is None or target_field is None:
        return [f"关系 {rel.code}：匹配属性 {link.get('source_field')} = {link.get('target_field')} 不存在"]
    if conn.execute(sa.select(rules.c.id).where(rules.c.relation_id == rel.id, rules.c.rule_type == "property_match")).first():
        return []
    conn.execute(rules.insert().values(
        tenant_id=rel.tenant_id, relation_id=rel.id, rule_type="property_match",
        source_field_id=source_field, target_field_id=target_field,
    ))
    return []


def backfill_ontology_sources(conn: sa.Connection) -> list[str]:
    """Return the configurations that could not be copied."""
    objects, relations = OntologyObject.__table__, OntologyRelation.__table__
    field_table, form_table = OntologyField.__table__, Form.__table__
    fields = {(row.object_id, row.code): row.id
              for row in conn.execute(sa.select(field_table.c.id, field_table.c.object_id, field_table.c.code))}
    forms = {row.id: row.tenant_id for row in conn.execute(sa.select(form_table.c.id, form_table.c.tenant_id))}
    skipped: list[str] = []
    object_ids = {}
    for obj in conn.execute(sa.select(objects.c.id, objects.c.tenant_id, objects.c.code, objects.c.metadata_json)).all():
        object_ids[(obj.tenant_id, obj.code)] = obj.id
        metadata = _metadata(obj.metadata_json)
        if not isinstance(metadata.get("record_binding"), dict) or metadata.get(SOURCE_MARK):
            continue
        skipped += _copy_source(conn, obj, metadata["record_binding"], fields, forms)
        conn.execute(objects.update().where(objects.c.id == obj.id).values(metadata_json={**metadata, SOURCE_MARK: True}))
    for rel in conn.execute(sa.select(
        relations.c.id, relations.c.tenant_id, relations.c.code, relations.c.source_object_code,
        relations.c.target_object_code, relations.c.metadata_json,
    )).all():
        metadata = _metadata(rel.metadata_json)
        if not isinstance(metadata.get("record_link"), dict) or metadata.get(RULE_MARK):
            continue
        skipped += _copy_rule(conn, rel, metadata["record_link"], fields, object_ids)
        conn.execute(relations.update().where(relations.c.id == rel.id).values(metadata_json={**metadata, RULE_MARK: True}))
    return skipped
