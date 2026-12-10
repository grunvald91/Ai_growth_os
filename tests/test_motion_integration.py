"""Offline Motion Lite format isolation and feature gate."""
from uuid import uuid4
from types import SimpleNamespace
import pytest
from fastapi import HTTPException
from app.api.whiteboard import CreateJob, _queue
from app.api.growth_v4 import create_workspace_v4
from app.content.whiteboard.contracts import WhiteboardRequest
from app.content.whiteboard.jobs import digest
from app.dispatcher.editable import CreateHints
from app.dispatcher.registry import VideoParams
from app.dispatcher.forms import form_for
from app.dispatcher.blocks import ToolFormBlock
from app.dispatcher.fast_routes import quick_video_request


def test_create_card_is_separate_and_gated():
    assert 'data-sg-format="motion_lite"' not in create_workspace_v4("fixture", "")
    html = create_workspace_v4("fixture", "", motion_lite=True)
    assert 'data-sg-format="whiteboard"' in html
    assert 'data-sg-format="motion_lite"' in html
    assert "Анимационное видео" in html


def test_disabled_format_cannot_queue_or_call_provider():
    with pytest.raises(HTTPException) as exc:
        _queue(None, None, CreateJob(topic="Проверка формата видео", video_format="motion_lite"),
               SimpleNamespace(motion_lite_enabled=False))
    assert exc.value.status_code == 503


def test_format_bound_to_serialized_request():
    legacy = WhiteboardRequest(product_id=uuid4(), topic="Проверка формата видео")
    motion = WhiteboardRequest.model_validate({**legacy.model_dump(), "visual_style": "motion_lite"})
    assert legacy.visual_style == "whiteboard_marker"
    assert motion.visual_style == "motion_lite"
    assert digest(legacy.model_dump_json()) != digest(motion.model_dump_json())


def test_motion_create_hints_and_sdk_params():
    hints = CreateHints(format="motion_lite", topic="Проверка формата видео", video={"length": "60"})
    assert hints.video.length == "60"
    params = VideoParams(topic=hints.topic, video_format="motion_lite", **hints.video.model_dump())
    assert params.video_format == "motion_lite"
    form = ToolFormBlock.model_validate(form_for("whiteboard_video",
        {"topic": hints.topic, "video_format": "motion_lite"}))
    assert any(field.name == "video_format" and field.value == "motion_lite" for field in form.fields)
    assert quick_video_request("Создай анимационное видео на тему: как работает CRM") is None
