import sqlalchemy as sa
from alembic import op

revision = "bcc590ce2a6a"
down_revision = None
branch_labels = None
depends_on = None


# smelt: ignore-next[complexity/unused-definition] -- Alembic loads this by path.
def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(200), nullable=False),
        sa.Column("completed", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_tasks_user_id", "tasks", ["user_id"])


# smelt: ignore-next[complexity/unused-definition] -- Alembic loads this by path.
def downgrade() -> None:
    op.drop_table("tasks")
