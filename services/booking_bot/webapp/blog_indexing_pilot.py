"""Small editorial trial for existing ServGo URLs; does not change the feed."""
from datetime import datetime
from zoneinfo import ZoneInfo

EDIT_DATE = "2026-12-21"
EDIT_LABEL = "21 декабря 2026"
EDIT_TIMESTAMP = "2026-12-21T11:50:00+03:00"

SECTIONS = {
    "salon-krasoty": {
        "title": "Пример: как вести запись вручную, если клиенты пишут в мессенджер",
        "paragraphs": (
            "Условный пример: клиентка пишет во вторник и просит стрижку после работы. Администратор видит в расписании 18:00–19:00. Стрижка занимает 45 минут, на уборку нужно ещё 10. Значит, визит помещается в это окно; следующий можно начинать не раньше 18:55.",
            "Создайте запись в календаре и привяжите её к карточке клиента. Сохраните услугу, мастера, дату и время. Если клиентка просит перенести визит, сначала обновите существующую запись, а не создавайте вторую и не оставляйте старый слот занятым.",
            "Для передачи смены проверьте три вещи: нет ли визитов без мастера, подтверждены ли записи на завтра и совпадает ли расписание с тем, что уже пообещали клиентам. Онлайн-запись для этого процесса включать не обязательно.",
        ),
    },
    "programma-dlya-zapisi-klientov-po-vremeni": {
        "title": "Пять проверок календаря перед покупкой программы",
        "paragraphs": (
            "Запустите тестовый день по своим правилам, а не по красивой демонстрации. Например, поставьте услугу на 70 минут, перерыв в 13:00 и следующую запись в 15:10. Проверьте, что календарь не предлагает время, если визит пересекает перерыв или уже занятую запись.",
        ),
        "bullets": (
            "Запишите одного клиента вручную и проверьте, исчезло ли это время из онлайн-записи.",
            "Проверьте границу: услуга на 70 минут не должна помещаться в окно на 60 минут.",
            "Перенесите визит: старое время должно освободиться, а новое — заняться.",
            "Отмените запись и проверьте, что клиент и администратор видят один и тот же статус.",
            "Если один кабинет используют два мастера, уточните, умеет ли программа учитывать занятость помещения отдельно от их графиков.",
        ),
    },
    "fill-empty-slots-in-beauty-salon": {
        "title": "Как понять, нужны ли скидки: расчёт на двух окнах",
        "paragraphs": (
            "Условный пример: стрижка стоит 50, расходники и переменная оплата мастера на визит — 30. При полной цене остаётся 20 на покрытие постоянных расходов. Со скидкой 20% цена снижается до 40, остаётся 10. Два визита со скидкой в этом примере дают столько же, сколько один по полной цене.",
            "Сначала предложите удобное время без скидки. Если тестируете скидку, сравнивайте сопоставимые дни и смотрите на сумму после переменных расходов по состоявшимся визитам. Учтите, не перенёс ли клиент уже запланированный визит на более дешёвый слот.",
        ),
    },
}

LINKS = {
    "uchet-klientov": (
        ("salon-krasoty", "Как связать базу клиентов с расписанием салона"),
    ),
    "vedenie-zapisey": (
        ("programma-dlya-zapisi-klientov-po-vremeni", "Как проверить календарь перед покупкой программы"),
        ("fill-empty-slots-in-beauty-salon", "Как заполнить свободные окна в расписании"),
    ),
}


def apply_editorial_pilot(articles: list[dict]) -> list[dict]:
    available = {article["slug"] for article in articles}
    result = []
    for article in articles:
        slug = article["slug"]
        section = SECTIONS.get(slug)
        links = tuple((target, title) for target, title in LINKS.get(slug, ()) if target in available)
        if not section and not links:
            result.append(article)
            continue
        article = {**article}
        if section:
            article["sections"] = (*article["sections"], section)
        if links:
            article["editorial_links"] = links
        if article["updated"] < EDIT_DATE:
            article.update(updated=EDIT_DATE, date_label=EDIT_LABEL)
            if article.get("from_feed"):
                article.update(updated_timestamp=EDIT_TIMESTAMP, modified_since_published=True)
        elif article.get("from_feed"):
            stamp = datetime.fromisoformat(article["updated_timestamp"].replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=ZoneInfo("UTC"))
            if stamp < datetime.fromisoformat(EDIT_TIMESTAMP):
                article.update(updated_timestamp=EDIT_TIMESTAMP, modified_since_published=True)
        result.append(article)
    return result
