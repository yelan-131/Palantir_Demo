"""Persist the delivery outcome of tenant invitations."""

import sqlalchemy as sa
from alembic import op


revision = "0052_tenant_invite_delivery"
down_revision = "0051_ontology_record_metadata"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("tenant_invites")
        if any(column["name"] == "email_delivered" for column in columns):
            return
    op.add_column("tenant_invites", sa.Column("email_delivered", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("tenant_invites", "email_delivered")
