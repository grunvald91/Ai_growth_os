"""Bounded confirmed Yandex directory lookup; never imports recipients or sends mail."""
from pathlib import Path

from app.dispatcher.outcome import Confirmation, Context, Outcome, links_block
from app.dispatcher.registry import OrganizationSearchParams
from app.integrations import yandex_organizations as yandex


def _allowed(ctx: Context) -> bool:
    return ctx.studio_role in (None, "owner", "co_owner")


async def describe_search_organizations(ctx: Context, params: OrganizationSearchParams):
    if not _allowed(ctx):
        return Outcome("Поиск с расходом квоты доступен владельцу компании.", ok=False)
    if not yandex.capability()["enabled"]:
        return Outcome("Яндекс API не подключён в Growth. Поиск сейчас недоступен.",
                       blocks=[links_block(ctx, "market_research")], ok=False)
    return Confirmation("Найти организации?",
        [f"Ниша: {params.query}", f"Город: {params.city}",
         "Один запрос к Яндекс Картам, до 25 карточек; расходуется квота API.",
         "Получатели и письма не создаются."],
        params.model_dump(mode="json"), paid=True, confirm_label="Найти")


async def confirm_search_organizations(ctx: Context, stored: dict, via: str) -> Outcome:
    if not _allowed(ctx):
        return Outcome("Текущая роль не разрешает поиск с расходом квоты.", ok=False)
    try:
        params = OrganizationSearchParams.model_validate(stored)
        result = await yandex.search(params.query, params.city,
            quota_path=Path(ctx.settings.products_root) / "_integrations" / "yandex_ppo_usage.sqlite",
            results=25, skip=0)
    except yandex.YandexOrganizationsError:
        return Outcome("Не удалось получить выдачу Яндекс Карт. Проверьте подключение и квоту API.",
                       blocks=[links_block(ctx, "market_research")], ok=False)
    except (TypeError, ValueError):
        return Outcome("Параметры поиска некорректны.", ok=False)
    rows = []
    for item in result["organizations"][:25]:
        rows.append([str(item["name"])[:200], str(item.get("address") or "Не указан")[:300],
                     ", ".join(item.get("categories", [])[:5])[:300] or "Не указаны",
                     str(item.get("website") or "Не указан")[:300]])
    detail = (f"Яндекс Карты: {params.query}, {params.city}. В первой выдаче {len(rows)} карточек. "
              "Это данные справочника, не проверенные email и не список получателей.")
    blocks = ([{"type": "table", "columns": ["Организация", "Адрес", "Категории", "Сайт"], "rows": rows}]
              if rows else [])
    blocks.append(links_block(ctx, "market_research", "mail"))
    return Outcome(detail, blocks=blocks, no_data=not rows)
