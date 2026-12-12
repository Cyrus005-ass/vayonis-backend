BEGIN;

-- Running upgrade a7f3c9d2e4b1 -> 930b99a9ede3

CREATE TABLE plans (
    id UUID DEFAULT gen_random_uuid() NOT NULL, 
    code VARCHAR(50) NOT NULL, 
    name VARCHAR(100) NOT NULL, 
    price_fcfa INTEGER NOT NULL, 
    billing_period VARCHAR(20) DEFAULT 'monthly' NOT NULL, 
    max_social_accounts INTEGER, 
    max_posts_per_month INTEGER, 
    max_ai_analyses_per_month INTEGER, 
    is_active BOOLEAN DEFAULT true NOT NULL, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT ck_plans_price_fcfa_non_negative CHECK (price_fcfa >= 0), 
    UNIQUE (code)
);

CREATE TABLE subscriptions (
    id UUID DEFAULT gen_random_uuid() NOT NULL, 
    user_id UUID NOT NULL, 
    plan_id UUID NOT NULL, 
    status VARCHAR(20) DEFAULT 'trialing' NOT NULL, 
    current_period_start TIMESTAMP WITH TIME ZONE NOT NULL, 
    current_period_end TIMESTAMP WITH TIME ZONE NOT NULL, 
    trial_ends_at TIMESTAMP WITH TIME ZONE, 
    cancel_at_period_end BOOLEAN DEFAULT false NOT NULL, 
    canceled_at TIMESTAMP WITH TIME ZONE, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT subscriptions_user_id_fkey FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
    CONSTRAINT subscriptions_plan_id_fkey FOREIGN KEY(plan_id) REFERENCES plans (id)
);

CREATE TABLE payments (
    id UUID DEFAULT gen_random_uuid() NOT NULL, 
    user_id UUID NOT NULL, 
    subscription_id UUID, 
    plan_id UUID, 
    provider VARCHAR(30) DEFAULT 'kkiapay' NOT NULL, 
    provider_transaction_id VARCHAR(100), 
    amount_fcfa INTEGER NOT NULL, 
    currency VARCHAR(3) DEFAULT 'XOF' NOT NULL, 
    status VARCHAR(20) DEFAULT 'pending' NOT NULL, 
    payment_method VARCHAR(30), 
    failure_reason TEXT, 
    paid_at TIMESTAMP WITH TIME ZONE, 
    raw_json JSONB, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT ck_payments_amount_fcfa_non_negative CHECK (amount_fcfa >= 0), 
    CONSTRAINT payments_user_id_fkey FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
    CONSTRAINT payments_subscription_id_fkey FOREIGN KEY(subscription_id) REFERENCES subscriptions (id) ON DELETE SET NULL, 
    CONSTRAINT payments_plan_id_fkey FOREIGN KEY(plan_id) REFERENCES plans (id)
);

CREATE TABLE payment_webhook_events (
    id UUID DEFAULT gen_random_uuid() NOT NULL, 
    provider VARCHAR(30) DEFAULT 'kkiapay' NOT NULL, 
    event_id VARCHAR(150), 
    event_type VARCHAR(100) NOT NULL, 
    payload JSONB NOT NULL, 
    signature_valid BOOLEAN, 
    processed_at TIMESTAMP WITH TIME ZONE, 
    error TEXT, 
    received_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id)
);

CREATE TABLE ai_analyses (
    id UUID DEFAULT gen_random_uuid() NOT NULL, 
    user_id UUID NOT NULL, 
    social_account_id UUID NOT NULL, 
    status VARCHAR(20) DEFAULT 'pending' NOT NULL, 
    score INTEGER, 
    report_json JSON, 
    data_used_json JSON, 
    model VARCHAR(100), 
    error_message TEXT, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    completed_at TIMESTAMP WITH TIME ZONE, 
    PRIMARY KEY (id), 
    CONSTRAINT ck_ai_analyses_score_range CHECK (score >= 0 AND score <= 100), 
    CONSTRAINT ai_analyses_user_id_fkey FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
    CONSTRAINT ai_analyses_social_account_id_fkey FOREIGN KEY(social_account_id) REFERENCES social_accounts (id) ON DELETE CASCADE
);

CREATE TABLE notifications (
    id UUID DEFAULT gen_random_uuid() NOT NULL, 
    user_id UUID NOT NULL, 
    type VARCHAR(50) NOT NULL, 
    title VARCHAR(200) NOT NULL, 
    body TEXT, 
    link VARCHAR(300), 
    read_at TIMESTAMP WITH TIME ZONE, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT notifications_user_id_fkey FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE
);

CREATE TABLE password_reset_tokens (
    id UUID DEFAULT gen_random_uuid() NOT NULL, 
    user_id UUID NOT NULL, 
    token_hash VARCHAR(128) NOT NULL, 
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL, 
    used_at TIMESTAMP WITH TIME ZONE, 
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
    PRIMARY KEY (id), 
    CONSTRAINT password_reset_tokens_user_id_fkey FOREIGN KEY(user_id) REFERENCES users (id) ON DELETE CASCADE, 
    UNIQUE (token_hash)
);

CREATE UNIQUE INDEX IF NOT EXISTS subscriptions_one_live_per_user ON subscriptions (user_id) WHERE status IN ('trialing', 'active', 'past_due');

CREATE UNIQUE INDEX IF NOT EXISTS payments_provider_tx_uidx ON payments (provider, provider_transaction_id) WHERE provider_transaction_id IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS payment_webhook_events_provider_event_uidx ON payment_webhook_events (provider, event_id) WHERE event_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ai_analyses_user_created_idx ON ai_analyses (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS ai_analyses_account_created_idx ON ai_analyses (social_account_id, created_at DESC);

CREATE INDEX IF NOT EXISTS notifications_user_created_idx ON notifications (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS notifications_unread_idx ON notifications (user_id) WHERE read_at IS NULL;

CREATE INDEX IF NOT EXISTS subscriptions_user_id_idx ON subscriptions (user_id);

CREATE INDEX IF NOT EXISTS subscriptions_status_period_idx ON subscriptions (status, current_period_end);

CREATE INDEX IF NOT EXISTS payments_user_id_idx ON payments (user_id);

CREATE INDEX IF NOT EXISTS password_reset_tokens_user_id_idx ON password_reset_tokens (user_id);

UPDATE alembic_version SET version_num='930b99a9ede3' WHERE alembic_version.version_num = 'a7f3c9d2e4b1';

-- Running upgrade 930b99a9ede3 -> d2e60a4a237a

ALTER TABLE posts DROP CONSTRAINT IF EXISTS posts_user_id_fkey;

ALTER TABLE posts ADD CONSTRAINT posts_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE social_accounts DROP CONSTRAINT IF EXISTS social_accounts_user_id_fkey;

ALTER TABLE social_accounts ADD CONSTRAINT social_accounts_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE media_assets DROP CONSTRAINT IF EXISTS media_assets_user_id_fkey;

ALTER TABLE media_assets ADD CONSTRAINT media_assets_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE feedback DROP CONSTRAINT IF EXISTS feedback_user_id_fkey;

ALTER TABLE feedback ADD CONSTRAINT feedback_user_id_fkey FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;

ALTER TABLE post_media DROP CONSTRAINT IF EXISTS post_media_post_id_fkey;

ALTER TABLE post_media ADD CONSTRAINT post_media_post_id_fkey FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE;

ALTER TABLE post_media DROP CONSTRAINT IF EXISTS post_media_media_asset_id_fkey;

ALTER TABLE post_media ADD CONSTRAINT post_media_media_asset_id_fkey FOREIGN KEY (media_asset_id) REFERENCES media_assets(id) ON DELETE CASCADE;

ALTER TABLE post_targets DROP CONSTRAINT IF EXISTS post_targets_post_id_fkey;

ALTER TABLE post_targets ADD CONSTRAINT post_targets_post_id_fkey FOREIGN KEY (post_id) REFERENCES posts(id) ON DELETE CASCADE;

ALTER TABLE post_targets DROP CONSTRAINT IF EXISTS post_targets_social_account_id_fkey;

ALTER TABLE post_targets ADD CONSTRAINT post_targets_social_account_id_fkey FOREIGN KEY (social_account_id) REFERENCES social_accounts(id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS ix_posts_user_created ON posts (user_id, created_at DESC);

CREATE INDEX IF NOT EXISTS ix_posts_due ON posts (scheduled_at) WHERE status = 'scheduled';

CREATE INDEX IF NOT EXISTS ix_post_targets_post_id ON post_targets (post_id);

CREATE INDEX IF NOT EXISTS ix_post_targets_social_account_id ON post_targets (social_account_id);

CREATE INDEX IF NOT EXISTS ix_post_media_post_id ON post_media (post_id);

CREATE INDEX IF NOT EXISTS ix_post_media_media_asset_id ON post_media (media_asset_id);

CREATE INDEX IF NOT EXISTS ix_media_assets_user_id ON media_assets (user_id);

CREATE INDEX IF NOT EXISTS ix_payments_plan_id ON payments (plan_id);

CREATE INDEX IF NOT EXISTS ix_payments_subscription_id ON payments (subscription_id);

CREATE INDEX IF NOT EXISTS ix_subscriptions_plan_id ON subscriptions (plan_id);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'feedback_rating_range'
    ) THEN
        ALTER TABLE feedback
            ADD CONSTRAINT feedback_rating_range CHECK (rating BETWEEN 1 AND 5);
    END IF;
END $$;;

UPDATE alembic_version SET version_num='d2e60a4a237a' WHERE alembic_version.version_num = '930b99a9ede3';

COMMIT;

