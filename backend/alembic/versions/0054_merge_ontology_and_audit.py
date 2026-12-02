"""Merge the ontology source and audit migration branches."""

revision = "0054_merge_ontology_and_audit"
down_revision = ("0052_ontology_sources_rules", "0053_audit_batch_events")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
