"""Skills the team shares, kept for every server that shares the database. One that was deleted keeps its row, empty,
as the MCP servers do, so that the last `revision` tells every server that something changed."""

import sqlalchemy as sa
from alembic import op

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "keystone_team_skill",
        sa.Column("name", sa.Text, primary_key=True),
        sa.Column("revision", sa.BigInteger, nullable=False, unique=True),
        sa.Column("body", sa.JSON),
    )


def downgrade() -> None:
    op.drop_table("keystone_team_skill")
