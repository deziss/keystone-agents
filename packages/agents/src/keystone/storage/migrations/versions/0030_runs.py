"""The runs of a workspace are listed by their time."""

from alembic import op

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("keystone_answer_of_workspace", "keystone_answer", ["workspace", "created_at", "run_id"])


def downgrade() -> None:
    op.drop_index("keystone_answer_of_workspace", "keystone_answer")
