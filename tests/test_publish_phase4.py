"""Phase 4 : publication programmée et manuelle durcies.

Tests sur Postgres local uniquement (jamais SQLite : le verrouillage
`FOR UPDATE SKIP LOCKED` et les transactions exigent le vrai moteur).
Base dédiée `vayonis_test_phase4` : la créer au préalable, par exemple
`docker compose up -d db` puis `CREATE DATABASE vayonis_test_phase4`.
"""

import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

import app.models  # noqa: F401  (enregistre toutes les tables sur Base)
from app.core.config import settings
from app.core.database import Base, get_db
from app.core.deps import get_current_user
from app.main import app
from app.models.post import Post
from app.models.post_target import PostTarget
from app.models.social_account import SocialAccount
from app.models.user import User
from app.services import publish_dispatcher
from app.api.v1.routes import internal as internal_module

TEST_URL = os.environ.get(
    "PHASE4_TEST_DATABASE_URL",
    "postgresql://vayonis:vayonis@127.0.0.1:5432/vayonis_test_phase4",
)

engine = create_engine(TEST_URL)
TestingSession = sessionmaker(bind=engine, autoflush=False)


@pytest.fixture(scope="module", autouse=True)
def _schema():
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)
    engine.dispose()


@pytest.fixture(autouse=True)
def _clean_tables():
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM post_targets"))
        conn.execute(text("DELETE FROM posts"))
        conn.execute(text("DELETE FROM social_accounts"))
        conn.execute(text("DELETE FROM users"))


@pytest.fixture()
def db():
    session = TestingSession()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def user(db):
    u = User(email=f"{uuid.uuid4().hex[:12]}@test.local")
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


@pytest.fixture()
def client(db, user, monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_CRON_SECRET", "test-cron-secret")
    monkeypatch.setattr(internal_module, "SessionLocal", TestingSession)

    def override_get_db():
        session = TestingSession()
        try:
            yield session
        finally:
            session.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user.id)
    yield TestClient(app)
    app.dependency_overrides.clear()


def make_account(db, user, platform="instagram"):
    account = SocialAccount(
        user_id=user.id,
        platform=platform,
        external_id=str(uuid.uuid4()),
        display_name="Compte test",
        access_token_encrypted="jeton-chiffre-factice",
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def make_post(db, user, status="draft", scheduled_at=None):
    post = Post(
        user_id=user.id,
        caption="Publication de test",
        content_type="post_classique",
        scheduled_at=scheduled_at,
        status=status,
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    return post


def make_target(db, post, account, status="pending"):
    target = PostTarget(
        post_id=post.id,
        social_account_id=account.id,
        platform=account.platform,
        status=status,
    )
    db.add(target)
    db.commit()
    db.refresh(target)
    return target


@pytest.fixture()
def fake_dispatcher(monkeypatch):
    calls = []

    async def fake_publish(db_session, target):
        calls.append(target.id)
        target.status = "published"
        target.external_post_id = "ext-factice"
        db_session.commit()
        return target

    monkeypatch.setattr(publish_dispatcher, "publish_target", fake_publish)
    return calls


class _FakeBackgroundTasks:
    def __init__(self):
        self.tasks = []

    def add_task(self, fn, *args, **kwargs):
        self.tasks.append((fn, args, kwargs))


def test_two_overlapping_cron_calls_claim_post_only_once(db, user):
    account = make_account(db, user)
    post = make_post(
        db, user, status="scheduled", scheduled_at=datetime.now(UTC) - timedelta(minutes=5)
    )
    make_target(db, post, account)

    barrier = threading.Barrier(2)
    results = {}

    def run_claim(index):
        session = TestingSession()
        fake_bt = _FakeBackgroundTasks()
        try:
            barrier.wait(timeout=10)
            res = internal_module.publish_scheduled_posts(
                background_tasks=fake_bt, db=session, _=None
            )
            results[index] = (res, fake_bt)
        finally:
            session.close()

    threads = [threading.Thread(target=run_claim, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=20)

    assert sum(len(r[0]["post_ids"]) for r in results.values()) == 1
    assert sum(len(r[1].tasks) for r in results.values()) == 1

    db.refresh(post)
    assert post.status == "processing"


def test_cron_never_republishes_published_target(db, user, client, fake_dispatcher):
    account = make_account(db, user)
    post = make_post(
        db, user, status="scheduled", scheduled_at=datetime.now(UTC) - timedelta(minutes=1)
    )
    done = make_target(db, post, account, status="published")
    done.external_post_id = "deja-publie"
    pending = make_target(db, post, account, status="pending")
    db.commit()

    resp = client.post(
        "/api/v1/internal/publish-scheduled",
        headers={"x-internal-secret": "test-cron-secret"},
    )
    assert resp.status_code == 200
    assert resp.json()["claimed_count"] == 1

    assert fake_dispatcher == [pending.id]
    db.refresh(post)
    db.refresh(done)
    db.refresh(pending)
    assert done.external_post_id == "deja-publie"
    assert pending.status == "published"
    assert post.status == "published"


def test_cron_secret_empty_or_missing_is_401(db, client, monkeypatch):
    monkeypatch.setattr(settings, "INTERNAL_CRON_SECRET", "")
    resp = client.post("/api/v1/internal/publish-scheduled", headers={"x-internal-secret": "nimporte"})
    assert resp.status_code == 401

    monkeypatch.setattr(settings, "INTERNAL_CRON_SECRET", "test-cron-secret")
    resp = client.post("/api/v1/internal/publish-scheduled")
    assert resp.status_code == 401


def test_stale_processing_post_is_recovered(db, user, client):
    account = make_account(db, user)
    post = make_post(db, user, status="processing")
    stuck = make_target(db, post, account, status="processing")
    done = make_target(db, post, account, status="published")
    db.commit()
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE posts SET updated_at = :past WHERE id = :pid"),
            {"past": datetime.now(UTC) - timedelta(minutes=20), "pid": post.id},
        )

    resp = client.post(
        "/api/v1/internal/publish-scheduled",
        headers={"x-internal-secret": "test-cron-secret"},
    )
    assert resp.status_code == 200
    assert resp.json()["recovered_count"] == 1

    db.refresh(post)
    db.refresh(stuck)
    assert stuck.status == "failed"
    assert stuck.error_message == "Publication interrompue. Réessayez."
    assert post.status == "partially_failed"
    assert done.status == "published"


def test_double_publish_of_processing_post_returns_409(db, user, client, fake_dispatcher):
    account = make_account(db, user)
    post = make_post(db, user, status="processing")
    make_target(db, post, account, status="processing")

    resp = client.post(f"/api/v1/posts/{post.id}/publish")
    assert resp.status_code == 409
    assert resp.json()["detail"] == "Publication already in progress"
    assert fake_dispatcher == []


def test_publish_target_published_or_processing_returns_409(db, user, client, fake_dispatcher):
    account = make_account(db, user)
    post = make_post(db, user, status="draft")
    published = make_target(db, post, account, status="published")
    processing = make_target(db, post, account, status="processing")

    resp = client.post(f"/api/v1/posts/post-targets/{published.id}/publish")
    assert resp.status_code == 409
    resp = client.post(f"/api/v1/posts/post-targets/{processing.id}/publish")
    assert resp.status_code == 409
    assert fake_dispatcher == []


def test_publish_target_checks_ownership_before_action(db, user, client, fake_dispatcher):
    other = User(email=f"{uuid.uuid4().hex[:12]}@test.local")
    db.add(other)
    db.commit()
    db.refresh(other)
    other_account = make_account(db, other)
    other_post = make_post(db, other, status="draft")
    target = make_target(db, other_post, other_account, status="published")

    resp = client.post(f"/api/v1/posts/post-targets/{target.id}/publish")
    assert resp.status_code == 403
    assert fake_dispatcher == []
