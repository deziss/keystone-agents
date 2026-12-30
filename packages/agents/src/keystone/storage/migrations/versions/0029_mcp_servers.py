"""MCP servers added while the app runs. One that was removed keeps its row, empty, so that the last `revision` tells
every server that something changed."""

import sqlalchemy as sa
from alembic import op

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "keystone_mcp_server",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("revision", sa.BigInteger, nullable=False, unique=True),
        sa.Column("body", sa.JSON),
    )


def downgrade() -> None:
    op.drop_table("keystone_mcp_server")
