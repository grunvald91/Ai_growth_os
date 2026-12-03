"""Speech punctuation between the topic marker and title is not part of the title."""
import json

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.executors import Context
from app.dispatcher.fast_routes import quick_video_request
from app.models.domain import Artifact, Product, Task, TaskStatus


@pytest.mark.parametrize(("utterance", "topic", "length"), [
    ("Сделай видео минутное на тему, почему шины самолёта накачивают азотом",
     "почему шины самолёта накачивают азотом", "60"),
    ("Сделай минутное видео на тему, «Почему лёд скользкий, если он сухой?»",
     "Почему лёд скользкий, если он сухой?", "60"),
    ("Полуминутное видео на тему , как наушники подавляют шум",
     "как наушники подавляют шум", "30"),
    ("Сделай объясняющее видео на тему: шум, вибрация и демпфирование",
     "шум, вибрация и демпфирование", "30"),
])
def test_topic_separator_is_removed_without_modifying_subject(utterance, topic, length):
    assert quick_video_request(utterance) == {"topic": topic, "length": length}


@pytest.mark.asyncio
async def test_voice_video_topic_reaches_persisted_draft_and_paid_confirmation(db, tmp_path):
    product = Product(name="Video Topic", slug="video-topic-separator")
    db.add(product)
    db.commit()

    settings = Settings(
        _env_file=None, products_root=tmp_path, whiteboard_storyboard_model="story-model",
        whiteboard_image_model="google/image", whiteboard_speech_model="speech-model",
        whiteboard_regions_model="regions-model",
    )
    ctx = Context(db=db, product=product, settings=settings, account="owner")

    class OfflineLLM:
        async def generate(self, *args, **kwargs):
            raise AssertionError("This unambiguous draft does not require the LLM")

    topic = "почему шины самолёта накачивают азотом"
    result = await service.handle_message(
        db, ctx, OfflineLLM(), text="Сделай видео минутное на тему, " + topic,
        client_key="voice-transcript-topic-comma", mode="voice",
    )
    card = next(block for block in result["messages"][-1]["blocks"] if block["type"] == "confirm")
    assert card["details"][0] == "Тема: " + topic + "."
    assert card["paid"] and card["state"] == "pending"
    task = db.scalar(select(Task).where(Task.product_id == product.id, Task.assigned_agent == "whiteboard_renderer"))
    assert task is not None and task.status == TaskStatus.WAITING_APPROVAL
    artifact = db.scalar(select(Artifact).where(Artifact.task_id == task.id, Artifact.kind == "whiteboard_request"))
    stored = json.loads(artifact.content)["request"]
    assert stored["topic"] == topic and stored["duration_seconds"] == 60
