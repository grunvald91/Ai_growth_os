"""The VK publication screen belongs to the authenticated ServGo Studio workspace."""
from __future__ import annotations

import hashlib
import html
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, urlencode
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse, JSONResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.content_studio import _owner_product, _studio_form, studio_page_shell
from app.api.content_studio_auth import require_studio_auth, require_studio_csrf
from app.comments.service import CommentService
from app.comments.contracts import ConnectInput
from app.core.config import get_settings
from app.db.session import get_db
from app.models.domain import Artifact, Product, Publication
from app.vk_service import platform_service_token, group_app_verified
from app.vk_wall import VIDEO_ACCESS_MESSAGES, VKVideoAccessError, require_stored_video_access, video_publish_token
from app.social_vk import (
    OAUTH_COOKIE, OAUTH_PATH, VKStore, approved_posts, begin_oauth,
    cancel, connected, connected_options, connect_community, connect_photo_user_key,
    photo_upload_connection, finish_oauth, read_oauth_cookie, schedule,
    community_reference, resolve_community, resolve_publisher_community, verify_community_key, VKKeyVerificationError, client_id, redirect_uri,
    GROUP_OAUTH_COOKIE, GROUP_OAUTH_PATH, community_oauth_config,
    begin_community_oauth, read_community_oauth_cookie, finish_community_oauth,
    begin_admin_group_discovery, read_admin_group_discovery, list_admin_communities,
    read_admin_group_selection, begin_photo_oauth, read_photo_oauth_cookie, finish_photo_oauth,
    photo_access_state, assess_photo_access,
)

router = APIRouter(dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])
MOSCOW = ZoneInfo("Europe/Moscow")


VK_TOKEN_DEEPLINK_SCRIPT = r"""<script>
(() => {
  const input = document.getElementById("sg-vk-community-link");
  const mainInput = document.getElementById("sg-vk-oauth-community-link");
  const link = document.getElementById("sg-vk-token-link");
  const groupLink = document.getElementById("sg-vk-group-link");
  const mainGroupLink = document.getElementById("sg-vk-oauth-group-link");
  const copy = document.getElementById("sg-vk-token-copy");
  const hint = document.getElementById("sg-vk-token-help");
  if (!input || !link || !hint || !copy) return;
  let manualChange = false;

  function communityName(value) {
    const raw = value.trim();
    if (!raw) return null;
    let name = raw;
    if (/^(?:https?:\/\/)?(?:(?:www|m)\.)?vk\.(?:ru|com)\//i.test(raw)) {
      try {
        const url = new URL(/^https?:\/\//i.test(raw) ? raw : "https://" + raw);
        if (url.protocol !== "https:" || url.username || url.password ||
            !["vk.com", "www.vk.com", "m.vk.com", "vk.ru", "www.vk.ru", "m.vk.ru"].includes(url.hostname) ||
            (url.port && url.port !== "443")) return null;
        name = decodeURIComponent(url.pathname.replace(/^\/|\/$/g, ""));
      } catch (_) { return null; }
    } else if (raw.includes("/") || raw.includes(":") || raw.includes("?") || raw.includes("#")) {
      return null;
    }
    if (/^[1-9]\d{0,14}$/.test(name)) name = "club" + name;
    if (/^(?:id|app)\d+$/i.test(name)) return null;
    if (/^(?:club|public|event)\d+$/i.test(name) &&
        !/^(?:club|public|event)[1-9]\d{0,14}$/i.test(name)) return null;
    return /^(?:club|public|event)[1-9]\d{0,14}$/i.test(name) ||
           /^[A-Za-z][A-Za-z0-9_.]{2,99}$/.test(name) ? name : null;
  }

  function updateGroupLink(anchor, value) {
    if (!anchor) return;
    const name = communityName(value);
    if (!name) { anchor.removeAttribute("href"); anchor.hidden = true; }
    else { anchor.href = "https://vk.ru/" + encodeURIComponent(name); anchor.hidden = false; }
  }

  function update() {
    updateGroupLink(groupLink, input.value);
    updateGroupLink(mainGroupLink, mainInput ? mainInput.value : "");
    const name = communityName(input.value);
    // No href at all until we know which community the user is managing.
    // The old /groups fallback silently took the user to the wrong page.
    if (!name) {
      link.removeAttribute("href");
      link.hidden = true;
      copy.hidden = true;
      hint.textContent = input.value.trim()
        ? "Проверьте адрес: нужна ссылка на сообщество vk.com/название."
        : "Вставьте ссылку на своё сообщество выше — появится переход прямо к ключам API.";
      return;
    }
    link.href = "https://vk.ru/" + encodeURIComponent(name) + "?act=tokens";
    link.hidden = false;
    copy.hidden = false;
    hint.textContent = "Если ВКонтакте открыл приложение вместо настроек, скопируйте ссылку и вставьте её в адресную строку браузера.";
  }

  input.addEventListener("input", () => { manualChange = true; update(); });
  // Reuse the group address already entered in the one-click connection form.
  if (mainInput) {
    if (!input.value.trim() && mainInput.value.trim()) input.value = mainInput.value;
    mainInput.addEventListener("input", () => {
      if (!manualChange) { input.value = mainInput.value; update(); }
    });
  }
  copy.addEventListener("click", async () => {
    if (!link.href || link.hidden) return;
    try {
      await navigator.clipboard.writeText(link.href);
      hint.textContent = "Ссылка на настройки скопирована. Вставьте её в адресную строку браузера.";
    } catch (_) {
      hint.textContent = "Не удалось скопировать автоматически. Откройте ссылку на настройки выше.";
    }
  });
  update();
})();
</script>"""


def esc(value):
    return html.escape(str(value or ""), quote=True)


def feedback(key):
    return {"connected": "Сообщество VK подключено. Проверьте первую публикацию.",
            "scheduled": "Публикация поставлена в очередь.",
            "video_access_checked": "VK подтвердил права пользователя на видео. Подтвердите отправку.",
            "photo_checked": "VK разрешил запрос сервера загрузки фото. Полная публикация с фотографией подтверждается только после отправки тестового поста.",
            "photo_connected": "Пользовательский доступ к фотографиям сохранён и проверен. Теперь можно отправить один утверждённый пост с изображением.",
            "cancelled": "Запланированная публикация отменена.",
            "checked": "Результат ручной проверки сохранён.",
            "disconnected": "VK отключён, будущие публикации отменены.",
            "connected_key": "Подключены текстовые публикации и чтение комментариев. Отправку тестового поста и ответа нужно проверить отдельно.",
            "disconnected_callback_pending": "ServGo отключён. VK не подтвердил удаление старого Callback-сервера; его события больше не принимаются.",
            "photo_oauth_connected": "VK подтвердил пользовательский доступ к загрузке фотографий.",
            "callback_connected": "Callback API настроен: VK подтвердил сервер и подписку на новые комментарии.",
            "connected_via_vk": "Разрешение ВКонтакте сохранено. Реальная отправка ещё не подтверждена: опубликуйте один утверждённый тестовый пост.",
            "connected_post_only": "Ключ сообщества сохранён для текстовых публикаций. Чтение комментариев пока недоступно: сервисный ключ не настроен или проверка чтения не прошла.",
            }.get(key, "")


def _can_begin_community_oauth(settings, request: Request) -> bool:
    try:
        community_oauth_config(settings)
    except ValueError:
        return False
    if group_app_verified(settings):
        return True
    # Until the first real success, only an operator may try legacy OAuth.
    # Use exactly the same allowlist and organization scope as /studio/tune.
    return _is_tune_owner(settings, request)


def _is_tune_owner(settings, request: Request) -> bool:
    """Mirror /studio/tune's operator allowlist and company-scope rule."""
    login = getattr(request.state, "studio_login", None)
    allowed = {name.strip() for name in
               (settings.studio_tune_usernames or "").split(",") if name.strip()}
    return (bool(login) and login in allowed
            and getattr(request.state, "studio_product_ids", None) is None)


def _vk_owner_settings_link(settings, request: Request, product_id: UUID) -> str:
    """Only link to the operator-only screen if this account can access it."""
    if not _is_tune_owner(settings, request):
        return ""
    # Internal relative route; no external redirect, token or company data.
    return (' <a href="/studio/tune/vk" class="sg-footnote"'
            ' aria-label="Настройки подключения ВКонтакте в ServGo">'
            'Настроить подключение VK</a>')


def connection_error(key):
    return {
        "bad_link": "Не удалось распознать ссылку. Скопируйте адрес страницы сообщества из ВКонтакте.",
        "bad_key": "Ключ не указан либо содержит недопустимые символы. Вставьте ключ доступа из «Работа с API» вашего сообщества.",
        "group_lookup_failed": "Адрес принят, но ВКонтакте не подтвердил сообщество по короткому имени. Попробуйте ссылку вида vk.ru/club123456; ключ и разрешения проверяются отдельно.",
        "key_rights_failed": "Адрес сообщества принят, но VK не завершил проверку ключа. Это не обязательно означает недостаток разрешений; проверьте повторно после обновления страницы.",
        "key_permissions_unverified": "VK не смог подтвердить действительность ключа и его разрешения через API. Ключ не сохранён. Повторите попытку; дополнительные разрешения могут не требоваться.",
        "key_wall_missing": "VK ответил, но разрешение «Стена» в правах этого ключа не найдено. Проверьте выбранный ключ в разделе «Работа с API».",
        "key_group_unverified": "Право на стену подтверждено, но VK не подтвердил, что ключ принадлежит именно указанному сообществу. Ключ не сохранён. Если адрес и ключ верны, причина может быть в доступности метода VK API.",
        "save_failed": "Не удалось сохранить подключение. Проверьте настройки и повторите.",
        "already_connected": "Сообщество уже подключено через VK ID. Ограниченный ключ не заменит действующее подключение.",
        "vk_not_configured": "VK ID пока не настроен на сервере ServGo. Нужны ID приложения VK и разрешённый HTTPS-адрес возврата.",
        "vk_id_input": "Проверьте ссылку на сообщество и настройки VK ID. Адрес вида vk.com/название подходит.",
        "comments_connect_failed": "Не удалось проверить чтение комментариев VK. Проверьте сервисный ключ, доступность стены и права сообщества.",
        **VIDEO_ACCESS_MESSAGES,
        "video_oauth_not_configured": "Подключение через VK сейчас недоступно. Можно сохранить пользовательский ключ вручную.",
        "video_oauth_cancelled": "Подключение прав на видео отменено. Видео не отправлено.",
        "video_connect_failed": "VK не подтвердил пользовательский доступ к видео. Прежний ключ не изменён. Проверьте права и повторите подключение.",
        "photo_check_failed": "Подключение к VK активно, но право загрузки фото не подтверждено. Ключ сообщества может разрешать публикацию текста, но не фото. Для фото может понадобиться отдельный пользовательский доступ с правами photos и wall.",
        "photo_connect_failed": "Не удалось подтвердить пользовательский доступ к фото. Нужен ключ вашего собственного приложения VK API с правами photos и wall, принадлежащий администратору этого сообщества. Токен VK ID и ключ сообщества для этого не подходят.",
        "disconnect_not_confirmed": "Подтвердите отключение сообщества в настройках.",
        "publish_not_confirmed": "Подтвердите отправку поста в подключённое сообщество ВКонтакте.",
        "publish_not_ready": "Публикация пока недоступна: проверьте подключение, состояние картинки и согласование поста.",
        "publish_duplicate": "Этот материал уже поставлен в очередь либо опубликован. Проверьте историю VK.",
        "publish_bad_time": "Укажите корректное время публикации в будущем.",
        "publish_disabled": "Автопубликация ВКонтакте отключена на сервере. Проверьте настройки работника.",

        "callback_setup_failed": "VK не подтвердил настройку Callback API. Публикации продолжают работать; проверьте разрешения сообщества и повторите подключение.",
        "media_publish_failed": "Материал не поставлен в очередь: проверьте его версию, разрешения и выбранное сообщество.",
        "group_oauth_input": "Не удалось начать авторизацию сообщества VK. Проверьте ссылку или воспользуйтесь подключением по ключу.",
        "group_oauth_not_configured": "Авторизация через VK сейчас недоступна. Пока можно подключить ключ сообщества вручную.",
    }.get(key, "")


@router.get("/studio/products/{product_id}/vk", response_class=HTMLResponse)
def vk_page(product_id: UUID, request: Request, done: str = "", error: str = "",
            post_id: UUID | None = None, db: Session = Depends(get_db),
            settings=Depends(get_settings)):
    product = _owner_product(db, product_id)
    channel = connected(db, product_id)
    posts = approved_posts(db, product_id)
    options = "".join(
        f'<option value="{p.id}"{" selected" if p.id == post_id else ""}>{esc(p.title[:85])}</option>'
        for p in posts
    )
    rows = db.scalars(select(Publication).where(
        Publication.product_id == product_id, Publication.channel == "vk",
    ).order_by(Publication.created_at.desc()).limit(30))
    statuses = {"scheduled": "Запланировано", "sending": "Отправляется",
                "processing": "Видео принято VK — ожидает подтверждения обработки",
                "delivery_unknown": "Требует проверки", "published": "Опубликовано",
                "cancelled": "Отменено", "failed_before_send": "Не отправлено"}
    history = ""
    issues = {}
    for issue in db.scalars(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.kind == "vk_publish_issue",
    ).order_by(Artifact.created_at.desc()).limit(60)):
        try:
            issue_data = json.loads(issue.content)
            issues.setdefault(issue_data.get("publication_id"), issue_data.get("reason", ""))
        except (ValueError, TypeError):
            continue
    for row in rows:
        buttons = ""
        intent = db.scalar(select(Artifact).where(
            Artifact.product_id == product_id, Artifact.kind == "vk_publish_intent",
            Artifact.title == "VK schedule " + str(row.id)))
        try:
            media_mode = json.loads(intent.content).get("media_mode") if intent else None
        except (ValueError, TypeError, AttributeError):
            media_mode = None
        native_label = {"video": "видео", "story": "история"}.get(media_mode, "пост")
        if row.status == "scheduled":
            buttons = (f'<form method="post" action="/studio/products/{product_id}/vk/cancel">'
                       f'<input type="hidden" name="publication_id" value="{row.id}">'
                       '<button class="btn secondary small">Отменить</button></form>')
        elif row.status in {"delivery_unknown", "processing"}:
            buttons = (f'<form method="post" action="/studio/products/{product_id}/vk/reconcile" class="sg-fields sg-compact-form">'
                       f'<input type="hidden" name="publication_id" value="{row.id}">'
                       f'<label class="sg-field">Результат после проверки VK ({native_label}) '
                       '<select name="outcome"><option value="published">Материал опубликован</option>'
                       + ('<option value="not_sent">Материала нет</option>' if row.status == "delivery_unknown" else "")
                       + '</select></label>'
                       '<label class="sg-field">ID материала (если опубликован) '
                       '<input name="post_id" type="number" min="1"></label>'
                       '<label><input type="checkbox" name="confirmed" value="yes" required> '
                       'Я лично проверил выбранное сообщество и формат материала</label>'
                       '<button class="btn secondary small">Сохранить проверку</button></form>')
        stamp = row.scheduled_at.astimezone(MOSCOW).strftime("%d.%m.%Y %H:%M") if row.scheduled_at else "—"
        reference = (f'<small>{esc(row.external_reference)}</small>' if row.external_reference else "")
        issue = issues.get(str(row.id), "") if row.status == "failed_before_send" else ""
        note = f'<small role="status">{esc(issue)}</small>' if issue else ""
        row_label = statuses.get(row.status, row.status)
        history += (f'<li class="sg-publication-row"><div><b>{esc(row_label)}</b>'
                    f'<small>{esc(stamp)} МСК</small>{reference}{note}</div>{buttons}</li>')
    alert = f'<p role="status" class="sg-notice">{esc(feedback(done))}</p>' if feedback(done) else ""
    if connection_error(error):
        alert += f'<p role="alert" class="sg-notice">{esc(connection_error(error))}</p>'
    if channel:
        current = (f'<div class="sg-channel-line"><span class="sg-link-dot">✓</span><div>'
                   f'<b>{esc(channel.account_name)}</b><small>Сообщество VK · ID {esc(channel.account_id)}</small></div>' +
                   ('<span class="sg-channel-status">Ключ сообщества · можно проверить текстовую публикацию</span></div>'
                    if channel.is_community_token else
                    '<span class="sg-channel-status">VK ID · права отправки не подтверждены</span></div>'))
        reply_channel = CommentService(db, settings).channel(product_id, "vk")
        replies_ready = bool(reply_channel and reply_channel.status == "connected"
                             and reply_channel.account_id == channel.account_id
                             and (not channel.is_community_token or platform_service_token(settings)))
        current += (
            f'<a class="btn ghost small" href="/studio/products/{product_id}/vk/settings">'
            '⚙ Настройки ВКонтакте</a>'
        )
        current += (f'<a class="btn secondary small" href="/studio/products/{product_id}/vk/wall">Стена ВКонтакте</a>')
        current += f'<a class="btn primary small" href="/studio/products/{product_id}/vk/inbox/all">Сообщения ВКонтакте</a>'
        options_vk = connected_options(db, product_id)
        current += '<p>Подключённые сообщества для публикаций: ' + ", ".join(
            esc(ch.account_name) + " (ID " + esc(ch.account_id) + ")" for ch in options_vk) + '</p>'
        if _can_begin_community_oauth(settings, request):
            try:
                client_id(settings)
                current += (f'<form method="post" action="/studio/products/{product_id}/vk/group-discover">'
                            '<input type="hidden" name="additional" value="yes">'
                            '<button class="btn secondary" type="submit">Добавить сообщество VK</button></form>')
            except ValueError:
                pass
        if photo_access_state(db, channel) == "consent_required":
            current += (
                '<p class="sg-footnote">VK запросил дополнительный доступ для публикаций с фото.</p>'
                f'<a class="btn secondary small" href="/studio/products/{product_id}/vk/settings">Завершить подключение VK</a>'
            )
        if channel.is_community_token and channel.expires_at:
            current += '<p class="sg-footnote">Доступ VK ограничен по сроку. Для продления подключите сообщество заново до окончания действия ключа.</p>'
        if replies_ready:
            current += '<p class="sg-footnote">Комментарии: подключены, отправка ответов не проверена.</p>'
        else:
            owner_help = (_vk_owner_settings_link(settings, request, product_id)
                          if channel.is_community_token and not platform_service_token(settings) else "")
            current += ('<p class="sg-footnote">Комментарии: не подключены.'
                        + owner_help + '</p>')
    else:
        current = '<p class="sg-muted">Сообщество ещё не подключено.</p>'
    group_oauth_ready = _can_begin_community_oauth(settings, request)
    pilot_mode = group_oauth_ready and not group_app_verified(settings)
    settings_link = _vk_owner_settings_link(settings, request, product_id)
    try:
        client_id(settings)
        discovery_ready = group_oauth_ready and bool(getattr(request.state, "studio_login", None))
    except ValueError:
        discovery_ready = False
    discovery_form = (f"""
 <form method="post" action="/studio/products/{product_id}/vk/group-discover" class="sg-fields sg-compact-form">
  <button class="btn primary" type="submit">Выбрать моё сообщество ВКонтакте</button>
  <p class="sg-footnote">Войдите в VK, выберите сообщество, которым управляете, и подтвердите разрешения. Ключи копировать не нужно.</p>
 </form>""" if discovery_ready else "")
    oauth_first = (f"""
 {discovery_form}
 <form method="post" action="/studio/products/{product_id}/vk/group-connect" class="sg-fields sg-compact-form">
  <label class="sg-field"><span>Ссылка на сообщество ВКонтакте <a id="sg-vk-oauth-group-link" target="_blank" rel="noopener noreferrer" hidden>Открыть указанное сообщество</a></span>
   <input id="sg-vk-oauth-community-link" type="text" name="community_link" maxlength="255" autocomplete="url"
     placeholder="https://vk.com/my_community" required></label>
  <button class="btn primary" type="submit">{"Проверить вход ВКонтакте" if pilot_mode else "Подключить по ссылке через VK"}</button>
  <p class="sg-footnote">Вы перейдёте во ВКонтакте, чтобы подтвердить доступ ServGo.
  Ключи копировать не требуется. Подключение станет активным только после проверки прав.
  {"Пробный режим: совместимость с вашим VK-приложением ещё не подтверждена." if pilot_mode else ""}{settings_link if pilot_mode else ""}</p>
 </form>""" if group_oauth_ready else
 ('<p class="sg-footnote">Авторизация одним нажатием пока не настроена.'
  + settings_link
  + '</p>' if settings_link else
  '<p class="sg-footnote">Подключение одним нажатием пока недоступно. Используйте ключ сообщества ниже.</p>'))
    enabled = bool(settings.content_vk_autopost_enabled)
    can_schedule = bool(channel and posts and enabled)
    status = ("Отправка по расписанию включена на сервере."
              if enabled else "Отправка на сервере выключена. Планирование сохраняется, но публикации не уходят.")
    onboarding_tools = f"""
 {oauth_first}
 <details {"open" if not group_oauth_ready else ""}><summary>{"Подключить по ключу сообщества (резервный способ)" if group_oauth_ready else "Подключить сообщество сейчас (по ключу)"}</summary>
 <form method="post" action="/studio/products/{product_id}/vk/community-key" class="sg-fields sg-compact-form">
  <label class="sg-field"><span>Ссылка на сообщество <a id="sg-vk-group-link" target="_blank" rel="noopener noreferrer" hidden>Открыть указанное сообщество</a></span>
   <input id="sg-vk-community-link" name="community_link" type="text" maxlength="255" autocomplete="off"
      placeholder="https://vk.com/my_community" required></label>
  <p class="sg-footnote" id="sg-vk-token-help" role="status" aria-live="polite">Вставьте ссылку на своё сообщество выше — появится переход прямо к ключам API.</p>
  <label class="sg-field"><span>Ключ сообщества <a id="sg-vk-token-link" target="_blank" rel="noopener noreferrer" hidden>Открыть ключи API моего сообщества</a></span>
   <input name="access_token" type="password" maxlength="8000" autocomplete="off"
      placeholder="Ключ из настроек сообщества" required></label>
  <button id="sg-vk-token-copy" type="button" class="btn secondary small" hidden>Скопировать ссылку на настройки в браузере</button>
  <button class="btn primary" type="submit">Проверить и подключить публикации</button>
 </form>
 <details open><summary>Как получить ключ сообщества? Пошаговая инструкция</summary>
  <p class="sg-footnote"><strong>Сначала включите двухфакторную аутентификацию (2FA) для VK ID.</strong>
  Это дополнительная защита аккаунта: при входе, кроме пароля, требуется ещё одно подтверждение.
  Если 2FA выключена, ВКонтакте предложит включить её перед созданием ключа.</p>
  <ol class="sg-footnote">
    <li>Откройте <strong>своё сообщество ВКонтакте</strong> (ссылка выше).</li>
    <li>Перейдите в <strong>Управление</strong> сообществом, затем нажмите <strong>«Дополнительно»</strong>.</li>
    <li>Откройте <strong>«Работа с API» → «Ключи доступа»</strong>.</li>
    <li>Нажмите <strong>«Создать ключ»</strong>, предоставьте необходимые права на управление и работу со стеной и подтвердите создание в VK.</li>
    <li>Скопируйте полученный ключ и вставьте его в поле <strong>«Ключ сообщества»</strong> выше.</li>
  </ol>
  <p class="sg-footnote">Если адрес содержит номер, например vk.ru/club123456, ServGo извлечёт ID автоматически — отдельно искать его не нужно.
  Ключ храните в секрете; никому не отправляйте его в сообщениях или чатах.</p>
 </details>
 </details>
 <p class="sg-footnote">Посты без изображения можно отправлять ключом сообщества. Для постов с фото ВКонтакте может потребовать авторизацию пользователя с правами photos и wall: ключ сообщества иногда не допускается к загрузке фото. Если ВК отклонит загрузку, ServGo покажет ошибку и НЕ опубликует один текст без фотографии. Для чтения комментариев может потребоваться отдельный доступ; успешное подключение ещё не доказывает права публикации.</p>
"""
    body = f"""
<section class="sg-surface">
 <div class="sg-section-head"><div><span class="sg-overline">КАНАЛЫ</span><h2>ВКонтакте</h2>
 <p>{"Сообщество подключено. Управление доступами — в настройках." if channel else "Скопируйте ссылку на ваше сообщество из ВКонтакте. Числовой ID искать не нужно."}</p></div></div>
 {alert}{current}
 {onboarding_tools if channel is None else ""}
</section>
<section class="sg-surface">
 <div class="sg-section-head"><div><span class="sg-overline">АВТОПУБЛИКАЦИЯ</span>
 <h2>Готовые посты VK</h2><p>{esc(status)}</p></div></div>
 <form method="post" action="/studio/products/{product_id}/vk/schedule" class="sg-fields sg-compact-form">
  <label class="sg-field"><span>Утверждённый материал</span>
   <select name="post_id" required>{options}</select></label>
  <label class="sg-field"><span>Дата и время (Москва)</span>
   <input type="datetime-local" name="when"></label>
  <label><input type="checkbox" name="confirmed" value="yes" required>
   Я проверил материал и разрешаю публикацию в подключённом сообществе</label>
  <button name="mode" value="scheduled" class="btn secondary" type="submit"
   {"disabled" if not can_schedule else ""}>Запланировать</button>
  <button name="mode" value="now" class="btn primary" type="submit"
   {"disabled" if not can_schedule else ""}>Опубликовать сейчас</button>
 </form>
 <p class="sg-footnote">Отправляются утверждённые посты VK — с проверенной картинкой или без неё. Перед отправкой изображение проверяется снова. Если ключ не разрешает загрузку фотографии, текст отдельно не публикуется, а ошибка отображается в истории. Неизвестный результат отправки не повторяется автоматически.</p>
</section>
<section class="sg-surface">
 <h2>История VK</h2><ul class="sg-publication-list">
 {history or '<li class="sg-muted">Публикаций пока нет.</li>'}</ul>
</section>
"""
    if channel is None:
        body += VK_TOKEN_DEEPLINK_SCRIPT
    # This HTML contains same-origin POST forms protected by require_studio_csrf.
    # no-referrer can turn their Origin into "null" and suppress Referer in
    # browsers, so do not use it on the form page. same-origin keeps the
    # document URL private from third-party VK links while allowing own forms.
    return HTMLResponse(studio_page_shell(product, active="channels", title="Публикации ВКонтакте",
        subtitle="Авторизация, очередь и история отправок", body=body),
        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "same-origin"})


@router.post("/studio/products/{product_id}/vk/group-discover")
async def vk_group_discover(product_id: UUID, request: Request,
                            db: Session = Depends(get_db), settings=Depends(get_settings)):
    _owner_product(db, product_id)
    login = getattr(request.state, "studio_login", None)
    if not login or not _can_begin_community_oauth(settings, request):
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?error=group_oauth_not_configured", status_code=303)
    try:
        fields = await _studio_form(request)
        url, cookie = begin_admin_group_discovery(settings, product_id, owner_login=login,
                                                 additional=fields.get("additional") == "yes")
    except ValueError:
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?error=group_oauth_input", status_code=303)
    response = RedirectResponse(url, status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.set_cookie(OAUTH_COOKIE, cookie, max_age=600, path=OAUTH_PATH,
                        secure=settings.app_env.casefold() in {"prod", "production"},
                        httponly=True, samesite="lax")
    return response


def _check_discovery_owner(db, settings, request, payload):
    login = getattr(request.state, "studio_login", None)
    if not login or payload.get("owner_login") != login:
        raise ValueError("Войдите в ServGo под тем же аккаунтом")
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and payload["product_id"] not in scope:
        raise ValueError("Нет доступа к организации")
    if not _can_begin_community_oauth(settings, request):
        raise ValueError("Авторизация VK недоступна")
    return _owner_product(db, UUID(payload["product_id"]))


def _group_picker_page(product, groups, *, additional=False):
    product_id = product.id
    options = "".join(
        f'<option value="{esc(ticket)}">{esc(name)} · ID {esc(gid)}</option>'
        for gid, name, ticket in groups)
    form = (f'<form method="post" action="/studio/products/{product_id}/vk/group-connect" '
            f'class="sg-fields sg-compact-form"><label class="sg-field">Сообщество '
            f'<select name="selection_ticket" required>{options}</select></label>'
            f'<input type="hidden" name="additional" value="{"yes" if additional else "no"}">'
            '<button class="btn primary" type="submit">Подтвердить доступ сообщества</button></form>'
            if options else '<p>VK не вернул сообществ, где вы администратор.</p>')
    body = (f'<section class="sg-surface"><h2>Выберите сообщество ВКонтакте</h2>{form}'
            f'<p><a href="/studio/products/{product_id}/vk">Вернуться к настройкам VK</a></p></section>')
    return HTMLResponse(studio_page_shell(product, active="channels", title="ВКонтакте",
        subtitle="Выбор администрируемого сообщества", body=body),
        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "same-origin"})


@router.post("/studio/products/{product_id}/vk/group-connect")
async def vk_group_connect(product_id: UUID, request: Request,
                           db: Session = Depends(get_db), settings=Depends(get_settings)):
    _owner_product(db, product_id)
    if not _can_begin_community_oauth(settings, request):
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?error=group_oauth_not_configured", status_code=303)
    fields = await _studio_form(request)
    try:
        login = getattr(request.state, "studio_login", None)
        reference = fields.get("community_link", "")
        additional = fields.get("additional") == "yes"
        if fields.get("selection_ticket"):
            if not login:
                raise ValueError("Необходим вход в ServGo")
            reference = read_admin_group_selection(settings, fields["selection_ticket"],
                                                   product_id, login, additional=additional)
        url, cookie = await begin_community_oauth(
            settings, product_id, reference, owner_login=login, additional=additional)
    except ValueError:
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?error=group_oauth_input", status_code=303)
    response = RedirectResponse(url, status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.set_cookie(GROUP_OAUTH_COOKIE, cookie, max_age=600,
                        path=GROUP_OAUTH_PATH,
                        secure=settings.app_env.casefold() in {"prod", "production"},
                        httponly=True, samesite="lax")
    return response


def _video_source_id(db, product_id, value):
    if not value:
        return None
    from app.vk_media import modes
    try:
        source_id = UUID(str(value))
    except (ValueError, TypeError):
        return None
    source = db.get(Artifact, source_id)
    return source_id if source and source.product_id == product_id and modes(source) == ("video",) else None


def _vk_media_location(db, product_id, connection_id, *, video=False, source_id=None,
                       settings_page=False, done="", error=""):
    """Build a same-company destination for OAuth/manual setup and result."""
    base = f"/studio/products/{product_id}/vk"
    channel = connected(db, product_id, connection_id)
    if channel is None:
        return base + "?" + urlencode({"error": "publish_not_ready"})
    source_id = _video_source_id(db, product_id, source_id) if video else None
    query = {"connection_id": str(channel.id)} if video or channel.additional else {}
    if done:
        query["done"] = done
    if error:
        query["error"] = error
    if video and source_id and not settings_page:
        return f"{base}/publish/{source_id}?" + urlencode(query)
    if video:
        query["media_mode"] = "video"
        if source_id:
            query["source_id"] = str(source_id)
    return base + "/settings?" + urlencode(query)


@router.get(GROUP_OAUTH_PATH)
async def vk_group_callback(request: Request, state: str = "", code: str = "",
                            error: str = "", db: Session = Depends(get_db),
                            settings=Depends(get_settings)):
    try:
        cookie = request.cookies.get(GROUP_OAUTH_COOKIE)
        try:
            photo = read_photo_oauth_cookie(settings, cookie, state)
        except ValueError:
            photo = None
        if photo is not None:
            _check_discovery_owner(db, settings, request, photo)
            product_id = UUID(photo["product_id"])
            is_video = photo.get("video") is True
            if is_video:
                # The intent and destination are signed in the OAuth cookie.
                # A scope check happens before saving/replacing the prior grant.
                result, failed = "", ""
                if error:
                    failed = "video_oauth_cancelled"
                else:
                    try:
                        await finish_photo_oauth(db, settings, photo, code)
                        result = "video_access_checked"
                    except VKVideoAccessError as exc:
                        db.rollback()
                        failed = exc.code
                    except (ValueError, LookupError, OSError, TypeError):
                        db.rollback()
                        failed = "video_connect_failed"
                location = _vk_media_location(db, product_id, photo["connection_id"], video=True,
                    source_id=photo.get("source_id"), done=result, error=failed)
            else:
                if error:
                    raise ValueError("Подключение фотографий отменено")
                await finish_photo_oauth(db, settings, photo, code)
                try:
                    await assess_photo_access(db, settings, product_id, connection_id=photo["connection_id"])
                except (ValueError, LookupError, OSError, TypeError):
                    db.rollback()
                location = _vk_media_location(db, product_id, photo["connection_id"],
                                              done="photo_oauth_connected")
            response = RedirectResponse(location,
                status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            response.delete_cookie(GROUP_OAUTH_COOKIE, path=GROUP_OAUTH_PATH)
            return response
        payload = read_community_oauth_cookie(settings, cookie, state)
        if (payload.get("owner_login") is not None
                and payload["owner_login"] != getattr(request.state, "studio_login", None)):
            raise ValueError("Войдите в ServGo под тем же аккаунтом, с которого начали подключение")
        scope = getattr(request.state, "studio_product_ids", None)
        if scope is not None and payload["product_id"] not in scope:
            raise ValueError("Нет доступа к организации")
        _owner_product(db, UUID(payload["product_id"]))
        if not _can_begin_community_oauth(settings, request):
            raise ValueError("Авторизация VK больше недоступна")
        if error:
            raise ValueError("Подключение отменено во ВКонтакте")
        row = await finish_community_oauth(db, settings, payload, code)
        result = "connected_via_vk"
        primary = connected(db, row.product_id)
        if primary and primary.id != row.id:
            # Additional communities have their own webhook, but keep the
            # primary comment channel untouched.
            from app.vk_callbacks import setup_callback
            try:
                await setup_callback(db, settings, row.product_id, connection_id=row.id)
            except (ValueError, LookupError, OSError, TypeError):
                db.rollback()
            response = RedirectResponse(f"/studio/products/{row.product_id}/vk?done=connected_via_vk",
                status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
            response.delete_cookie(GROUP_OAUTH_COOKIE, path=GROUP_OAUTH_PATH)
            return response
        try:
            await assess_photo_access(db, settings, row.product_id)
        except (ValueError, LookupError, OSError, TypeError):
            db.rollback()
        if platform_service_token(settings):
            try:
                token = VKStore(settings.products_root).load_token(row.id)
                await CommentService(db, settings).connect(
                    row.product_id, ConnectInput(platform="vk",
                        account_id=payload["group_id"], token=token))
                result = "connected_key"
            except (ValueError, LookupError):
                db.rollback()  # publication key is already committed
        # Registration is additive. A rejected Callback API must never undo
        # a successful OAuth connection or existing publishing credentials.
        from app.vk_callbacks import setup_callback
        try:
            await setup_callback(db, settings, UUID(payload["product_id"]))
        except (ValueError, LookupError, OSError, TypeError):
            db.rollback()
        response = RedirectResponse(
            f"/studio/products/{payload['product_id']}/vk?done={result}", status_code=303)
    except (ValueError, LookupError) as exc:
        db.rollback()
        response = HTMLResponse(
            '<!doctype html><html lang="ru"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Подключение ВКонтакте</title><p>Не удалось подтвердить доступ: '
            + esc(str(exc))
            + '</p><p>Вернитесь в Studio. Можно использовать подключение по ключу.</p></html>',
            status_code=422)
    response.delete_cookie(GROUP_OAUTH_COOKIE, path=GROUP_OAUTH_PATH)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post("/studio/products/{product_id}/vk/connect")
async def vk_connect(product_id: UUID, request: Request, db: Session = Depends(get_db),
                     settings=Depends(get_settings)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    try:
        url, cookie = begin_oauth(settings, product_id, fields.get("community_link", fields.get("group_id", "")),
                                  owner_login=getattr(request.state, "studio_login", None))
    except ValueError as exc:
        key = "vk_not_configured" if ("SOCIAL_VK_CLIENT_ID" in str(exc) or "HTTPS origin VK" in str(exc)) else "vk_id_input"
        return RedirectResponse(f"/studio/products/{product_id}/vk?error={key}", status_code=303)
    response = RedirectResponse(url, status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.set_cookie(OAUTH_COOKIE, cookie, max_age=600, path=OAUTH_PATH,
                        secure=settings.app_env.casefold() in {"prod", "production"},
                        httponly=True, samesite="lax")
    return response


@router.post("/studio/products/{product_id}/vk/community-key")
async def vk_community_key(product_id: UUID, request: Request,
                           db: Session = Depends(get_db), settings=Depends(get_settings)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    token = fields.get("access_token", "")
    reference = fields.get("community_link", fields.get("group_id", ""))
    try:
        community_reference(reference)
    except ValueError:
        return RedirectResponse(f"/studio/products/{product_id}/vk?error=bad_link", status_code=303)
    if not token or len(token) > 8000 or any(ord(ch) < 32 for ch in token):
        return RedirectResponse(f"/studio/products/{product_id}/vk?error=bad_key", status_code=303)
    try:
        account_id, name = await resolve_publisher_community(token, reference)
    except ValueError:
        return RedirectResponse(f"/studio/products/{product_id}/vk?error=group_lookup_failed",
                                status_code=303)
    try:
        await verify_community_key(token, account_id)
    except VKKeyVerificationError as exc:
        reason_to_error = {
            "permissions_unverified": "key_permissions_unverified",
            "wall_missing": "key_wall_missing",
            "group_unverified": "key_group_unverified",
        }
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?error={reason_to_error[exc.reason]}",
            status_code=303)
    except ValueError:
        return RedirectResponse(f"/studio/products/{product_id}/vk?error=key_rights_failed",
                                status_code=303)
    existing = connected(db, product_id)
    if existing is not None and not existing.is_community_token:
        return RedirectResponse(f"/studio/products/{product_id}/vk?error=already_connected",
                                status_code=303)
    try:
        connect_community(db, settings, product_id, account_id, token, name=name)
    except (LookupError, ValueError):
        db.rollback()
        return RedirectResponse(f"/studio/products/{product_id}/vk?error=save_failed", status_code=303)
    # A community key can write text, but reading public posts needs a separate
    # operator-owned VK service key. Never claim comments work without probing.
    if not platform_service_token(settings):
        return RedirectResponse(f"/studio/products/{product_id}/vk?done=connected_post_only",
                                status_code=303)
    try:
        await CommentService(db, settings).connect(
            product_id, ConnectInput(platform="vk", account_id=account_id, token=token))
    except (LookupError, ValueError):
        db.rollback()
        return RedirectResponse(f"/studio/products/{product_id}/vk?done=connected_post_only",
                                status_code=303)
    return RedirectResponse(f"/studio/products/{product_id}/vk?done=connected_key",
                            status_code=303)


@router.post("/studio/products/{product_id}/vk/connect-comments")
async def vk_connect_comments(product_id: UUID, db: Session = Depends(get_db),
                              settings=Depends(get_settings)):
    """Reconnect an already verified community without asking for its key again."""
    _owner_product(db, product_id)
    channel = connected(db, product_id)
    if channel is None or not channel.is_community_token or not platform_service_token(settings):
        return RedirectResponse(f"/studio/products/{product_id}/vk?error=comments_connect_failed",
                                status_code=303)
    try:
        key = VKStore(settings.products_root).load_token(channel.id)
        await CommentService(db, settings).connect(
            product_id, ConnectInput(platform="vk", account_id=channel.account_id, token=key))
    except (ValueError, LookupError):
        db.rollback()
        return RedirectResponse(f"/studio/products/{product_id}/vk?error=comments_connect_failed",
                                status_code=303)
    return RedirectResponse(f"/studio/products/{product_id}/vk?done=connected_key", status_code=303)


@router.get(OAUTH_PATH)
async def vk_callback(request: Request, state: str = "", code: str = "", device_id: str = "",
                      error: str = "", db: Session = Depends(get_db),
                      settings=Depends(get_settings)):
    # Even an admin's OAuth callback must retain the original business scope.
    try:
        cookie = request.cookies.get(OAUTH_COOKIE)
        try:
            discovery = read_admin_group_discovery(settings, cookie, state)
        except ValueError:
            discovery = None
        if discovery is not None:
            product = _check_discovery_owner(db, settings, request, discovery)
            if error:
                raise ValueError("Подключение отменено во ВКонтакте")
            groups = await list_admin_communities(settings, discovery, code, device_id)
            response = _group_picker_page(product, groups, additional=bool(discovery.get("additional")))
            response.delete_cookie(OAUTH_COOKIE, path=OAUTH_PATH)
            return response
        data = read_oauth_cookie(settings, cookie, state)
        if data.get("owner_login") is not None and data["owner_login"] != getattr(request.state, "studio_login", None):
            raise ValueError("Вы вошли под другим аккаунтом ServGo. Начните подключение VK заново")
        scope = getattr(request.state, "studio_product_ids", None)
        if scope is not None and data["product_id"] not in scope:
            raise ValueError("Нет доступа к этой организации")
        if error:
            raise ValueError("Авторизация VK была отменена")
        channel = await finish_oauth(db, settings, data, state, code, device_id)
        response = RedirectResponse(
            f"/studio/products/{channel.product_id}/vk?done=connected", status_code=303)
    except (ValueError, LookupError) as exc:
        db.rollback()
        response = HTMLResponse(
            '<!doctype html><html lang="ru"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Подключение VK</title><p>Не удалось подключить ВКонтакте: '
            + esc(str(exc)) + '</p><p>Вернитесь в ServGo Studio и попробуйте заново.</p></html>',
            status_code=422)
    response.delete_cookie(OAUTH_COOKIE, path=OAUTH_PATH)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.get("/studio/products/{product_id}/vk/settings", response_class=HTMLResponse)
def vk_photo_settings_page(product_id: UUID, request: Request,
                           done: str = "", error: str = "", connection_id: str = "",
                           media_mode: str = "", source_id: str = "", db: Session = Depends(get_db),
                           settings=Depends(get_settings)):
    """Separate, rarely used VK credential setup; ordinary publishing stays lean."""
    product = _owner_product(db, product_id)
    channel = connected(db, product_id, connection_id or None)
    if connection_id and channel is None:
        raise HTTPException(404, "Сообщество недоступно")
    is_video = media_mode == "video"
    source_id = _video_source_id(db, product_id, source_id) if is_video else None
    note = ""
    if feedback(done):
        note += f'<p class="sg-notice" role="status">{esc(feedback(done))}</p>'
    if connection_error(error):
        note += f'<p class="sg-notice" role="alert">{esc(connection_error(error))}</p>'
    main_url = f"/studio/products/{product_id}/vk"
    if channel is None:
        body = (
            f'<section class="sg-surface"><h2>Подключение к фото</h2>{note}'
            '<p>Сначала подключите сообщество ВКонтакте. После этого здесь '
            'можно настроить пользовательский доступ к фотографиям.</p>'
            f'<a class="btn primary" href="{main_url}">Подключить сообщество</a>'
            '</section>'
        )
    else:
        record = photo_upload_connection(db, product_id, channel.account_id)
        state = (
            'Пользовательский ключ сохранён и проверен при подключении'
            if record else
            'Пользовательский доступ к фото пока не подключён'
        )
        status_hint = (
            'ServGo хранит ключ в защищённом хранилище и использует его '
            'для следующих публикаций фотографий. При отзыве или окончании '
            'срока действия ключа VK его потребуется обновить.'
            if record else
            'Подключите отдельно права пользователя для загрузки фото. '
            'Уже работающее подключение сообщества для текста останется без изменений.'
        )
        update = (
            'Заменить сохранённый ключ' if record else 'Сохранить доступ к фото'
        )
        photo_state = photo_access_state(db, channel)
        if photo_state == "community":
            state = "VK подтвердил запрос сервера загрузки с существующим ключом"
            status_hint = "Дополнительное согласие не требуется. Полный цикл подтверждается тестовой публикацией."
        elif photo_state == "consent_required":
            state = "VK запросил дополнительное разрешение"
            status_hint = "Завершите подключение через VK. Рабочие публикации сохраняются."
        elif not record:
            state = "Доступ к загрузке фото ещё не подтверждён"
            status_hint = "Сначала проверьте существующие разрешения. При временной ошибке повторите проверку."
        oauth_available = _can_begin_community_oauth(settings, request)
        video_fields = (
            '<input type="hidden" name="media_mode" value="video">'
            + (f'<input type="hidden" name="source_id" value="{source_id}">' if source_id else "")
            if is_video else ""
        )
        if is_video:
            try:
                require_stored_video_access(db, settings, channel)
                state = "Права на видео проверяются перед отправкой"
                status_hint = ("Проверьте или подключите доступ к видео." if oauth_available
                               else "Вернитесь к видео для проверки прав или сохраните новый пользовательский ключ.")
            except VKVideoAccessError as exc:
                state = str(exc)
                status_hint = "Проверка прав не отправляет видео и не создаёт публикацию."
            update = "Проверить и сохранить доступ к видео"
        photo_oauth_form = (
            f'<form method="post" action="/studio/products/{product_id}/vk/photo-oauth">'
            f'<input type="hidden" name="connection_id" value="{channel.id}">'
            + video_fields +
            '<button class="btn primary" type="submit">'
            + ('Проверить или подключить доступ к видео' if is_video else 'Завершить подключение VK')
            + '</button></form>'
            '<p class="sg-footnote">Проверка не публикует материал. Если VK не выдаст нужные права, сохранённый доступ останется прежним.</p>'
            if oauth_available and (is_video or photo_state == "consent_required") else ""
        )
        photo_check_form = (
            f'<form method="post" action="/studio/products/{product_id}/vk/check-photo">'
            '<button type="submit" class="btn secondary small">Проверить доступ VK</button></form>'
            '<p class="sg-footnote">Проверка запрашивает адрес сервера загрузки, но не отправляет фото и не публикует пост.</p>'
            if not connection_id and not is_video else ""
        )
        manual_open = " open" if is_video and not oauth_available else ""
        body = f"""
<section class="sg-surface">
  <div class="sg-section-head"><div>
    <span class="sg-overline">НАСТРОЙКИ VK</span>
    <h2>Доступ к фотографиям и видео</h2>
    <p>{esc(channel.account_name)} · ID {esc(channel.account_id)}</p>
  </div></div>
  {note}
  <p role="status"><strong>{esc(state)}</strong></p>
  <p class="sg-footnote">{esc(status_hint)}</p>
  {photo_oauth_form}
  {photo_check_form}
</section>
<section class="sg-surface">
  <details{manual_open}><summary>Резервный способ: ручной ключ пользователя</summary>
  <h2>Где получить ключ пользователя</h2>
  <p>Понадобится пользовательский доступ вашего VK-приложения с разрешениями
  <code>photos</code> и <code>wall</code> (для видео также <code>video</code>). Это <strong>не</strong> ключ
  сообщества из «Управление → Работа с API».</p>
  <ol class="sg-footnote">
    <li>Откройте <a href="https://dev.vk.ru/ru/admin/apps-list"
        target="_blank" rel="noopener noreferrer">Мои приложения VK Developers</a>
        и выберите своё приложение. Если его ещё нет, используйте
        <a href="https://dev.vk.ru/ru/admin/create-app"
        target="_blank" rel="noopener noreferrer">создание приложения VK</a>.</li>
    <li>Откройте <a href="https://dev.vk.ru/ru/api/access-token/user-token"
        target="_blank" rel="noopener noreferrer">официальную инструкцию VK:
        ключ доступа пользователя</a>. Настройте разрешённую для
        вашего приложения авторизацию пользователя с правами
        <code>photos</code>, <code>wall</code> и, для видео, <code>video</code>.</li>
    <li>Пройдите авторизацию от имени администратора указанного сообщества.
        Скопируйте полученный пользовательский ключ доступа и сохраните
        его в ServGo ниже. Пароль аккаунта и секрет приложения сюда вводить
        не нужно.</li>
  </ol>
  <p class="sg-footnote">У документации также есть
    <a href="https://dev.vk.ru/ru/api/access-token/getting-started"
    target="_blank" rel="noopener noreferrer">обзор типов ключей VK API</a>.
    Если VK выдаёт только несовместимый токен VK ID или не предлагает
    права <code>photos</code>/<code>wall</code>, не используйте
    сторонние генераторы токенов. Работоспособный пользовательский
    ключ в таком случае не подтверждён.</p>
  <details class="sg-manual-editor"{manual_open}>
    <summary>{esc("Изменить сохранённый ключ" if record else "Ввести полученный ключ")}</summary>
    <form method="post" action="/studio/products/{product_id}/vk/photo-key"
          class="sg-fields sg-compact-form">
      <input type="hidden" name="connection_id" value="{esc(str(channel.id) if is_video else connection_id)}">
      {video_fields}
      <label class="sg-field"><span>Ключ доступа пользователя VK</span>
        <input name="access_token" type="password" autocomplete="off"
               maxlength="8000" required
               placeholder="Вставьте пользовательский access_token">
      </label>
      <button class="btn primary" type="submit">{esc(update)}</button>
      <p class="sg-footnote">Ключ проверяется на принадлежность администратору
      этого сообщества, право получить сервер загрузки фотографий{", а также разрешение на видеозаписи" if is_video else ""}.
      После сохранения значение не показывается на сайте.</p>
    </form>
  </details>
  </details>
</section>
"""
    if channel is not None and not connection_id and not is_video:
        reply_channel = CommentService(db, settings).channel(product_id, "vk")
        replies_ready = bool(
            reply_channel and reply_channel.status == "connected"
            and reply_channel.account_id == channel.account_id
            and (not channel.is_community_token or platform_service_token(settings))
        )
        comments_form = (
            f'<form method="post" action="/studio/products/{product_id}/vk/connect-comments">'
            '<button class="btn secondary" type="submit">Подключить чтение комментариев</button>'
            '</form>'
            if channel.is_community_token and platform_service_token(settings)
            and not replies_ready else
            '<p class="sg-footnote">Чтение комментариев: '
            + ('подключено.' if replies_ready else 'недоступно в текущем подключении.')
            + '</p>'
        )
        if channel.is_community_token:
            from app.vk_callbacks import callback_state
            callback_ready = bool(callback_state(settings, channel).get("ready"))
            body += (
                '<section class="sg-surface"><h2>События сообщества (Callback API)</h2>'
                '<p>' + ('VK подтвердил подписку при последней настройке.' if callback_ready
                          else 'Подписка на новые комментарии пока не подтверждена.') + '</p>'
                '<p class="sg-footnote">События ускоряют существующий импорт комментариев. '
                'Требуются подключённое чтение, включённый автоматический импорт и фоновый worker.</p>'
                f'<form method="post" action="/studio/products/{product_id}/vk/setup-callback">'
                '<button type="submit" class="btn secondary">Проверить и настроить события VK</button>'
                '</form></section>'
            )
        body += (
            '<section class="sg-surface">'
            '<details><summary>Другие настройки сообщества</summary>'
            + comments_form +
            '<details><summary>Отключить все сообщества ВКонтакте</summary>'
            '<p class="sg-footnote">Отключение всех сообществ этой компании отменит назначенные публикации '
            'и удалит сохранённый доступ к фотографиям. Уже опубликованные посты не удаляются.</p>'
            f'<form method="post" action="/studio/products/{product_id}/vk/disconnect">'
            '<label><input type="checkbox" name="confirmed" value="yes" required>'
            'Я хочу отключить ВКонтакте от ServGo (все сообщества этой компании)</label>'
            '<button type="submit" class="btn secondary">Отключить VK</button>'
            '</form></details>'
            '</details></section>'
        )
    response = HTMLResponse(studio_page_shell(
        product, active="channels", title="Настройки ВКонтакте",
        subtitle="Разовое подключение и проверка доступа к медиа.",
        body=body,
        actions=(f'<a class="btn ghost" href="{esc(_vk_media_location(db, product_id, channel.id, video=True, source_id=source_id))}">К видео</a>'
                 if source_id and channel else f'<a class="btn ghost" href="{main_url}">К публикациям VK</a>'),
    ))
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@router.post("/studio/products/{product_id}/vk/video-settings")
async def vk_video_settings(product_id: UUID, request: Request,
                            db: Session = Depends(get_db)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    channel = connected(db, product_id, fields.get("connection_id"))
    if channel is None:
        raise HTTPException(404, "Сообщество недоступно")
    return RedirectResponse(_vk_media_location(db, product_id, channel.id, video=True,
        source_id=fields.get("source_id"), settings_page=True), status_code=303)


@router.post("/studio/products/{product_id}/vk/photo-oauth")
async def vk_photo_oauth_start(product_id: UUID, request: Request,
                               db: Session = Depends(get_db), settings=Depends(get_settings)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    channel = connected(db, product_id, fields.get("connection_id") or None)
    if channel is None:
        raise HTTPException(404, "Сообщество недоступно")
    selected_id = channel.id
    is_video = fields.get("media_mode") == "video"
    source_id = _video_source_id(db, product_id, fields.get("source_id")) if is_video else None
    if not _can_begin_community_oauth(settings, request):
        return RedirectResponse(_vk_media_location(db, product_id, selected_id, video=is_video,
            source_id=source_id, settings_page=True,
            error="video_oauth_not_configured" if is_video else "group_oauth_not_configured"), status_code=303)
    if is_video:
        try:
            await video_publish_token(db, settings, channel)
        except VKVideoAccessError:
            # This is an explicit user action to connect. Do not trap a revoked
            # key in a loop of unverified access checks. No publish API is called.
            pass
        else:
            return RedirectResponse(_vk_media_location(db, product_id, selected_id, video=True,
                source_id=source_id, done="video_access_checked"), status_code=303)
    else:
        access = await assess_photo_access(db, settings, product_id, connection_id=selected_id)
        if access != "consent_required":
            result = {"done": "photo_checked"} if access in {"community", "user"} else {"error": "photo_check_failed"}
            return RedirectResponse(_vk_media_location(db, product_id, selected_id, **result), status_code=303)
    channel = connected(db, product_id, selected_id)
    if channel is None:
        raise HTTPException(404, "Сообщество недоступно")
    try:
        url, cookie = begin_photo_oauth(settings, channel,
            owner_login=getattr(request.state, "studio_login", None), video=is_video, source_id=source_id)
    except ValueError:
        return RedirectResponse(_vk_media_location(db, product_id, selected_id, video=is_video,
            source_id=source_id, settings_page=True,
            error="video_connect_failed" if is_video else "group_oauth_input"), status_code=303)
    response = RedirectResponse(url, status_code=303,
        headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})
    response.set_cookie(GROUP_OAUTH_COOKIE, cookie, max_age=600, path=GROUP_OAUTH_PATH,
                        secure=settings.app_env.casefold() in {"prod", "production"},
                        httponly=True, samesite="lax")
    return response


@router.post("/studio/products/{product_id}/vk/photo-key")
async def vk_connect_photo_key(product_id: UUID, request: Request,
                               db: Session = Depends(get_db), settings=Depends(get_settings)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    channel = connected(db, product_id, fields.get("connection_id") or None)
    if channel is None:
        raise HTTPException(404, "Сообщество недоступно")
    is_video = fields.get("media_mode") == "video"
    source_id = _video_source_id(db, product_id, fields.get("source_id")) if is_video else None
    try:
        await connect_photo_user_key(db, settings, product_id, fields.get("access_token", ""),
                                     expected_connection_id=channel.id, require_video=is_video)
    except VKVideoAccessError as exc:
        db.rollback()
        result = {"error": exc.code}
    except (ValueError, LookupError, OSError):
        db.rollback()
        result = {"error": "video_connect_failed" if is_video else "photo_connect_failed"}
    else:
        result = {"done": "video_access_checked" if is_video else "photo_connected"}
    return RedirectResponse(_vk_media_location(db, product_id, channel.id, video=is_video,
        source_id=source_id, settings_page="error" in result, **result), status_code=303)


@router.post("/studio/products/{product_id}/vk/check-photo")
async def vk_check_photo(product_id: UUID, db: Session = Depends(get_db),
                         settings=Depends(get_settings)):
    _owner_product(db, product_id)
    try:
        if await assess_photo_access(db, settings, product_id) not in {"community", "user"}:
            raise ValueError("VK не подтвердил доступ")
    except (ValueError, OSError, TypeError):
        db.rollback()
        return RedirectResponse(
            f"/studio/products/{product_id}/vk/settings?error=photo_check_failed", status_code=303,
        )
    return RedirectResponse(
        f"/studio/products/{product_id}/vk/settings?done=photo_checked", status_code=303,
    )


VK_VIDEO_ACCESS_SCRIPT = r"""<script>
(() => {
  const form = document.querySelector("form[data-sg-vk-video-access]");
  if (!form) return;
  const destination = form.elements.connection_id;
  const notice = form.querySelector("[data-sg-vk-video-status]");
  const buttons = form.querySelectorAll("button[name=mode]");
  const access = form.querySelector("[data-sg-vk-video-connect]");
  if (!destination || !notice || !access) return;
  function refresh() {
    const message = destination.selectedOptions[0]?.dataset.videoBlock || "";
    notice.textContent = message;
    notice.hidden = !message;
    // Without JS, the server still refuses invalid destinations. With JS,
    // a known blocked selection cannot be accidentally submitted.
    for (const button of buttons) button.disabled = Boolean(message);
    access.classList.toggle("primary", Boolean(message));
    access.classList.toggle("ghost", !message);
  }
  refresh();
  destination.addEventListener("change", refresh);
  // Only preserve transient form text on this tab when the user explicitly
  // leaves for permission setup; never persist confirmation or access tokens.
  const key = form.dataset.sgVkDraftKey;
  try {
    if (!key) throw new Error("no draft key");
    const draft = JSON.parse(sessionStorage.getItem(key) || "null");
    if (draft && draft.connection === destination.value && Date.now() - draft.at < 15 * 60 * 1000) {
      if (!form.elements.message.value) form.elements.message.value = draft.message || "";
      if (!form.elements.when.value) form.elements.when.value = draft.when || "";
    }
    sessionStorage.removeItem(key);
  } catch (_) {}
  form.addEventListener("submit", event => {
    try {
      if (!key) return;
      if (event.submitter === access) {
        sessionStorage.setItem(key, JSON.stringify({
          connection: destination.value, message: form.elements.message.value,
          when: form.elements.when.value, at: Date.now()
        }));
      } else {
        sessionStorage.removeItem(key);
      }
    } catch (_) {}
  });
})();
</script>"""


@router.get("/studio/products/{product_id}/vk/publish/{source_id}", response_class=HTMLResponse)
def vk_publish_source(product_id: UUID, source_id: UUID, request: Request,
                      connection_id: str = "", done: str = "", error: str = "", db: Session = Depends(get_db), settings=Depends(get_settings)):
    return _render_vk_publish_source(product_id, source_id, request, db, settings,
        fields={"connection_id": connection_id}, error=connection_error(error), done=feedback(done))


def _render_vk_publish_source(product_id, source_id, request, db, settings, *, fields=None, error="", done=""):
    from app.vk_media import modes, media_path, file_hash
    from app.content.revisions import source_fingerprint
    from app.content.vk_photo_upload import prepared_image
    product = _owner_product(db, product_id)
    source = db.get(Artifact, source_id)
    if not source or source.product_id != product_id or not modes(source):
        raise HTTPException(404, "Материал недоступен для публикации")
    base = f"/studio/products/{product_id}/vk"
    channel = connected(db, product_id)
    fields = fields or {}
    body = f'<section class="sg-surface"><h2>{esc(source.title)}</h2>'
    if error:
        body += f'<p class="sg-notice" role="alert">{esc(error)}</p>'
    if done:
        body += f'<p class="sg-notice" role="status">{esc(done)}</p>'
    if not channel:
        body += f'<p>Сначала подключите ВКонтакте.</p><a class="btn primary" href="{base}">Подключить ВКонтакте</a>'
    elif not settings.content_vk_autopost_enabled:
        body += '<p>Отправка VK отключена на сервере.</p>'
    else:
        choices = modes(source)
        try:
            if choices == ("post",):
                value = json.loads(source.content)
                if value.get("channel") != "vk" and (value.get("image_artifact_id") or value.get("image_model", "none") != "none" or value.get("attachments")):
                    raise ValueError("Подготовьте версию VK с вложениями")
                pair = prepared_image(db, settings.products_root, source) if value.get("channel") == "vk" else None
                digest = file_hash(pair[1], video=False) if pair else ""
                body += f'<p>{esc(value.get("body") or "")}</p>'
                if pair:
                    body += f'<img style="max-width:100%;max-height:360px" src="/studio/products/{product_id}/tasks/{source.task_id}/images/{pair[0].id}" alt="Изображение публикации">'
                caption = ""
            else:
                path = media_path(db, settings.products_root, source)
                digest = file_hash(path, video="video" in choices)
                if "video" in choices:
                    if source.kind == "whiteboard_video":
                        preview = f"/studio/products/{product_id}/whiteboard/{source.task_id}/files/video.mp4"
                    else:
                        preview = f"/studio/products/{product_id}/renders/{source.id}/video.mp4?preview=1"
                    body += f'<video controls playsinline preload="metadata" style="max-width:100%;max-height:420px" src="{preview}"></video>'
                else:
                    body += f'<img style="max-width:100%;max-height:420px" src="/studio/products/{product_id}/tasks/{source.task_id}/images/{source.id}" alt="Выбранный кадр">'
                caption_label = "Подпись" if "video" in choices else "Подпись (не используется в Stories)"
                caption = (f'<label class="sg-field">{caption_label}'
                           f'<textarea name="message" maxlength="15000">{esc(fields.get("message", ""))}</textarea></label>')
            labels = {"post": "Пост на стене", "image": "Изображение на стене",
                      "video": "Видео сообщества", "story": "История ВКонтакте"}
            options = "".join(f'<option value="{m}">{labels[m]}</option>' for m in choices)
            destinations = connected_options(db, product_id)
            selected = next((ch for ch in destinations if str(ch.id) == fields.get("connection_id")), channel)
            video_only = choices == ("video",)
            blocked = {}
            if video_only:
                for ch in destinations:
                    try:
                        require_stored_video_access(db, settings, ch)
                    except VKVideoAccessError as exc:
                        blocked[str(ch.id)] = str(exc)
            disabled = ' disabled' if video_only and len(blocked) == len(destinations) else ''
            selected_problem = blocked.get(str(selected.id), "")
            if error and error == selected_problem:
                # The selected-destination status already explains this error.
                body = body.replace(f'<p class="sg-notice" role="alert">{esc(error)}</p>', "", 1)

            def option_label(ch):
                # Generated names already include the group ID. Don't display it twice.
                default_name = "Сообщество VK #" + ch.account_id
                name = ch.account_name
                return name if name == default_name else f"{name} · ID {ch.account_id}"
            connection_options = "".join(
                f'<option value="{ch.id}"{" selected" if ch.id == selected.id else ""}'
                + (f' data-video-block="{esc(blocked.get(str(ch.id), ""))}"' if video_only else "")
                + f'>{esc(option_label(ch))}</option>' for ch in destinations)
            media_access = ''
            access_class = "primary" if selected_problem else "ghost"
            if choices != ("post",) and _can_begin_community_oauth(settings, request):
                access_label = 'Подключить или проверить доступ к видео' if video_only else 'Проверить доступ к медиа'
                media_access = (f'<button type="submit" class="btn {access_class}" formaction="{base}/photo-oauth" '
                                + ('data-sg-vk-video-connect ' if video_only else "")
                                + f'formnovalidate>{access_label}</button>')
            elif video_only:
                media_access = (f'<button type="submit" class="btn {access_class}" formaction="{base}/video-settings" '
                                'data-sg-vk-video-connect formnovalidate>Настроить пользовательский доступ VK</button>')
            video_details = (
                f'<p class="sg-notice" role="status" data-sg-vk-video-status{"" if selected_problem else " hidden"}>'
                f'{esc(selected_problem)}</p>'
                + media_access
                + '<p class="sg-footnote">Проверка прав не отправляет видео.</p>'
                + f'<input type="hidden" name="source_id" value="{source.id}">'
                if video_only else ""
            )
            login = getattr(getattr(request, "state", None), "studio_login", None) or ""
            draft_key = hashlib.sha256(f"{login}:{product_id}:{source.id}:{source_fingerprint(source)}".encode()).hexdigest()
            data_form = f' data-sg-vk-video-access data-sg-vk-draft-key="servgo:vk-video-setup:{draft_key}"' if video_only else ''
            body += (f'<form method="post" action="{base}/publish/{source.id}" class="sg-fields"{data_form}>'
                     f'<label class="sg-field">Сообщество<select name="connection_id" required>'
                     + connection_options
                     + '</select></label>'
                     + video_details
                     + f'<label class="sg-field">Формат<select name="media_mode">{options}</select></label>'
                     f'<input type="hidden" name="source_digest" value="{source_fingerprint(source)}">'
                     f'<input type="hidden" name="file_hash" value="{digest}">'
                     + caption + f'<label class="sg-field">Дата и время (МСК, для отложенной отправки)<input type="datetime-local" name="when" value="{esc(fields.get("when", ""))}"></label>'
                     '<label><input type="checkbox" name="confirmed" value="yes" required> Я просмотрел этот материал и разрешаю публикацию в выбранном сообществе</label>'
                     f'<button name="mode" value="now" class="btn primary" type="submit"{disabled}>Опубликовать сейчас</button> '
                     f'<button name="mode" value="scheduled" class="btn secondary" type="submit"{disabled}>Запланировать</button>'
                     + ("" if video_only else media_access)
                     + '</form>'
                     '<p class="sg-footnote">Статус отправки появится в истории VK. Stories и видео зависят от разрешений VK; при отказе не заменяются публикацией текста.</p>'
                     + (VK_VIDEO_ACCESS_SCRIPT if video_only else ""))
        except (ValueError, LookupError, OSError, TypeError, KeyError, RuntimeError):
            body += '<p>Не удалось проверить готовый файл или версию материала. Публикация недоступна.</p>'
    body += '</section>'
    return HTMLResponse(studio_page_shell(product, active="channels", title="Публикация ВКонтакте",
        subtitle="Проверьте материал, выберите сообщество и время", body=body,
        actions=f'<a class="btn ghost" href="{base}">История публикаций VK</a>'),
        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "same-origin"})


@router.post("/studio/products/{product_id}/vk/publish/{source_id}")
async def vk_publish_source_submit(product_id: UUID, source_id: UUID, request: Request,
                                    db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_media import schedule_media, modes
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    base = f"/studio/products/{product_id}/vk"
    if fields.get("confirmed") != "yes" or not settings.content_vk_autopost_enabled:
        return RedirectResponse(base + "?error=publish_not_confirmed", status_code=303)
    try:
        if fields.get("mode") == "now":
            when = datetime.now(timezone.utc) + timedelta(seconds=1)
        elif fields.get("mode") == "scheduled":
            when = datetime.fromisoformat(fields.get("when", "")).replace(tzinfo=MOSCOW)
        else:
            raise ValueError("Некорректное время")
        if fields.get("media_mode") == "video":
            source = db.get(Artifact, source_id)
            destination = connected(db, product_id, UUID(fields.get("connection_id", "")))
            if (source is None or source.product_id != product_id or "video" not in modes(source)
                    or destination is None):
                raise ValueError("Материал или сообщество недоступны")
            # Bind the successful preflight to the exact grant that was checked.
            grant_id = require_stored_video_access(db, settings, destination, when=when)
            await video_publish_token(db, settings, destination, when=when)
            if fields.get("mode") == "now":
                when = datetime.now(timezone.utc) + timedelta(seconds=1)
        queue_checks = {"expected_video_grant": grant_id} if fields.get("media_mode") == "video" else {}
        schedule_media(db, settings, product_id, source_id, UUID(fields.get("connection_id", "")),
                       fields.get("media_mode", ""), when, fields.get("message", ""),
                       fields.get("source_digest", ""), fields.get("file_hash", ""), **queue_checks)
    except VKVideoAccessError as exc:
        db.rollback()
        response = _render_vk_publish_source(product_id, source_id, request, db, settings,
                                             fields=fields, error=str(exc))
        response.status_code = 422
        return response
    except (ValueError, LookupError, OSError, TypeError, KeyError, RuntimeError):
        db.rollback()
        return RedirectResponse(base + "?error=media_publish_failed", status_code=303)
    return RedirectResponse(base + "?done=scheduled", status_code=303)


VK_INBOX_REFRESH_SCRIPT = r"""<script>
(() => {
  const status = document.getElementById("vk-inbox-events");
  if (!status) return;
  const refresh = document.getElementById("vk-inbox-refresh");
  const draft = document.querySelector('textarea[name="message"]');
  const context = document.querySelector('textarea[name="reviewed_context"]');
  let busy = false, changed = false, submitting = false;
  const safeToReload = () => !submitting && !document.hidden &&
      (!draft || !draft.value.trim()) && (!context || context.value === context.defaultValue) &&
      !["TEXTAREA", "INPUT", "SELECT", "BUTTON"].includes(document.activeElement?.tagName);
  document.addEventListener("submit", () => { submitting = true; }, true);
  refresh.addEventListener("click", () => {
    if (((!draft || !draft.value.trim()) && (!context || context.value === context.defaultValue)) || window.confirm("Черновик будет потерян. Обновить?"))
      window.location.reload();
  });
  const check = async () => {
    if (busy || submitting || document.hidden) return;
    busy = true;
    try {
      const response = await fetch(status.dataset.url, {credentials: "same-origin", cache: "no-store"});
      if (response.ok) {
        const data = await response.json();
        if (data.ready && data.revision !== status.dataset.revision) changed = true;
      }
      if (changed) {
        status.hidden = false;
        if (status.dataset.auto === "1" && safeToReload()) window.location.reload();
      }
    } catch (_) { /* Keep manual refresh available on transient failures. */ }
    finally { busy = false; }
  };
  window.setInterval(check, 10000);
  document.addEventListener("visibilitychange", check);
})();
</script>"""


def _handoff_notice(inbox, db, product_id):
    from app.vk_handoff import waiting_count
    count = waiting_count(db, product_id)
    return (f'<p><a class="btn secondary" href="{inbox}/handoff">Требуют участия администратора: '
            f'<span id="vk-handoff-count" data-url="{inbox}/handoff/count" role="status">{count}</span></a></p>'
            + """<script>(() => {
              const count = document.getElementById("vk-handoff-count");
              if (!count) return;
              let busy = false;
              const poll = async () => {
                if (busy || document.hidden) return;
                busy = true;
                try {
                  const r = await fetch(count.dataset.url, {credentials:"same-origin",cache:"no-store"});
                  if (r.ok) {
                    const data = await r.json();
                    if (Number.isSafeInteger(data.waiting) && data.waiting >= 0)
                      count.textContent = String(data.waiting);
                  }
                } catch (_) {} finally { busy = false; }
              };
              window.setInterval(poll, 10000);
              document.addEventListener("visibilitychange", poll);
            })();</script>""")


@router.get("/studio/products/{product_id}/vk/inbox/handoff/count")
def vk_handoff_count(product_id: UUID, request: Request,
                     db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_handoff import waiting_count
    _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    return JSONResponse({"waiting": waiting_count(db, product_id)}, headers={"Cache-Control":"private, no-store"})


@router.get("/studio/products/{product_id}/vk/inbox/all", response_class=HTMLResponse)
async def vk_combined_inbox_page(product_id: UUID, request: Request, group_offset: int = 0,
                                 unread: bool = False, db: Session = Depends(get_db),
                                 settings=Depends(get_settings)):
    from app.vk_inbox import combined_inbox, COMMUNITY_BATCH, PAGE_SIZE
    from app.vk_callbacks import combined_message_state
    product = _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    base = f"/studio/products/{product_id}/vk"
    inbox = base + "/inbox"
    here = f"{inbox}/all?group_offset={group_offset}&unread={str(unread).lower()}"
    try:
        # Snapshot before reading so an arriving event cannot be lost during loading.
        state = combined_message_state(db, settings, product_id, group_offset)
        rows, coverage, failures, total_groups = await combined_inbox(
            db, settings, product_id, group_offset=group_offset, unread_only=unread)
    except ValueError:
        raise HTTPException(422, "Некорректная страница") from None
    body = ('<section class="sg-surface"><h2>Все обращения ВКонтакте</h2>'
            f'<a class="btn {"primary" if not unread else "secondary"}" href="{inbox}/all?group_offset={group_offset}">Все</a> '
            f'<a class="btn {"primary" if unread else "secondary"}" href="{inbox}/all?group_offset={group_offset}&amp;unread=true">Непрочитанные</a> '
            f'<a class="btn ghost" href="{inbox}">Выбрать сообщество</a> '
            f'<a class="btn ghost" href="{here}">Обновить</a>'
            f'<p class="sg-footnote">Последние {PAGE_SIZE} диалогов каждого сообщества в этой выборке. Сортировка по времени последнего сообщения. Для полной истории откройте конкретное сообщество.</p>')
    body += _handoff_notice(inbox, db, product_id)
    if total_groups == 0:
        body += f'<p>Нет подключённых сообществ.</p><a class="btn primary" href="{base}">Подключить VK</a>'
    else:
        body += (f'<p>Сообщества в выборке: {min(group_offset + 1, total_groups)}–'
                 f'{min(group_offset + COMMUNITY_BATCH, total_groups)} из {total_groups}. '
                 f'Ответили VK API: {len(coverage)}. Подписка на события: {state["ready_count"]} из {state["total"]}.</p>')
    for channel, total in coverage:
        body += (f'<p><a href="{inbox}?connection_id={channel.id}">{esc(channel.account_name)}</a>'
                 f' · диалогов по фильтру VK: {total}</p>')
    if failures:
        body += '<p role="alert">Часть сообществ недоступна. Лента неполная:</p>'
        for channel in failures:
            body += f'<p><a href="{inbox}?connection_id={channel.id}">{esc(channel.account_name)}</a> — проверить доступ</p>'
    if not rows:
        body += '<p>В доступной выборке нет диалогов по этому фильтру.</p>'
    for row in rows:
        text = esc(row["text"][:400]).replace("\\n", "<br>") or "Без текста"
        sender = "Сообщество" if row["out"] else "Клиент"
        attachment = ' · есть вложения' if row["has_attachments"] else ""
        body += (f'<article class="sg-surface"><h3>{esc(row["community_name"])} · клиент VK #{row["peer_id"]}</h3>'
                 f'<small>{esc(row["date"])} · {sender}{attachment}</small><p>{text}</p>'
                 f'<a class="btn secondary" href="{inbox}?connection_id={row["connection_id"]}&amp;peer_id={row["peer_id"]}">Открыть диалог ({row["unread"]} новых)</a></article>')
    if group_offset:
        body += f'<a class="btn secondary" href="{inbox}/all?group_offset={max(0, group_offset-COMMUNITY_BATCH)}&amp;unread={str(unread).lower()}">Предыдущие сообщества</a> '
    if group_offset + COMMUNITY_BATCH < total_groups:
        body += f'<a class="btn secondary" href="{inbox}/all?group_offset={group_offset+COMMUNITY_BATCH}&amp;unread={str(unread).lower()}">Следующие сообщества</a>'
    if state["ready"]:
        body += (f'<div id="vk-inbox-events" data-url="{inbox}/all/events?group_offset={group_offset}" '
                 f'data-revision="{esc(state["revision"])}" data-auto="0" hidden>'
                 '<p role="status">Появились новые сообщения в подключённых сообществах.</p>'
                 '<button type="button" class="btn secondary" id="vk-inbox-refresh">Обновить ленту</button></div>'
                 + VK_INBOX_REFRESH_SCRIPT)
    body += '</section>'
    return HTMLResponse(studio_page_shell(product, active="channels", title="Все обращения VK",
                        subtitle="Единая лента личных диалогов подключённых сообществ", body=body,
                        actions=f'<a class="btn ghost" href="{base}">ВКонтакте</a>'),
                        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


@router.get("/studio/products/{product_id}/vk/inbox", response_class=HTMLResponse)
async def vk_inbox_page(product_id: UUID, request: Request, connection_id: UUID | None = None,
                        peer_id: int | None = None, offset: int = 0, result: str = "",
                        booking_service_id: int | None = None, booking_resource_id: int | None = None,
                        booking_day: str = "", db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_inbox import conversations, history, history_revision, reply_ticket, PAGE_SIZE, MAX_OFFSET, MAX_REPLY
    from app.vk_callbacks import callback_state
    from app.vk_consultant import excerpt, DRAFT_KIND, MAX_CONTEXT
    from app.vk_auto_faq import policy, dialog_review
    from app.vk_handoff import get_state
    from app.schedule.source import linked_business_ids
    product = _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    base = f"/studio/products/{product_id}/vk"
    inbox = base + "/inbox"
    options = [ch for ch in connected_options(db, product_id) if ch.is_community_token]
    selected = next((ch for ch in options if ch.id == connection_id), None) if connection_id else (options[0] if options else None)
    if connection_id and selected is None:
        raise HTTPException(404, "Сообщество не найдено")
    body = f'<section class="sg-surface"><h2>Сообщения клиентов</h2><p><a class="btn secondary" href="{inbox}/all">Все сообщества</a></p>'
    body += _handoff_notice(inbox, db, product_id)
    notices = {"sent": "VK подтвердил отправку ответа.",
               "unknown": "Результат отправки неизвестен. Проверьте переписку, не отправляйте тот же ответ повторно.",
               "rejected": "Ответ не отправлен: проверьте доступ, актуальность диалога, каталога и свободных окон.",
               "events_ready": "VK подтвердил подписку на новые сообщения.",
               "events_unavailable": "VK пока не подтвердил события сообщений. Проверьте права и доступность Callback API.",
               "consultation_failed": "Не удалось подготовить черновик. Проверьте профиль бизнеса, настройки ИИ и актуальность диалога.",
               "handoff_saved": "Режим обслуживания диалога изменён.",
               "handoff_failed": "Режим не изменён. Обновите диалог и повторите действие.",
               "faq_saved": "Настройки автоответов сохранены.",
               "faq_failed": "Настройки не сохранены. Проверьте формат FAQ, права владельца и Callback API."}
    if result in notices:
        body += f'<p role="status">{esc(notices[result])}</p>'
    if not selected:
        body += f'<p>Подключите сообщество через VK OAuth.</p><a class="btn primary" href="{base}">Подключить VK</a>'
    else:
        choices = "".join(
            f'<option value="{ch.id}"{" selected" if ch.id == selected.id else ""}>{esc(ch.account_name)} · ID {esc(ch.account_id)}</option>'
            for ch in options)
        body += (f'<form action="{inbox}" method="get"><label class="sg-field">Сообщество'
                 f'<select name="connection_id">{choices}</select></label>'
                 '<button type="submit" class="btn secondary">Открыть сообщения</button></form>')
        here = f"{inbox}?connection_id={selected.id}"
        event_state = callback_state(settings, selected)
        events_base = f"{inbox}/{selected.id}"
        if event_state.get("messages_ready"):
            body += '<p class="sg-footnote">Новые сообщения: автоматическое обновление включено.</p>'
        else:
            body += (f'<form method="post" action="{events_base}/setup">'
                     '<p>Автоматическое получение событий сообщений пока не подтверждено.</p>'
                     '<button type="submit" class="btn secondary">Подключить события сообщений</button></form>')
        faq = policy(settings, selected)
        body += '<p>Автоответы: ' + ('включены для утверждённых FAQ' if faq.get("enabled") else 'выключены') + '</p>'
        if getattr(request.state, "studio_sso_role", None) in {"owner", "co_owner"} or scope is None:
            raw_faq = "\n".join(e["question"] + " | " + e["answer"] for e in faq.get("entries", []))
            body += (f'<details class="sg-surface"><summary>Настройки автоответов сообщества</summary>'
                     f'<form method="post" action="{events_base}/auto-faq" class="sg-fields">'
                     f'<label><input type="checkbox" name="enabled" value="yes"{" checked" if faq.get("enabled") else ""}> Автоматически отвечать утверждёнными FAQ</label>'
                     f'<label><input type="checkbox" name="ai" value="yes"{" checked" if faq.get("ai") else ""}> Разрешить ИИ-подбор близких формулировок (только словарь публичных FAQ)</label>'
                     '<p>До 10 пар, по одной на строку: вопрос | утверждённый ответ. Без персональных данных, цен, оплаты, свободных окон и обещаний записи. До 20 попыток автоответа и 10 запросов к ИИ в сутки на компанию (UTC).</p>'
                     f'<label class="sg-field">Утверждённые FAQ<textarea name="faq" maxlength="8000" rows="6">{esc(raw_faq)}</textarea></label>'
                     '<button class="btn primary" type="submit">Сохранить</button></form></details>')
        if peer_id is not None:
            body += f'<p><a class="btn ghost" href="{here}">Все диалоги</a></p>'
            review = dialog_review(db, settings, product_id, selected.id, peer_id)
            if review in {"human_review", "delivery_unknown", "claimed"} and get_state(db, settings, product_id, selected.id, peer_id)["mode"] != "auto":
                body += '<p role="status">Автоответ требует проверки администратором. Проверьте последнее сообщение и не повторяйте неизвестную отправку.</p>'
        body += '<p class="sg-footnote">Чтение непосредственно из VK, без сохранения переписки в ServGo и без отметки о прочтении. Пока только личные диалоги.</p>'
        try:
            if peer_id is None:
                _, rows, total = await conversations(db, settings, product_id, selected.id, offset=offset)
            else:
                _, rows, total = await history(db, settings, product_id, selected.id, peer_id, offset=offset)
                here += f"&peer_id={peer_id}"
            if not rows:
                body += '<p>На этой странице нет доступных личных сообщений.</p>'
            for row in rows:
                text = esc(row["text"]).replace("\\n", "<br>") or "Без текста"
                heading = ("Сообщество" if row["out"] else "Клиент") if peer_id is not None else f'Клиент VK #{row["peer_id"]}'
                attachment = '<p>Есть вложения — откройте их в VK.</p>' if row["has_attachments"] else ""
                forward = '<p>Есть пересланное сообщение или ответ на другое сообщение.</p>' if row["has_forward"] else ""
                link = "" if peer_id is not None else f'<p><a class="btn secondary" href="{here}&amp;peer_id={row["peer_id"]}">Открыть диалог ({row["unread"]} новых)</a></p>'
                body += (f'<article class="sg-surface"><h3>{esc(heading)}</h3>'
                         f'<small>{esc(row["date"])}</small><p>{text}</p>{attachment}{forward}{link}</article>')
            if offset:
                body += f'<a class="btn secondary" href="{here}&amp;offset={max(0, offset-PAGE_SIZE)}">Назад</a> '
            if offset + PAGE_SIZE < total and offset + PAGE_SIZE <= MAX_OFFSET:
                body += f'<a class="btn secondary" href="{here}&amp;offset={offset+PAGE_SIZE}">Далее</a> '
            body += f'<a class="btn ghost" href="{here}&amp;offset={offset}">Обновить</a>'
            login = getattr(request.state, "studio_login", None)
            if peer_id is not None and login and offset == 0 and rows:
                revision = history_revision(rows)
                handoff = get_state(db, settings, product_id, selected.id, peer_id)
                mode = handoff["mode"]
                mode_label = {"auto": "Автоответы разрешены, если включены для сообщества", "waiting": "Ожидает администратора — ИИ на паузе", "manual": "Ручное обслуживание — ИИ на паузе"}[mode]
                handoff_ticket = reply_ticket(settings, product_id, selected.id, peer_id, login,
                    kind="vk_handoff", revision=revision, booking_receipt={"handoff_revision": handoff["revision"]})
                body += (f'<section class="sg-surface"><h3>Режим обслуживания</h3><p role="status">{esc(mode_label)}</p>'
                         f'<form method="post" action="{inbox}/handoff" class="sg-fields">'
                         f'<input type="hidden" name="connection_id" value="{selected.id}">'
                         f'<input type="hidden" name="peer_id" value="{peer_id}">'
                         f'<input type="hidden" name="ticket" value="{esc(handoff_ticket)}">')
                if mode != "manual":
                    body += '<button class="btn primary" name="mode" value="manual" type="submit">Взять диалог в работу</button>'
                if mode != "auto":
                    body += '<button class="btn secondary" name="mode" value="auto" type="submit">Вернуть управление ИИ</button><p>ИИ обработает только новые сообщения. Прежние ответы не возобновляются.</p>'
                body += '</form></section>'
                ticket = reply_ticket(settings, product_id, selected.id, peer_id, login, revision=revision)
                body += (f'<form class="sg-fields" method="post" action="{inbox}/reply">'
                         f'<input type="hidden" name="connection_id" value="{selected.id}">'
                         f'<input type="hidden" name="peer_id" value="{peer_id}">'
                         f'<input type="hidden" name="reply_ticket" value="{esc(ticket)}">'
                         f'<label class="sg-field">Ответ от имени сообщества<textarea name="message" maxlength="{MAX_REPLY}" required></textarea></label>'
                         '<button class="btn primary" type="submit">Отправить ответ</button></form>')
                from app.vk_booking_status import dialog_statuses, STATUS_TEXT
                offers = dialog_statuses(db, settings, product_id, selected.id, peer_id)
                if offers:
                    body += '<section class="sg-surface"><h3>Статусы предложений записи</h3>'
                    for offer in offers:
                        label = STATUS_TEXT.get(offer.get("state"), "Статус ещё не подтверждён")
                        if offer.get("state") == "not_redeemed":
                            label = "По предложению ещё нет записи"
                        if offer.get("tracking") == "unavailable":
                            label += " · обновление временно недоступно"
                        if offer.get("tracking") == "expired":
                            label += " · срок отслеживания завершён"
                        delivery = {"sent": "VK подтвердил отправку уведомления", "unknown": "Результат уведомления неизвестен"}.get(offer.get("delivery"), "")
                        body += f'<p>{esc(offer["day"])} · {esc(label)} {esc(delivery)}</p>'
                    body += '</section>'
                reviewed = excerpt(rows) if offset == 0 else ""
                if reviewed and CommentService(db, settings).config(product_id)[0].enabled:
                    draft_ticket = reply_ticket(settings, product_id, selected.id, peer_id, login, kind=DRAFT_KIND, revision=revision)
                    selection_fields = ""
                    booking_ids = linked_business_ids(db, product_id)
                    booking_link = ""
                    if len(booking_ids) == 1:
                        booking_link = f'<p><a class="btn secondary" href="{inbox}/booking-options?connection_id={selected.id}&amp;peer_id={peer_id}">Подобрать услугу, мастера и время</a></p>'
                    if len(booking_ids) == 1 and booking_service_id and booking_day:
                        selection_fields = (f'<p>Подобранные окна на {esc(booking_day)} будут проверены заново перед генерацией.</p>'
                            f'<input type="hidden" name="booking_service_id" value="{booking_service_id}">'
                            f'<input type="hidden" name="booking_day" value="{esc(booking_day)}">'
                            f'<input type="hidden" name="booking_resource_id" value="{booking_resource_id or ""}">')
                    body += (f'<details class="sg-surface"{" open" if selection_fields else ""}><summary>Подготовить ответ с ИИ</summary>'
                             f'{booking_link}'
                             '<p>ИИ получит факты компании и этот фрагмент переписки. Проверьте и удалите имена, адреса, номера заказов и другие личные данные. Автоматическое скрытие не гарантирует обезличивание.</p>'
                             f'<form class="sg-fields" method="post" action="{inbox}/consult">'
                             f'<input type="hidden" name="connection_id" value="{selected.id}">'
                             f'<input type="hidden" name="peer_id" value="{peer_id}">'
                             f'<input type="hidden" name="draft_ticket" value="{esc(draft_ticket)}">'
                             f'{selection_fields}'
                             f'<label class="sg-field">Контекст для ИИ<textarea name="reviewed_context" maxlength="{MAX_CONTEXT}" required>{esc(reviewed)}</textarea></label>'
                             '<label><input type="checkbox" name="reviewed" value="yes" required> Я проверил контекст и разрешаю передать его настроенному ИИ-провайдеру.</label>'
                             '<button class="btn secondary" type="submit">Создать черновик</button></form>'
                             f'<p><a href="/studio/products/{product_id}/comments?tab=agent">Настройки и факты бизнеса</a></p></details>')
        except LookupError:
            raise HTTPException(404, "Диалог не найден") from None
        except (ValueError, OSError, RuntimeError, TypeError, KeyError):
            body += '<p role="alert">VK не подтвердил чтение сообщений. Проверьте доступ к сообщениям сообщества и повторите запрос.</p>'
        if event_state.get("messages_ready"):
            body += (f'<div id="vk-inbox-events" data-url="{events_base}/events" '
                     f'data-revision="{esc(event_state.get("message_revision", ""))}" '
                     f'data-auto="{1 if offset == 0 and result != "unknown" else 0}" hidden>'
                     '<p role="status">Поступили новые сообщения. Обновите переписку, когда закончите ввод ответа.</p>'
                     '<button type="button" class="btn secondary" id="vk-inbox-refresh">Обновить</button></div>'
                     + VK_INBOX_REFRESH_SCRIPT)
        body += '<p>Автоответы ограничены утверждёнными FAQ; остальные вопросы обрабатывает администратор.</p>'
    body += '</section>'
    return HTMLResponse(studio_page_shell(product, active="channels", title="Сообщения ВКонтакте",
                        subtitle="Входящие диалоги выбранного сообщества", body=body,
                        actions=f'<a class="btn ghost" href="{base}">ВКонтакте</a>'),
                        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


@router.get("/studio/products/{product_id}/vk/inbox/handoff", response_class=HTMLResponse)
def vk_handoff_queue(product_id: UUID, request: Request, offset: int = 0,
                     db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_handoff import queue_page
    product = _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    inbox = f"/studio/products/{product_id}/vk/inbox"
    try:
        rows, more = queue_page(db, settings, product_id, offset=offset)
    except ValueError:
        raise HTTPException(422, "Некорректная страница") from None
    body = '<section class="sg-surface"><h2>Диалоги администратора</h2><p>Автоответы в этих диалогах приостановлены. Очередь не зависит от отметки прочтения VK.</p>'
    body += _handoff_notice(inbox, db, product_id)
    body += f'<p><a class="btn ghost" href="{inbox}/handoff?offset={offset}">Обновить очередь</a></p>'
    if not rows:
        body += '<p>На этой странице нет активных передач.</p>'
    for row in rows:
        label = "Ожидает администратора" if row["mode"] == "waiting" else "В ручной работе"
        body += (f'<article class="sg-surface"><h3>{esc(row["community"])} · клиент VK #{row["peer"]}</h3>'
                 f'<p>{esc(label)}</p><a class="btn primary" href="{inbox}?connection_id={row["connection_id"]}&amp;peer_id={row["peer"]}">Открыть диалог</a></article>')
    if offset:
        body += f'<a class="btn secondary" href="{inbox}/handoff?offset={max(0,offset-25)}">Назад</a> '
    if more and offset < 10000:
        body += f'<a class="btn secondary" href="{inbox}/handoff?offset={offset+25}">Далее</a> '
    body += f'<a class="btn ghost" href="{inbox}">Все сообщения</a></section>'
    return HTMLResponse(studio_page_shell(product, active="channels", title="Диалоги администратора",
                        subtitle="Ручное обслуживание", body=body),
                        headers={"Cache-Control":"private, no-store", "Referrer-Policy":"no-referrer"})


@router.post("/studio/products/{product_id}/vk/inbox/handoff")
async def vk_change_handoff(product_id: UUID, request: Request,
                            db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_inbox import lock_product, history, history_revision, _read_ticket
    from app.vk_handoff import set_state
    _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    fields = await _studio_form(request)
    base = f"/studio/products/{product_id}/vk/inbox"
    result = "handoff_failed"
    try:
        connection_id = UUID(fields.get("connection_id", ""))
        peer = int(fields.get("peer_id", ""))
        base += f"?connection_id={connection_id}&peer_id={peer}"
        mode = fields.get("mode")
        if mode not in {"manual", "auto"}:
            raise ValueError("Invalid mode")
        login = getattr(request.state, "studio_login", None)
        _, _, revision, receipt = _read_ticket(settings, fields.get("ticket", ""), product_id,
            connection_id, peer, login, kind="vk_handoff", with_receipt=True)
        if not revision or not isinstance(receipt, dict) or not isinstance(receipt.get("handoff_revision"), str):
            raise ValueError("Invalid ticket")
        lock_product(db, product_id)
        _, rows, _ = await history(db, settings, product_id, connection_id, peer)
        if not rows or history_revision(rows) != revision:
            raise ValueError("Диалог изменился")
        floor = max((r["conversation_message_id"] for r in rows
                     if type(r.get("conversation_message_id")) is int), default=0)
        if floor <= 0:
            raise ValueError("VK не подтвердил номер сообщения")
        set_state(db, settings, product_id, connection_id, peer, mode, cmid=floor,
            reason="manual_takeover" if mode == "manual" else "", expected=receipt["handoff_revision"])
        db.commit()
        result = "handoff_saved"
    except (ValueError, LookupError, OSError, RuntimeError, TypeError, KeyError):
        db.rollback()
    return RedirectResponse(base + ("&" if "?" in base else "?") + "result=" + result, status_code=303,
                            headers={"Cache-Control":"no-store", "Referrer-Policy":"no-referrer"})


@router.get("/studio/products/{product_id}/vk/inbox/booking-options", response_class=HTMLResponse)
async def vk_inbox_booking_options(product_id: UUID, request: Request, connection_id: UUID,
                                   peer_id: int, service_id: int | None = None,
                                   resource_id: str = "", day: str = "",
                                   service_query: str = "", resource_query: str = "", offer_time: str = "",
                                   db: Session = Depends(get_db), settings=Depends(get_settings)):
    from datetime import date
    from app.dispatcher.booking_options import read_booking_options
    product = _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token or not 0 < peer_id < 2_000_000_000:
        raise HTTPException(404, "Диалог не найден")
    inbox = f"/studio/products/{product_id}/vk/inbox"
    here = f"{inbox}?connection_id={connection_id}&amp;peer_id={peer_id}"
    url = inbox + "/booking-options"
    login = getattr(request.state, "studio_login", None)
    from app.schedule.source import linked_business_ids
    if not linked_business_ids(db, product_id):
        return HTMLResponse(studio_page_shell(product, active="channels", title="Онлайн-запись",
            subtitle="Организация работает без BookingBot",
            body='<section class="sg-surface"><p>Онлайн-запись для этой организации не подключена. Сообщения и ИИ-консультант доступны независимо от неё.</p>'
                 f'<p><a class="btn ghost" href="{here}">Вернуться к диалогу</a></p></section>'),
            headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})
    body = '<section class="sg-surface"><h2>Подбор записи в BookingBot</h2><p>Поиск не создаёт и не резервирует запись. Все даты и время — Москва.</p>'
    data = None
    selected_resource = None
    try:
        selected_resource = int(resource_id) if resource_id else None
        if (len(service_query) > 100 or len(resource_query) > 100
                or (day and date.fromisoformat(day).isoformat() != day)
                or (service_id is not None and service_id <= 0)
                or (selected_resource is not None and selected_resource <= 0)):
            raise ValueError("Проверьте параметры поиска")
        data = await read_booking_options(db, settings, product_id, login,
            service_id=service_id, resource_id=selected_resource, day=day or None,
            service_query=service_query, resource_query=resource_query)
    except (ValueError, LookupError, OSError, RuntimeError, TypeError):
        body += '<p role="alert">BookingBot не подтвердил варианты. Проверьте вход через ServGo, связь компании или сузьте поиск.</p>'
    hidden = (f'<input type="hidden" name="connection_id" value="{connection_id}">'
              f'<input type="hidden" name="peer_id" value="{peer_id}">')
    body += (f'<form class="sg-fields" method="get" action="{url}">{hidden}'
             f'<label class="sg-field">Найти услугу<input name="service_query" maxlength="100" value="{esc(service_query)}"></label>'
             f'<label class="sg-field">Найти мастера<input name="resource_query" maxlength="100" value="{esc(resource_query)}"></label>'
             '<button class="btn secondary" type="submit">Найти в каталоге</button></form>')
    if data:
        services = '<option value="">Выберите услугу</option>' + "".join(
            f'<option value="{s.id}"{" selected" if s.id == service_id else ""}>{esc(s.name)}</option>' for s in data.services)
        resources = '<option value="">Любой подходящий мастер</option>' + "".join(
            f'<option value="{r.id}"{" selected" if r.id == selected_resource else ""}>{esc(r.name)}</option>' for r in data.resources)
        body += (f'<form class="sg-fields" method="get" action="{url}">{hidden}'
                 f'<label class="sg-field">Услуга<select name="service_id" required>{services}</select></label>'
                 f'<label class="sg-field">Мастер или ресурс<select name="resource_id">{resources}</select></label>'
                 f'<label class="sg-field">Дата<input type="date" name="day" min="{esc(data.today)}" value="{esc(day)}" required></label>'
                 '<button class="btn primary" type="submit">Проверить окна</button></form>')
        if service_id and day:
            names = {r.id: r.name for r in data.resources}
            rows = []
            for slot in data.slots:
                times = sorted(set(slot.times))[:12]
                if not times:
                    continue
                choices = " ".join(
                    f'<a class="btn secondary" href="{url}?connection_id={connection_id}&amp;peer_id={peer_id}'
                    f'&amp;service_id={service_id}&amp;resource_id={slot.resource_id}&amp;day={esc(day)}&amp;offer_time={esc(t)}">{esc(t)}</a>'
                    for t in times)
                rows.append(f'<li>{esc(names[slot.resource_id])}: {choices}</li>')
            body += '<ul>' + "".join(rows) + '</ul>' if rows else '<p>Подтверждённых свободных окон по выбранным параметрам нет.</p>'
            body += '<p>Показано до 12 окон на мастера.</p>'
            resource_arg = f"&amp;booking_resource_id={selected_resource}" if selected_resource else ""
            body += (f'<a class="btn primary" href="{here}&amp;booking_service_id={service_id}&amp;booking_day={esc(day)}{resource_arg}">'
                     'Использовать в черновике ответа</a>')
            if offer_time:
                from app.vk_inbox import history, history_revision, reply_ticket, MAX_REPLY
                from app.vk_booking_context import booking_context, booking_receipt, verify_booking_receipt, slot_context
                from app.schedule.source import linked_business_ids
                from app.vk_booking_status import make_offer, OFFER_KIND
                try:
                    if not login or not selected_resource or not any(
                            s.resource_id == selected_resource and offer_time in s.times for s in data.slots):
                        raise ValueError("Окно недоступно")
                    ids = linked_business_ids(db, product_id)
                    if ids != [data.business_id]:
                        raise ValueError("Связь изменилась")
                    selection = {"service_id": service_id, "day": day, "resource_id": selected_resource}
                    status, catalog = await booking_context(db, settings, product_id, login)
                    slots = await slot_context(db, settings, product_id, login, **selection)
                    import json
                    if not any(offer_time in row["times"] for row in json.loads(slots["text"])["resources"]):
                        raise ValueError("Окно изменилось")
                    receipt = booking_receipt(db, product_id, status, catalog, selection, slots)
                    if receipt["business_ids"] != ids:
                        raise ValueError("Связь изменилась")
                    _, messages, _ = await history(db, settings, product_id, connection_id, peer_id)
                    if not messages:
                        raise ValueError("Нет переписки")
                    await verify_booking_receipt(db, settings, product_id, login, receipt)
                    offer = make_offer(settings, data.business_id, service_id, selected_resource, day, offer_time)
                    receipt["offer"] = offer
                    link = offer["url"]
                    message = (f"Можем предложить: {data.services[0].name}, {names[selected_resource]}, "
                               f"{day} в {offer_time} (Москва). Окно пока не забронировано. "
                               "Проверьте актуальную стоимость, условия и подтвердите запись на странице ServGo: " + link)
                    ticket = reply_ticket(settings, product_id, connection_id, peer_id, login,
                        kind=OFFER_KIND, revision=history_revision(messages), booking_receipt=receipt)
                    body += (f'<section class="sg-surface"><h3>Предложение клиенту</h3><p>Клиент сам проверит стоимость, введёт контакты и подтвердит запись. До этого окно не зарезервировано.</p>'
                             f'<form method="post" action="{inbox}/reply" class="sg-fields">{hidden}'
                             f'<input type="hidden" name="reply_ticket" value="{esc(ticket)}">'
                             f'<input type="hidden" name="reply_kind" value="{OFFER_KIND}">'
                             f'<label class="sg-field">Сообщение<textarea name="message" required maxlength="{MAX_REPLY}">{esc(message)}</textarea></label>'
                             '<label><input type="checkbox" name="reviewed" value="yes" required> Проверил предложение и переписку.</label>'
                             '<button class="btn primary" type="submit">Отправить предложение клиенту</button></form></section>')
                except (ValueError, LookupError, OSError, RuntimeError, TypeError, KeyError):
                    body += '<p role="alert">Не удалось подтвердить предложение. Выберите актуальное окно заново.</p>'
    body += f'<p><a class="btn ghost" href="{here}">Вернуться к диалогу</a></p></section>'
    return HTMLResponse(studio_page_shell(product, active="channels", title="Подбор записи",
                        subtitle="Актуальные данные BookingBot", body=body),
                        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


@router.post("/studio/products/{product_id}/vk/inbox/{connection_id}/auto-faq")
async def vk_auto_faq_settings(product_id: UUID, connection_id: UUID, request: Request,
                               db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_auto_faq import configure
    _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and (str(product_id) not in scope or
            getattr(request.state, "studio_sso_role", None) not in {"owner", "co_owner"}):
        raise HTTPException(403, "Настройки доступны владельцу компании")
    fields = await _studio_form(request)
    result = "faq_failed"
    try:
        await configure(db, settings, product_id, connection_id,
                  getattr(request.state, "studio_login", None),
                  enabled=fields.get("enabled") == "yes", ai=fields.get("ai") == "yes",
                  raw=fields.get("faq", ""))
        result = "faq_saved"
    except (ValueError, LookupError, OSError, RuntimeError, TypeError):
        db.rollback()
    return RedirectResponse(f"/studio/products/{product_id}/vk/inbox?connection_id={connection_id}&result={result}",
                            status_code=303, headers={"Cache-Control": "no-store"})


@router.post("/studio/products/{product_id}/vk/inbox/consult", response_class=HTMLResponse)
async def vk_inbox_consult(product_id: UUID, request: Request,
                           db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_consultant import draft_reply, DRAFT_KIND
    from app.vk_inbox import reply_ticket, _read_ticket, MAX_REPLY
    product = _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    fields = await _studio_form(request)
    inbox = f"/studio/products/{product_id}/vk/inbox"
    here = inbox
    try:
        connection_id = UUID(fields.get("connection_id", ""))
        peer_id = int(fields.get("peer_id", ""))
        here += f"?connection_id={connection_id}&peer_id={peer_id}"
        login = getattr(request.state, "studio_login", None)
        if fields.get("reviewed") != "yes":
            raise ValueError("Контекст не подтверждён")
        _, _, revision = _read_ticket(settings, fields.get("draft_ticket", ""), product_id,
                                      connection_id, peer_id, login, kind=DRAFT_KIND)
        if revision is None:
            raise ValueError("Откройте актуальный диалог")
        booking_selection = None
        if any(fields.get(key) for key in ("booking_service_id", "booking_day", "booking_resource_id")):
            booking_selection = {"service_id": int(fields.get("booking_service_id", "")),
                                 "day": fields.get("booking_day", ""),
                                 "resource_id": int(fields["booking_resource_id"]) if fields.get("booking_resource_id") else None}
        result, receipt = await draft_reply(db, settings, product_id, connection_id, peer_id, login,
                                   fields.get("draft_ticket", ""), fields.get("reviewed_context", ""),
                                   booking_selection=booking_selection, return_receipt=True)
    except (ValueError, LookupError, OSError, RuntimeError, TypeError, KeyError):
        db.rollback()
        return RedirectResponse(here + ("&" if "?" in here else "?") + "result=consultation_failed",
                                status_code=303, headers={"Cache-Control": "no-store"})
    body = '<section class="sg-surface"><h2>Черновик ответа ИИ</h2><p>Ничего не отправлено в VK. Проверьте факты и актуальность переписки.</p>'
    if result.action == "human_review":
        body += '<p role="alert">Требуется проверка администратором. Не обещайте клиенту неподтверждённые условия.</p>'
    if booking_selection is not None:
        body += '<p role="status">Окна не зарезервированы. Перед отправкой ServGo повторно проверит выбранные варианты и каталог.</p>'
    if result.missing_information:
        body += '<p>Недостающие сведения: ' + esc("; ".join(result.missing_information)) + '</p>'
    if result.action == "skip":
        body += '<p>ИИ предлагает не отвечать. Вернитесь к диалогу для ручной проверки.</p>'
    else:
        ticket = reply_ticket(settings, product_id, connection_id, peer_id, login,
                              kind="vk_reviewed_reply", revision=revision, booking_receipt=receipt)
        body += (f'<form class="sg-fields" method="post" action="{inbox}/reply">'
                 f'<input type="hidden" name="connection_id" value="{connection_id}">'
                 f'<input type="hidden" name="peer_id" value="{peer_id}">'
                 f'<input type="hidden" name="reply_ticket" value="{esc(ticket)}">'
                 f'<label class="sg-field">Отредактируйте ответ<textarea name="message" maxlength="{MAX_REPLY}" required>{esc(result.reply)}</textarea></label>'
                 '<input type="hidden" name="reply_kind" value="vk_reviewed_reply">'
                 '<label><input type="checkbox" name="reviewed" value="yes" required> Я проверил ответ и переписку.</label>'
                 '<button class="btn primary" type="submit">Отправить проверенный ответ</button></form>')
    body += f'<a class="btn secondary" href="{here}">Вернуться к диалогу без отправки</a></section>'
    return HTMLResponse(studio_page_shell(product, active="channels", title="Консультант VK",
                        subtitle="Ручная проверка ответа", body=body),
                        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer"})


@router.post("/studio/products/{product_id}/vk/inbox/reply")
async def vk_inbox_reply(product_id: UUID, request: Request,
                         db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_inbox import send_reply, _read_ticket
    _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    fields = await _studio_form(request)
    base = f"/studio/products/{product_id}/vk/inbox"
    try:
        connection_id = UUID(fields.get("connection_id", ""))
        peer_id = int(fields.get("peer_id", ""))
        base += f"?connection_id={connection_id}&peer_id={peer_id}"
        kind = fields.get("reply_kind", "vk_reply")
        from app.vk_booking_status import OFFER_KIND
        if kind not in {"vk_reply", "vk_reviewed_reply", OFFER_KIND} or (kind != "vk_reply" and fields.get("reviewed") != "yes"):
            raise ValueError("Ответ не подтверждён")
        login = getattr(request.state, "studio_login", None)
        _, _, revision = _read_ticket(settings, fields.get("reply_ticket", ""), product_id,
                                      connection_id, peer_id, login, kind=kind)
        if revision is None:
            raise ValueError("Откройте актуальный диалог")
        result = await send_reply(db, settings, product_id, connection_id, peer_id, login,
                                  fields.get("reply_ticket", ""), fields.get("message", ""), kind=kind)
    except (ValueError, LookupError, OSError, RuntimeError, TypeError, KeyError):
        db.rollback()
        result = "rejected"
    return RedirectResponse(base + ("&" if "?" in base else "?") + "result=" + result,
                            status_code=303, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/studio/products/{product_id}/vk/wall", response_class=HTMLResponse)
async def vk_wall_page(product_id: UUID, request: Request, offset: int = 0, result: str = "",
                       db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_wall import list_wall
    product = _owner_product(db, product_id)
    main_url = f"/studio/products/{product_id}/vk"
    notices = {"confirmed": "VK подтвердил операцию. Список обновлён.",
               "unknown": "VK не подтвердил результат. Проверьте стену, не повторяйте операцию вслепую.",
               "rejected": "Операция не выполнена: проверьте права и актуальность публикации."}
    body = '<section class="sg-surface"><h2>Публикации сообщества</h2>'
    if result in notices:
        body += f'<p role="status">{esc(notices[result])}</p>'
    try:
        channel, rows, total = await list_wall(db, settings, product_id, offset=offset)
        body += '<p>Просмотр фактической стены VK. Изменения требуют подтверждения.</p>'
        for row in rows:
            form = ""
            hidden = (f'<input type="hidden" name="connection_id" value="{channel.id}">'
                      f'<input type="hidden" name="post_id" value="{row["id"]}">'
                      f'<input type="hidden" name="revision" value="{row["revision"]}">')
            action_url = main_url + "/wall/change"
            confirm = ('<label><input type="checkbox" name="confirmed" value="yes" required> '
                       'Подтверждаю изменение во ВКонтакте</label>')
            if row["editable"]:
                form += (f'<details><summary>Редактировать текст</summary><form method="post" action="{action_url}">'
                         + hidden + '<input type="hidden" name="action" value="edit">'
                         + f'<textarea name="message" maxlength="16000" required>{esc(row["text"])}</textarea>'
                         + confirm + '<button class="btn secondary" type="submit">Сохранить текст</button></form></details>')
            if row["deletable"]:
                form += (f'<details><summary>Удалить публикацию</summary><form method="post" action="{action_url}">'
                         + hidden + '<input type="hidden" name="action" value="delete">'
                         + '<p>Публикация будет удалена из VK.</p>' + confirm
                         + '<button class="btn secondary" type="submit">Удалить из VK</button></form></details>')
            body += (f'<article><h3>Пост №{row["id"]}</h3><p>{esc(row["text"] or "Пост без текста")}</p>'
                     f'<a href="https://vk.com/wall-{channel.account_id}_{row["id"]}" target="_blank" rel="noopener noreferrer">Открыть в VK</a>'
                     + form + '</article>')
        if not rows:
            body += '<p>Нет публикаций на этой странице.</p>'
        if offset > 0:
            body += f'<a class="btn secondary" href="{main_url}/wall?offset={max(0, offset - 20)}">Назад</a>'
        if len(rows) == 20 and (total is None or total > offset + 20) and offset < 10000:
            body += f'<a class="btn secondary" href="{main_url}/wall?offset={offset + 20}">Далее</a>'
    except (ValueError, OSError, TypeError, RuntimeError):
        body += '<p>VK не подтвердил чтение стены. Проверьте подключение и повторите попытку.</p>'
    body += '</section>'
    return HTMLResponse(studio_page_shell(product, active="channels", title="Стена ВКонтакте",
        subtitle="Публикации подключённого сообщества", body=body,
        actions=f'<a class="btn ghost" href="{main_url}">К публикациям VK</a>'),
        headers={"Cache-Control": "private, no-store", "Referrer-Policy": "same-origin"})


@router.post("/studio/products/{product_id}/vk/wall/change")
async def vk_wall_change(product_id: UUID, request: Request, db: Session = Depends(get_db),
                         settings=Depends(get_settings)):
    from app.vk_wall import change_wall
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    result = "rejected"
    if fields.get("confirmed") == "yes":
        try:
            result = await change_wall(db, settings, product_id,
                UUID(fields.get("connection_id", "")), int(fields.get("post_id", "")),
                fields.get("revision", ""), fields.get("action", ""), fields.get("message", ""))
        except (ValueError, OSError, TypeError, RuntimeError):
            pass
    db.rollback()
    return RedirectResponse(f"/studio/products/{product_id}/vk/wall?result={result}", status_code=303,
                            headers={"Cache-Control": "no-store"})


@router.post("/studio/products/{product_id}/vk/schedule")
async def vk_schedule(product_id: UUID, request: Request, db: Session = Depends(get_db),
                      settings=Depends(get_settings)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    if fields.get("confirmed") != "yes":
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?error=publish_not_confirmed", status_code=303,
        )
    if not settings.content_vk_autopost_enabled:
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?error=publish_disabled", status_code=303,
        )
    try:
        post_id = UUID(fields.get("post_id", ""))
        if fields.get("mode") == "now":
            when = datetime.now(timezone.utc) + timedelta(seconds=1)
        elif fields.get("mode") == "scheduled":
            when = datetime.fromisoformat(fields.get("when", "")).replace(tzinfo=MOSCOW)
        else:
            raise ValueError("Неизвестный режим публикации")
        schedule(db, product_id, post_id, when, products_root=settings.products_root)
    except (ValueError, LookupError, TypeError) as exc:
        db.rollback()
        message = str(exc).lower()
        code = ("publish_duplicate" if "уже назначена" in message else
                "publish_bad_time" if ("дата" in message or "время" in message or
                                       "isoformat" in message) else
                "publish_not_ready")
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?error={code}", status_code=303,
        )
    return RedirectResponse(f"/studio/products/{product_id}/vk?done=scheduled", status_code=303)


@router.post("/studio/products/{product_id}/vk/cancel")
async def vk_cancel(product_id: UUID, request: Request, db: Session = Depends(get_db)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    try:
        cancel(db, product_id, UUID(fields.get("publication_id", "")))
    except (LookupError, ValueError) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    return RedirectResponse(f"/studio/products/{product_id}/vk?done=cancelled", status_code=303)


@router.post("/studio/products/{product_id}/vk/reconcile")
async def vk_reconcile(product_id: UUID, request: Request, db: Session = Depends(get_db)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    if fields.get("confirmed") != "yes":
        raise HTTPException(422, "Сначала проверьте стену VK")
    try:
        pub = db.scalar(select(Publication).where(
            Publication.product_id == product_id, Publication.channel == "vk",
            Publication.id == UUID(fields.get("publication_id", ""))).with_for_update())
        if pub is None or pub.status not in {"delivery_unknown", "processing"}:
            raise ValueError("Нет неопределённой отправки для проверки")
        if fields.get("outcome") == "published":
            post_id = int(fields.get("post_id") or "")
            if post_id <= 0:
                raise ValueError("Нужен ID опубликованного поста")
            intent = db.scalar(select(Artifact).where(
                Artifact.product_id == product_id, Artifact.kind == "vk_publish_intent",
                Artifact.title == "VK schedule " + str(pub.id)))
            if intent is None:
                raise ValueError("Не найден первоначальный адрес публикации")
            details = json.loads(intent.content)
            original_group = str(details.get("group_id") or "")
            if not original_group.isdigit() or original_group.startswith("0"):
                raise ValueError("Нет действительного ID сообщества")
            pub.status = "published"
            media_mode = details.get("media_mode")
            prefix = {"video": "video", "story": "story"}.get(media_mode, "")
            reference = f"vk:{prefix}-{original_group}_{post_id}"
            if pub.external_reference and pub.external_reference != reference:
                raise ValueError("ID не совпадает с подтверждённой загрузкой")
            pub.external_reference = reference
            pub.published_at = datetime.now(timezone.utc)
        elif fields.get("outcome") == "not_sent" and pub.status == "delivery_unknown":
            pub.status = "failed_before_send"
        else:
            raise ValueError("Неизвестный результат проверки")
        db.commit()
    except (ValueError, LookupError) as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    return RedirectResponse(f"/studio/products/{product_id}/vk?done=checked", status_code=303)


@router.post("/studio/products/{product_id}/vk/disconnect")
async def vk_disconnect(product_id: UUID, request: Request,
                        db: Session = Depends(get_db),
                        settings=Depends(get_settings)):
    _owner_product(db, product_id)
    fields = await _studio_form(request)
    if fields.get("confirmed") != "yes":
        return RedirectResponse(
            f"/studio/products/{product_id}/vk/settings?error=disconnect_not_confirmed",
            status_code=303,
        )
    db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    sending = db.scalar(select(Publication.id).where(
        Publication.product_id == product_id, Publication.channel == "vk",
        Publication.status == "sending").limit(1))
    if sending:
        raise HTTPException(409, "Публикация ещё отправляется. Проверьте её статус")
    from app.vk_callbacks import callback_state, delete_owned_callback
    store = VKStore(settings.products_root)
    callback_tokens = []
    cleanup_pending = False
    for channel in connected_options(db, product_id):
        if channel.is_community_token and callback_state(settings, channel).get("secret"):
            try:
                callback_tokens.append((channel, store.load_token(channel.id)))
            except (ValueError, OSError):
                cleanup_pending = True
    service = CommentService(db, settings)
    try:
        comment_id = service.disconnect(product_id, "vk", commit=False)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(409, str(exc)) from None
    retired = list(db.scalars(select(Artifact).where(
        Artifact.product_id == product_id,
        Artifact.kind.in_(["vk_publish_connection", "vk_photo_upload_connection"]),
        Artifact.status == "approved").with_for_update()))
    for row in retired:
        row.status = "rejected"
    for pub in db.scalars(select(Publication).where(
        Publication.product_id == product_id, Publication.channel == "vk",
        Publication.status == "scheduled").with_for_update()):
        pub.status = "cancelled"
    if comment_id:
        store.forget(comment_id)
    db.commit()
    for connection_id in [row.id for row in retired]:
        try:
            store.forget(connection_id)
        except OSError:
            cleanup_pending = True
    for channel, token in callback_tokens:
        try:
            await delete_owned_callback(settings, product_id, channel, token)
        except (ValueError, OSError, TypeError):
            cleanup_pending = True
    if cleanup_pending:
        return RedirectResponse(
            f"/studio/products/{product_id}/vk?done=disconnected_callback_pending", status_code=303)
    return RedirectResponse(f"/studio/products/{product_id}/vk?done=disconnected", status_code=303)
