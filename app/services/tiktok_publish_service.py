"""TikTok content publishing service.

With the video.upload scope (no Direct Post audit) a video is only dropped
into the user's TikTok inbox as a draft: they open the TikTok app to
finish and publish it. Text-only or image posts are not supported.

FILE_UPLOAD is used instead of PULL_FROM_URL: PULL_FROM_URL needs the
video URL to be on a domain verified in the TikTok portal, and our media
lives on Cloudflare R2, not on app.vayonis.site. We download the video
from our own presigned URL and send the bytes to TikTok.
"""

import asyncio
import uuid
from datetime import UTC, datetime

import httpx
from sqlalchemy.orm import Session, joinedload

from app.core.config import settings
from app.models.post_target import PostTarget
from app.services import storage_service, tiktok_oauth_service
from app.services.error_sanitizer import sanitize_error

TIKTOK_API_URL = "https://open.tiktokapis.com/v2"

VIDEO_URL_TTL_SECONDS = 1800

# Single-chunk upload: TikTok accepts one chunk up to 64 MB. Larger files
# need chunked upload, which is not implemented yet.
MAX_SINGLE_CHUNK_BYTES = 64 * 1024 * 1024

STATUS_POLL_INTERVAL_SECONDS = 5
STATUS_POLL_MAX_ATTEMPTS = 36  # ~3 minutes

_PROCESSING_STATUSES = {"PROCESSING_UPLOAD", "PROCESSING_DOWNLOAD"}
_SUCCESS_STATUSES = {"SEND_TO_USER_INBOX", "PUBLISH_COMPLETE"}


class TikTokPublishError(Exception):
    pass


def _is_video(content_type: str) -> bool:
    return content_type.startswith("video/")


async def _download_video_bytes(client: httpx.AsyncClient, asset) -> bytes:
    media_url = storage_service.generate_presigned_url(
        asset.storage_key, expires_in=VIDEO_URL_TTL_SECONDS
    )
    response = await client.get(media_url)
    if response.status_code >= 400:
        raise TikTokPublishError(f"Téléchargement de la vidéo impossible : {response.text}")
    return response.content


async def _init_upload(
    client: httpx.AsyncClient, access_token: str, video_size: int
) -> tuple[str, str]:
    """Start a draft (inbox) upload. Returns (publish_id, upload_url)."""
    response = await client.post(
        f"{TIKTOK_API_URL}/post/publish/inbox/video/init/",
        json={
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": video_size,
                "chunk_size": video_size,
                "total_chunk_count": 1,
            }
        },
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
        },
    )
    if response.status_code >= 400:
        raise TikTokPublishError(f"Initialisation de l'envoi TikTok refusée : {response.text}")

    data = response.json()
    error = data.get("error", {})
    if error.get("code") not in (None, "ok"):
        raise TikTokPublishError(f"TikTok a refusé l'envoi : {error.get('message') or error}")

    publish_id = data.get("data", {}).get("publish_id")
    upload_url = data.get("data", {}).get("upload_url")
    if not publish_id or not upload_url:
        raise TikTokPublishError(f"Réponse TikTok inattendue : {data}")
    return publish_id, upload_url


async def _upload_video_bytes(
    client: httpx.AsyncClient, upload_url: str, video_bytes: bytes, content_type: str
) -> None:
    size = len(video_bytes)
    response = await client.put(
        upload_url,
        content=video_bytes,
        headers={
            "Content-Range": f"bytes 0-{size - 1}/{size}",
            "Content-Type": content_type,
        },
    )
    if response.status_code >= 400:
        raise TikTokPublishError(f"Envoi de la vidéo à TikTok échoué : {response.text}")


async def _wait_for_publish_status(
    client: httpx.AsyncClient, access_token: str, publish_id: str
) -> None:
    for _ in range(STATUS_POLL_MAX_ATTEMPTS):
        response = await client.post(
            f"{TIKTOK_API_URL}/post/publish/status/fetch/",
            json={"publish_id": publish_id},
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json; charset=UTF-8",
            },
        )
        if response.status_code >= 400:
            raise TikTokPublishError(f"Lecture du statut TikTok impossible : {response.text}")

        data = response.json().get("data", {})
        tiktok_status = data.get("status")

        if tiktok_status in _SUCCESS_STATUSES:
            return
        if tiktok_status == "FAILED":
            raise TikTokPublishError(
                f"TikTok n'a pas pu traiter la vidéo : {data.get('fail_reason', 'raison inconnue')}"
            )
        if tiktok_status not in _PROCESSING_STATUSES:
            return

        await asyncio.sleep(STATUS_POLL_INTERVAL_SECONDS)

    raise TikTokPublishError("Délai dépassé pendant le traitement de la vidéo par TikTok")


async def publish_post_target(
    db: Session,
    post_target_id: uuid.UUID,
    client: httpx.AsyncClient | None = None,
) -> PostTarget:
    if not settings.ENABLE_TIKTOK:
        raise TikTokPublishError("La publication TikTok n'est pas encore disponible")

    post_target = (
        db.query(PostTarget)
        .options(joinedload(PostTarget.post), joinedload(PostTarget.social_account))
        .filter(PostTarget.id == post_target_id)
        .first()
    )
    if post_target is None:
        raise TikTokPublishError(f"PostTarget {post_target_id} not found")

    post = post_target.post
    social_account = post_target.social_account
    media_items = sorted(post.media_items, key=lambda item: item.sort_order)

    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(timeout=120.0)

    try:
        if not media_items:
            raise TikTokPublishError(
                "TikTok exige une vidéo : les publications sans vidéo ne sont pas prises en charge"
            )
        if len(media_items) > 1:
            raise TikTokPublishError("TikTok n'accepte qu'une seule vidéo par publication")

        asset = media_items[0].media_asset
        if not _is_video(asset.content_type):
            raise TikTokPublishError("TikTok n'accepte que des vidéos, pas des images")

        access_token = await tiktok_oauth_service.ensure_fresh_token(db, social_account, client)

        video_bytes = await _download_video_bytes(client, asset)
        if len(video_bytes) > MAX_SINGLE_CHUNK_BYTES:
            raise TikTokPublishError("Vidéo trop lourde pour TikTok pour l'instant (maximum 64 Mo)")

        publish_id, upload_url = await _init_upload(client, access_token, len(video_bytes))
        await _upload_video_bytes(client, upload_url, video_bytes, asset.content_type)
        await _wait_for_publish_status(client, access_token, publish_id)

        post_target.status = "published"
        post_target.external_post_id = publish_id
        post_target.error_message = None
        post_target.published_at = datetime.now(UTC)

    except (TikTokPublishError, tiktok_oauth_service.TikTokOAuthError) as exc:
        post_target.status = "failed"
        post_target.error_message = sanitize_error(str(exc))
    except httpx.HTTPError as exc:
        post_target.status = "failed"
        post_target.error_message = f"Erreur réseau pendant la publication : {sanitize_error(str(exc))}"
    finally:
        if owns_client:
            await client.aclose()

    db.commit()
    db.refresh(post_target)
    return post_target