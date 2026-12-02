"""Link batch audit details to their operation event."""

import sqlalchemy as sa
from alembic import op


revision = "0053_audit_batch_events"
down_revision = "0052_tenant_invite_delivery"
branch_labels = None
depends_on = None

TABLE = "audit_logs"
PARENT_COLUMN = "parent_event_id"
PARENT_FK = "fk_audit_logs_parent_event"
PARENT_INDEX = "ix_audit_logs_tenant_parent"


def _parent_foreign_key(inspector):
    return next(
        (
            foreign_key
            for foreign_key in inspector.get_foreign_keys(TABLE)
            if foreign_key["constrained_columns"] == [PARENT_COLUMN]
            and foreign_key["referred_table"] == TABLE
            and foreign_key["referred_columns"] == ["id"]
        ),
        None,
    )


def upgrade() -> None:
    has_column = has_foreign_key = has_index = False
    if not op.get_context().as_sql:
        # Fresh databases already have these objects from the model-based baseline.
        inspector = sa.inspect(op.get_bind())
        has_column = any(column["name"] == PARENT_COLUMN for column in inspector.get_columns(TABLE))
        has_foreign_key = _parent_foreign_key(inspector) is not None
        has_index = any(index["name"] == PARENT_INDEX for index in inspector.get_indexes(TABLE))
        if has_column and has_foreign_key and has_index:
            return

    with op.batch_alter_table(TABLE) as batch:
        if not has_column:
            batch.add_column(sa.Column(PARENT_COLUMN, sa.Integer(), nullable=True))
        if not has_foreign_key:
            batch.create_foreign_key(PARENT_FK, TABLE, [PARENT_COLUMN], ["id"])
        if not has_index:
            batch.create_index(PARENT_INDEX, ["tenant_id", PARENT_COLUMN])


def downgrade() -> None:
    naming_convention = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}
    foreign_key_name = PARENT_FK
    if not op.get_context().as_sql:
        foreign_key = _parent_foreign_key(sa.inspect(op.get_bind()))
        if foreign_key is not None:
            # Old SQLite demo databases can have an unnamed constraint.
            foreign_key_name = foreign_key["name"] or f"fk_{TABLE}_{PARENT_COLUMN}_{TABLE}"

    with op.batch_alter_table(TABLE, naming_convention=naming_convention) as batch:
        batch.drop_index(PARENT_INDEX)
        batch.drop_constraint(foreign_key_name, type_="foreignkey")
        batch.drop_column(PARENT_COLUMN)
