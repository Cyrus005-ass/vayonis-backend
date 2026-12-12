from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.deps import get_current_user
from app.core.database import get_db
from app.models.post import Post

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("")
def get_analytics(current_user=Depends(get_current_user), db: Session = Depends(get_db)) -> dict:
    posts = db.query(Post).filter(Post.user_id == current_user.id).all()
    total = len(posts)
    published = sum(1 for p in posts if p.status == "published")
    scheduled = sum(1 for p in posts if p.status == "scheduled")
    failed = sum(1 for p in posts if p.status == "failed")
    return {
        "total_posts": total,
        "published": published,
        "scheduled": scheduled,
        "failed": failed,
    }