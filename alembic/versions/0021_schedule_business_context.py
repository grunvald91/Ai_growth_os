"""Private per-business context for booking without marketing onboarding."""
from alembic import op
import sqlalchemy as sa

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("schedule_business_contexts",
        sa.Column("servgo_business_id", sa.Integer(), primary_key=True),
        sa.Column("product_id", sa.Uuid(), sa.ForeignKey("products.id"), nullable=False, unique=True))


def downgrade():
    # Refuse to discard live conversation ownership mappings.
    if op.get_bind().execute(sa.text("SELECT 1 FROM schedule_business_contexts LIMIT 1")).first():
        raise RuntimeError("Cannot drop live schedule business contexts")
    op.drop_table("schedule_business_contexts")
