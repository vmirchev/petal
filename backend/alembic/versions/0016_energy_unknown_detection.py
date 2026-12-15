"""Persist the open-set recognition decision and its calibrated energy score.

Revision ID: 0016_energy_unknown_detection
Revises: 0015_photo_classification
"""

from alembic import op

revision = "0016_energy_unknown_detection"
down_revision = "0015_photo_classification"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE photo_classifications
        ADD COLUMN pc_recognition_status VARCHAR(16)
            CHECK (pc_recognition_status IN ('recognized', 'unknown', 'not_evaluated')),
        ADD COLUMN pc_energy_score DOUBLE PRECISION,
        ADD COLUMN pc_energy_threshold DOUBLE PRECISION
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE photo_classifications
        DROP COLUMN pc_energy_threshold,
        DROP COLUMN pc_energy_score,
        DROP COLUMN pc_recognition_status
    """)
