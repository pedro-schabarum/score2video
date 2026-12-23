from alembic import command

from tests.conftest import alembic_config


def test_models_match_the_migrations(database_url):
    """Fails when a model changed without a new Alembic revision."""
    command.check(alembic_config(database_url))


def test_downgrade_and_upgrade_again(tmp_path):
    url = f"sqlite+aiosqlite:///{tmp_path / 'm.db'}"
    cfg = alembic_config(url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
