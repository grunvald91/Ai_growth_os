"""Shared VK media publication intent; immutable source + explicit destination.

Use the existing Publication queue, no separate worker. Stories use the
native stories API, not a silent wall-post fallback.
"""
import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from app.content.brand_story_pipeline import verified_gallery_image
from app.content.revisions import source_fingerprint
from app.models.domain import Artifact, ArtifactStatus, Product, Publication, Task, TaskStatus
from app.services.campaign_lifecycle import closing_campaign_for_material

IMAGE_KINDS = {"generated_image", "creative_story_render"}
VIDEO_KINDS = {"video_render", "whiteboard_video"}
_NO_GRANT_CHECK = object()
MAX_VIDEO = 100 * 1024 * 1024  # local worker safety limit, not a VK limit


def modes(source):
    if source.kind == "channel_text" and source.status == ArtifactStatus.APPROVED:
        return ("post",)
    if source.kind in IMAGE_KINDS and source.status != ArtifactStatus.REJECTED:
        return ("story", "image") if source.kind == "creative_story_render" else ("image", "story")
    if source.kind in VIDEO_KINDS and source.status in {ArtifactStatus.APPROVED, ArtifactStatus.AWAITING_APPROVAL}:
        return ("video",)
    return ()


def media_path(db, root, source):
    if source.kind in IMAGE_KINDS:
        if not source.task_id:
            raise ValueError("Нет задания изображения")
        return verified_gallery_image(db, root, source.product_id, source.task_id, source)
    if source.kind == "whiteboard_video":
        from app.content.whiteboard.jobs import job_directory, owner_task, records
        task = owner_task(db, source.product_id, source.task_id)
        _, state, approval, _ = records(db, task)
        if (task.status != TaskStatus.COMPLETED or approval.status != "approved"
                or json.loads(state.content).get("artifact_id") != str(source.id)):
            raise ValueError("Видео не завершено или версия изменилась")
        path = job_directory(root, source.product_id, task.id) / "output" / "video.mp4"
    elif source.kind == "video_render":
        from app.content.render import asset_path
        from uuid import UUID
        metadata = json.loads(source.content)
        script = db.get(Artifact, UUID(str(metadata["script_id"])))
        if not script or script.product_id != source.product_id:
            raise ValueError("Источник видео не найден")
        path = asset_path(root, source.product_id, script.id, "video.mp4")
    else:
        raise ValueError("Неподдерживаемый материал")
    if not path.is_file() or path.is_symlink() or path.parent.is_symlink() or not path.resolve().is_relative_to(Path(root).resolve()):
        raise ValueError("Видео недоступно")
    return path


def file_hash(path, *, video):
    limit = MAX_VIDEO if video else 10 * 1024 * 1024
    if not 0 < path.stat().st_size <= limit:
        raise ValueError("Размер файла превышает ограничение публикации ServGo")
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as reader:
        first = reader.read(16)
        if (video and first[4:8] != b"ftyp") or (not video and not first.startswith(b"\x89PNG\r\n\x1a\n")):
            raise ValueError("Неподдерживаемый формат файла")
        digest.update(first)
        total += len(first)
        for block in iter(lambda: reader.read(1024 * 1024), b""):
            total += len(block)
            if total > limit:
                raise ValueError("Файл слишком большой")
            digest.update(block)
    return digest.hexdigest()


def schedule_media(db, settings, product_id, source_id, connection_id, mode, when, text,
                   expected_digest, expected_file_hash, *, expected_video_grant=_NO_GRANT_CHECK):
    from app.social_vk import already_scheduled, connected, schedule
    from app.content.vk_photo_upload import prepared_image
    now = datetime.now(timezone.utc)
    if not when.tzinfo or not now - timedelta(seconds=10) <= when <= now + timedelta(days=90):
        raise ValueError("Некорректное время отправки")
    if db.scalar(select(Product).where(Product.id == product_id).with_for_update()) is None:
        raise LookupError("Компания не найдена")
    channel = connected(db, product_id, connection_id)
    if not channel:
        raise ValueError("Выбранное подключение изменилось")
    source = db.scalar(select(Artifact).where(Artifact.id == source_id,
                       Artifact.product_id == product_id).with_for_update().execution_options(populate_existing=True))
    if not source or mode not in modes(source) or source_fingerprint(source) != expected_digest:
        raise ValueError("Материал изменился или ещё не утверждён")
    if closing_campaign_for_material(db, product_id, source.id):
        raise ValueError("Кампания остановлена")
    if db.scalar(select(Task.id).where(Task.product_id == product_id,
            Task.assigned_agent == "content_editor", Task.title == "EDIT: " + str(source.id),
            Task.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING])).limit(1)):
        raise ValueError("Редактирование материала ещё не завершено")
    if mode == "post":
        value = json.loads(source.content)
        if value.get("channel") == "vk":
            pair = prepared_image(db, settings.products_root, source)
            actual = file_hash(pair[1], video=False) if pair else ""
            if actual != expected_file_hash:
                raise ValueError("Изображение изменилось")
            return schedule(db, product_id, source.id, when, products_root=settings.products_root,
                            connection_id=channel.id)
        # Do not omit existing attachments when reusing a post from another channel.
        if value.get("image_artifact_id") or value.get("image_model", "none") != "none" or value.get("attachments"):
            raise ValueError("Сначала подготовьте версию поста VK с вложениями")
        text = value.get("body")
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Нет текста публикации")
        path = None
        digest = ""
    else:
        path = media_path(db, settings.products_root, source)
        digest = file_hash(path, video=mode == "video")
        if digest != expected_file_hash:
            raise ValueError("Файл изменился после просмотра")
    if not isinstance(text, str) or len(text) > 15000 or (mode == "story" and text.strip()):
        raise ValueError("Некорректная подпись")
    if channel.is_community_token and channel.expires_at:
        deadline = datetime.fromisoformat(channel.expires_at)
        if not deadline.tzinfo or deadline <= when:
            raise ValueError("Срок ключа истечёт до отправки")
    if mode == "video":
        # Repeat the local check under the same company lock as queue insertion.
        from app.vk_wall import require_stored_video_access, VKVideoAccessError
        grant = require_stored_video_access(db, settings, channel, when=when)
        if expected_video_grant is not _NO_GRANT_CHECK and grant != expected_video_grant:
            raise VKVideoAccessError("video_grant_changed")
    # Same artifact, destination and format must not be published twice.
    if already_scheduled(db, product_id, source.id, channel.account_id, mode):
        raise ValueError("Материал уже поставлен в очередь или опубликован")
    pub = Publication(product_id=product_id, artifact_id=source.id, channel="vk",
                      status="scheduled", scheduled_at=when.astimezone(timezone.utc))
    db.add(pub)
    db.flush()
    db.add(Artifact(product_id=product_id, kind="vk_publish_intent",
        title="VK schedule " + str(pub.id), status=ArtifactStatus.APPROVED,
        content=json.dumps({"publication_id": str(pub.id), "post_id": str(source.id),
            "source_version": source.version, "source_digest": expected_digest,
            "channel_id": str(channel.id), "group_id": channel.account_id,
            "text": text.strip(), "scheduled_at": pub.scheduled_at.isoformat(),
            "media_mode": mode, "media_sha256": digest, "media_title": source.title[:180]},
            ensure_ascii=False)))
    db.commit()
    return pub


def validate_intent(db, settings, source, data):
    mode = data["media_mode"]
    if mode not in modes(source):
        raise ValueError("Источник недоступен")
    if mode == "post":
        value = json.loads(source.content)
        if (value.get("channel") == "vk" or value.get("image_artifact_id")
                or value.get("image_model", "none") != "none" or value.get("attachments")
                or not isinstance(value.get("body"), str) or value["body"].strip() != data["text"]):
            raise ValueError("Пост изменился")
        return None
    path = media_path(db, settings.products_root, source)
    if file_hash(path, video=mode == "video") != data["media_sha256"]:
        raise ValueError("Файл изменился")
    return path


def upload_url(value):
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("VK не предоставил адрес загрузки")
    parsed = urlsplit(value)
    host = parsed.hostname or ""
    # Only HTTPS VK-owned domains; never follow redirects, never send a token.
    if (parsed.scheme != "https" or parsed.port not in (None, 443)
            or parsed.username or parsed.password or parsed.fragment
            or not any(host == d or host.endswith("." + d)
                       for d in ("vk.com", "vk.ru", "vkvideo.ru", "userapi.com", "vk-cdn.net"))):
        raise ValueError("Неподтверждённый адрес загрузки VK")
    return value


async def upload(adapter, token, group, mode, path, data, *, client=None):
    """Return native reference only on explicit response and matching owner."""
    if mode not in {"video", "story"}:
        raise ValueError("Неподдерживаемый тип загрузки VK")
    is_video = mode == "video"
    digest = file_hash(path, video=is_video)
    if digest != data["media_sha256"]:
        raise ValueError("Медиафайл изменился")
    # Read the verified snapshot before contacting VK; cap memory per worker.
    limit = MAX_VIDEO if is_video else 10 * 1024 * 1024
    with path.open("rb") as reader:
        blob = reader.read(limit + 1)
    if len(blob) > limit or hashlib.sha256(blob).hexdigest() != digest:
        raise ValueError("Медиафайл изменился")
    if is_video:
        init = await adapter.call("video.save", token, group_id=int(group),
                                  name=data["media_title"], description=data["text"],
                                  wallpost=0, is_private=0, auto_publish=1)
        if (not isinstance(init, dict) or init.get("owner_id") != -int(group)
                or type(init.get("video_id")) is not int or init["video_id"] <= 0):
            raise ValueError("VK не подтвердил видео в выбранном сообществе")
        field, filename, mime = "video_file", "video.mp4", "video/mp4"
    else:
        init = await adapter.call("stories.getPhotoUploadServer", token,
                                  group_id=int(group), add_to_news=1)
        field, filename, mime = "file", "story.png", "image/png"
    url = upload_url(init["upload_url"])
    async def send(http):
        response = await http.post(url, files={field: (filename, blob, mime)})
        if response.status_code != 200:
            raise ValueError("VK не подтвердил загрузку файла")
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("error"):
            raise ValueError("VK не подтвердил загрузку файла")
        return payload.get("response", payload)
    if client is None:
        async with httpx.AsyncClient(timeout=httpx.Timeout(240, connect=10),
                                     trust_env=False, follow_redirects=False) as http:
            result = await send(http)
    else:
        result = await send(client)
    if is_video:
        if (not isinstance(result, dict) or result.get("video_id") != init["video_id"]
                or (result.get("owner_id") is not None and result["owner_id"] != -int(group))
                or type(result.get("size")) is not int or result["size"] <= 0):
            raise ValueError("VK не подтвердил принятие видео")
        return f"vk:video-{group}_{init['video_id']}"
    upload_result = result.get("upload_result") if isinstance(result, dict) else None
    if not isinstance(upload_result, str) or not 0 < len(upload_result) <= 100000:
        raise ValueError("VK не вернул результат загрузки истории")
    saved = await adapter.call("stories.save", token, upload_results=upload_result)
    items = saved.get("items") if isinstance(saved, dict) else None
    if not isinstance(items, list) or len(items) != 1:
        raise ValueError("VK не подтвердил историю")
    item = items[0]
    if (not isinstance(item, dict) or item.get("owner_id") != -int(group)
            or type(item.get("id")) is not int or item["id"] <= 0):
        raise ValueError("VK не подтвердил историю выбранного сообщества")
    return f"vk:story-{group}_{item['id']}"
