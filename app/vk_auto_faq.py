"""Opt-in automatic VK FAQ replies: approved text only, no autonomous booking."""
import asyncio
import json
import re
import secrets
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid5

from sqlalchemy import select, func
from app.models.domain import ToolCall, CostRecord
from app.social_vk import VKStore, connected
from app.comments.service import CommentService
from app.schedule.source import linked_business_ids
from app.sso import access
from app.sso.models import StudioAccountProduct
from app.vk_handoff import get_state, mark_waiting

OP = "auto_faq"
DAILY_LIMIT = 20
MODEL_LIMIT = 10
MAX_AGE = 600
RISK = re.compile(r"\d|https?://|@|возврат|жалоб|оплат|цен[аыуе]|стоимост|сколько стоит|слот|свободн|запис[аыь]|брон|сегодня|завтра|диагноз|бол[ьи]|паспорт|адрес|refund|payment|price|book|complaint", re.I)
WORD = re.compile(r"[a-zа-яё]+", re.I)


def normalize(text):
    return " ".join(WORD.findall(text.casefold().replace("ё", "е")))


def safe_question(text):
    return (isinstance(text, str) and 0 < len(text) <= 180
            and not RISK.search(text) and not re.search(r"[^a-zа-яё\s?!.,-]", text, re.I)
            and bool(normalize(text)))


def parse_faq(raw):
    if not isinstance(raw, str) or len(raw) > 8000:
        raise ValueError("Слишком большой список FAQ")
    entries, seen = [], set()
    for line in raw.splitlines():
        if not line.strip():
            continue
        question, sep, answer = line.partition("|")
        question, answer = question.strip(), answer.strip()
        key = normalize(question)
        if (not sep or not safe_question(question) or not 0 < len(answer) <= 500
                or RISK.search(answer) or key in seen):
            raise ValueError("FAQ: вопрос | утверждённый ответ. Без цен, записи, контактов и спорных вопросов.")
        seen.add(key)
        entries.append({"question": question, "answer": answer})
    if len(entries) > 10:
        raise ValueError("До 10 утверждённых FAQ")
    return entries


def policy(settings, channel):
    value = VKStore(settings.products_root).load_oauth(channel.id).get("auto_faq")
    return value if isinstance(value, dict) else {}


async def authorized_owner(db, settings, product_id, login, business_ids):
    """Check current owner rights, including standalone Studio workspaces.

    Linked companies keep their existing live BookingBot authorization.
    For Studio-only companies require both active central account and an
    explicit Studio ownership row. Neither path trusts a saved session role.
    """
    match = re.fullmatch(r"servgo:([1-9][0-9]{0,17})", login or "")
    if not match or len(business_ids) > 1:
        return False
    user_id = int(match.group(1))
    if business_ids:
        allowed = await asyncio.to_thread(access.servgo_role, settings, user_id,
                                          business_ids[0], fresh=True) in {"owner", "co_owner"}
    else:
        owned = db.scalar(select(StudioAccountProduct.product_id).where(
            StudioAccountProduct.product_id == product_id,
            StudioAccountProduct.servgo_user_id == user_id))
        allowed = owned is not None and await asyncio.to_thread(
            access.servgo_account_active, settings, user_id)
        if allowed:
            # Recheck local ownership after the network round trip.
            allowed = db.scalar(select(StudioAccountProduct.product_id).where(
                StudioAccountProduct.product_id == product_id,
                StudioAccountProduct.servgo_user_id == user_id)) is not None
    return bool(allowed and linked_business_ids(db, product_id) == business_ids)


async def configure(db, settings, product_id, connection_id, login, *, enabled, ai, raw):
    from app.vk_inbox import lock_product
    from app.vk_callbacks import callback_state
    lock_product(db, product_id)
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token:
        raise LookupError("Сообщество не найдено")
    entries = parse_faq(raw) if enabled else policy(settings, channel).get("entries", [])
    ids = linked_business_ids(db, product_id)
    if enabled and (not entries
            or not await authorized_owner(db, settings, product_id, login, ids)
            or not callback_state(settings, channel).get("messages_ready")
            or not CommentService(db, settings).config(product_id)[0].enabled):
        raise ValueError("Нужны активный агент, Callback API и подтверждённые полномочия владельца компании")
    store = VKStore(settings.products_root)
    info = store.load_oauth(channel.id)
    info["auto_faq"] = {"enabled": bool(enabled), "ai": bool(enabled and ai),
                        "entries": entries, "login": login, "business_id": ids[0] if len(ids) == 1 else None,
                        "revision": secrets.token_hex(16),
                        "enabled_at": int(datetime.now(timezone.utc).timestamp())}
    store.save_oauth(channel.id, info)
    db.commit()


def enqueue(db, settings, product_id, channel, payload):
    """Called only after verified Callback secret/group; do not store message text."""
    current = policy(settings, channel)
    if not current.get("enabled"):
        return
    obj = payload.get("object")
    message = obj.get("message") if isinstance(obj, dict) else None
    if not isinstance(message, dict):
        return
    peer, cmid, stamp = message.get("peer_id"), message.get("conversation_message_id"), message.get("date")
    if (type(peer) is not int or not 0 < peer < 2_000_000_000
            or message.get("from_id") != peer or message.get("out") not in (0, False)
            or type(cmid) is not int or cmid <= 0 or type(stamp) is not int
            or stamp < current.get("enabled_at", 0)
            or not -60 <= datetime.now(timezone.utc).timestamp() - stamp <= MAX_AGE):
        return
    handoff = get_state(db, settings, product_id, channel.id, peer)
    if handoff["mode"] != "auto" or cmid <= handoff["floor"]:
        return
    row_id = uuid5(channel.id, f"vk-faq:{peer}:{cmid}")
    if db.get(ToolCall, row_id):
        return
    if (db.scalar(select(func.count(ToolCall.id)).where(
            ToolCall.product_id == product_id, ToolCall.tool_name == "vk_inbox",
            ToolCall.operation == OP, ToolCall.status == "queued")) or 0) >= 100:
        mark_waiting(db, settings, product_id, channel.id, peer, cmid, handoff["revision"], "needs_review")
        return
    store = VKStore(settings.products_root)
    route = {"product": str(product_id), "connection": str(channel.id), "peer": peer,
             "cmid": cmid, "stamp": stamp, "revision": current["revision"],
             "handoff_revision": handoff["revision"]}
    with store.locked():
        sealed = store.cipher().encrypt(json.dumps(route).encode()).decode()
    db.add(ToolCall(id=row_id, product_id=product_id, tool_name="vk_inbox",
                    operation=OP, status="queued", request_data={"route": sealed, "connection_id": str(channel.id)}))
    db.flush()


def route_for(settings, row):
    store = VKStore(settings.products_root)
    with store.locked():
        value = json.loads(store.cipher().decrypt(row.request_data["route"].encode()))
    if (value["product"] != str(row.product_id) or value["connection"] != row.request_data["connection_id"]
            or type(value["peer"]) is not int or not 0 < value["peer"] < 2_000_000_000):
        raise ValueError("Invalid route")
    return value


def finish(db, row, status, reason, *, settings=None, route=None):
    row.status = status
    previous = row.response_data or {}
    row.response_data = {"reason": reason, **{k: previous[k] for k in ("model_claim", "claim_day") if k in previous}}
    row.executed_at = datetime.now(timezone.utc)
    if settings is not None and route is not None and status in {"human_review", "delivery_unknown"}:
        mark_waiting(db, settings, row.product_id, UUID(route["connection"]), route["peer"], route["cmid"],
                     route.get("handoff_revision", ""), "delivery_unknown" if status == "delivery_unknown" else "needs_review")
    db.commit()


async def live_policy(db, settings, product_id, route):
    from app.vk_callbacks import callback_state
    ch = connected(db, product_id, UUID(route["connection"]))
    if not ch or not ch.is_community_token:
        return None
    p = policy(settings, ch)
    handoff = get_state(db, settings, product_id, ch.id, route["peer"])
    if (handoff["mode"] != "auto" or handoff["revision"] != route.get("handoff_revision", "")
            or route["cmid"] <= handoff["floor"]):
        return None
    if (not p.get("enabled") or p.get("revision") != route["revision"]
            or not callback_state(settings, ch).get("messages_ready")
            or not CommentService(db, settings).config(product_id)[0].enabled
            or "business_id" not in p):
        return None
    business_id = p["business_id"]
    # Preserve the policy's original scope, including a deliberate Studio-only
    # scope. A link/unlink requires a fresh explicit opt-in.
    ids = [] if business_id is None else [business_id]
    if linked_business_ids(db, product_id) != ids or not await authorized_owner(
            db, settings, product_id, p.get("login"), ids):
        return None
    return p


def question_for(rows, route):
    if not rows:
        return None
    msg = rows[0]
    if (msg["out"] or msg["has_attachments"] or msg["has_forward"]
            or msg.get("conversation_message_id") != route["cmid"]
            or not safe_question(msg["text"])):
        return None
    return normalize(msg["text"])


async def choose_model(settings, question, entries, llm=None):
    """Only approved question vocabulary goes to the model. It selects an ID, never writes a reply."""
    words = set(question.split())
    if words & {"не", "нет", "нельзя", "без", "not", "no", "never", "without"}:
        return None, None
    vocab = set().union(*(set(normalize(e["question"]).split()) for e in entries))
    if not words or not words <= vocab:
        return None, None
    candidates = [(i, normalize(e["question"])) for i,e in enumerate(entries)
                  if len(words & set(normalize(e["question"]).split())) /
                     len(words | set(normalize(e["question"]).split())) >= 0.60]
    if not candidates:
        return None, None
    from app.llm.schemas import LLMRequest, LLMMessage
    if llm is None:
        from app.core.composition import build_llm_provider
        from app.llm.service import LLMService
        from app.privacy import PrivacyGateway
        llm = LLMService(privacy_gateway=PrivacyGateway(), provider=build_llm_provider(
            settings.model_copy(update={"llm_fallback_models": "", "model_router_enabled": False})))
    response = await llm.generate(LLMRequest(model=settings.llm_model, max_tokens=100, temperature=0,
        system_prompt="Выбери только ID FAQ с тем же смыслом. Если смысл отличается или неясен, верни -1. Никаких действий. Верни JSON {id: целое число}.",
        messages=[LLMMessage(role="user", content=json.dumps({"question":question,"faq":candidates}, ensure_ascii=False))],
        response_schema={"type":"object","properties":{"id":{"type":"integer"}},"required":["id"],"additionalProperties":False}))
    result = json.loads(response.content)
    selected = result.get("id") if isinstance(result, dict) else None
    return (selected if type(selected) is int and selected in {i for i,_ in candidates} else None), response.usage


async def process(db, settings, row_id, product_id, *, adapter=None, llm=None):
    from app.vk_inbox import lock_product, history, history_revision, _context, _conversation, _positive
    lock_product(db, product_id)
    row = db.get(ToolCall, row_id)
    if not row or row.product_id != product_id or row.tool_name != "vk_inbox" or row.operation != OP or row.status != "queued":
        return False
    db.refresh(row)
    if row.status != "queued":
        return False
    route = route_for(settings, row)
    p = await live_policy(db, settings, product_id, route)
    if not p:
        finish(db, row, "human_review", "paused_or_access")
        return False
    now = datetime.now(timezone.utc)
    if not -60 <= now.timestamp() - route["stamp"] <= MAX_AGE:
        # Escalate only a still-authorized automation generation. Do not
        # silently discard an unanswered message or reactivate a paused job.
        finish(db, row, "human_review", "expired", settings=settings, route=route)
        return False
    connection = UUID(route["connection"])
    _, rows, _ = await history(db, settings, product_id, connection, route["peer"], adapter=adapter)
    question = question_for(rows, route)
    if question is None:
        if rows and not rows[0]["out"] and rows[0].get("conversation_message_id") == route["cmid"]:
            finish(db, row, "human_review", "not_safe", settings=settings, route=route)
        else:
            finish(db, row, "human_review", "not_latest")
        return False
    entries = p["entries"]
    chosen = next((i for i,e in enumerate(entries) if normalize(e["question"]) == question), None)
    # Company-wide quota includes in-flight/unknown attempts, not only successes.
    # Count on the day a claim is made, not when the callback arrived.
    # Keep the claim even if delivery fails or review becomes necessary.
    claim_day = now.date().isoformat()
    claimed = select(func.count(ToolCall.id)).where(ToolCall.product_id == product_id,
        ToolCall.tool_name == "vk_inbox", ToolCall.operation == OP,
        ToolCall.response_data["claim_day"].as_string() == claim_day)
    model_claim = ToolCall.response_data["model_claim"].as_boolean().is_(True)
    used = db.scalar(claimed) or 0
    model_used = db.scalar(claimed.where(model_claim)) or 0
    if used >= DAILY_LIMIT or (chosen is None and (not p.get("ai") or model_used >= MODEL_LIMIT)):
        finish(db, row, "human_review", "quota_or_no_match", settings=settings, route=route)
        return False
    if chosen is None:
        vocab = set().union(*(set(normalize(e["question"]).split()) for e in entries))
        if (not set(question.split()) <= vocab or set(question.split()) &
                {"не", "нет", "нельзя", "без", "not", "no", "never", "without"}):
            finish(db, row, "human_review", "unknown_vocabulary", settings=settings, route=route)
            return False
    revision = history_revision(rows)
    row.status = "claimed"
    row.response_data = {"model_claim": chosen is None, "claim_day": claim_day}
    db.commit()
    attempted = False
    try:
        if chosen is None:
            chosen, usage = await choose_model(settings, question, entries, llm)
            db.add(CostRecord(product_id=product_id, tool_call_id=row_id, category="llm",
                provider=settings.llm_provider, amount=0, currency="USD", incurred_at=datetime.now(timezone.utc),
                input_tokens=usage.input_tokens if usage else None, output_tokens=usage.output_tokens if usage else None,
                details={"cost_known":False,"usage_known":bool(usage)}))
            db.commit()
        lock_product(db, product_id)
        db.refresh(row)
        if row.status != "claimed":
            db.rollback()
            return False
        if chosen is None or not await live_policy(db, settings, product_id, route):
            finish(db, row, "human_review", "no_safe_answer", settings=settings, route=route)
            return False
        if datetime.now(timezone.utc).timestamp() - route["stamp"] > MAX_AGE:
            finish(db, row, "human_review", "expired", settings=settings, route=route)
            return False
        _, latest, _ = await history(db, settings, product_id, connection, route["peer"], adapter=adapter)
        if history_revision(latest) != revision:
            finish(db, row, "human_review", "dialog_changed")
            return False
        channel, transport, token = await _context(db, settings, product_id, connection, adapter)
        conv = await _conversation(channel, transport, token, route["peer"])
        if not isinstance(conv.get("can_write"), dict) or conv["can_write"].get("allowed") is not True:
            finish(db, row, "human_review", "cannot_write", settings=settings, route=route)
            return False
        answer = entries[chosen]["answer"]
        if RISK.search(answer) or not 0 < len(answer) <= 500:
            finish(db, row, "human_review", "unsafe_answer", settings=settings, route=route)
            return False
        attempted = True
        result = await transport.call("messages.send", token, group_id=int(channel.account_id),
            peer_id=route["peer"], random_id=secrets.randbelow(2**31-1)+1, message=answer)
        if not _positive(result):
            raise ValueError("Unknown delivery")
        finish(db, row, "executed", "approved_faq")
        return True
    except Exception:
        db.rollback()
        try:
            lock_product(db, product_id)
            row = db.get(ToolCall, row_id, populate_existing=True)
            if row and row.status == "claimed":
                finish(db, row, "delivery_unknown" if attempted else "human_review", "failed", settings=settings, route=route)
        except Exception:
            db.rollback()
        return False


async def run_once(session_factory, settings):
    # A worker crash after claiming a message must never replay the send.
    # Recover the orphan into manual review once the freshness window expires.
    from app.vk_inbox import lock_product
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=MAX_AGE)
    with session_factory() as db:
        abandoned = list(db.execute(select(ToolCall.id, ToolCall.product_id).where(
            ToolCall.tool_name == "vk_inbox", ToolCall.operation == OP,
            ToolCall.status == "claimed", ToolCall.updated_at <= cutoff)
            .order_by(ToolCall.updated_at, ToolCall.id).limit(10)))
    for row_id, product_id in abandoned:
        with session_factory() as db:
            try:
                lock_product(db, product_id)
                row = db.scalar(select(ToolCall).where(ToolCall.id == row_id,
                    ToolCall.product_id == product_id, ToolCall.status == "claimed",
                    ToolCall.updated_at <= cutoff).execution_options(populate_existing=True))
                if row:
                    finish(db, row, "delivery_unknown", "abandoned_claim", settings=settings, route=route_for(settings, row))
            except Exception:
                db.rollback()
    with session_factory() as db:
        candidates = list(db.execute(select(ToolCall.id, ToolCall.product_id).where(
            ToolCall.tool_name == "vk_inbox", ToolCall.operation == OP, ToolCall.status == "queued")
            .order_by(ToolCall.created_at, ToolCall.id).limit(10)))
    for row_id, product_id in candidates:
        with session_factory() as db:
            try:
                await process(db, settings, row_id, product_id)
            except Exception as exc:
                db.rollback()
                from app.vk_inbox import VKBusy, lock_product
                if isinstance(exc, VKBusy):
                    continue
                try:
                    lock_product(db, product_id)
                    row = db.get(ToolCall, row_id)
                    if row and row.status == "queued":
                        finish(db, row, "human_review", "provider_unavailable", settings=settings, route=route_for(settings, row))
                except Exception:
                    db.rollback()


def dialog_review(db, settings, product_id, connection_id, peer):
    # created_at can have second precision and callbacks can arrive out of order.
    # The authoritative order within a VK conversation is its message ID.
    rows = db.scalars(select(ToolCall).where(ToolCall.product_id == product_id,
        ToolCall.tool_name == "vk_inbox", ToolCall.operation == OP,
        ToolCall.request_data["connection_id"].as_string() == str(connection_id))
        .order_by(ToolCall.created_at.desc(), ToolCall.id.desc()).limit(100))
    latest_id = -1
    status = None
    for row in rows:
        try:
            route = route_for(settings, row)
            if (route["connection"] == str(connection_id) and route["peer"] == peer
                    and type(route["cmid"]) is int and route["cmid"] > latest_id):
                latest_id = route["cmid"]
                status = row.status
        except Exception:
            continue
    return status
