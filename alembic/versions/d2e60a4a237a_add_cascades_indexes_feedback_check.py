"""cascades, indexes and feedback rating check (phase 2B)

Idempotent: foreign keys are dropped with IF EXISTS before being recreated
with ON DELETE CASCADE, indexes use IF NOT EXISTS, and the CHECK constraint
is added only when pg_constraint does not already contain it.

Revision ID: d2e60a4a237a
Revises: 930b99a9ede3
Create Date: 2026-12-12
"""

from typing import Sequence, Union

from alembic import op

revision: str = "d2e60a4a237a"
down_revision: Union[str, None] = "930b99a9ede3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (table, column, referenced table) -- constraint name is <table>_<column>_fkey
FOREIGN_KEYS = [
    ("posts", "user_id", "users"),
    ("social_accounts", "user_id", "users"),
    ("media_assets", "user_id", "users"),
    ("feedback", "user_id", "users"),
    ("post_media", "post_id", "posts"),
    ("post_media", "media_asset_id", "media_assets"),
    ("post_targets", "post_id", "posts"),
    ("post_targets", "social_account_id", "social_accounts"),
]

INDEXES = [
    (
        "ix_posts_user_created",
        "CREATE INDEX IF NOT EXISTS ix_posts_user_created ON posts (user_id, created_at DESC)",
    ),
    (
        "ix_posts_due",
        "CREATE INDEX IF NOT EXISTS ix_posts_due ON posts (scheduled_at) WHERE status = 'scheduled'",
    ),
    (
        "ix_post_targets_post_id",
        "CREATE INDEX IF NOT EXISTS ix_post_targets_post_id ON post_targets (post_id)",
    ),
    (
        "ix_post_targets_social_account_id",
        "CREATE INDEX IF NOT EXISTS ix_post_targets_social_account_id "
        "ON post_targets (social_account_id)",
    ),
    (
        "ix_post_media_post_id",
        "CREATE INDEX IF NOT EXISTS ix_post_media_post_id ON post_media (post_id)",
    ),
    (
        "ix_post_media_media_asset_id",
        "CREATE INDEX IF NOT EXISTS ix_post_media_media_asset_id ON post_media (media_asset_id)",
    ),
    (
        "ix_media_assets_user_id",
        "CREATE INDEX IF NOT EXISTS ix_media_assets_user_id ON media_assets (user_id)",
    ),
    (
        "ix_payments_plan_id",
        "CREATE INDEX IF NOT EXISTS ix_payments_plan_id ON payments (plan_id)",
    ),
    (
        "ix_payments_subscription_id",
        "CREATE INDEX IF NOT EXISTS ix_payments_subscription_id ON payments (subscription_id)",
    ),
    (
        "ix_subscriptions_plan_id",
        "CREATE INDEX IF NOT EXISTS ix_subscriptions_plan_id ON subscriptions (plan_id)",
    ),
]

ADD_FEEDBACK_CHECK = """
DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'feedback_rating_range'
    ) THEN
        ALTER TABLE feedback
            ADD CONSTRAINT feedback_rating_range CHECK (rating BETWEEN 1 AND 5);
    END IF;
END $$;
"""


def upgrade() -> None:
    for table, column, ref_table in FOREIGN_KEYS:
        constraint = f"{table}_{column}_fkey"
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {constraint}")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {constraint} "
            f"FOREIGN KEY ({column}) REFERENCES {ref_table}(id) ON DELETE CASCADE"
        )

    for _name, statement in INDEXES:
        op.execute(statement)

    op.execute(ADD_FEEDBACK_CHECK)


def downgrade() -> None:
    for name, _statement in reversed(INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")

    op.execute("ALTER TABLE feedback DROP CONSTRAINT IF EXISTS feedback_rating_range")

    # Restore the pre-phase-2 foreign keys (no ON DELETE rule).
    for table, column, ref_table in reversed(FOREIGN_KEYS):
        constraint = f"{table}_{column}_fkey"
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT IF EXISTS {constraint}")
        op.execute(
            f"ALTER TABLE {table} ADD CONSTRAINT {constraint} "
            f"FOREIGN KEY ({column}) REFERENCES {ref_table}(id)"
        )
