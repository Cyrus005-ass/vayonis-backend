"""Phase 1 (backend) : les 7 modèles des tables sans modèle jusqu'ici.

Concordance vérifiée au niveau métadonnées contre le schéma de la base
Supabase \"vayonis-backend\" (colonnes, nullabilité, unicité, CHECK, index
partiels). Aucune connexion à une base n'est requise pour ces tests.
"""

from sqlalchemy import CheckConstraint, DateTime, Integer
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import JSON, JSONB
from sqlalchemy.orm import configure_mappers

import app.models as models
from app.core.database import Base

# table -> colonnes attendues dans l'ordre du schéma, (nom, nullable)
EXPECTED = {
    "plans": [
        ("id", False), ("code", False), ("name", False), ("price_fcfa", False),
        ("billing_period", False), ("max_social_accounts", True),
        ("max_posts_per_month", True), ("max_ai_analyses_per_month", True),
        ("is_active", False), ("created_at", False), ("updated_at", False),
    ],
    "subscriptions": [
        ("id", False), ("user_id", False), ("plan_id", False), ("status", False),
        ("current_period_start", False), ("current_period_end", False),
        ("trial_ends_at", True), ("cancel_at_period_end", False),
        ("canceled_at", True), ("created_at", False), ("updated_at", False),
    ],
    "payments": [
        ("id", False), ("user_id", False), ("subscription_id", True),
        ("plan_id", True), ("provider", False), ("provider_transaction_id", True),
        ("amount_fcfa", False), ("currency", False), ("status", False),
        ("payment_method", True), ("failure_reason", True), ("paid_at", True),
        ("raw_json", True), ("created_at", False), ("updated_at", False),
    ],
    "payment_webhook_events": [
        ("id", False), ("provider", False), ("event_id", True),
        ("event_type", False), ("payload", False), ("signature_valid", True),
        ("processed_at", True), ("error", True), ("received_at", False),
    ],
    "ai_analyses": [
        ("id", False), ("user_id", False), ("social_account_id", False),
        ("status", False), ("score", True), ("report_json", True),
        ("data_used_json", True), ("model", True), ("error_message", True),
        ("created_at", False), ("completed_at", True),
    ],
    "notifications": [
        ("id", False), ("user_id", False), ("type", False), ("title", False),
        ("body", True), ("link", True), ("read_at", True), ("created_at", False),
    ],
    "password_reset_tokens": [
        ("id", False), ("user_id", False), ("token_hash", False),
        ("expires_at", False), ("used_at", True), ("created_at", False),
    ],
}

EXISTING = {"users", "social_accounts", "media_assets", "posts", "post_media", "post_targets", "feedback"}


def test_all_fourteen_tables_registered():
    assert set(Base.metadata.tables) == EXISTING | set(EXPECTED)


def test_models_exported_from_package():
    for name in ("Plan", "Subscription", "Payment", "PaymentWebhookEvent",
                 "AiAnalysis", "Notification", "PasswordResetToken"):
        assert name in models.__all__
        assert hasattr(models, name)


def test_mappers_configure():
    configure_mappers()


def test_columns_match_supabase_schema():
    for table_name, expected in EXPECTED.items():
        table = Base.metadata.tables[table_name]
        actual = [(c.name, c.nullable) for c in table.columns]
        assert actual == expected, table_name


def test_timestamps_are_timestamptz():
    for table_name, expected in EXPECTED.items():
        for col_name, _nullable in expected:
            column = Base.metadata.tables[table_name].columns[col_name]
            if col_name.endswith("_at"):
                assert isinstance(column.type, DateTime) and column.type.timezone, (
                    f"{table_name}.{col_name}"
                )


def test_money_columns_are_integer():
    assert isinstance(Base.metadata.tables["plans"].columns["price_fcfa"].type, Integer)
    assert isinstance(Base.metadata.tables["payments"].columns["amount_fcfa"].type, Integer)


def test_unique_columns():
    assert Base.metadata.tables["plans"].columns["code"].unique
    assert Base.metadata.tables["password_reset_tokens"].columns["token_hash"].unique


def test_check_constraints():
    def checks(table_name):
        return {
            c.name: str(c.sqltext)
            for c in Base.metadata.tables[table_name].constraints
            if isinstance(c, CheckConstraint)
        }

    assert any("price_fcfa >= 0" in sql for sql in checks("plans").values())
    assert any("amount_fcfa >= 0" in sql for sql in checks("payments").values())
    assert any("score >= 0 AND score <= 100" in sql for sql in checks("ai_analyses").values())


def test_partial_unique_indexes():
    def index(table_name, name):
        found = [i for i in Base.metadata.tables[table_name].indexes if i.name == name]
        assert len(found) == 1, f"{table_name}.{name}"
        return found[0]

    sub = index("subscriptions", "subscriptions_one_live_per_user")
    assert sub.unique
    assert [c.name for c in sub.columns] == ["user_id"]
    assert "status IN ('trialing', 'active', 'past_due')" in str(
        sub.dialect_options["postgresql"]["where"]
    )

    pay = index("payments", "payments_provider_tx_uidx")
    assert pay.unique
    assert [c.name for c in pay.columns] == ["provider", "provider_transaction_id"]
    assert "provider_transaction_id IS NOT NULL" in str(
        pay.dialect_options["postgresql"]["where"]
    )

    hook = index("payment_webhook_events", "payment_webhook_events_provider_event_uidx")
    assert hook.unique
    assert [c.name for c in hook.columns] == ["provider", "event_id"]
    assert "event_id IS NOT NULL" in str(hook.dialect_options["postgresql"]["where"])


def test_foreign_keys():
    def targets(table_name, column):
        fks = Base.metadata.tables[table_name].columns[column].foreign_keys
        return {(fk.column.table.name, fk.column.name) for fk in fks}

    assert targets("subscriptions", "user_id") == {("users", "id")}
    assert targets("subscriptions", "plan_id") == {("plans", "id")}
    assert targets("payments", "user_id") == {("users", "id")}
    assert targets("payments", "subscription_id") == {("subscriptions", "id")}
    assert targets("payments", "plan_id") == {("plans", "id")}
    assert targets("ai_analyses", "user_id") == {("users", "id")}
    assert targets("ai_analyses", "social_account_id") == {("social_accounts", "id")}
    assert targets("notifications", "user_id") == {("users", "id")}
    assert targets("password_reset_tokens", "user_id") == {("users", "id")}


def test_json_flavours_match_schema():
    # payments.raw_json et payment_webhook_events.payload sont en jsonb,
    # ai_analyses.report_json / data_used_json en json dans la base.
    # Les colonnes jsonb utilisent JSON().with_variant(JSONB, "postgresql")
    # pour rester compilables sur SQLite (scripts de fumée historiques).
    pg = postgresql.dialect()
    raw = Base.metadata.tables["payments"].columns["raw_json"].type.dialect_impl(pg)
    payload = Base.metadata.tables["payment_webhook_events"].columns["payload"].type.dialect_impl(pg)
    report = Base.metadata.tables["ai_analyses"].columns["report_json"].type.dialect_impl(pg)
    assert isinstance(raw, JSONB)
    assert isinstance(payload, JSONB)
    assert isinstance(report, JSON) and not isinstance(report, JSONB)


def test_server_defaults():
    plans = Base.metadata.tables["plans"]
    assert "gen_random_uuid()" in str(plans.columns["id"].server_default.arg)
    assert str(plans.columns["billing_period"].server_default.arg) == "monthly"
    assert "true" in str(plans.columns["is_active"].server_default.arg)


def _default(table, column):
    return str(Base.metadata.tables[table].columns[column].server_default.arg)


def test_status_and_provider_defaults():
    assert _default("payments", "provider") == "kkiapay"
    assert _default("payments", "currency") == "XOF"
    assert _default("payments", "status") == "pending"
    assert _default("payment_webhook_events", "provider") == "kkiapay"
    assert _default("subscriptions", "status") == "trialing"
    assert _default("ai_analyses", "status") == "pending"
    assert "false" in _default("subscriptions", "cancel_at_period_end")


# Longueurs vérifiées en lecture seule sur la base Supabase.
EXPECTED_LENGTHS = {
    ("plans", "code"): 50,
    ("plans", "name"): 100,
    ("plans", "billing_period"): 20,
    ("subscriptions", "status"): 20,
    ("payments", "status"): 20,
    ("ai_analyses", "status"): 20,
    ("payments", "provider"): 30,
    ("payment_webhook_events", "provider"): 30,
    ("payments", "currency"): 3,
    ("notifications", "type"): 50,
    ("notifications", "title"): 200,
    ("notifications", "link"): 300,
    ("payment_webhook_events", "event_id"): 150,
    ("payment_webhook_events", "event_type"): 100,
    ("payments", "provider_transaction_id"): 100,
    ("payments", "payment_method"): 30,
    ("password_reset_tokens", "token_hash"): 128,
    ("ai_analyses", "model"): 100,
}


def test_column_lengths_match_supabase():
    for (table, column), length in EXPECTED_LENGTHS.items():
        actual = Base.metadata.tables[table].columns[column].type.length
        assert actual == length, f"{table}.{column}: {actual} != {length}"


def test_foreign_key_ondelete_rules():
    cascade = [
        ("ai_analyses", "user_id"),
        ("ai_analyses", "social_account_id"),
        ("notifications", "user_id"),
        ("password_reset_tokens", "user_id"),
        ("payments", "user_id"),
        ("subscriptions", "user_id"),
    ]
    for table, column in cascade:
        fk = next(iter(Base.metadata.tables[table].columns[column].foreign_keys))
        assert fk.ondelete == "CASCADE", f"{table}.{column}"

    fk = next(iter(Base.metadata.tables["payments"].columns["subscription_id"].foreign_keys))
    assert fk.ondelete == "SET NULL"

    for table, column in [("payments", "plan_id"), ("subscriptions", "plan_id")]:
        fk = next(iter(Base.metadata.tables[table].columns[column].foreign_keys))
        assert fk.ondelete is None, f"{table}.{column}"


def _named_index(table, name):
    found = [i for i in Base.metadata.tables[table].indexes if i.name == name]
    assert len(found) == 1, f"{table}.{name}"
    return found[0]


def test_named_indexes_from_supabase():
    from sqlalchemy.dialects import postgresql as pg_dialect_module
    from sqlalchemy.schema import CreateIndex

    pg = pg_dialect_module.dialect()

    def columns(table, name):
        return [c.name for c in _named_index(table, name).columns]

    def ddl(table, name):
        return str(CreateIndex(_named_index(table, name)).compile(dialect=pg))

    assert "created_at DESC" in ddl("ai_analyses", "ai_analyses_user_created_idx")
    assert columns("ai_analyses", "ai_analyses_user_created_idx") == ["user_id"]
    assert "created_at DESC" in ddl("ai_analyses", "ai_analyses_account_created_idx")
    assert columns("ai_analyses", "ai_analyses_account_created_idx") == ["social_account_id"]
    assert "created_at DESC" in ddl("notifications", "notifications_user_created_idx")
    assert columns("notifications", "notifications_user_created_idx") == ["user_id"]

    unread = _named_index("notifications", "notifications_unread_idx")
    assert [c.name for c in unread.columns] == ["user_id"]
    assert "read_at IS NULL" in str(unread.dialect_options["postgresql"]["where"])

    assert columns("subscriptions", "subscriptions_user_id_idx") == ["user_id"]
    assert columns("subscriptions", "subscriptions_status_period_idx") == [
        "status",
        "current_period_end",
    ]
    assert columns("payments", "payments_user_id_idx") == ["user_id"]
    assert columns("password_reset_tokens", "password_reset_tokens_user_id_idx") == ["user_id"]
