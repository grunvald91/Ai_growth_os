"""Tenant-scoped, owner-controlled visibility of previously published SEO articles.

Hiding a page removes it from the read-only blog feed and sitemap without
deleting its URL record. Restoring keeps the original permalink and does not
start the SEO worker or spend model credits.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.domain import Artifact, ArtifactStatus, Product, Publication
from app.seo.activation import is_enabled

CHANNEL = "own_site"
VISIBLE = "published"
HIDDEN = "unpublished"


class VisibilityError(ValueError):
    pass


def _visibility_rows(db, product_id, article_id, *, lock=False):
    article_query = select(Artifact).where(Artifact.id == article_id,
        Artifact.product_id == product_id, Artifact.kind == "article")
    publication_query = select(Publication).where(Publication.artifact_id == article_id,
        Publication.product_id == product_id, Publication.channel == CHANNEL)
    if lock:
        article_query = article_query.with_for_update()
        publication_query = publication_query.with_for_update()
    row = db.scalar(article_query.execution_options(populate_existing=True))
    records = list(db.scalars(publication_query.execution_options(populate_existing=True)))
    if row is None or not records:
        raise LookupError("Опубликованная статья не найдена")
    if len(records) != 1 or records[0].status not in (VISIBLE, HIDDEN):
        raise VisibilityError("Неоднозначное состояние публикации")
    publication = records[0]
    expected_status = ArtifactStatus.PUBLISHED if publication.status == VISIBLE else ArtifactStatus.APPROVED
    if row.status != expected_status:
        raise VisibilityError("Состояние статьи и публикации расходится")
    return row, publication


def _revision(row, publication):
    def utc(stamp):
        return (stamp.replace(tzinfo=timezone.utc) if stamp.tzinfo is None else stamp.astimezone(timezone.utc)).isoformat()
    return {"article_updated": utc(row.updated_at), "publication_updated": utc(publication.updated_at),
            "publication_id": str(publication.id), "status": publication.status,
            "path": publication.external_reference}


def inspect_article_visibility(db: Session, *, product_id: UUID, article_id: UUID):
    row, publication = _visibility_rows(db, product_id, article_id)
    return {"article_id": str(row.id), "title": row.title, "revision": _revision(row, publication)}


def change_article_visibility(db: Session, *, product_id: UUID,
                              article_id: UUID, action: str,
                              actor: str, expected_revision: dict | None = None) -> bool:
    """Return True on a state change, False for an idempotent repeat.

    The same company row serializes visibility changes and SEO producers.
    A hidden article remains in the database and can be restored at the
    original public URL; unrelated companies and channels are untouched.
    """
    product = db.scalar(select(Product.id).where(
        Product.id == product_id).with_for_update())
    if product is None:
        raise LookupError("Компания не найдена")
    if action not in ("hide", "restore"):
        raise VisibilityError("Неизвестное действие")
    row, publication = _visibility_rows(db, product_id, article_id, lock=True)
    if expected_revision is not None and _revision(row, publication) != expected_revision:
        raise VisibilityError("Состояние изменилось. Откройте статью заново.")
    if action == "restore" and not is_enabled(db, product_id):
        raise VisibilityError("SEO-завод выключен. Включите его перед возвращением статьи.")
    target = HIDDEN if action == "hide" else VISIBLE
    if publication.status == target:
        return False
    if target == VISIBLE:
        from app.seo.publishing import duplicate_page_problems
        from app.workflows.article_contracts import ArticleArtifact
        # Legacy articles may predate the current ArticleArtifact schema.
        # With no other public article in this company there is nothing to
        # compare; preserve the existing restore contract. If a competitor
        # exists, require a valid article rather than bypassing duplicate checks.
        competing = db.scalar(select(Publication.id).join(
            Artifact, Publication.artifact_id == Artifact.id).where(
            Publication.product_id == product_id, Artifact.product_id == product_id,
            Publication.channel == CHANNEL, Publication.status == VISIBLE,
            Artifact.kind == "article", Artifact.id != row.id).limit(1))
        if competing is not None:
            try:
                article = ArticleArtifact.model_validate_json(row.content)
            except (ValueError, TypeError) as exc:
                raise VisibilityError("Не удалось проверить сохранённую статью на дубли") from exc
            if duplicate_page_problems(db, row, article):
                raise VisibilityError("У компании уже опубликована статья с этим запросом или текстом")
        # Never overwrite another page at the retained URL.
        if not publication.external_reference or db.scalar(select(Publication.id).where(
                Publication.product_id == product_id, Publication.channel == CHANNEL,
                Publication.status == VISIBLE, Publication.id != publication.id,
                Publication.external_reference == publication.external_reference).limit(1)) is not None:
            raise VisibilityError("Исходный адрес статьи недоступен")
    publication.status = target
    row.status = ArtifactStatus.APPROVED if target == HIDDEN else ArtifactStatus.PUBLISHED
    db.add(Artifact(
        product_id=product_id, task_id=row.task_id, kind="seo_visibility_event",
        title="SEO: статья скрыта" if target == HIDDEN else "SEO: статья возвращена",
        content=json.dumps({
            "article_id": str(article_id), "action": action,
            "actor": actor[:200], "at": datetime.now(timezone.utc).isoformat(),
        }, ensure_ascii=False),
    ))
    db.commit()
    return True
