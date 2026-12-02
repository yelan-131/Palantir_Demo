import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, insert, inspect, select

from app.models.relational import (
    Base, Form, OntologyField, OntologyObject, OntologyObjectSource, OntologyRelation, OntologyRelationRule,
    OntologySourceProperty, Tenant,
)
from app.services.ontology_source_backfill import backfill_ontology_sources

MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0052_ontology_sources_rules.py"
NEW_TABLES = {"ontology_object_sources", "ontology_source_properties", "ontology_relation_rules"}


def load_migration():
    spec = importlib.util.spec_from_file_location("migration_0052", MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(connection, step):
    with Operations.context(MigrationContext.configure(connection)):
        step()


def test_upgrade_moves_json_configuration_into_tables_and_downgrade_restores_it():
    migration = load_migration()
    engine = create_engine("sqlite://")
    binding = {"form_id": 1, "key_field": "no", "property_fields": {"model": "model_no", "gone": "x"}}
    link = {"source_field": "material", "target_field": "grade"}
    with engine.begin() as connection:
        Base.metadata.create_all(connection, tables=[table for table in Base.metadata.sorted_tables if table.name not in NEW_TABLES])
        connection.execute(insert(Tenant.__table__), [{"id": 1, "name": "One", "slug": "one"}])
        connection.execute(insert(Form.__table__), [{"id": 1, "tenant_id": 1, "code": "valves", "name": "阀门台账"}])
        connection.execute(insert(OntologyObject.__table__), [
            {"id": 1, "tenant_id": 1, "code": "Valve", "name": "阀门", "metadata_json": {"record_binding": binding, "other": 1}},
            {"id": 2, "tenant_id": 1, "code": "Material", "name": "材料", "metadata_json": {}},
            {"id": 3, "tenant_id": 1, "code": "Broken", "name": "失效", "metadata_json": {"record_binding": {"form_id": 99, "key_field": "no"}}},
        ])
        connection.execute(insert(OntologyField.__table__), [
            {"id": 10, "tenant_id": 1, "object_id": 1, "code": "model", "name": "型号"},
            {"id": 11, "tenant_id": 1, "object_id": 1, "code": "material", "name": "材料"},
            {"id": 20, "tenant_id": 1, "object_id": 2, "code": "grade", "name": "牌号"},
        ])
        connection.execute(insert(OntologyRelation.__table__), [
            {"id": 5, "tenant_id": 1, "code": "valve_material", "name": "阀体材料", "source_object_code": "Valve",
             "target_object_code": "Material", "metadata_json": {"record_link": link}},
            {"id": 6, "tenant_id": 1, "code": "dangling", "name": "失效关系", "source_object_code": "Valve",
             "target_object_code": "Material", "metadata_json": {"record_link": {"source_field": "x", "target_field": "grade"}}},
        ])

        run(connection, migration.upgrade)
        sources = connection.execute(select(migration.sources)).all()
        assert [(row.object_id, row.form_id, row.key_field) for row in sources] == [(1, 1, "no")]
        properties = connection.execute(select(migration.source_properties)).all()
        assert [(row.field_id, row.form_field) for row in properties] == [(10, "model_no")]
        rules = connection.execute(select(migration.rules)).all()
        assert [(row.relation_id, row.rule_type, row.source_field_id, row.target_field_id) for row in rules] == [
            (5, "property_match", 11, 20),
        ]
        run(connection, migration.upgrade)
        assert len(connection.execute(select(migration.sources)).all()) == 1

        connection.execute(migration.source_properties.update().values(form_field="model_code"))
        run(connection, migration.downgrade)
        assert not NEW_TABLES & set(inspect(connection).get_table_names())
        objects = {row.id: row.metadata_json for row in connection.execute(select(migration.objects))}
        assert objects[1] == {"other": 1, "record_binding": {"form_id": 1, "key_field": "no", "property_fields": {"model": "model_code"}}}
        assert objects[3] == {}
        relations = {row.id: row.metadata_json for row in connection.execute(select(migration.relations))}
        assert relations == {5: {"record_link": link}, 6: {}}


def test_sqlite_startup_backfill_copies_once_and_keeps_later_removals():
    engine = create_engine("sqlite://")
    binding = {"form_id": 1, "key_field": "no", "property_fields": {"model": "model_no", "gone": "x"}}
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        connection.execute(insert(Tenant.__table__), [{"id": 1, "name": "One", "slug": "one"}])
        connection.execute(insert(Form.__table__), [{"id": 1, "tenant_id": 1, "code": "valves", "name": "阀门台账"}])
        connection.execute(insert(OntologyObject.__table__), [
            {"id": 1, "tenant_id": 1, "code": "Valve", "name": "阀门", "metadata_json": {"record_binding": binding}},
            {"id": 2, "tenant_id": 1, "code": "Material", "name": "材料", "metadata_json": {}},
            {"id": 3, "tenant_id": 1, "code": "Broken", "name": "失效", "metadata_json": {"record_binding": {"form_id": 99, "key_field": "no"}}},
        ])
        connection.execute(insert(OntologyField.__table__), [
            {"id": 10, "tenant_id": 1, "object_id": 1, "code": "model", "name": "型号"},
            {"id": 11, "tenant_id": 1, "object_id": 1, "code": "material", "name": "材料"},
            {"id": 20, "tenant_id": 1, "object_id": 2, "code": "grade", "name": "牌号"},
        ])
        connection.execute(insert(OntologyRelation.__table__), [
            {"id": 5, "tenant_id": 1, "code": "valve_material", "name": "阀体材料", "source_object_code": "Valve",
             "target_object_code": "Material", "metadata_json": {"record_link": {"source_field": "material", "target_field": "grade"}}},
        ])

        skipped = backfill_ontology_sources(connection)
        assert skipped == ["对象 Valve：属性 gone 不存在，未迁移这些属性映射", "对象 Broken：记录来源表单 99 不存在或配置不完整"]
        sources = connection.execute(select(OntologyObjectSource.__table__)).all()
        assert [(row.object_id, row.form_id, row.key_field, row.position) for row in sources] == [(1, 1, "no", 0)]
        properties = connection.execute(select(OntologySourceProperty.__table__)).all()
        assert [(row.field_id, row.form_field) for row in properties] == [(10, "model_no")]
        rules = connection.execute(select(OntologyRelationRule.__table__)).all()
        assert [(row.relation_id, row.source_field_id, row.target_field_id) for row in rules] == [(5, 11, 20)]

        connection.execute(OntologyObjectSource.__table__.delete())
        connection.execute(OntologyRelationRule.__table__.delete())
        assert backfill_ontology_sources(connection) == []
        assert not connection.execute(select(OntologyObjectSource.__table__)).all()
        assert not connection.execute(select(OntologyRelationRule.__table__)).all()
