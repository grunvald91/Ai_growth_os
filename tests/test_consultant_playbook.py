"""Shared playbook contract for both independently released services."""
from pathlib import Path
from types import SimpleNamespace

from app.consultant_playbook import consultation_guidance


def test_consultant_playbook_deployment_copies_are_identical():
    root = Path(__file__).resolve().parents[1]
    canonical = root / "app/consultant_playbook.py"
    booking = root / "services/booking_bot/web/api/sales/consultant_playbook.py"
    assert canonical.read_bytes() == booking.read_bytes()


def test_booking_prompt_keeps_shared_guidance_and_confirmation_boundaries():
    from services.booking_bot.web.api.sales.stages import system_prompt
    business = SimpleNamespace(id=17, name="Тест", description="Услуги", address=None,
        phone=None, business_type="salon", ai_instruction="", cancellation_policy_text=None,
        sales_agent_settings={"policy": {"booking_mode": "operator_only"}},
        booking_flow_order=None, booking_labels=None)
    conversation = SimpleNamespace(stage="needs_analysis", facts={})
    prompt = system_prompt(business, conversation)
    assert prompt.count(consultation_guidance()) == 1
    assert '"booking_mode": "operator_only"' in prompt
    assert "create_booking лишь готовит карточку" in prompt
    assert "Не продолжай предложение после отказа" in prompt
    assert "Не выдумывай компенсацию" in prompt
    assert "Текущая просьба важнее прежних предпочтений" in prompt
