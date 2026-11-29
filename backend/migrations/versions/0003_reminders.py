"""Persistent reminder schedules and deliveries."""
from alembic import op
from notes_tracker.infrastructure.models import ReminderRow, ReminderSettingsRow

revision = "0003_reminders"
down_revision = "0002_project_hierarchy"
branch_labels = None
depends_on = None


def upgrade():
    ReminderSettingsRow.__table__.create(op.get_bind())
    ReminderRow.__table__.create(op.get_bind())


def downgrade():
    ReminderRow.__table__.drop(op.get_bind())
    ReminderSettingsRow.__table__.drop(op.get_bind())
