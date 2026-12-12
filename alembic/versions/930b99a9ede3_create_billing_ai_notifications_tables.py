"""create billing, ai and notifications tables (phase 2A)

Idempotent: a table that already exists is skipped (e.g. present on the
production database), and indexes are created with IF NOT EXISTS.

Revision ID: 930b99a9ede3
Revises: a7f3c9d2e4b1
Create Date: 2026-12-12
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects import postgresql

revision: str = "930b99a9ede3"
down_revision: Union[str, None] = "a7f3c9d2e4b1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = [
    "plans",
    "subscriptions",
    "payments",
    "payment_webhook_events",
    "ai_analyses",
    "notifications",
    "password_reset_tokens",
]

# (index name, CREATE statement) -- IF NOT EXISTS keeps this idempotent.
INDEXES = [
    (
        "subscriptions_one_live_per_user",
        "CREATE UNIQUE INDEX IF NOT EXISTS subscriptions_one_live_per_user "
        "ON subscriptions (user_id) WHERE status IN ('trialing', 'active', 'past_due')",
    ),
    (
        "payments_provider_tx_uidx",
        "CREATE UNIQUE INDEX IF NOT EXISTS payments_provider_tx_uidx "
        "ON payments (provider, provider_transaction_id) "
        "WHERE provider_transaction_id IS NOT NULL",
    ),
    (
        "payment_webhook_events_provider_event_uidx",
        "CREATE UNIQUE INDEX IF NOT EXISTS payment_webhook_events_provider_event_uidx "
        "ON payment_webhook_events (provider, event_id) WHERE event_id IS NOT NULL",
    ),
    (
        "ai_analyses_user_created_idx",
        "CREATE INDEX IF NOT EXISTS ai_analyses_user_created_idx "
        "ON ai_analyses (user_id, created_at DESC)",
    ),
    (
        "ai_analyses_account_created_idx",
        "CREATE INDEX IF NOT EXISTS ai_analyses_account_created_idx "
        "ON ai_analyses (social_account_id, created_at DESC)",
    ),
    (
        "notifications_user_created_idx",
        "CREATE INDEX IF NOT EXISTS notifications_user_created_idx "
        "ON notifications (user_id, created_at DESC)",
    ),
    (
        "notifications_unread_idx",
        "CREATE INDEX IF NOT EXISTS notifications_unread_idx "
        "ON notifications (user_id) WHERE read_at IS NULL",
    ),
    (
        "subscriptions_user_id_idx",
        "CREATE INDEX IF NOT EXISTS subscriptions_user_id_idx ON subscriptions (user_id)",
    ),
    (
        "subscriptions_status_period_idx",
        "CREATE INDEX IF NOT EXISTS subscriptions_status_period_idx "
        "ON subscriptions (status, current_period_end)",
    ),
    (
        "payments_user_id_idx",
        "CREATE INDEX IF NOT EXISTS payments_user_id_idx ON payments (user_id)",
    ),
    (
        "password_reset_tokens_user_id_idx",
        "CREATE INDEX IF NOT EXISTS password_reset_tokens_user_id_idx "
        "ON password_reset_tokens (user_id)",
    ),
]


def _existing_tables() -> set[str]:
    if context.is_offline_mode():
        return set()
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    existing = _existing_tables()

    if "plans" not in existing:
        op.create_table(
            "plans",
            sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
            sa.Column("code", sa.String(length=50), nullable=False, unique=True),
            sa.Column("name", sa.String(length=100), nullable=False),
            sa.Column("price_fcfa", sa.Integer(), nullable=False),
            sa.Column("billing_period", sa.String(length=20), server_default="monthly", nullable=False),
            sa.Column("max_social_accounts", sa.Integer(), nullable=True),
            sa.Column("max_posts_per_month", sa.Integer(), nullable=True),
            sa.Column("max_ai_analyses_per_month", sa.Integer(), nullable=True),
            sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.CheckConstraint("price_fcfa >= 0", name="ck_plans_price_fcfa_non_negative"),
            sa.PrimaryKeyConstraint("id"),
        )

    if "subscriptions" not in existing:
        op.create_table(
            "subscriptions",
            sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
            sa.Column(
                "user_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("users.id", name="subscriptions_user_id_fkey", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "plan_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("plans.id", name="subscriptions_plan_id_fkey"),
                nullable=False,
            ),
            sa.Column("status", sa.String(length=20), server_default="trialing", nullable=False),
            sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=False),
            sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=False),
            sa.Column("trial_ends_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("cancel_at_period_end", sa.Boolean(), server_default=sa.text("false"), nullable=False),
            sa.Column("canceled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    if "payments" not in existing:
        op.create_table(
            "payments",
            sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
            sa.Column(
                "user_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("users.id", name="payments_user_id_fkey", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "subscription_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("subscriptions.id", name="payments_subscription_id_fkey", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "plan_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("plans.id", name="payments_plan_id_fkey"),
                nullable=True,
            ),
            sa.Column("provider", sa.String(length=30), server_default="kkiapay", nullable=False),
            sa.Column("provider_transaction_id", sa.String(length=100), nullable=True),
            sa.Column("amount_fcfa", sa.Integer(), nullable=False),
            sa.Column("currency", sa.String(length=3), server_default="XOF", nullable=False),
            sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
            sa.Column("payment_method", sa.String(length=30), nullable=True),
            sa.Column("failure_reason", sa.Text(), nullable=True),
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("raw_json", postgresql.JSONB(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.CheckConstraint("amount_fcfa >= 0", name="ck_payments_amount_fcfa_non_negative"),
            sa.PrimaryKeyConstraint("id"),
        )

    if "payment_webhook_events" not in existing:
        op.create_table(
            "payment_webhook_events",
            sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
            sa.Column("provider", sa.String(length=30), server_default="kkiapay", nullable=False),
            sa.Column("event_id", sa.String(length=150), nullable=True),
            sa.Column("event_type", sa.String(length=100), nullable=False),
            sa.Column("payload", postgresql.JSONB(), nullable=False),
            sa.Column("signature_valid", sa.Boolean(), nullable=True),
            sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("error", sa.Text(), nullable=True),
            sa.Column("received_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    if "ai_analyses" not in existing:
        op.create_table(
            "ai_analyses",
            sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
            sa.Column(
                "user_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("users.id", name="ai_analyses_user_id_fkey", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "social_account_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("social_accounts.id", name="ai_analyses_social_account_id_fkey", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("status", sa.String(length=20), server_default="pending", nullable=False),
            sa.Column("score", sa.Integer(), nullable=True),
            sa.Column("report_json", postgresql.JSON(), nullable=True),
            sa.Column("data_used_json", postgresql.JSON(), nullable=True),
            sa.Column("model", sa.String(length=100), nullable=True),
            sa.Column("error_message", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.CheckConstraint("score >= 0 AND score <= 100", name="ck_ai_analyses_score_range"),
            sa.PrimaryKeyConstraint("id"),
        )

    if "notifications" not in existing:
        op.create_table(
            "notifications",
            sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
            sa.Column(
                "user_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("users.id", name="notifications_user_id_fkey", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("type", sa.String(length=50), nullable=False),
            sa.Column("title", sa.String(length=200), nullable=False),
            sa.Column("body", sa.Text(), nullable=True),
            sa.Column("link", sa.String(length=300), nullable=True),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    if "password_reset_tokens" not in existing:
        op.create_table(
            "password_reset_tokens",
            sa.Column("id", postgresql.UUID(as_uuid=True), server_default=sa.text("gen_random_uuid()"), nullable=False),
            sa.Column(
                "user_id",
                postgresql.UUID(as_uuid=True),
                sa.ForeignKey("users.id", name="password_reset_tokens_user_id_fkey", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("token_hash", sa.String(length=128), nullable=False, unique=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.PrimaryKeyConstraint("id"),
        )

    for _name, statement in INDEXES:
        op.execute(statement)


def downgrade() -> None:
    for name, _statement in reversed(INDEXES):
        op.execute(f"DROP INDEX IF EXISTS {name}")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
