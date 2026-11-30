"""Read and confirm exact visibility operations through the existing SEO service."""
from uuid import UUID

from sqlalchemy import select

from app.dispatcher.outcome import Confirmation, Context, Outcome, links_block
from app.models.domain import Artifact, Publication
from app.seo.activation import is_enabled
from app.seo.visibility import (VisibilityError, inspect_article_visibility,
                                change_article_visibility)


def _allowed(ctx):
    return ctx.studio_role in (None, "owner", "co_owner")


def _chip(article_id):
    return {"type": "chips", "items": [{"label": "Проверить видимость статьи",
        "capability": "show_seo_visibility", "params": {"article_id": str(article_id)}}]}


async def list_articles(ctx: Context, params):
    query = select(Artifact.id, Artifact.title, Publication.status).join(
        Publication, Publication.artifact_id == Artifact.id).where(
        Artifact.product_id == ctx.product.id, Publication.product_id == ctx.product.id,
        Artifact.kind == "article", Publication.channel == "own_site",
        Publication.status.in_(["published", "unpublished"]))
    if params.status != "all":
        query = query.where(Publication.status == params.status)
    rows = list(ctx.db.execute(query.order_by(Publication.published_at.desc(), Publication.id.desc())
                               .offset((params.page - 1) * 20).limit(21)))
    if not rows:
        return Outcome("На этой странице ранее опубликованных SEO-статей нет.", no_data=True,
                       blocks=[links_block(ctx, "seo")])
    chips = [{"label": (str(title)[:65] + " · открыть")[:80], "capability": "show_seo_visibility",
              "params": {"article_id": str(key)}} for key, title, state in rows[:20]]
    if params.page > 1:
        chips.append({"label": "Предыдущая страница", "capability": "list_seo_visibility",
                      "params": {"page": str(params.page - 1), "status": params.status}})
    if len(rows) > 20 and params.page < 1000:
        chips.append({"label": "Следующая страница", "capability": "list_seo_visibility",
                      "params": {"page": str(params.page + 1), "status": params.status}})
    return Outcome("Ранее опубликованные статьи выбранной компании, состояние по БД.",
        blocks=[{"type": "table", "columns": ["Статья", "Видимость"], "rows": [
                    [str(title)[:200], "Опубликована" if state == "published" else "Скрыта"]
                    for key, title, state in rows[:20]]},
                {"type": "chips", "items": chips}, links_block(ctx, "seo")])


async def show_article(ctx: Context, params):
    try:
        info = inspect_article_visibility(ctx.db, product_id=ctx.product.id, article_id=params.article_id)
    except LookupError:
        return Outcome("Ранее опубликованная статья не найдена в выбранной компании.", no_data=True)
    except VisibilityError:
        return Outcome("Записи о видимости расходятся. Изменение недоступно.", ok=False)
    rev = info["revision"]
    visible = rev["status"] == "published"
    blocks = [{"type": "table", "columns": ["Показатель", "Значение"], "rows": [
        ["Статья", str(info["title"])[:200]], ["Видимость", "Опубликована" if visible else "Скрыта"],
        ["Исходный путь", rev["path"] or "Нет данных"]]}]
    if _allowed(ctx) and (visible or is_enabled(ctx.db, ctx.product.id)):
        blocks.append({"type": "chips", "items": [{
            "label": "Подготовить скрытие" if visible else "Подготовить возвращение",
            "capability": "hide_seo_article" if visible else "restore_seo_article",
            "params": {"article_id": info["article_id"]}}]})
    blocks.append(links_block(ctx, "seo"))
    return Outcome("Состояние видимости по БД, не проверка HTTP или индексации.", blocks=blocks)


async def _describe(ctx, params, action):
    if not _allowed(ctx):
        return Outcome("Видимость статьи меняет только владелец компании.", ok=False)
    try:
        info = inspect_article_visibility(ctx.db, product_id=ctx.product.id, article_id=params.article_id)
    except (LookupError, VisibilityError):
        return Outcome("Статья не найдена или её состояние неоднозначно.", ok=False)
    hide = action == "hide"
    rev = info["revision"]
    if rev["status"] != ("published" if hide else "unpublished"):
        return Outcome("Статья уже находится в запрошенном состоянии.", blocks=[_chip(params.article_id)])
    if not hide and not is_enabled(ctx.db, ctx.product.id):
        return Outcome("SEO-завод выключен; возвращение недоступно.", ok=False)
    return Confirmation("Скрыть статью?" if hide else "Вернуть статью?",
        [str(info["title"])[:200], "Исходный путь: " + (rev["path"] or "Нет данных"),
         "Материал не удаляется. Исходный URL сохраняется. Генерация не запускается.",
         "Изменение видимости не подтверждает изменение поискового индекса."],
        {"article_id": info["article_id"], "revision": rev}, confirm_label="Скрыть" if hide else "Вернуть")


async def _confirm(ctx, stored, via, action):
    if not _allowed(ctx) or via != "button":
        return Outcome("Видимость подтверждается владельцем кнопкой.", ok=False)
    try:
        key = UUID(stored["article_id"])
        revision = stored["revision"]
        if not isinstance(revision, dict) or not revision:
            raise ValueError
        changed = change_article_visibility(ctx.db, product_id=ctx.product.id, article_id=key,
            action=action, actor=ctx.account, expected_revision=revision)
        if not changed:
            raise ValueError
    except (LookupError, ValueError, TypeError, KeyError):
        ctx.db.rollback()
        return Outcome("Видимость не изменена: проверьте состояние, настройки и возможные дубли.", ok=False)
    return Outcome(("Статья скрыта по данным БД." if action == "hide" else "Статья возвращена по данным БД.")
                   + " Индексация не проверялась.", blocks=[_chip(key)])


async def describe_hide(ctx, params):
    return await _describe(ctx, params, "hide")


async def describe_restore(ctx, params):
    return await _describe(ctx, params, "restore")


async def confirm_hide(ctx, stored, via):
    return await _confirm(ctx, stored, via, "hide")


async def confirm_restore(ctx, stored, via):
    return await _confirm(ctx, stored, via, "restore")
