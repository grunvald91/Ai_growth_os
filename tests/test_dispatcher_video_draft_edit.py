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
    "Пусть рисунки делает ChatGPT и убери призыв.",
    "Пусть рисунки делает ChatGPT, научную проверку выключи.",
    "Пусть рисунки делает ChatGPT. Тема теперь про космос.",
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
    assert "запущена" in result["messages"][-1]["text"]
    assert task.status == TaskStatus.QUEUED and records(db, task)[3] == old
    assert len(list(db.scalars(select(Task).where(Task.product_id == ctx.product.id)))) == 1


def test_an_explicit_destination_survives_a_rejected_model_alias():
    assert image_model_edit("Пусть рисунки делает ChatGPT вместо Gemini.") == "gpt-image-2.5-sunburst"
    assert image_model_edit("Пусть рисунки делает Gemini, не ChatGPT.") == "gemini-3.1-flash-image"


@pytest.mark.asyncio
async def test_semantic_video_patch_uses_same_card_and_keeps_unspecified_fields(db, tmp_path, monkeypatch):
    from app.dispatcher.decision import DispatcherDecision
    from app.dispatcher.video_draft_edit import pending_video_cards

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
    old = db.scalar(select(Task).where(Task.product_id == ctx.product.id))

    async def decide(db_arg, llm, settings, ctx_arg, history, text, **kwargs):
        [active] = pending_video_cards(ctx_arg, history)
        assert active["topic"] == topic and active["length"] == "60"
        assert active["confirmation_id"] == card_block(old_message)["confirmation_id"]
        assert active["voice"] == "egor" and "profile" in active["editable_fields"]
        assert "max_api_calls" not in active["editable_fields"]
        return DispatcherDecision(intent="edit_card", confidence=1.0, params={
            "confirmation_id": active["confirmation_id"], "revision": "0",
            "topic": "Почему шины самолётов накачивают сухим азотом?",
            "length": "30", "call_to_action": "", "profile": "grok", "visual_review": "false",
            "image_model": "gpt-image-2.5-sunburst",
        }), "test-dispatcher"

    monkeypatch.setattr(service, "ask_model", decide)
    result = await service.handle_message(db, ctx, object(),
        text="Пусть рисунки делает ChatGPT, сделай полминуты, голос Grok, убери критику и призыв, название уточни про сухой азот.",
        client_key="multi-edit", mode="voice")
    assert result["messages"][-1]["intent"] == "edit_card"
    assert result["messages"][1]["id"] == old_message["id"]
    card = card_block(result["messages"][1])
    assert card["revision"] == 1
    changes = {row["label"]: row for row in card["change_preview"]["rows"]}
    assert changes["Длительность"] == {"label": "Длительность", "before": "60 секунд", "after": "30 секунд"}
    assert "Озвучка" in changes and "Рисунки" in changes
    assert old.status == TaskStatus.CANCELLED
    new = db.scalar(select(Task).where(Task.product_id == ctx.product.id, Task.id != old.id))
    _, _, approval, payload = records(db, new)
    assert payload.request.duration_seconds == 30 and payload.request.scenes == 3
    assert payload.request.topic.endswith("сухим азотом?")
    assert payload.request.call_to_action == "" and payload.request.source_script == "Исходный сценарий"
    assert payload.models.image == "gpt-image-2.5-sunburst" and payload.models.speech.startswith("x-ai/")
    assert not payload.visual_review and payload.request.science_mode == "scientific"
    assert payload.max_api_calls == 45 and approval.status == "pending"
    assert new.status == TaskStatus.WAITING_APPROVAL


@pytest.mark.asyncio
@pytest.mark.parametrize("proposed", [{"length": "60"}, {"max_api_calls": "45", "length": "60"}])
async def test_semantic_video_patch_does_not_increase_the_approved_call_cap(db, tmp_path, monkeypatch, proposed):
    from app.dispatcher.decision import DispatcherDecision

    ctx = setup(db, tmp_path)
    topic = "Почему небо голубое?"
    created = await service.handle_message(db, ctx, NoLLM(), text=topic,
        client_key="original", creation=CreateHints(format="whiteboard", topic=topic))
    old_message = created["messages"][-1]
    old = db.scalar(select(Task).where(Task.product_id == ctx.product.id))
    _, _, _, original = records(db, old)

    async def decide(*args, **kwargs):
        return DispatcherDecision(intent="edit_card", confidence=1.0, params={
            "confirmation_id": card_block(old_message)["confirmation_id"], "revision": "0", **proposed,
        }), "test-dispatcher"

    monkeypatch.setattr(service, "ask_model", decide)
    result = await service.handle_message(db, ctx, object(), text="Сделай подлиннее, на минуту",
                                          client_key="over-budget")
    answer = result["messages"][-1]
    assert answer["intent"] == "clarify" and "Черновик не изменён" in answer["text"]
    assert ("нужно не меньше" in answer["text"]) == (len(proposed) == 1)
    assert old.status == TaskStatus.WAITING_APPROVAL and records(db, old)[3] == original
    assert len(list(db.scalars(select(Task).where(Task.product_id == ctx.product.id)))) == 1


@pytest.mark.asyncio
async def test_foreign_video_card_id_cannot_be_edited_by_semantic_route(db, tmp_path, monkeypatch):
    from app.dispatcher.decision import DispatcherDecision
    from app.dispatcher.video_draft_edit import pending_video_cards

    ctx = setup(db, tmp_path)
    other = Product(name="Another Business", slug="another-video")
    db.add(other)
    db.commit()
    other_ctx = Context(db=db, product=other, settings=ctx.settings, account="other-owner")
    created = await service.handle_message(db, other_ctx, NoLLM(),
        text="Сделай видео минутное на тему, почему небо голубое", client_key="foreign-draft")
    foreign = card_block(created["messages"][-1])["confirmation_id"]
    task = db.scalar(select(Task).where(Task.product_id == other.id))

    async def decide(db_arg, llm, settings, ctx_arg, history, text, **kwargs):
        assert pending_video_cards(ctx_arg, history) == []
        return DispatcherDecision(intent="edit_card", confidence=1.0, params={
            "confirmation_id": foreign, "revision": "0", "length": "30",
        }), "test-dispatcher"

    monkeypatch.setattr(service, "ask_model", decide)
    result = await service.handle_message(db, ctx, object(), text="Сделай этот ролик короче",
                                          client_key="foreign-edit")
    assert result["messages"][-1]["intent"] == "clarify"
    assert task.status == TaskStatus.WAITING_APPROVAL and records(db, task)[3].request.duration_seconds == 60
    assert not db.scalars(select(Task).where(Task.product_id == ctx.product.id)).all()


@pytest.mark.parametrize("name,model", [
    ("GPT Image 2.6 Flare", "gpt-image-2.6-flare"),
    ("GPT Image 2.6 Sunburst", "gpt-image-2.6-sunburst"),
    ("GPT Image 2.6", "gpt-image-2.6"),
])
def test_explicit_new_image_model_alias(name, model):
    assert image_model_edit(f"Пусть рисунки делает {name}.") == model


@pytest.mark.parametrize("name", ["GPT Image 2.6.1", "GPT Image 2.7", "GPT Image 2.6 unknown"])
def test_unknown_image_model_version_is_not_silently_substituted(name):
    assert image_model_edit(f"Пусть рисунки делает {name}.") is None
