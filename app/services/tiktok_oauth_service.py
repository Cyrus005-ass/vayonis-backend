"""TikTok OAuth service.

TikTok's OAuth 2.0 flow calls the app identifier "client_key" (not
"client_id"). Access tokens only live ~24h (refresh tokens ~365 days), so
the refresh token is stored and ensure_fresh_token() renews the access
token on demand - there is no background worker running in production.
"""

import asyncio
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import decrypt_token, encrypt_token
from app.models.social_account import SocialAccount
from app.models.user import User

TIKTOK_AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
TIKTOK_TOKEN_URL = "https://open.tiktokapis.com/v2/oauth/token/"
TIKTOK_USERINFO_URL = "https://open.tiktokapis.com/v2/user/info/"

# Must match the scopes added to the app in the TikTok developer portal.
# video.upload = draft in the user's TikTok inbox. video.publish (direct
# post) is NOT added to the app and requires a separate TikTok audit.
TIKTOK_SCOPES = ["user.info.basic", "video.upload"]

# Renew the access token when it expires in less than this.
_REFRESH_MARGIN = timedelta(minutes=10)

_oauth_states: dict[str, uuid.UUID] = {}
_recent_results: dict[str, tuple[datetime, list[uuid.UUID]]] = {}
_STATE_RESULT_TTL = timedelta(seconds=60)


class TikTokOAuthError(Exception):
    pass


def _get_cached_result(state: str) -> list[uuid.UUID] | None:
    """Absorbs the duplicate OAuth callback a browser can fire (same
    mechanism as in instagram_oauth_service.py)."""
    entry = _recent_results.get(state)
    if entry is None:
        return None
    timestamp, account_ids = entry
    if datetime.now(UTC) - timestamp > _STATE_RESULT_TTL:
        _recent_results.pop(state, None)
        return None
    return account_ids


def _store_result(state: str, account_ids: list[uuid.UUID]) -> None:
    _recent_results[state] = (datetime.now(UTC), account_ids)
    now = datetime.now(UTC)
    for s in [s for s, (ts, _) in _recent_results.items() if now - ts > _STATE_RESULT_TTL]:
        _recent_results.pop(s, None)


def build_connect_url(user: User) -> str:
    if not settings.ENABLE_TIKTOK:
        raise TikTokOAuthError("L'intégration TikTok n'est pas activée")

    if not settings.TIKTOK_CLIENT_KEY or not settings.TIKTOK_CLIENT_SECRET:
        raise TikTokOAuthError("La configuration TikTok est incomplète")

    state = secrets.token_urlsafe(32)
    _oauth_states[state] = user.id
    params = {
        "client_key": settings.TIKTOK_CLIENT_KEY,
        "redirect_uri": settings.TIKTOK_REDIRECT_URI,
        "response_type": "code",
        "scope": ",".join(TIKTOK_SCOPES),
        "state": state,
    }
    return f"{TIKTOK_AUTH_URL}?{urlencode(params)}"


def _resolve_user_from_state(state: str) -> uuid.UUID:
    user_id = _oauth_states.pop(state, None)
    if user_id is None:
        raise TikTokOAuthError("État OAuth TikTok invalide ou expiré")
    return user_id


def _check_token_response(data: dict) -> dict:
    if "access_token" not in data:
        detail = data.get("error_description") or data.get("error") or data
        raise TikTokOAuthError(f"Réponse TikTok inattendue : {detail}")
    return data


async def _exchange_code_for_token(client: httpx.AsyncClient, code: str) -> dict:
    response = await client.post(
        TIKTOK_TOKEN_URL,
        data={
            "client_key": settings.TIKTOK_CLIENT_KEY,
            "client_secret": settings.TIKTOK_CLIENT_SECRET,
            "code": code,
            "grant_type": "authorization_code",
            "redirect_uri": settings.TIKTOK_REDIRECT_URI,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    response.raise_for_status()
    return _check_token_response(response.json())


async def _refresh_access_token(client: httpx.AsyncClient, refresh_token: str) -> dict:
    response = await client.post(
        TIKTOK_TOKEN_URL,
        data={
            "client_key": settings.TIKTOK_CLIENT_KEY,
            "client_secret": settings.TIKTOK_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    response.raise_for_status()
    return _check_token_response(response.json())


async def _fetch_tiktok_profile(client: httpx.AsyncClient, access_token: str) -> dict:
    response = await client.get(
        TIKTOK_USERINFO_URL,
        params={"fields": "open_id,display_name"},
        headers={"Authorization": f"Bearer {access_token}"},
    )
    response.raise_for_status()
    user = response.json().get("data", {}).get("user")
    if not user:
        raise TikTokOAuthError("Impossible de lire le profil TikTok")
    return user


def _upsert_social_account(
    db: Session,
    user_id: uuid.UUID,
    external_id: str,
    display_name: str,
    access_token: str,
    refresh_token: str | None,
    expires_at: datetime | None,
    metadata: dict | None = None,
) -> SocialAccount:
    account = (
        db.query(SocialAccount)
        .filter(
            SocialAccount.user_id == user_id,
            SocialAccount.platform == "tiktok",
            SocialAccount.external_id == external_id,
        )
        .first()
    )
    encrypted_access = encrypt_token(access_token)
    encrypted_refresh = encrypt_token(refresh_token) if refresh_token else None

    if account:
        account.display_name = display_name
        account.access_token_encrypted = encrypted_access
        account.refresh_token_encrypted = encrypted_refresh
        account.token_expires_at = expires_at
        account.metadata_json = metadata
    else:
        account = SocialAccount(
            user_id=user_id,
            platform="tiktok",
            external_id=external_id,
            display_name=display_name,
            access_token_encrypted=encrypted_access,
            refresh_token_encrypted=encrypted_refresh,
            token_expires_at=expires_at,
            metadata_json=metadata,
        )
        db.add(account)
    db.commit()
    db.refresh(account)
    return account


async def handle_callback(
    db: Session,
    code: str,
    state: str,
    client: httpx.AsyncClient | None = None,
) -> list[SocialAccount]:
    cached_ids = _get_cached_result(state)
    if cached_ids is not None:
        accounts = db.query(SocialAccount).filter(SocialAccount.id.in_(cached_ids)).all()
        if accounts:
            return accounts

    user_id = _resolve_user_from_state(state)
    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(timeout=30.0)

    try:
        token_data = await _exchange_code_for_token(client, code)
        access_token = token_data["access_token"]
        expires_at = datetime.now(UTC) + timedelta(seconds=token_data.get("expires_in", 86400))

        profile = await _fetch_tiktok_profile(client, access_token)

        account = _upsert_social_account(
            db=db,
            user_id=user_id,
            external_id=profile["open_id"],
            display_name=profile.get("display_name") or profile["open_id"],
            access_token=access_token,
            refresh_token=token_data.get("refresh_token"),
            expires_at=expires_at,
            metadata={"open_id": profile["open_id"]},
        )

        _store_result(state, [account.id])
        return [account]
    finally:
        if owns_client:
            await client.aclose()


async def ensure_fresh_token(
    db: Session,
    account: SocialAccount,
    client: httpx.AsyncClient,
    force: bool = False,
) -> str:
    """Return a valid access token, renewing it first if it is about to expire."""
    still_valid = (
        account.token_expires_at is not None
        and account.token_expires_at - datetime.now(UTC) > _REFRESH_MARGIN
    )
    if still_valid and not force:
        return decrypt_token(account.access_token_encrypted)

    if not account.refresh_token_encrypted:
        raise TikTokOAuthError("Session TikTok expirée : reconnecte ton compte TikTok")

    try:
        data = await _refresh_access_token(client, decrypt_token(account.refresh_token_encrypted))
    except httpx.HTTPError as exc:
        raise TikTokOAuthError("Session TikTok expirée : reconnecte ton compte TikTok") from exc

    account.access_token_encrypted = encrypt_token(data["access_token"])
    if data.get("refresh_token"):
        account.refresh_token_encrypted = encrypt_token(data["refresh_token"])
    account.token_expires_at = datetime.now(UTC) + timedelta(seconds=data.get("expires_in", 86400))
    db.commit()
    db.refresh(account)
    return data["access_token"]


def refresh_account_token(db: Session, account: SocialAccount) -> SocialAccount:
    """Sync entry point for the periodic token-refresh job (same signature
    as the other platforms)."""

    async def _run() -> None:
        async with httpx.AsyncClient(timeout=30.0) as client:
            await ensure_fresh_token(db, account, client, force=True)

    asyncio.run(_run())
    return account