"""Move object record sources and relation matching rules from JSON into tables.

The JSON copies in ``metadata_json`` are left in place for one release so a
downgrade can restore them; the application reads only the new tables.
"""

import json
import logging

from alembic import op
import sqlalchemy as sa


revision = "0052_ontology_sources_rules"
down_revision = "0051_ontology_record_metadata"
branch_labels = None
depends_on = None

log = logging.getLogger("alembic.runtime.migration")

sources = sa.table(
    "ontology_object_sources",
    sa.column("id", sa.Integer), sa.column("tenant_id", sa.Integer), sa.column("object_id", sa.Integer),
    sa.column("form_id", sa.Integer), sa.column("key_field", sa.String), sa.column("position", sa.Integer),
)
source_properties = sa.table(
    "ontology_source_properties",
    sa.column("source_id", sa.Integer), sa.column("field_id", sa.Integer), sa.column("form_field", sa.String),
)
rules = sa.table(
    "ontology_relation_rules",
    sa.column("tenant_id", sa.Integer), sa.column("relation_id", sa.Integer), sa.column("rule_type", sa.String),
    sa.column("source_field_id", sa.Integer), sa.column("target_field_id", sa.Integer),
)
objects = sa.table(
    "ontology_objects",
    sa.column("id", sa.Integer), sa.column("tenant_id", sa.Integer), sa.column("code", sa.String),
    sa.column("metadata_json", sa.JSON),
)
relations = sa.table(
    "ontology_relations",
    sa.column("id", sa.Integer), sa.column("tenant_id", sa.Integer), sa.column("code", sa.String),
    sa.column("source_object_code", sa.String), sa.column("target_object_code", sa.String),
    sa.column("metadata_json", sa.JSON),
)


def _timestamps():
    return [
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
    ]


def _metadata(value) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _create_tables(existing: set[str]) -> None:
    if "ontology_object_sources" not in existing:
        op.create_table(
            "ontology_object_sources",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("object_id", sa.Integer(), sa.ForeignKey("ontology_objects.id", ondelete="CASCADE"), nullable=False),
            sa.Column("form_id", sa.Integer(), sa.ForeignKey("forms.id", ondelete="CASCADE"), nullable=False),
            sa.Column("key_field", sa.String(120), nullable=False),
            sa.Column("position", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_by", sa.Integer(), nullable=True),
            sa.Column("updated_by", sa.Integer(), nullable=True),
            *_timestamps(),
            sa.UniqueConstraint("tenant_id", "object_id", "form_id", name="uq_ontology_object_sources_form"),
        )
        op.create_index("ix_ontology_object_sources_tenant_id", "ontology_object_sources", ["tenant_id"])
        op.create_index("ix_ontology_object_sources_object_id", "ontology_object_sources", ["object_id"])
        op.create_index("ix_ontology_object_sources_tenant_form", "ontology_object_sources", ["tenant_id", "form_id"])
    if "ontology_source_properties" not in existing:
        op.create_table(
            "ontology_source_properties",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("source_id", sa.Integer(), sa.ForeignKey("ontology_object_sources.id", ondelete="CASCADE"), nullable=False),
            sa.Column("field_id", sa.Integer(), sa.ForeignKey("ontology_fields.id"), nullable=False),
            sa.Column("form_field", sa.String(120), nullable=False),
            sa.UniqueConstraint("source_id", "field_id", name="uq_ontology_source_properties_field"),
        )
        op.create_index("ix_ontology_source_properties_source_id", "ontology_source_properties", ["source_id"])
        op.create_index("ix_ontology_source_properties_field_id", "ontology_source_properties", ["field_id"])
    if "ontology_relation_rules" not in existing:
        op.create_table(
            "ontology_relation_rules",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id"), nullable=False),
            sa.Column("relation_id", sa.Integer(), sa.ForeignKey("ontology_relations.id", ondelete="CASCADE"), nullable=False),
            sa.Column("rule_type", sa.String(40), nullable=False),
            sa.Column("source_field_id", sa.Integer(), sa.ForeignKey("ontology_fields.id"), nullable=True),
            sa.Column("target_field_id", sa.Integer(), sa.ForeignKey("ontology_fields.id"), nullable=True),
            sa.Column("created_by", sa.Integer(), nullable=True),
            *_timestamps(),
        )
        op.create_index("ix_ontology_relation_rules_tenant_relation", "ontology_relation_rules", ["tenant_id", "relation_id"])
        op.create_index("ix_ontology_relation_rules_source_field_id", "ontology_relation_rules", ["source_field_id"])
        op.create_index("ix_ontology_relation_rules_target_field_id", "ontology_relation_rules", ["target_field_id"])


def _copy_sources(bind, fields: dict, forms: dict) -> list[str]:
    skipped = []
    if bind.execute(sa.select(sa.func.count()).select_from(sources)).scalar():
        return skipped
    for obj in bind.execute(sa.select(objects)).all():
        binding = _metadata(obj.metadata_json).get("record_binding")
        if not binding:
            continue
        form_id, key_field, properties = binding.get("form_id"), binding.get("key_field"), binding.get("property_fields")
        if forms.get(form_id) != obj.tenant_id or not key_field or not isinstance(properties, dict):
            skipped.append(f"对象 {obj.code}：记录来源表单 {form_id} 不存在或配置不完整")
            continue
        missing = sorted(code for code in properties if (obj.id, code) not in fields)
        if missing:
            skipped.append(f"对象 {obj.code}：属性 {', '.join(missing)} 不存在，未迁移这些属性映射")
        bind.execute(sources.insert().values(
            tenant_id=obj.tenant_id, object_id=obj.id, form_id=form_id, key_field=key_field, position=0,
        ))
        source_id = bind.execute(sa.select(sources.c.id).where(
            sources.c.object_id == obj.id, sources.c.form_id == form_id,
        )).scalar_one()
        rows = [{"source_id": source_id, "field_id": fields[(obj.id, code)], "form_field": form_field}
                for code, form_field in properties.items() if (obj.id, code) in fields and isinstance(form_field, str)]
        if rows:
            bind.execute(source_properties.insert(), rows)
    return skipped


def _copy_rules(bind, fields: dict) -> list[str]:
    skipped = []
    if bind.execute(sa.select(sa.func.count()).select_from(rules)).scalar():
        return skipped
    object_ids = {(row.tenant_id, row.code): row.id for row in bind.execute(sa.select(objects.c.id, objects.c.tenant_id, objects.c.code))}
    for rel in bind.execute(sa.select(relations)).all():
        link = _metadata(rel.metadata_json).get("record_link")
        if not link:
            continue
        source_object = object_ids.get((rel.tenant_id, rel.source_object_code))
        target_object = object_ids.get((rel.tenant_id, rel.target_object_code))
        source_field = fields.get((source_object, link.get("source_field")))
        target_field = fields.get((target_object, link.get("target_field")))
        if source_field is None or target_field is None:
            skipped.append(f"关系 {rel.code}：匹配属性 {link.get('source_field')} = {link.get('target_field')} 不存在")
            continue
        bind.execute(rules.insert().values(
            tenant_id=rel.tenant_id, relation_id=rel.id, rule_type="property_match",
            source_field_id=source_field, target_field_id=target_field,
        ))
    return skipped


def upgrade():
    bind = op.get_bind()
    _create_tables(set(sa.inspect(bind).get_table_names()) if not op.get_context().as_sql else set())
    if op.get_context().as_sql:
        return
    fields = {(row.object_id, row.code): row.id for row in bind.execute(sa.text("SELECT id, object_id, code FROM ontology_fields"))}
    forms = {row.id: row.tenant_id for row in bind.execute(sa.text("SELECT id, tenant_id FROM forms"))}
    for message in _copy_sources(bind, fields, forms) + _copy_rules(bind, fields):
        log.warning("0052 未迁移：%s", message)


def downgrade():
    bind = op.get_bind()
    codes = {row.id: row.code for row in bind.execute(sa.text("SELECT id, code FROM ontology_fields"))}
    bindings = {}
    for row in bind.execute(sa.text(
        "SELECT s.id, s.object_id, s.form_id, s.key_field FROM ontology_object_sources s ORDER BY s.position, s.id"
    )):
        bindings.setdefault(row.object_id, {"id": row.id, "form_id": row.form_id, "key_field": row.key_field})
    properties = {}
    for row in bind.execute(sa.text("SELECT source_id, field_id, form_field FROM ontology_source_properties")):
        properties.setdefault(row.source_id, {})[codes.get(row.field_id)] = row.form_field
    for obj in bind.execute(sa.select(objects)).all():
        metadata = {key: value for key, value in _metadata(obj.metadata_json).items() if key != "record_binding"}
        if (binding := bindings.get(obj.id)) is not None:
            metadata["record_binding"] = {
                "form_id": binding["form_id"], "key_field": binding["key_field"],
                "property_fields": {code: field for code, field in properties.get(binding["id"], {}).items() if code},
            }
        bind.execute(objects.update().where(objects.c.id == obj.id).values(metadata_json=metadata))

    links = {}
    for row in bind.execute(sa.text(
        "SELECT relation_id, source_field_id, target_field_id FROM ontology_relation_rules "
        "WHERE rule_type = 'property_match' ORDER BY id"
    )):
        links.setdefault(row.relation_id, {"source_field": codes.get(row.source_field_id), "target_field": codes.get(row.target_field_id)})
    for rel in bind.execute(sa.select(relations)).all():
        metadata = {key: value for key, value in _metadata(rel.metadata_json).items() if key != "record_link"}
        if rel.id in links:
            metadata["record_link"] = links[rel.id]
        bind.execute(relations.update().where(relations.c.id == rel.id).values(metadata_json=metadata))

    op.drop_table("ontology_relation_rules")
    op.drop_table("ontology_source_properties")
    op.drop_table("ontology_object_sources")
