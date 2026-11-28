"""Применение версионированных изменений схемы."""

from alembic import command
from alembic.config import Config

from notes_tracker.config import BACKEND_DIRECTORY


def upgrade():
    command.upgrade(Config(str(BACKEND_DIRECTORY / "alembic.ini")), "head")


if __name__ == "__main__":
    upgrade()
