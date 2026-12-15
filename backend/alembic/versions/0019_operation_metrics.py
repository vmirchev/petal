"""Count external-operation failures across API and worker processes.

Revision ID: 0019_operation_metrics
Revises: 0018_photo_upload_settling
"""

from alembic import op

revision = "0019_operation_metrics"
down_revision = "0018_photo_upload_settling"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE TABLE operational_failure_counters (
            ofc_area VARCHAR(32) NOT NULL,
            ofc_operation VARCHAR(32) NOT NULL,
            ofc_total BIGINT NOT NULL DEFAULT 0,
            PRIMARY KEY (ofc_area, ofc_operation)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE operational_failure_counters")
