"""Store the client IP observed when an audit event occurs."""

from alembic import op
import sqlalchemy as sa


revision = "0056_audit_ip_address"
down_revision = "0055_ontology_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        # The model-based baseline already includes the column on fresh databases.
        if any(column["name"] == "ip_address" for column in sa.inspect(op.get_bind()).get_columns("audit_logs")):
            return
    op.add_column("audit_logs", sa.Column("ip_address", sa.String(45), nullable=True))


def downgrade() -> None:
    op.drop_column("audit_logs", "ip_address")
