"""Shared company-scoped pending-material selection for the owner inbox."""
from sqlalchemy import func, select

from app.content.review import REVIEW_KINDS
from app.models.domain import Artifact, ArtifactStatus
from app.seo.publishing import factory_article_filter


def pending_review_filters(product_id, *, kinds=REVIEW_KINDS):
    """Only materials the owner can review, not automatic SEO checks or drafts."""
    return (
        Artifact.product_id == product_id,
        Artifact.kind.in_(kinds),
        Artifact.status == ArtifactStatus.AWAITING_APPROVAL,
        ~factory_article_filter(),
    )


def pending_review_count(db, product_id):
    return int(db.scalar(select(func.count(Artifact.id)).where(
        *pending_review_filters(product_id),
    )) or 0)
