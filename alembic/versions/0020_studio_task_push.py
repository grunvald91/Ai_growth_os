"""Bind manually created content tasks to a verified central account."""
from alembic import op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("studio_task_push",
        sa.Column("task_id", sa.Uuid(), sa.ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("servgo_user_id", sa.Integer(), nullable=False),
        sa.Column("servgo_business_id", sa.Integer(), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    op.drop_table("studio_task_push")
