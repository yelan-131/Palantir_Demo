"""Store explicit links between published ontology records."""

from alembic import op
import sqlalchemy as sa


revision = "0055_ontology_links"
down_revision = "0054_merge_ontology_and_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql and sa.inspect(op.get_bind()).has_table("ontology_links"):
        return
    op.create_table(
        "ontology_links",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("tenant_id", sa.Integer(), sa.ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False),
        sa.Column("relation_id", sa.Integer(), sa.ForeignKey("ontology_relations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_form_id", sa.Integer(), sa.ForeignKey("forms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("source_record_id", sa.Integer(), nullable=False),
        sa.Column("source_created_at", sa.String(64), nullable=False),
        sa.Column("target_form_id", sa.Integer(), sa.ForeignKey("forms.id", ondelete="CASCADE"), nullable=False),
        sa.Column("target_record_id", sa.Integer(), nullable=False),
        sa.Column("target_created_at", sa.String(64), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint(
            "tenant_id", "relation_id",
            "source_form_id", "source_record_id", "source_created_at",
            "target_form_id", "target_record_id", "target_created_at",
            name="uq_ontology_links_endpoints",
        ),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_ontology_links_tenant_source", "ontology_links", ["tenant_id", "source_form_id", "source_record_id"])
    op.create_index("ix_ontology_links_tenant_target", "ontology_links", ["tenant_id", "target_form_id", "target_record_id"])


def downgrade() -> None:
    op.drop_table("ontology_links")
