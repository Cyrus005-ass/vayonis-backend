"""Endpoint interne de publication des posts programmés.

Appelé toutes les 5-10 minutes par un cron externe (cron-job.org).
Les posts échus sont d'abord « réservés » (statut "processing") dans une
transaction, puis publiés en tâche de fond avec une session dédiée : deux
appels qui se chevauchent ne publient donc jamais deux fois le même post.
"""

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal, get_db
from app.models.post import Post
from app.models.post_target import PostTarget
from app.services import publish_dispatcher
from app.services.error_sanitizer import sanitize_error

router = APIRouter(prefix="/internal", tags=["internal"])

# Un post resté en "processing" plus longtemps a été interrompu
# (serveur redémarré, par exemple) : on le marque en échec.
STALE_AFTER = timedelta(minutes=15)


def verify_cron_secret(x_internal_secret: str = Header(default="")) -> None:
    expected = settings.INTERNAL_CRON_SECRET
    if not expected or not secrets.compare_digest(
        x_internal_secret.encode(), expected.encode()
    ):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid secret")


def _final_status(targets: list[PostTarget]) -> str:
    published = sum(1 for t in targets if t.status == "published")
    if targets and published == len(targets):
        return "published"
    if published > 0:
        return "partially_failed"
    return "failed"


async def _publish_claimed(post_ids: list) -> None:
    db = SessionLocal()
    try:
        for post_id in post_ids:
            post = db.query(Post).filter(Post.id == post_id).first()
            if post is None:
                continue
            targets = db.query(PostTarget).filter(PostTarget.post_id == post.id).all()
            for target in targets:
                if target.status == "published":
                    continue  # ne jamais republier une cible déjà publiée
                try:
                    await publish_dispatcher.publish_target(db, target)
                except Exception as exc:  # noqa: BLE001
                    db.rollback()
                    target.status = "failed"
                    target.error_message = sanitize_error(str(exc))
                    db.commit()
            post.status = _final_status(targets)
            db.commit()
    except Exception as exc:  # noqa: BLE001
        print(f"[publish-scheduled] unexpected failure: {exc}")
    finally:
        db.close()


@router.post("/publish-scheduled")
def publish_scheduled_posts(
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    _: None = Depends(verify_cron_secret),
) -> dict:
    now = datetime.now(UTC)

    # 1. Posts interrompus en cours de publication : on les remet en échec
    stale_posts = (
        db.query(Post)
        .filter(Post.status == "processing", Post.updated_at <= now - STALE_AFTER)
        .all()
    )
    for post in stale_posts:
        targets = db.query(PostTarget).filter(PostTarget.post_id == post.id).all()
        for target in targets:
            if target.status == "processing":
                target.status = "failed"
                target.error_message = "Publication interrompue. Réessayez."
        post.status = _final_status(targets)
    db.commit()

    # 2. Réserver les posts échus (verrou : un autre appel ne peut pas les prendre)
    due_posts = (
        db.query(Post)
        .filter(Post.status == "scheduled", Post.scheduled_at <= now)
        .with_for_update(skip_locked=True)
        .all()
    )
    post_ids = []
    for post in due_posts:
        has_targets = (
            db.query(PostTarget.id).filter(PostTarget.post_id == post.id).first() is not None
        )
        if not has_targets:
            continue
        post.status = "processing"
        post_ids.append(post.id)
    db.commit()

    # 3. Publier en tâche de fond : la réponse au cron revient tout de suite
    if post_ids:
        background_tasks.add_task(_publish_claimed, post_ids)

    return {
        "claimed_count": len(post_ids),
        "recovered_count": len(stale_posts),
        "post_ids": [str(i) for i in post_ids],
    }
