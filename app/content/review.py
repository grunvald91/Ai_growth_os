"""Owner decisions on ready materials, shared by the Studio pages and the dispatcher.

One implementation means the dispatcher cannot approve anything the page would refuse.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.content.render import asset_path
from app.content.telegram_publishing import validate_telegram_text
from app.models.domain import Approval, Artifact, ArtifactStatus, Product, Task, TaskStatus

REVIEW_KINDS = ("channel_text", "creative_brief", "article", "video_script", "video_render")


class ReviewError(Exception):
    """A refusal with an HTTP-like status and a message the owner can read."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def material_data(row: Artifact) -> dict:
    try:
        value = json.loads(row.content)
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}


def needs_fact_check(row: Artifact) -> bool:
    return bool(material_data(row).get("fact_check_required"))


def approve_material(db: Session, products_root: Path, product_id: UUID, artifact_id: UUID, *,
                     facts_confirmed: bool = False, actor: str = "local-owner",
                     image_confirmed: bool = False,
                     expected_image_sha256: str | None = None,
                     expected_post_sha256: str | None = None,
                     action_type: str = "studio:approve_material",
                     via: str = "studio") -> Artifact:
    """Approve once and record the owner's decision in the same transaction.

    A repeated approval is a read, never another history event. Publication
    approvals are separate records with separate rules and statuses.
    """
    db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    row = db.scalar(select(Artifact).where(
        Artifact.id == artifact_id, Artifact.product_id == product_id, Artifact.kind.in_(REVIEW_KINDS),
    ).with_for_update().execution_options(populate_existing=True))
    if row is None:
        raise ReviewError(404, "Материал не найден")
    from app.seo.publishing import is_factory_article
    if is_factory_article(db, row):
        raise ReviewError(409, "Статьи SEO-завода выходят автоматически после проверки качества")
    if row.status == ArtifactStatus.APPROVED:
        return row
    if row.status != ArtifactStatus.AWAITING_APPROVAL:
        raise ReviewError(409, "Согласовать эту версию уже нельзя")
    if needs_fact_check(row) and not facts_confirmed:
        raise ReviewError(422, "Сначала проверьте числа, цены и результаты в полном просмотре материала")
    if row.kind == "video_render":
        metadata = material_data(row)
        try:
            script_id = UUID(str(metadata["script_id"]))
            video_file = asset_path(products_root, product_id, script_id, "video.mp4")
        except (ValueError, KeyError, TypeError):
            raise ReviewError(409, "У видео нет корректных исходных данных") from None
        if not video_file.is_file():
            raise ReviewError(409, "Видеофайл ещё не создан или недоступен")
    if row.kind == "channel_text":
        source = material_data(row)
        if not source.get("body"):
            raise ReviewError(409, "Текст материала отсутствует")
        if source.get("channel") == "telegram":
            try:
                validate_telegram_text(source["body"])
            except ValueError as exc:
                raise ReviewError(422, str(exc)) from None
        pending = db.scalar(select(Task.id).where(
            Task.product_id == product_id, Task.assigned_agent == "content_editor",
            Task.title == "EDIT: " + str(row.id), Task.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING]),
        ).limit(1))
        if pending:
            raise ReviewError(409, "Доработка ещё выполняется — подтвердите новую версию")
        if source.get("channel") == "vk" and source.get("image_model", "none") != "none":
            from app.content.vk_image_critic import (
                _post_digest, verified_vk_image_approval,
            )
            from app.content.brand_story_pipeline import verified_gallery_image
            from app.services.artifacts import ArtifactService
            import hashlib
            try:
                image_id = UUID(str(source["image_artifact_id"]))
                image = db.scalar(select(Artifact).where(
                    Artifact.id == image_id,
                    Artifact.product_id == product_id,
                    Artifact.task_id == row.task_id,
                    Artifact.kind == "generated_image",
                ))
                if image is None:
                    raise LookupError("Image missing")
                valid = verified_vk_image_approval(db, row, image)
                # A form opened on the older picture may not approve a newer
                # critic-approved picture merely because the URL is the same.
                if image_confirmed and (
                    source.get("image_sha256") != expected_image_sha256 or
                    _post_digest(source) != expected_post_sha256
                ):
                    raise ValueError("Stale visual approval form")
                if not valid:
                    if (not image_confirmed or
                            source.get("image_state") not in {"blocked", "review_unavailable"} or
                            source.get("image_review_state") not in {"blocked", "unavailable"}):
                        raise ValueError("Image requires owner choice or new image")
                    if (source.get("image_sha256") != expected_image_sha256 or
                            _post_digest(source) != expected_post_sha256):
                        raise ValueError("Image or text changed while owner was reviewing")
                path = verified_gallery_image(db, products_root, product_id, row.task_id, image)
                if hashlib.sha256(path.read_bytes()).hexdigest() != source.get("image_sha256"):
                    raise ValueError("Image hash mismatch")
                if not valid:
                    critic_state = source["image_state"]
                    decision = ArtifactService(db).create(
                        product_id=product_id, task_id=row.task_id,
                        kind="vk_image_owner_approval", title="Решение владельца о картинке VK",
                        content=json.dumps({
                            "decision": "approved",
                            "post_artifact_id": str(row.id),
                            "image_artifact_id": str(image.id),
                            "image_sha256": source["image_sha256"],
                            "post_sha256": _post_digest(source),
                            "critic_state_before_override": critic_state,
                            "critic_artifact_id": source.get("image_review_artifact_id"),
                            "actor": actor[:200],
                        }, ensure_ascii=False),
                        status="draft",
                    )
                    source["image_review_state"] = "owner_approved"
                    source["image_state"] = "ready"
                    source["image_owner_approval_artifact_id"] = str(decision.id)
                    row.content = json.dumps(source, ensure_ascii=False)
                    db.flush()
                    if not verified_vk_image_approval(db, row, image):
                        raise ValueError("Owner decision could not be verified")
                    action_type = "studio:approve_vk_owner_image"
            except (KeyError, ValueError, TypeError, LookupError, OSError):
                db.rollback()
                raise ReviewError(
                    409, "Изображение не согласовано: выберите сохранённую картинку "
                         "в полном просмотре или создайте новую."
                ) from None
    row.status = ArtifactStatus.APPROVED
    row.version += 1
    db.add(Approval(
        product_id=product_id, artifact_id=row.id,
        action_type=action_type[:100], risk_level="YELLOW",
        status="approved", requested_by=actor[:200], decided_by=actor[:200],
        decided_at=datetime.now(timezone.utc), reason=f"via={via}"[:400],
    ))
    db.commit()
    return row


def schedule_owner_post(db: Session, product_id: UUID, post_id: UUID, connection_id: UUID, when, *, commit=True):
    """Schedule an approved Telegram post. If it belongs to a slot of the active plan at exactly this time,
    the slot is linked to the publication, as on the channels page. Raises ValueError / LookupError with a
    message the owner can read."""
    from app.api.content_studio import latest_plan, parse_dt  # local: that module imports the whole Studio
    from app.content.telegram_publishing import schedule_post
    post = db.get(Artifact, post_id)
    if post is None or post.product_id != product_id:
        raise LookupError("Пост другой компании")
    plan_id, slot_id = None, None
    plan_row, plan = latest_plan(db, product_id)
    if plan_row and plan and plan.get("approval_state") == "active":
        matches = [slot for slot in plan.get("slots", []) if
                   slot.get("task_id") == str(post.task_id) and slot.get("platform") == "telegram"
                   and not slot.get("telegram_publication_id") and not slot.get("publication_url")
                   and parse_dt(slot.get("publish_at")) == when]
        if len(matches) == 1:
            plan_id, slot_id = plan_row.id, str(matches[0]["slot_id"])
    return schedule_post(db, post_id, connection_id, when, plan_id=plan_id, slot_id=slot_id, commit=commit)
