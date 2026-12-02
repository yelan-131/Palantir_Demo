"""Record the execution source and AI run of new audit events."""

from alembic import op
import sqlalchemy as sa


revision = "0057_audit_execution_source"
down_revision = "0056_audit_ip_address"
branch_labels = None
depends_on = None


def upgrade() -> None:
    columns = set()
    indexes = set()
    if not op.get_context().as_sql:
        inspector = sa.inspect(op.get_bind())
        columns = {column["name"] for column in inspector.get_columns("audit_logs")}
        indexes = {index["name"] for index in inspector.get_indexes("audit_logs")}
    if "operation_source" not in columns:
        op.add_column("audit_logs", sa.Column("operation_source", sa.String(16), nullable=True))
    if "ai_run_id" not in columns:
        op.add_column("audit_logs", sa.Column("ai_run_id", sa.String(128), nullable=True))
    if "ix_audit_logs_tenant_source" not in indexes:
        op.create_index("ix_audit_logs_tenant_source", "audit_logs", ["tenant_id", "operation_source"])


def downgrade() -> None:
    op.drop_index("ix_audit_logs_tenant_source", table_name="audit_logs")
    op.drop_column("audit_logs", "ai_run_id")
    op.drop_column("audit_logs", "operation_source")
