import asyncio
import logging

from sqlalchemy import select

from app.core.composition import build_team_cycle
from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.domain import AgentRun, Product, Task, TaskStatus
from app.services.control import ControlService
from app.services.campaign_lifecycle import task_campaign, reconcile_pending
from app.telegram_control_bot import TelegramAPI


async def _notify_owner(settings, *, product_name: str, result, decisions_waiting: int) -> None:
    if not settings.telegram_bot_token or settings.telegram_owner_chat_id is None:
        return
    completed = len(result.completed_task_ids)
    failed = len(result.failed_task_ids)
    skipped = len(result.skipped_task_ids)
    lines = [
        "🤖 Команда завершила очередной этап работы",
        "",
        f"📌 Проект: {product_name}",
        f"✅ Выполнено задач: {completed}",
        f"⚠️ С ошибкой: {failed}",
        f"⏭ Пропущено: {skipped}",
        "",
        (
            f"🙋 Нужно твоё решение: {decisions_waiting}"
            if decisions_waiting
            else "✅ От тебя сейчас ничего не требуется."
        ),
    ]
    keyboard = {
        "inline_keyboard": [
            [
                {"text": "✅ На согласование", "callback_data": "menu:inbox"},
                {"text": "📊 Главное", "callback_data": "menu:status"},
            ],
            [{"text": "🧪 Тесты", "callback_data": "menu:experiments"}],
        ]
    }
    try:
        await TelegramAPI(
            settings.telegram_bot_token,
            settings.telegram_proxy_url,
        ).call(
            "sendMessage",
            {
                "chat_id": settings.telegram_owner_chat_id,
                "text": "\n".join(lines),
                "reply_markup": keyboard,
            },
        )
    except Exception:
        # A control notification must never change task outcome or crash the worker.
        return




def _recover_transient_failed_experiment_tasks(
    db,
    current_model: str | None = None,
    fallback_enabled: bool = False,
    repair_enabled: bool = False,
    reuse_enabled: bool = False,
) -> int:
    """Recover a bounded transient failure, including one model-failover attempt.

    A first research attempt creates up to four child runs and may be retried once.
    If two generations (up to eight runs) all failed transiently on a *different*
    model than the worker now uses, one additional failover attempt is allowed.
    No recovery is allowed beyond that.
    """
    parents = list(
        db.scalars(
            select(Task)
            .where(
                Task.status == TaskStatus.FAILED,
                Task.parent_id.is_(None),
                Task.title.like("EXP-%"),
            )
            .order_by(Task.created_at.asc(), Task.id)
            .limit(20)
        )
    )
    recovered = 0
    for parent in parents:
        # Recovery must never restart an explicitly stopped/finished experiment.
        # Only a verified task brief can establish the relationship.
        import json
        from app.models.domain import Artifact
        brief = db.scalar(select(Artifact).where(
            Artifact.product_id == parent.product_id, Artifact.task_id == parent.id,
            Artifact.kind == "task_brief",
        ).order_by(Artifact.created_at.desc(), Artifact.id.desc()).limit(1))
        # Preserve the legacy research retry path for old tasks with no
        # experiment binding. Campaign-linked retries require an exact UUID,
        # title and product match under the Experiment row lock.
        campaign = None
        if brief is not None:
            try:
                payload = json.loads(brief.content)
            except (TypeError, ValueError):
                db.rollback()
                continue
            if not isinstance(payload, dict):
                db.rollback()
                continue
            if payload.get("experiment_id"):
                campaign = task_campaign(db, parent, payload, lock=True)
                if campaign is None or campaign.status != "running":
                    db.rollback()
                    continue
        parent = db.scalar(select(Task).where(
            Task.id == parent.id, Task.product_id == parent.product_id,
        ).with_for_update().execution_options(populate_existing=True))
        if parent is None or parent.status != TaskStatus.FAILED:
            db.rollback()
            continue
        child_tasks = list(
            db.scalars(select(Task).where(Task.parent_id == parent.id))
        )
        child_ids = [task.id for task in child_tasks]
        if not child_ids:
            db.rollback()
            continue
        runs = list(
            db.scalars(
                select(AgentRun)
                .where(AgentRun.task_id.in_(child_ids))
                .order_by(AgentRun.started_at.asc(), AgentRun.id)
            )
        )
        if not runs:
            db.rollback()
            continue
        transient_only = all(
            run.error == "research_worker_failed:HTTPStatusError" for run in runs
        )
        first_generation = len(runs) <= 4
        model_failover = (
            current_model is not None
            and len(runs) <= 8
            and all(run.model and run.model != current_model for run in runs)
        )
        fallback_recovery = fallback_enabled and len(runs) <= 8
        validation_errors = sum(
            run.error == "research_worker_failed:ValidationError" for run in runs
        )
        repair_recovery = (
            repair_enabled
            and 9 <= len(runs) <= 12
            and 1 <= validation_errors <= 4
            and all(
                run.error in {
                    None,
                    "research_worker_failed:HTTPStatusError",
                    "research_worker_failed:ValidationError",
                }
                for run in runs
            )
        )
        completed_roles = {
            task.assigned_agent
            for task in child_tasks
            if task.status == TaskStatus.COMPLETED
        }
        reuse_recovery = (
            reuse_enabled
            and 13 <= len(runs) <= 16
            and len(completed_roles) >= 2
        )
        if (
            transient_only and (first_generation or model_failover or fallback_recovery)
        ) or repair_recovery or reuse_recovery:
            parent.status = TaskStatus.QUEUED
            db.commit()
            recovered += 1
        else:
            # Release the experiment row lock for the next company/task.
            db.rollback()
    return recovered

async def run_once(*, independent_seo: bool = False) -> int:
    settings = get_settings()
    # Reconcile pending stop/finish after a worker acknowledgement. This is
    # read-only for running campaigns and does not authorize any publication.
    with SessionLocal() as db:
        try:
            reconcile_pending(db)
        except Exception:
            import logging
            db.rollback()
            logging.getLogger(__name__).warning("campaign_reconcile_failed", exc_info=True)
    from app.content.whiteboard.worker import run_whiteboard_once
    if await run_whiteboard_once(SessionLocal, settings):
        return 1
    from app.competitive_intelligence.worker import run_intelligence_once
    if await run_intelligence_once(SessionLocal, settings):
        return 1
    from app.insights.worker import run_insights_once
    if await run_insights_once(SessionLocal, settings):
        return 1
    from app.insights.specialists import run_specialists_once
    if await run_specialists_once(SessionLocal, settings):
        return 1
    from app.content.calendar import run_planner_once, tick_calendar, recover_stale_planner
    with SessionLocal() as db:
        recover_stale_planner(db)
        tick_calendar(db, settings)
    if await run_planner_once(SessionLocal, settings):
        return 1
    # Publication runs independently in _seo_publication_loop, including
    # while a video or model request holds up this generation worker.
    if not independent_seo:
        from app.seo.autoschedule import enqueue_enabled_if_due
        with SessionLocal() as db:
            enqueue_enabled_if_due(db, settings)
        from app.seo.factory import run_factory_once
        if await run_factory_once(SessionLocal, settings):
            return 1
        from app.seo.held_repair import run_held_repair_once
        if await run_held_repair_once(SessionLocal, settings):
            return 1
    # Durable, opt-in IndexNow notices for committed ServGo public articles.
    # When no public verification key is configured, this does no network IO.
    if settings.geo_indexnow_key:
        from app.seo.indexnow_outbox import deliver_one
        with SessionLocal() as db:
            try:
                deliver_one(db, key=settings.geo_indexnow_key)
            except Exception:
                db.rollback()
                logging.getLogger(__name__).exception("IndexNow delivery failed")
    # Only explicitly scheduled, owner-approved posts can leave the system.
    # The dispatcher is a durable at-most-once sender and is OFF by default.
    if settings.content_telegram_autopost_enabled:
        from app.content.telegram_publishing import run_due_telegram_post_once
        if await run_due_telegram_post_once(SessionLocal, settings):
            return 1
    if settings.content_vk_autopost_enabled:
        from app.social_vk import deliver_once as run_due_vk_post_once
        if await run_due_vk_post_once(SessionLocal, settings):
            return 1
    if not independent_seo:
        from app.seo.article_retry import recover_failed_schema_once
        with SessionLocal() as db:
            recover_failed_schema_once(db, enabled=settings.seo_schema_recovery_enabled)
    from app.content.worker import run_content_once
    content_count = (await run_content_once(SessionLocal, settings, seo_only=False)
                     if independent_seo else await run_content_once(SessionLocal, settings))
    if content_count:
        return content_count
    with SessionLocal() as db:
        _recover_transient_failed_experiment_tasks(
            db,
            current_model=settings.llm_model,
            fallback_enabled=bool(settings.llm_fallback_models.strip()),
            repair_enabled=True,
            reuse_enabled=True,
        )
        product_ids = list(
            db.scalars(
                select(Product.id)
                .join(Task, Task.product_id == Product.id)
                .where(
                    Task.status == TaskStatus.QUEUED,
                    Task.title.like("EXP-%"),
                )
                .distinct()
                .limit(10)
            )
        )

    completed_products = 0
    for product_id in product_ids:
        with SessionLocal() as db:
            try:
                product = db.get(Product, product_id)
                cycle = build_team_cycle(db, settings)
                result = await cycle.run(
                    product_id,
                    max_tasks=1,
                    followup_cmo=True,
                )
                if result.task_results:
                    completed_products += 1
                    decisions_waiting = ControlService(db).product_status(
                        product_id
                    ).decisions_waiting
                    await _notify_owner(
                        settings,
                        product_name=product.name if product is not None else str(product_id),
                        result=result,
                        decisions_waiting=decisions_waiting,
                    )
            except Exception:
                # The worker must survive provider/network failures. Individual
                # workflow code persists bounded failure state where applicable.
                continue
    return completed_products


def _seo_publication_tick(settings):
    from app.seo.publishing import publish_owner_approved, publish_pending
    with SessionLocal() as db:
        publish_pending(db, daily_limit=settings.seo_publications_per_day,
                        reserve_enabled=settings.seo_reserve_enabled)
        db.rollback()
        publish_owner_approved(db, daily_limit=settings.seo_publications_per_day,
                               reserve_enabled=settings.seo_reserve_enabled)


async def _seo_publication_loop(settings):
    # No model or remote network request on this path. Use a dedicated DB
    # session per tick, in a thread so synchronous SQL cannot block the loop.
    while True:
        try:
            await asyncio.to_thread(_seo_publication_tick, settings)
        except Exception:
            logging.getLogger(__name__).exception('seo_publication_tick_failed')
        await asyncio.sleep(60)


async def _seo_generation_once(settings, *, first=0):
    """Round-robin SEO work independently of videos and the general queue.

    One job per tick; rotate the starting phase so a backlog of held repairs,
    factory plans or fresh articles cannot monopolize this lane.
    """
    from app.seo.factory import run_factory_once
    from app.seo.held_repair import run_held_repair_once
    from app.content.worker import run_content_once

    async def articles():
        return await run_content_once(SessionLocal, settings, seo_only=True)

    async def planning():
        from app.seo.autoschedule import enqueue_enabled_if_due
        with SessionLocal() as db:
            enqueue_enabled_if_due(db, settings)
        return await run_factory_once(SessionLocal, settings)

    async def repair():
        return await run_held_repair_once(SessionLocal, settings)

    phases = (articles, planning, repair)
    for offset in range(len(phases)):
        index = (first + offset) % len(phases)
        try:
            if await phases[index]():
                return 1, (index + 1) % len(phases)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "seo_generation_phase_failed phase=%s type=%s",
                phases[index].__name__, type(exc).__name__)
    return 0, (first + 1) % len(phases)


async def _seo_generation_loop(settings):
    first = 0
    while True:
        count, first = await _seo_generation_once(settings, first=first)
        await asyncio.sleep(settings.team_worker_busy_poll_seconds if count
                            else settings.team_worker_idle_poll_seconds)


async def _seo_cover_loop(settings):
    from app.seo.covers import generate_cover_once
    while True:
        try:
            await generate_cover_once(SessionLocal, settings)
        except Exception as exc:
            logging.getLogger(__name__).warning("seo_cover_tick_failed type=%s", type(exc).__name__)
        await asyncio.sleep(600)


async def _seo_watchdog_loop(settings):
    from app.seo.watchdog import run_watchdog_once
    while True:
        try:
            await run_watchdog_once(SessionLocal, settings)
        except Exception as exc:
            logging.getLogger(__name__).warning('seo_watchdog_tick_failed type=%s', type(exc).__name__)
        await asyncio.sleep(900)


async def _calendar_loop(settings):
    from app.content.calendar import tick_calendar
    from app.comments.instagram_oauth import prune_expired_pending_oauth
    from time import monotonic

    last_oauth_prune = 0.0
    while True:
        try:
            with SessionLocal() as db:
                tick_calendar(db, settings)
        except Exception:
            import logging
            logging.getLogger(__name__).warning('calendar_tick_failed')
        # This protection runs independently of the opt-in comment poller and
        # draft worker: expired encrypted OAuth tokens should not remain on disk
        # merely because the owner did not enable comment automation.
        current = monotonic()
        if not last_oauth_prune or current - last_oauth_prune >= 3600:
            try:
                prune_expired_pending_oauth(SessionLocal, settings)
            except Exception:
                import logging
                logging.getLogger(__name__).warning('instagram_pending_oauth_prune_failed')
            last_oauth_prune = current
        await asyncio.sleep(settings.team_worker_idle_poll_seconds)


async def _comment_poll_loop(settings):
    """Import never waits for a paid LLM call in a separate worker task."""
    import logging
    from app.comments.polling import run_comment_poll_once
    while True:
        try:
            await run_comment_poll_once(SessionLocal, settings)
        except Exception:
            logging.getLogger(__name__).warning("comment_poll_tick_failed", exc_info=False)
        await asyncio.sleep(15)


async def _comment_draft_loop(settings):
    """Independent draft loop: no calls to publication endpoints."""
    import logging
    from app.comments.drafting import run_comment_draft_once
    while True:
        try:
            await run_comment_draft_once(SessionLocal, settings)
        except Exception:
            logging.getLogger(__name__).warning("comment_draft_tick_failed", exc_info=False)
        await asyncio.sleep(15)


async def _vk_auto_faq_loop(settings):
    from app.vk_auto_faq import run_once
    while True:
        try:
            await run_once(SessionLocal, settings)
        except Exception:
            logging.getLogger(__name__).warning("vk_auto_faq_tick_failed")
        await asyncio.sleep(15)


async def _vk_booking_status_loop(settings):
    """Bounded, independent status synchronization for sent VK invitations."""
    from app.vk_booking_status import run_status_once
    while True:
        try:
            await run_status_once(SessionLocal, settings)
        except Exception:
            logging.getLogger(__name__).warning("vk_booking_status_tick_failed")
        await asyncio.sleep(60)


async def _dispatcher_recovery_loop(settings):
    """Separate recovery lane; does not wait for generation or SEO."""
    from app.dispatcher.workflow_recovery import recover_batch
    cursor = None
    while True:
        try:
            cursor, _ = await asyncio.to_thread(
                lambda: asyncio.run(recover_batch(SessionLocal, settings, cursor=cursor)))
        except Exception:
            logging.getLogger(__name__).exception("dispatcher_recovery_tick_failed")
        await asyncio.sleep(30)


async def _whiteboard_recovery_loop(settings):
    """Recover abandoned locks independently of the generation lane."""
    from app.content.whiteboard.worker import recover_interrupted_jobs
    while True:
        try:
            await asyncio.to_thread(recover_interrupted_jobs,SessionLocal,settings)
        except Exception as exc:
            logging.getLogger(__name__).warning('whiteboard_recovery_tick_failed type=%s',type(exc).__name__)
        await asyncio.sleep(60)


async def main() -> None:
    settings = get_settings()
    calendar_task = asyncio.create_task(_calendar_loop(settings))
    seo_publication_task = asyncio.create_task(_seo_publication_loop(settings))
    comment_tasks = [asyncio.create_task(_dispatcher_recovery_loop(settings)),
                     asyncio.create_task(_whiteboard_recovery_loop(settings)),
                     asyncio.create_task(_vk_booking_status_loop(settings)),
                     asyncio.create_task(_vk_auto_faq_loop(settings))]
    if settings.seo_servgo_cover_active:
        comment_tasks.append(asyncio.create_task(_seo_cover_loop(settings)))
    if settings.seo_watchdog_enabled:
        comment_tasks.append(asyncio.create_task(_seo_watchdog_loop(settings)))
        comment_tasks.append(asyncio.create_task(_seo_generation_loop(settings)))
    if settings.comment_background_poll_enabled:
        comment_tasks.append(asyncio.create_task(_comment_poll_loop(settings)))
    if settings.comment_background_draft_enabled:
        comment_tasks.append(asyncio.create_task(_comment_draft_loop(settings)))
    try:
        while True:
            try:
                count = await run_once(independent_seo=True) if settings.seo_watchdog_enabled else await run_once()
            except Exception:
                import logging
                logging.getLogger(__name__).exception("team_worker_cycle_failed")
                count = 0
            await asyncio.sleep(
                settings.team_worker_busy_poll_seconds
                if count
                else settings.team_worker_idle_poll_seconds
            )
    finally:
        calendar_task.cancel()
        seo_publication_task.cancel()
        for task in comment_tasks:
            task.cancel()
        for task in (calendar_task, seo_publication_task, *comment_tasks):
            try:
                await task
            except asyncio.CancelledError:
                pass


if __name__ == "__main__":
    asyncio.run(main())
