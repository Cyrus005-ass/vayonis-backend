"""Phase 2 : migrations Alembic sur une base Postgres vide.

Le test crée sa propre base scratch sur le Postgres Docker local
(127.0.0.1:5432, service `db` de docker-compose), y applique
`alembic upgrade head` depuis zéro, vérifie `alembic check`, les objets
créés (tables, FK ON DELETE, index, CHECK feedback), puis un cycle
downgrade -1 / upgrade head. La base scratch est supprimée ensuite.
Si le Postgres local est injoignable, le test est sauté.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import OperationalError

REPO_ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
ADMIN_URL = f"postgresql+psycopg2://vayonis:vayonis@{HOST}:5432/postgres"
SCRATCH_DB = "vayonis_phase2_test"
SCRATCH_URL = f"postgresql+psycopg2://vayonis:vayonis@{HOST}:5432/{SCRATCH_DB}"
HEAD = "d2e60a4a237a"
PREVIOUS = "930b99a9ede3"

EXPECTED_TABLES = {
    "users", "social_accounts", "media_assets", "posts", "post_media",
    "post_targets", "feedback", "plans", "subscriptions", "payments",
    "payment_webhook_events", "ai_analyses", "notifications",
    "password_reset_tokens",
}

EXPECTED_INDEXES = {
    "ix_posts_user_created", "ix_posts_due", "ix_post_targets_post_id",
    "ix_post_targets_social_account_id", "ix_post_media_post_id",
    "ix_post_media_media_asset_id", "ix_media_assets_user_id",
    "ix_payments_plan_id", "ix_payments_subscription_id",
    "ix_subscriptions_plan_id", "subscriptions_one_live_per_user",
    "payments_provider_tx_uidx", "payment_webhook_events_provider_event_uidx",
    "ai_analyses_user_created_idx", "notifications_unread_idx",
}

CASCADE_FKS = {
    "posts_user_id_fkey", "social_accounts_user_id_fkey",
    "media_assets_user_id_fkey", "feedback_user_id_fkey",
    "post_media_post_id_fkey", "post_media_media_asset_id_fkey",
    "post_targets_post_id_fkey", "post_targets_social_account_id_fkey",
    "ai_analyses_user_id_fkey", "ai_analyses_social_account_id_fkey",
    "notifications_user_id_fkey", "password_reset_tokens_user_id_fkey",
    "payments_user_id_fkey", "subscriptions_user_id_fkey",
}


def run_alembic(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": SCRATCH_URL}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )


def assert_ok(result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture(scope="module")
def scratch_db():
    try:
        admin = create_engine(ADMIN_URL, isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)"))
            conn.execute(text(f"CREATE DATABASE {SCRATCH_DB}"))
    except OperationalError:
        pytest.skip("Postgres local injoignable (docker compose up -d db requis)")
    yield SCRATCH_URL
    with admin.connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {SCRATCH_DB} WITH (FORCE)"))
    admin.dispose()


def test_migrations_from_empty_database(scratch_db):
    result = run_alembic("upgrade", "head")
    assert_ok(result)

    engine = create_engine(scratch_db)
    insp = inspect(engine)
    assert set(insp.get_table_names()) >= EXPECTED_TABLES

    index_names = set()
    fk_rules = {}
    for table in EXPECTED_TABLES:
        index_names.update(i["name"] for i in insp.get_indexes(table))
        for fk in insp.get_foreign_keys(table):
            fk_rules[fk["name"]] = (fk.get("options") or {}).get("ondelete")
    assert EXPECTED_INDEXES <= index_names
    for name in CASCADE_FKS:
        assert fk_rules.get(name) == "CASCADE", name
    assert fk_rules.get("payments_subscription_id_fkey") == "SET NULL"
    assert fk_rules.get("payments_plan_id_fkey") in (None, "NO ACTION")
    assert fk_rules.get("subscriptions_plan_id_fkey") in (None, "NO ACTION")

    with engine.connect() as conn:
        check = conn.execute(
            text("SELECT 1 FROM pg_constraint WHERE conname = 'feedback_rating_range'")
        ).first()
    assert check is not None
    engine.dispose()

    result = run_alembic("check")
    assert_ok(result)
    assert "No new upgrade operations detected" in result.stdout + result.stderr

    result = run_alembic("downgrade", "-1")
    assert_ok(result)
    result = run_alembic("current")
    assert_ok(result)
    assert PREVIOUS in result.stdout

    result = run_alembic("upgrade", "head")
    assert_ok(result)
    result = run_alembic("current")
    assert_ok(result)
    assert HEAD in result.stdout

    result = run_alembic("check")
    assert_ok(result)
    assert "No new upgrade operations detected" in result.stdout + result.stderr
