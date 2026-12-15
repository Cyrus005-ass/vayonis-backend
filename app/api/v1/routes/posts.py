from fastapi import APIRouter, BackgroundTasks, Depends, File, HTTPException, UploadFile, status
from datetime import datetime, UTC, timedelta
from sqlalchemy.orm import Session

from app.core.database import SessionLocal, get_db
from app.core.deps import get_current_user
from app.models.media_asset import MediaAsset
from app.models.post import Post
from app.models.post_media import PostMedia
from app.models.post_target import PostTarget
from app.models.social_account import SocialAccount
from app.schemas.post import (
    PostCreate,
    PostMediaResponse,
    PostResponse,
    PostTargetCreate,
    PostTargetResponse,
    PostSchedule,
    PostUnschedule,
)
from app.services import publish_dispatcher, storage_service
from app.services.error_sanitizer import sanitize_error
from app.services.storage_service import StorageError

router = APIRouter(prefix="/posts", tags=["posts"])


def _final_status(targets: list[PostTarget]) -> str:
    published = sum(1 for t in targets if t.status == "published")
    if targets and published == len(targets):
        return "published"
    if published > 0:
        return "partially_failed"
    return "failed"


@router.get("", response_model=list[PostResponse])
def list_posts(
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[Post]:
    return db.query(Post).filter(Post.user_id == current_user.id).order_by(Post.created_at.desc()).all()

@router.post("", response_model=PostResponse, status_code=status.HTTP_201_CREATED)
def create_post(
    payload: PostCreate,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Post:
    post = Post(
        user_id=current_user.id,
        caption=payload.caption,
        content_type=payload.content_type,
        scheduled_at=payload.scheduled_at,
        status="draft",
    )
    db.add(post)
    db.commit()
    db.refresh(post)
    return post


# Media upload configuration
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
ALLOWED_VIDEO_TYPES = {"video/mp4", "video/quicktime"}
ALLOWED_TYPES = ALLOWED_IMAGE_TYPES | ALLOWED_VIDEO_TYPES
MAX_IMAGE_SIZE = 10 * 1024 * 1024  # 10 MB
MAX_VIDEO_SIZE = 300 * 1024 * 1024  # 300 MB


@router.post(
    "/{post_id}/media",
    response_model=PostMediaResponse,
    status_code=status.HTTP_201_CREATED,
)
def upload_media_to_post(
    post_id: str,
    file: UploadFile = File(...),
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PostMedia:
    post = (
        db.query(Post)
        .filter(Post.id == post_id, Post.user_id == current_user.id)
        .first()
    )
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    if post.status not in ("draft", "scheduled"):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Impossible d'ajouter un média : le post n'est plus modifiable.",
        )

    content_type = file.content_type or "application/octet-stream"
    if content_type not in ALLOWED_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Format de fichier non pris en charge. Types acceptés : JPEG, PNG, WebP, MP4, MOV.",
        )

    file.file.seek(0, 2)
    size_bytes = file.file.tell()
    file.file.seek(0)

    max_size = MAX_VIDEO_SIZE if content_type in ALLOWED_VIDEO_TYPES else MAX_IMAGE_SIZE
    if size_bytes > max_size:
        max_mb = max_size // (1024 * 1024)
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Fichier trop volumineux. Taille maximale : {max_mb} Mo.",
        )

    storage_key = storage_service.build_storage_key(current_user.id, file.filename or "upload")
    try:
        storage_service.upload_file(file.file, storage_key, content_type)
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Le stockage est momentanément indisponible",
        ) from exc

    asset = MediaAsset(
        user_id=current_user.id,
        filename=file.filename or storage_key.split("/")[-1],
        content_type=content_type,
        size_bytes=size_bytes,
        storage_key=storage_key,
    )
    db.add(asset)
    db.flush()

    sort_order = db.query(PostMedia).filter(PostMedia.post_id == post.id).count()
    post_media = PostMedia(
        post_id=post.id,
        media_asset_id=asset.id,
        sort_order=sort_order,
    )
    db.add(post_media)
    db.commit()
    db.refresh(post_media)
    return post_media


@router.post(
    "/{post_id}/targets",
    response_model=PostTargetResponse,
    status_code=status.HTTP_201_CREATED,
)
def add_post_target(
    post_id: str,
    payload: PostTargetCreate,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PostTarget:
    post = (
        db.query(Post)
        .filter(Post.id == post_id, Post.user_id == current_user.id)
        .first()
    )
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    social_account = (
        db.query(SocialAccount)
        .filter(
            SocialAccount.id == payload.social_account_id,
            SocialAccount.user_id == current_user.id,
        )
        .first()
    )
    if social_account is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Social account not found"
        )

    target = PostTarget(
        post_id=post.id,
        social_account_id=social_account.id,
        platform=social_account.platform,
    )
    db.add(target)
    db.commit()
    db.refresh(target)
    return target


def _validate_post_ready_for_schedule(db: Session, post: Post) -> str | None:
    """Validate that a post can be scheduled.
    Returns error message if not ready, None if ready."""
    if not post.caption or not post.caption.strip():
        if not db.query(PostMedia).filter(PostMedia.post_id == post.id).first():
            return "Le post doit avoir une légende ou au moins un média pour être programmé."
    targets = db.query(PostTarget).filter(PostTarget.post_id == post.id).all()
    if not targets:
        return "Le post doit avoir au moins une cible de publication."
    return None


@router.post(
    "/{post_id}/schedule",
    response_model=PostResponse,
)
def schedule_post(
    post_id: str,
    payload: PostSchedule,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Post:
    """Schedule a draft post for future publication."""
    post = (
        db.query(Post)
        .filter(Post.id == post_id, Post.user_id == current_user.id)
        .with_for_update()
        .first()
    )
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    if post.status != "draft":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Seul un brouillon peut être programmé.",
        )

    scheduled_at = payload.scheduled_at
    if scheduled_at.tzinfo is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="La date de programmation doit inclure un fuseau horaire.",
        )

    now = datetime.now(UTC)
    if scheduled_at <= now + timedelta(minutes=2):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="La date de programmation doit être dans le futur (marge de 2 minutes).",
        )

    error = _validate_post_ready_for_schedule(db, post)
    if error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=error,
        )

    post.scheduled_at = scheduled_at
    post.status = "scheduled"
    db.commit()
    db.refresh(post)
    return post


@router.post(
    "/{post_id}/unschedule",
    response_model=PostResponse,
)
def unschedule_post(
    post_id: str,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Post:
    """Unschedule a post, returning it to draft status."""
    post = (
        db.query(Post)
        .filter(Post.id == post_id, Post.user_id == current_user.id)
        .with_for_update()
        .first()
    )
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    if post.status != "scheduled":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Seul un post programmé peut être désactivé.",
        )

    post.scheduled_at = None
    post.status = "draft"
    db.commit()
    db.refresh(post)
    return post


@router.post(
    "/post-targets/{post_target_id}/publish",
    response_model=PostTargetResponse,
)
async def publish_post_target(
    post_target_id: str,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> PostTarget:
    target = (
        db.query(PostTarget)
        .filter(PostTarget.id == post_target_id)
        .with_for_update()
        .first()
    )
    if target is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="PostTarget not found")

    if target.post.user_id != current_user.id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Forbidden")

    if target.status == "published":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cible déjà publiée",
        )
    if target.status == "processing":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Publication déjà en cours pour cette cible",
        )

    post = target.post
    post.status = "processing"
    target.status = "processing"
    target.error_message = None
    db.commit()
    db.refresh(target)
    db.refresh(post)

    try:
        result = await publish_dispatcher.publish_target(db, target)
    except Exception as exc:
        db.rollback()
        fresh_target = (
            db.query(PostTarget).filter(PostTarget.id == post_target_id).first()
        )
        if fresh_target is not None:
            fresh_target.status = "failed"
            fresh_target.error_message = sanitize_error(str(exc))
            fresh_post = db.query(Post).filter(Post.id == fresh_target.post_id).first()
            if fresh_post is not None:
                all_targets = (
                    db.query(PostTarget).filter(PostTarget.post_id == fresh_post.id).all()
                )
                fresh_post.status = _final_status(all_targets)
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=sanitize_error(str(exc)),
        ) from exc

    db.refresh(result)
    all_targets = db.query(PostTarget).filter(PostTarget.post_id == post.id).all()
    post.status = _final_status(all_targets)
    db.commit()
    db.refresh(result)
    return result


@router.get("/{post_id}")
def get_post(
    post_id: str,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict:
    """Fetch a post and its targets - used by the frontend to poll for the
    final publish result after a background publish was kicked off."""
    post = (
        db.query(Post)
        .filter(Post.id == post_id, Post.user_id == current_user.id)
        .first()
    )
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    targets = db.query(PostTarget).filter(PostTarget.post_id == post.id).all()

    return {
        "id": str(post.id),
        "caption": post.caption,
        "content_type": post.content_type,
        "scheduled_at": post.scheduled_at,
        "status": post.status,
        "created_at": post.created_at,
        "updated_at": post.updated_at,
        "targets": [
            {
                "id": str(t.id),
                "post_id": str(t.post_id),
                "social_account_id": str(t.social_account_id),
                "platform": t.platform,
                "status": t.status,
                "external_post_id": t.external_post_id,
                "error_message": t.error_message,
                "published_at": t.published_at,
                "created_at": t.created_at,
                "updated_at": t.updated_at,
            }
            for t in targets
        ],
    }


@router.post(
    "/{post_id}/publish",
    response_model=list[PostTargetResponse],
)
async def publish_post(
    post_id: str,
    background_tasks: BackgroundTasks,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
) -> list[PostTarget]:
    """Kick off publishing a post to ALL of its targets in the background.

    Publishing a video/Reel can take 1-3 minutes (Meta processes it
    asynchronously), which is longer than most hosting platforms' HTTP
    request timeout (Render's free tier included). Instead of holding the
    request open the whole time - which gets silently killed mid-flight
    with no error ever reaching the client - this endpoint marks every
    target as "processing" and returns immediately. The actual publishing
    runs as a FastAPI background task, which keeps running after the
    response is sent (untied from the client's connection).

    The frontend polls GET /posts/{post_id} to see the final status.
    """
    post = (
        db.query(Post)
        .filter(Post.id == post_id, Post.user_id == current_user.id)
        .with_for_update()
        .first()
    )
    if post is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Post not found")

    if post.status == "processing":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Publication already in progress",
        )

    targets = db.query(PostTarget).filter(PostTarget.post_id == post.id).all()
    if not targets:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Post has no targets to publish to",
        )

    pending_targets = [target for target in targets if target.status != "published"]
    if not pending_targets:
        post.status = _final_status(targets)
        db.commit()
        for target in targets:
            db.refresh(target)
        return list(targets)

    for target in pending_targets:
        target.status = "processing"
        target.error_message = None
    post.status = "processing"
    db.commit()
    for target in targets:
        db.refresh(target)

    target_ids = [target.id for target in pending_targets]
    post_id_value = post.id

    async def _publish_all() -> None:
        # IMPORTANT: the `db` session injected into this request is closed
        # by FastAPI as soon as the HTTP response is sent - background
        # tasks run AFTER that point. Reusing it here silently no-ops every
        # commit, which is exactly why targets used to get stuck on
        # "processing" forever with no visible error. A background task
        # that touches the database must open its own session.
        task_db = SessionLocal()
        try:
            task_targets = (
                task_db.query(PostTarget).filter(PostTarget.id.in_(target_ids)).all()
            )

            async def _publish_one(target: PostTarget) -> PostTarget:
                if target.status == "published":
                    return target
                try:
                    return await publish_dispatcher.publish_target(task_db, target)
                except Exception as exc:  # noqa: BLE001
                    print(f"[publish_post background task] target {target.id} failed: {exc}")
                    target.status = "failed"
                    target.error_message = sanitize_error(str(exc))
                    task_db.commit()
                    task_db.refresh(target)
                    return target

            # Traitement séquentiel : une seule session dédiée, jamais
            # partagée entre plusieurs coroutines (les sessions SQLAlchemy
            # ne sont pas thread-safe et les commits s'entrecroiseraient).
            for target in task_targets:
                await _publish_one(target)

            task_post = task_db.query(Post).filter(Post.id == post_id_value).first()
            if task_post is not None:
                all_targets = (
                    task_db.query(PostTarget).filter(PostTarget.post_id == task_post.id).all()
                )
                task_post.status = _final_status(all_targets)
                task_db.commit()
        except Exception as exc:  # noqa: BLE001
            # Catch-all so a bug here never leaves targets silently stuck -
            # at minimum this shows up in Render's logs.
            print(f"[publish_post background task] unexpected failure: {exc}")
        finally:
            task_db.close()

    background_tasks.add_task(_publish_all)

    return list(targets)