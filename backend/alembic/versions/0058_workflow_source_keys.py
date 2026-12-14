"""Index workflow sources without interpreting historical workflow state."""

from contextlib import contextmanager

from alembic import op
import sqlalchemy as sa


revision = "0058_workflow_source_keys"
down_revision = "0057_audit_execution_source"
branch_labels = None
depends_on = None

INSTANCES = "workflow_instances"
APPROVALS = "workflow_approvals"
CHECK = "ck_workflow_instance_source"
SOURCE_RULE = "record_id IS NULL OR form_id IS NOT NULL"
INDEXES = (
    ("ix_workflow_instances_source_status", INSTANCES, ["tenant_id", "record_id", "form_id", "status"]),
    ("ix_workflow_approvals_instance_id_id", APPROVALS, ["instance_id", "id"]),
)


def _existing(*, downgrade=False):
    if op.get_context().as_sql:
        if downgrade:
            return {"form_id", "record_id"}, True, {name for name, _, _ in INDEXES}
        return set(), False, set()
    # 0001 creates the current ORM schema. Check each object independently
    # so pre-existing columns do not prevent a missing index from being added.
    inspector = sa.inspect(op.get_bind())
    columns = {col["name"] for col in inspector.get_columns(INSTANCES)}
    has_check = any(c["name"] == CHECK for c in inspector.get_check_constraints(INSTANCES))
    indexes = {idx["name"] for _, table, _ in INDEXES for idx in inspector.get_indexes(table)}
    return columns, has_check, indexes


@contextmanager
def _alter_instances():
    """SQLite must rebuild the parent table to change a table-level CHECK."""
    conn = op.get_bind()
    if conn.dialect.name != "sqlite" or not conn.exec_driver_sql("PRAGMA foreign_keys").scalar():
        with op.batch_alter_table(INSTANCES) as batch:
            yield batch
        return

    # A rebuild temporarily drops the parent. Deferral only protects NO ACTION
    # references; refuse to cascade a delete into an existing approval history.
    for fk in conn.exec_driver_sql("PRAGMA foreign_key_list(workflow_approvals)").mappings():
        if fk["table"] == INSTANCES and fk["on_delete"] != "NO ACTION":
            raise RuntimeError("Cannot safely rebuild workflow_instances with cascading approval references")
    with conn.begin_nested():
        deferred = conn.exec_driver_sql("PRAGMA defer_foreign_keys").scalar()
        conn.exec_driver_sql("PRAGMA defer_foreign_keys=ON")
        try:
            with op.batch_alter_table(INSTANCES) as batch:
                yield batch
            if conn.exec_driver_sql("PRAGMA foreign_key_check").first():
                raise RuntimeError("Foreign key violation after rebuilding workflow_instances")
        finally:
            if not deferred:
                conn.exec_driver_sql("PRAGMA defer_foreign_keys=OFF")


def upgrade() -> None:
    columns, has_check, indexes = _existing()
    if "form_id" not in columns:
        op.add_column(INSTANCES, sa.Column("form_id", sa.Integer(), nullable=True))
    if "record_id" not in columns:
        # An inline CHECK lets legacy SQLite databases append both columns
        # without copying the table or disturbing referencing approvals.
        constraints = []
        if op.get_bind().dialect.name == "sqlite" and not has_check:
            constraints.append(sa.CheckConstraint(SOURCE_RULE, name=CHECK))
            has_check = True
        op.add_column(INSTANCES, sa.Column("record_id", sa.Integer(), *constraints, nullable=True))
    if not has_check:
        with _alter_instances() as batch:
            batch.create_check_constraint(CHECK, SOURCE_RULE)
    for name, table, keys in INDEXES:
        if name not in indexes:
            op.create_index(name, table, keys, unique=False)


def downgrade() -> None:
    columns, has_check, indexes = _existing(downgrade=True)
    for name, table, _ in reversed(INDEXES):
        if name in indexes:
            op.drop_index(name, table_name=table)
    if has_check or columns.intersection({"form_id", "record_id"}):
        with _alter_instances() as batch:
            if has_check:
                batch.drop_constraint(CHECK, type_="check")
            for name in ("record_id", "form_id"):
                if name in columns:
                    batch.drop_column(name)
