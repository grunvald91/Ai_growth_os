"""A spoken or typed correction changes only the pending video draft."""
import pytest
from sqlalchemy import select

from app.content.whiteboard.jobs import approve_job, digest, records
from app.content.whiteboard.runtime import ReadinessError
from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.editable import CreateHints
from app.dispatcher.executors import Context
from app.dispatcher.video_draft_edit import image_model_edit
from app.models.domain import Product, Task, TaskStatus


class NoLLM:
    async def generate(self, *_args, **_kwargs):
        pytest.fail("A deterministic video draft edit must not call the LLM")


def card_block(message):
    return next(block for block in message["blocks"] if block["type"] == "confirm")


def setup(db, tmp_path):
    product = Product(name="Edit Video", slug="edit-video")
    db.add(product)
    db.commit()
    return Context(db=db, product=product, settings=Settings(_env_file=None, products_root=tmp_path,
                                                      whiteboard_storyboard_model="story-model",
                                                      speechify_api_key="test-key", speechify_voice_id="egor"),
                   account="owner")


@pytest.mark.asyncio
async def test_chatgpt_drawings_followup_replaces_only_the_unapproved_draft(db, tmp_path):
    ctx = setup(db, tmp_path)
    topic = "Почему шины самолёта накачивают азотом?"
    created = await service.handle_message(
        db, ctx, NoLLM(), text=topic, client_key="original", mode="text",
        creation=CreateHints(format="whiteboard", topic=topic, video={
            "length": "60", "profile": "speechify", "image_model": "gemini-3.1-flash-image",
            "visual_review": True, "science_mode": "scientific", "max_api_calls": 45,
            "call_to_action": "Подпишитесь на наш канал", "source_script": "Исходный сценарий",
        }),
    )
    old_message = created["messages"][-1]
    assert card_block(old_message), old_message
    old = db.scalar(select(Task).where(Task.product_id == ctx.product.id))
    old_source, _, _, original = records(db, old)
    old_digest = digest(old_source.content)

    kwargs = {"text": "Нет, рисунки пусть делает ChatGPT, модель для рисунков.",
              "client_key": "change", "mode": "voice"}
    result = await service.handle_message(db, ctx, NoLLM(), **kwargs)
    assert result["messages"][-1]["intent"] == "edit_card"
    edited = result["messages"][1]
    before, after = card_block(old_message), card_block(edited)
    assert edited["id"] == old_message["id"]
    assert after["confirmation_id"] == before["confirmation_id"]
    assert after["revision"] == before["revision"] + 1 and after["paid"]
    assert "gpt-image-2.5-sunburst" in "\n".join(after["details"])
    assert "Видео не запущено" in result["messages"][-1]["text"]
    assert old.status == TaskStatus.CANCELLED and records(db, old)[2].status == "rejected"
    new = db.scalar(select(Task).where(Task.product_id == ctx.product.id, Task.id != old.id))
    _, _, approval, payload = records(db, new)
    assert new.status == TaskStatus.WAITING_APPROVAL and approval.status == "pending"
    assert payload.model_dump(exclude={"models"}) == original.model_dump(exclude={"models"})
    assert payload.models.model_dump(exclude={"image"}) == original.models.model_dump(exclude={"image"})
    assert payload.models.image == "gpt-image-2.5-sunburst"

    # Neither a stale Studio page or chat button nor delivery retries can buy another variant.
    with pytest.raises(ReadinessError):
        approve_job(db, ctx.product.id, old.id, request_digest=old_digest, confirmed=True, decided_by=ctx.account)
    db.rollback()
    with pytest.raises(PermissionError, match="изменилось"):
        await service.confirm(db, ctx, after["confirmation_id"], accept=True, revision=0)
    db.rollback()
    replay = await service.handle_message(db, ctx, NoLLM(), **kwargs)
    assert replay["replayed"] and card_block(replay["messages"][1])["revision"] == 1
    assert len(list(db.scalars(select(Task).where(Task.product_id == ctx.product.id)))) == 2


@pytest.mark.parametrize("text", [
    "А ChatGPT умеет делать рисунки?",
    "Не надо менять рисунки на ChatGPT.",
    "Пусть рисунки делает Gemini или ChatGPT.",
    "Пусть ChatGPT делает рисунки и озвучку.",
    "Создай видео про дождь и пусть рисунки делает ChatGPT.",
    "Для другого ролика пусть картинки делает ChatGPT.",
])
def test_model_change_is_not_inferred_from_ambiguous_or_different_requests(text):
    assert image_model_edit(text) is None


@pytest.mark.asyncio
async def test_a_still_visible_card_cannot_edit_video_already_approved_in_studio(db, tmp_path):
    ctx = setup(db, tmp_path)
    await service.handle_message(
        db, ctx, NoLLM(), text="Сделай видео минутное на тему, почему небо голубое",
        client_key="original", mode="voice",
    )
    task = db.scalar(select(Task).where(Task.product_id == ctx.product.id))
    source, _, _, old = records(db, task)
    approve_job(db, ctx.product.id, task.id, request_digest=digest(source.content), confirmed=True,
                decided_by=ctx.account)
    result = await service.handle_message(
        db, ctx, NoLLM(), text="Нет, рисунки пусть делает ChatGPT.", client_key="too-late",
    )
    assert result["messages"][-1]["intent"] == "clarify"
    assert "уже запущен" in result["messages"][-1]["text"]
    assert task.status == TaskStatus.QUEUED and records(db, task)[3] == old
    assert len(list(db.scalars(select(Task).where(Task.product_id == ctx.product.id)))) == 1


def test_an_explicit_destination_survives_a_rejected_model_alias():
    assert image_model_edit("Пусть рисунки делает ChatGPT вместо Gemini.") == "gpt-image-2.5-sunburst"
    assert image_model_edit("Пусть рисунки делает Gemini, не ChatGPT.") == "gemini-3.1-flash-image"
