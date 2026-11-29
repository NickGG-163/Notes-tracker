"""Add optional project parent."""
from alembic import op
import sqlalchemy as sa

revision = "0002_project_hierarchy"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("nt_projects") as batch:
        batch.add_column(sa.Column("parent_id", sa.Uuid(), nullable=True))
        batch.create_foreign_key("fk_nt_projects_parent", "nt_projects", ["parent_id"], ["id"])
        batch.create_index("ix_nt_projects_parent_id", ["parent_id"])


def downgrade():
    with op.batch_alter_table("nt_projects") as batch:
        batch.drop_index("ix_nt_projects_parent_id")
        batch.drop_constraint("fk_nt_projects_parent", type_="foreignkey")
        batch.drop_column("parent_id")
