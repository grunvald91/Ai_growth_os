"""The reviewed v4 document, with real Studio content and dispatcher controls.

Only presentation is assembled here. The original handlers execute first, so
validation, access scope, forms and all write policies retain their owners.
The prototype JavaScript and its fabricated records are never shipped here.
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from pathlib import Path

from app.api.studio_mobile_nav import STUDIO_MOBILE_GROUPS
from app.content.whiteboard.image_models import image_model_options


ASSETS = Path(__file__).parent / 'assets'
DISPATCHER_ASSET_VERSION = 'decorative-links-20261217-r14-video-cards-soft-p2-review'
DISPATCHER_ASSET_URL = f'/studio/assets/dispatcher.js?v={DISPATCHER_ASSET_VERSION}'


class Document(HTMLParser):
    """Locate complete elements without regex matching nested HTML."""
    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.lines = [0]
        for m in re.finditer('\n', source):
            self.lines.append(m.end())
        self.stack = []
        self.elements = []
        self.feed(source)

    def position(self):
        line, col = self.getpos()
        return self.lines[line-1] + col

    def handle_starttag(self, tag, attrs):
        if tag in {'area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'}:
            return
        start = self.position()
        self.stack.append((tag, dict(attrs), start, start+len(self.get_starttag_text())))

    def handle_endtag(self, tag):
        for i in range(len(self.stack)-1, -1, -1):
            if self.stack[i][0] == tag:
                element = self.stack[i]
                self.elements.append((*element, self.position(), self.source.find('>', self.position())+1))
                del self.stack[i:]
                break

    def find(self, *, tag=None, cls=None, ident=None):
        return next((e for e in self.elements if
                     (not tag or e[0] == tag) and
                     (not cls or cls in (e[1].get('class') or '').split()) and
                     (not ident or e[1].get('id') == ident)), None)

    def inner(self, e):
        return self.source[e[3]:e[4]] if e else ''

    def outer(self, e):
        return self.source[e[2]:e[5]] if e else ''


def icon(name):
    return f'<svg class="icon" aria-hidden="true"><use href="#i-{name}"/></svg>'



def create_workspace_v4(pid, warning, voice_project="", voice_max=300, *, motion_lite=False, storage_scope=""):
    """Compact creation UI with the same dispatcher voice gesture as the owner home."""
    base = f"/studio/products/{pid}"
    formats = [
        ("post", "Пост", "Стратег и редактор создают текст для одной площадки."),
        ("story", "Stories", "Сценарий и готовые изображения каждого экрана. Доступны PNG и ZIP."),
        ("static_image", "Изображение", "Готовая картинка PNG с возможностью скачать файл."),
        ("short_video", "Видеосценарий", "Сценарий, кадры и озвучка, без готового MP4."),
        ("whiteboard", "Простое видео", "Анимированный MP4 с озвучкой и субтитрами."),
        ("package", "Полный пакет", "Статья, адаптации и сценарии. Готовый MP4 пока в этот пакет не включён."),
    ]
    if motion_lite:
        formats.insert(-1, ("motion_lite", "Анимационное видео", "Живые иллюстрации, плавная анимация и озвучка."))
    summaries = {
        "post": "Текст для публикации",
        "story": "Экраны и изображения",
        "static_image": "Готовая картинка PNG",
        "short_video": "Сценарий без MP4",
        "whiteboard": "Готовый ролик MP4",
        "motion_lite": "Динамичный ролик MP4",
        "package": "Комплект материалов",
    }
    cards = ''.join(
        f'<button type="button" class="sg-create-format" data-sg-format="{key}" '
        f'aria-pressed="{str(key == "post").lower()}" data-sg-description="{html.escape(description,quote=True)}"'
        + (' aria-label="Анимационное видео"' if key == "motion_lite" else '') + '>'
        + ('<span class="sg-create-format-full">Анимационное видео</span>'
           '<span class="sg-create-format-short">Анимационное</span>'
           if key == "motion_lite" else f'<span>{html.escape(label)}</span>')
        + f'<small>{html.escape(summaries[key])}</small></button>'
        for key, label, description in formats
    )
    tools = [
        ("Контент-план", base + "/plan", "Темы и сроки публикаций."),
        ("Исследование рынка", base + "/market-research", "Организации и конкуренты по данным Яндекс Карт."),
        ("Кампании", base + "/campaigns", "Цели, аудитории, каналы и результаты."),
        ("Разведка", f"/intelligence?product_id={pid}", "Конкуренты и маркетинговые гипотезы."),
    ]
    tool_rows = ''.join(
        f'<div class="sg-create-tool"><a href="{html.escape(href, quote=True)}">{html.escape(label)}</a>'
        f'<button type="button" class="sg-create-info" aria-controls="sg-create-info-panel" aria-expanded="false" data-sg-info="{html.escape(label)}" '
        f'data-sg-description="{html.escape(description,quote=True)}" '
        f'aria-label="Об инструменте {html.escape(label)}">i</button></div>'
        for label, href, description in tools
    )
    # V4 has one command path; classic Studio keeps the legacy /create POST.
    # Render the final form order on the server. JavaScript changes only state,
    # never the parent of an input after the user has seen the form.
    platform = '''
        <label class="sg-create-setting" id="sg-create-platform-row">
          <span>Площадка</span>
          <select id="sg-create-platform" name="platform" form="dp-form" aria-label="Площадка">
              <option value="telegram" selected>Telegram</option><option value="vk">ВКонтакте</option><option value="dzen">Дзен</option><option value="vc_ru">vc.ru</option><option value="tenchat">TenChat</option>
            </select>
        </label>
    '''
    duration = '''
        <div id="sg-create-video-settings" hidden>
          <div class="sg-create-video-fields">
          <label class="sg-create-setting" id="sg-create-video-length-fallback"><span>Длительность</span>
            <select id="sg-create-video-length" name="video_length" form="dp-form">
              <option value="30">30 секунд · 3 сцены</option><option value="60">60 секунд · 6 сцен</option><option value="auto">Авто · по содержанию</option>
            </select>
          </label>
          <div class="sg-create-duration-row">
            <span class="sg-create-duration-label">Длительность</span>
            <div class="sg-create-duration-switch" id="sg-create-duration-switch" role="group" aria-label="Длительность видео" hidden>
              <button type="button" data-video-length="30" aria-pressed="true">30 сек</button>
              <button type="button" data-video-length="60" aria-pressed="false">60 сек</button>
              <button type="button" data-video-length="auto" aria-pressed="false" title="По содержанию">Авто</button>
            </div>
          </div>
          <label class="sg-create-setting sg-create-model-line"><span>Модель</span>
            <select id="sg-create-video-image" form="dp-form" aria-label="Модель рисунков">
              ''' + image_model_options() + '''
            </select>
          </label>
          </div>
        </div>
    '''
    video_advanced = '''
        <div id="sg-create-video-advanced" hidden>
            <div class="sg-create-video-quick-actions">
              <button type="button" class="sg-create-sheet-trigger sg-create-script-trigger" id="sg-create-script-trigger" aria-haspopup="dialog" aria-controls="sg-create-video-sheet" aria-expanded="false"><svg class="sg-create-quick-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 3h7l4 4v14H7a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z"/><path d="M14 3v5h5M9 12h6M9 16h6"/></svg><span class="sg-create-quick-label">Сценарий</span><span id="sg-create-script-status">Добавить</span></button>
              <button type="button" class="sg-create-sheet-trigger" id="sg-create-cta-trigger" aria-haspopup="dialog" aria-controls="sg-create-video-sheet" aria-expanded="false"><svg class="sg-create-quick-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 11v2a2 2 0 0 0 2 2h3l10 4V5L8 9H5a2 2 0 0 0-2 2ZM8 15l2 5h3l-2-4M21 10v4"/></svg><span class="sg-create-quick-label">Призыв</span><span id="sg-create-cta-status">В конце</span></button>
              <button type="button" class="sg-create-sheet-trigger" id="sg-create-logo-trigger" aria-haspopup="dialog" aria-controls="sg-create-video-sheet" aria-expanded="false"><svg class="sg-create-quick-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m3 17 5-5 4 4 4-5 5 6"/></svg><span class="sg-create-quick-label">Логотип</span><span id="sg-create-logo-status">Выкл.</span></button>
              <button type="button" class="sg-create-sheet-trigger" id="sg-create-sheet-trigger" aria-haspopup="dialog" aria-controls="sg-create-video-sheet" aria-expanded="false"><svg class="sg-create-quick-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/><circle cx="8" cy="6" r="2" fill="var(--s-surface)"/><circle cx="16" cy="12" r="2" fill="var(--s-surface)"/><circle cx="10" cy="18" r="2" fill="var(--s-surface)"/></svg><span class="sg-create-quick-label">Настройки</span></button>
            </div>
            <dialog id="sg-create-video-sheet" class="sg-create-video-sheet" aria-labelledby="sg-create-sheet-title" data-snap="compact">
              <header class="sg-create-sheet-header">
                <button type="button" id="sg-create-video-grip" class="sg-create-sheet-grip" aria-label="Развернуть настройки" aria-expanded="false"><span aria-hidden="true"></span></button>
                <div class="sg-create-sheet-heading"><h2 id="sg-create-sheet-title">Настройки видео</h2><button type="button" id="sg-create-sheet-close" aria-label="Закрыть настройки">×</button></div>
              </header>
              <div class="sg-create-video-advanced-fields">
          <label class="sg-create-setting"><span>Модель озвучки</span>
            <select id="sg-create-video-profile" name="video_profile" form="dp-form">
              <option value="gemini_ru">Автоматический выбор озвучки</option>
              <option value="speechify">Speechify Simba 3.5 · Егор</option>
              <option value="fish">Fish Audio S2.1 Pro Free</option>
              <option value="grok">Grok Voice TTS · Eve</option>
              <option value="configured">Модель и голос из настроек сервера</option>
            </select>
          </label>

            <label class="sg-create-setting"><span>Проверка рисунков</span>
              <select id="sg-create-video-review"><option value="once" selected>Один проход критика</option><option value="off">Без критика</option></select>
            </label>
            <label class="sg-create-setting sg-create-toggle">
              <span class="sg-create-toggle-copy"><span>Научное подтверждение</span><small>Поиск источников и проверка фактов</small></span>
              <input type="checkbox" role="switch" id="sg-create-video-science" value="scientific">
            </label>
            <label class="sg-create-setting"><span>Лимит API-вызовов</span>
              <select id="sg-create-video-budget"><option value="auto">Минимальный</option><option value="robust">До 5 дополнительных</option><option value="19">19</option><option value="25">25</option><option value="34">34</option><option value="45">45</option></select>
            </label>
            <label class="sg-create-setting"><span>Дополнительная информация</span><textarea id="sg-create-video-notes" maxlength="6000" rows="2"></textarea></label>
            <label class="sg-create-setting"><span>Материалы для проверки фактов</span><textarea id="sg-create-video-references" maxlength="6000" rows="2"></textarea></label>
              </div>
              <div class="sg-create-script-editor" id="sg-create-script-editor" hidden>
                <label class="sg-create-setting" for="sg-create-video-script">
                  <span>Готовый сценарий</span>
                  <textarea id="sg-create-video-script" maxlength="12000" rows="8" placeholder="Вставьте или напишите свой сценарий…" aria-describedby="sg-create-script-help sg-create-script-count"></textarea>
                </label>
                <div class="sg-create-script-meta"><small id="sg-create-script-count">0 / 12000</small><button type="button" id="sg-create-script-clear">Очистить</button></div>
                <p id="sg-create-script-help">ИИ адаптирует сценарий под длительность видео, сохраняя смысл.</p>
              </div>
              <div class="sg-create-cta-editor" id="sg-create-cta-editor" hidden>
                <span>Где разместить</span>
                <select id="sg-create-video-cta-position" aria-label="Положение призыва" hidden>
                  <option value="start">В начале</option><option value="middle">В середине</option><option value="end" selected>В конце</option><option value="off">Выкл.</option>
                </select>
                <div class="sg-create-cta-switch" role="group" aria-label="Положение призыва">
                  <button type="button" data-cta-position="start" aria-pressed="false">Начало</button><button type="button" data-cta-position="middle" aria-pressed="false">Середина</button><button type="button" data-cta-position="end" aria-pressed="true">Конец</button><button type="button" data-cta-position="off" aria-pressed="false">Выкл.</button>
                </div>
                <label class="sg-create-setting" id="sg-create-cta-text-row"><span>Своя фраза</span>
                  <textarea id="sg-create-video-cta" maxlength="200" rows="3" placeholder="Подпишитесь на канал и поставьте лайк, если было интересно!" aria-describedby="sg-create-cta-help"></textarea>
                </label>
                <p id="sg-create-cta-help">Если поле пустое, используется обычный призыв. Собственная фраза — от 6 до 200 символов. В начале призыв звучит после первой вступительной реплики.</p>
              </div>
              <div class="sg-create-logo-editor" id="sg-create-logo-editor" hidden>
                <div class="sg-create-logo-preview"><img id="sg-create-logo-preview" alt="Логотип компании" hidden><span id="sg-create-logo-availability" role="status">Проверяю фирменный стиль…</span></div>
                <label class="sg-create-setting"><span>Размещение</span>
                  <select id="sg-create-video-logo-position"><option value="off">Без логотипа</option><option value="start">В начале</option><option value="end">В конце</option><option value="throughout">Весь ролик</option><option value="end_card">Финальная заставка</option></select>
                </label>
                <p>Логотип накладывается на готовое видео без генерации ИИ. Заставка — отдельный финальный экран после озвучки, если позволяет длительность.</p>
                <a id="sg-create-brand-link">Загрузить или изменить логотип в фирменном стиле</a>
              </div>
              <footer class="sg-create-sheet-footer"><button type="button" id="sg-create-sheet-done">Готово</button></footer>
            </dialog>
          </div>
    '''
    count = '''
        <label class="sg-create-setting" id="sg-create-count-row" hidden>
          <span>Количество экранов Stories</span>
          <select id="sg-create-count" name="frame_count" form="dp-form" aria-label="Количество экранов">
            <option value="">Автоматически (3–10)</option>
            ''' + ''.join(f'<option value="{n}">{n}</option>' for n in range(3, 11)) + '''
          </select>
        </label>
    '''
    aspect = '''
        <label class="sg-create-setting" id="sg-create-aspect-row" hidden>
          <span>Пропорции изображения</span>
          <select id="sg-create-aspect" name="aspect_ratio" form="dp-form" aria-label="Пропорции изображения">
            <option value="">Автоматически по площадке</option>
            <option value="1:1">1:1 · квадрат</option>
            <option value="4:5">4:5 · вертикальный пост</option>
            <option value="9:16">9:16 · вертикальный экран</option>
            <option value="16:9">16:9 · горизонтальный</option>
          </select>
        </label>
    '''
    vk_tip = '''
        <p class="sg-create-tip" id="sg-create-vk-review-tip" hidden>
          После генерации визуальный критик проверит картинку и текст поста.
          Мелкие недочёты допускаются; серьёзные несоответствия блокируют изображение.
          Предусмотрено два платных API-вызова: генерация и проверка, без автоматической перерисовки.
        </p>
    '''
    vk_ratio = '''
        <label class="sg-create-setting" id="sg-create-vk-ratio-row" hidden>
          <span>Формат картинки для ВКонтакте</span>
          <select id="sg-create-vk-image-ratio" name="vk_image_ratio" form="dp-form" aria-label="Формат иллюстрации VK">
            <option value="4:5">4:5 · вертикаль 1080×1350 (рекомендуем)</option>
            <option value="1:1">1:1 · квадрат 1080×1080</option>
          </select>
        </label>
    '''
    story_ratio = '''
        <p id="sg-create-story-ratio" class="sg-create-tip" hidden>Stories · вертикальные 9:16</p>
    '''
    model = '''
        <label class="sg-create-setting" id="sg-create-model-row" hidden>
          <span>Генерация изображений</span>
          <select id="sg-create-image-model" name="image_model" form="dp-form" aria-label="Модель изображений">
            <option value="auto">Автоматически · одна модель</option>
            <option value="gemini">Gemini</option>
            <option value="openai">ChatGPT Image</option>
          </select>
        </label>
    '''
    advanced = '''
        <label class="sg-create-setting">
          <span>Аудитория <small>· необязательно</small></span>
          <input id="sg-create-audience" name="audience" form="dp-form" maxlength="300" placeholder="Для кого готовим материал?">
        </label>
        <label class="sg-create-setting">
          <span>Дополнительные требования <small>· необязательно</small></span>
          <textarea id="sg-create-brief" name="editorial_brief" form="dp-form" maxlength="3500" rows="2"
            placeholder="Тон, важные условия, что нельзя обещать…"></textarea>
        </label>
        <p class="sg-create-tip">Параметры попадут в карточку диспетчера.
          Работа начнётся только после вашего подтверждения.</p>
    '''
    return f'''
    <section class="sg-create-screen">
      <div class="sg-create-scroll">
        <header class="sg-create-intro">
          <h1>Создать материал</h1>
          <p>Выберите формат, укажите тему и настройте площадку, если она нужна. Подготовку и проверку выполнит ИИ-команда.</p>
          <div class="sg-create-intro-links">
            <button type="button" data-sg-about aria-controls="sg-create-info-panel" aria-expanded="false">Как это работает <span aria-hidden="true">ⓘ</span></button>
          </div>
        </header>
        <div class="sg-create-info-panel" id="sg-create-info-panel" role="note" hidden></div>
        <div class="sg-create-layout">
          <div class="sg-create-main">
            {warning}
            <div class="sg-create-label">1. Что создаём?</div>
            <div class="sg-create-format-selector">
            <div class="sg-create-picks" id="sg-create-format-picks" role="group" aria-label="Формат материала">{cards}</div>
            <div class="sg-create-format-actions">
              <button type="button" class="sg-create-all-formats" id="sg-create-all-formats" aria-expanded="false" aria-controls="sg-create-format-picks" hidden aria-label="Все форматы" title="Все форматы"><span class="sg-create-all-formats-label">Все форматы</span><svg class="sg-create-quick-icon" viewBox="0 0 14 14" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 5L7 9L11 5"/></svg></button>
              <details class="sg-create-format-more">
                <summary>Что входит?</summary>
                <p class="sg-create-format-help" id="sg-create-format-help">{html.escape(formats[0][2])}</p>
              </details>
              <div class="sg-create-seo-link sg-create-seo-link-main">
                <a href="{base}/seo" aria-label="Нужна SEO-статья? Открыть SEO-завод">SEO-статья</a>
              </div>
            </div>
            </div>
            <label class="sg-create-label sg-create-topic-label" id="sg-create-topic-label" for="dp-input">2. О чём материал?</label>
        <div class="sg-create-context" id="sg-create-context" aria-live="polite"></div>
        <section class="dp-home sg-create-dispatch" data-create-format="post"
          data-api="{base}/dispatch" data-voice-url="/studio/voice/dictate"
          data-voice-preview-url="/studio/voice/preview" data-voice-max="{int(voice_max)}"
          data-voice-project="{html.escape(voice_project,quote=True)}"
          aria-label="Создание через диспетчера">
          <div class="command-dock">
            <div class="voice-hold-overlay vg" id="dp-voice-overlay" aria-hidden="true">
              <div class="vg__glow"></div>
              <div class="vg__label" id="dp-voice-overlay-text">Отпустите, чтобы отправить</div>
              <canvas class="vg__bars" id="vgBars" aria-hidden="true"></canvas>
              <div class="vg__knob" id="vgKnob" aria-hidden="true"></div>
            </div>
            <div class="dp-live" id="dp-live" hidden>
              <span id="dp-live-label">Слушаю…</span><p id="dp-live-text"></p>
            </div>
            <p class="dp-voice-note" id="dp-voice-note" role="status" aria-live="polite" hidden></p>
            <div class="command-topicbar">
              <button class="dp-new" id="dp-new" type="button">{icon("plus")}<span>Новая тема</span></button>
            </div>
            <form class="dp-form command-bar" id="dp-form" autocomplete="off">
              <label class="dp-sr" for="dp-input">Напишите или скажите, что создать</label>
              <textarea id="dp-input" name="topic" class="dp-input" rows="2"
                placeholder="Например: зачем бизнесу CRM?"
                enterkeyhint="send" aria-describedby="sg-create-context sg-create-voice-hint" required></textarea>
              <span id="sg-create-voice-hint" class="sg-create-input-voice-hint">Удерживайте поле — голосом</span>
              <span class="voice-hold-hitbox" id="dp-voice-hitbox" aria-hidden="true"></span>
              <span class="voice-composer-status" id="dp-voice-status" role="status" hidden></span>
              <button class="command-mode-mic" id="dp-mode-mic" type="button" hidden
                 aria-label="Скрыть клавиатуру и перейти к голосовому вводу"
                 title="Вернуться к голосовому вводу"><svg aria-hidden="true" viewBox="0 0 24 24"
                fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round">
                <rect x="9" y="2.5" width="6" height="12" rx="3"/>
                <path d="M5.5 10.5v1.5a6.5 6.5 0 0 0 13 0v-1.5M12 18.5V22M8.5 22h7"/>
              </svg></button>
              <div class="sg-create-suggest-row">
                <button type="button" data-sg-suggest>✦ Предложить тему</button>
              </div>
              <div class="sg-create-suggestions" id="sg-create-suggestions" hidden></div>
              <div class="sg-create-primary-platform" id="sg-create-primary-platform">
                <div class="sg-create-label">3. Площадка</div>
                <div id="sg-create-platform-slot">{platform}</div>
                <div class="sg-create-platform-state" id="sg-create-platform-state">
                  <span id="sg-create-platform-status">Статус публикации неизвестен · черновик доступен.</span>
                  <a href="{base}/channels">Настроить публикацию</a>
                </div>
              </div>
              <div class="sg-create-vk-image-primary" id="sg-create-vk-image-primary" hidden>
                <div class="sg-create-label">Изображение к посту ВКонтакте</div>
                <div class="sg-create-vk-image-choice" role="radiogroup" aria-label="Нужно ли изображение">
                  <label><input type="radio" name="vk_image_enabled" value="yes" checked>
                    С изображением</label>
                  <label><input type="radio" name="vk_image_enabled" value="no">
                    Только текст</label>
                </div>
                <label class="sg-create-vk-model-choice" id="sg-create-vk-model-choice-row">
                  Модель изображения
                  <select id="sg-create-vk-model-choice" name="vk_image_model" form="dp-form" aria-label="Модель изображения к посту">
                    <option value="auto">Автоматически</option>
                    <option value="none" hidden selected>Без изображения</option>
                    <option value="gemini">Gemini</option>
                    <option value="openai">ChatGPT Image</option>
                  </select>
                </label>
                <div id="sg-create-vk-image-slot">{vk_tip}</div>
              </div>
              <div id="sg-create-format-options" class="sg-create-format-options" hidden>
                <div class="sg-create-label">Параметры материала</div>
                <div id="sg-create-format-options-slot">{duration}{count}{model}{aspect}{vk_ratio}{story_ratio}</div>
              </div>
              <div id="sg-create-extra-settings-slot" class="sg-create-extra-settings-slot">
                <details class="sg-create-advanced" id="sg-create-advanced">
                  <summary>Дополнительные пожелания</summary>
                  <p class="sg-create-tip">Если важно, укажите аудиторию и требования к материалу. Можно оставить поля пустыми.</p>
                  <div id="sg-create-settings" class="sg-create-settings">{advanced}</div>
                </details>
                {video_advanced}
              </div>
              <div class="sg-create-review-summary" id="sg-create-review-summary" role="note">Пост · Telegram</div>
              <button class="dp-send command-go" id="dp-send" type="submit"
                aria-label="Проверить задание">Проверить задание</button>
            </form>
            <div class="command-tools"><div class="command-hints" id="dp-chips"
              aria-label="Подсказки"></div></div>
          </div>
          <div class="sg-create-result" id="sg-create-result" aria-label="Текущее задание">
            <div class="dp-feed" id="dp-feed" aria-live="polite" aria-label="Ответ по текущему заданию"></div>
          </div>
        </section>
          </div>
          <aside class="sg-create-aside" aria-label="Дополнительные возможности">
            <div class="sg-create-result-guide">
              <strong>Что дальше?</strong>
              <p>Видео запускается кнопкой создания; для других материалов и увеличенного лимита может потребоваться подтверждение. Публикация выполняется отдельно.</p>
              <a class="sg-create-work-link" href="{base}/work">Открыть задания</a>
            </div>
        <details class="sg-create-timing" id="sg-create-timing">
          <summary>Сколько занимает создание?</summary>
          <p>Зависит от формата, выбранной модели и количества материалов.
          После запуска следите за фактическим статусом на странице задания;
          точное время заранее не гарантируется.</p>
        </details>
        <details class="sg-create-extra">
          <summary>Другие инструменты</summary>
          <div class="sg-create-tools">{tool_rows}</div>
        </details>
          </aside>
        </div>
      </div>
    </section>
    <script type="application/json" id="dp-state">{{"messages":[],"hints":[],"storage_scope":"{html.escape(storage_scope, quote=True)}"}}</script>
    '''

def render_v4(page, request, pid, switch):
    original = Document(page)
    main = original.find(tag='main')
    if not main:
        # Some administrative handlers return a body without a main landmark.
        main = original.find(tag='body')
    content = original.inner(main)
    # Legacy inline styles are hoisted to the head below. Do not leave a
    # second copy inside main, where a later cascade could undo the Air adapter.
    if main:
        for element in sorted((e for e in original.elements if e[0] == 'style'
                               and main[3] <= e[2] < e[5] <= main[4]),
                              key=lambda e: e[2], reverse=True):
            start, end = element[2] - main[3], element[5] - main[3]
            content = content[:start] + content[end:]
    content = content.replace('class="topbar"','class="v4-module-head"')
    # Keep special page-level wrappers when transplanting old <main> content:
    # otherwise v4 drops their class, so dark-mode selector styles never apply.
    main_classes = set((main[1].get('class') or '').split())
    wrapper = next((item for item in ('sg-company-picker', 'sg-link-page')
                    if item in main_classes), None)
    if wrapper:
        content = f'<div class="{wrapper}">{content}</div>'
    if request.url.path.startswith('/studio/tune'):
        content = original.outer(original.find(tag='header'))+content
    template = (ASSETS/'growth_os_v4_preview.html').read_text()
    # Reuse the reviewed CSS, SVG symbols and structural markup verbatim.
    template = template[:template.index('<script>')] + '</body></html>'
    # The v4 shell replaces the original head, so restore the canonical icon.
    template = template.replace('</head>', '<link rel="icon" type="image/svg+xml" href="/studio/assets/servgo.svg"></head>', 1)
    doc = Document(template)
    base = f'/studio/products/{pid}' if pid else '/studio'
    current = request.url.path
    task_detail_route = bool(pid and re.fullmatch(
        re.escape(base) + r'/(?:tasks|whiteboard)/[0-9a-fA-F-]{36}', current))
    home = bool(pid and current == base and original.find(cls='dp-home'))
    links = [('home','Главная',base,'home'),('create','Создать',base+'/create','plus'),
             ('work','Задания',base+'/work','clock'),('calendar','Календарь',base+'/calendar','calendar'),
             ('seo','SEO-завод',base+'/seo','globe'),
             ('plan','Контент-план',base+'/plan','layers'),
             ('materials','Библиотека',base+'/materials','folder'),
             ('channels','Каналы и публикации',base+'/channels','layers'),
             ('campaigns','Кампании',base+'/campaigns','layers'),
             ('review','Согласование',base+'/review','check')]
    from app.api.content_studio import more_links
    if pid:
        seen = {link[2] for link in links}
        glyphs = {'chat':'message','whiteboard':'video','mail':'mail','team':'user','intelligence':'search','analytics':'chart','profile':'settings'}
        links += [(key, label, href, glyphs.get(key,'layers'))
                  for key,href,_,label in more_links(pid)
                  if href not in seen and key not in {'whiteboard', 'switch'}]
    else:
        links = [('companies','Компании','/studio?choose=1','layers'),
                 ('chat','ИИ-чат','/studio/chat','message'),
                 ('team','ИИ-команда','/studio/team','user')]

    # Keep the existing scoped AI Chat link near the top of desktop navigation.
    chat = next((row for row in links if row[0] == 'chat'), None)
    if chat is not None:
        links = [row for row in links if row[0] != 'chat']
        links.insert(1, chat)

    # The Mail workspace is platform-owner-only, not a tenant permission.
    # The canonical ServGo API verifies the browser's bearer before showing it.
    links.append(('mail', 'Почта', '/workspace/mail', 'mail'))

    def link(row, mobile=False):
        key,label,href,glyph = row
        active = current == href.split('?')[0] and ('?' not in href or str(request.url.query) == href.split('?')[1])
        if key == 'work' and task_detail_route:
            active = True
        mail_gate = ' data-sg-owner-mail hidden style="display:none"' if key == 'mail' else ''
        return (f'<a{mail_gate} class="{"active" if active else ""} {"" if mobile else "nav-btn"}" '
                f'href="{html.escape(href,quote=True)}"'+(' aria-current="page"' if active else '')+
                f'>{icon(glyph)}<span>{html.escape(label)}</span></a>')

    title = original.find(tag='h1')
    label = 'Главная' if home else html.unescape(re.sub('<[^>]+>', '', original.inner(title))) or 'Growth OS'
    if home:
        root = original.find(cls='dp-home')
        # Preserve every dispatcher node/id and its voice configuration, changing
        # the composition to v4 instead of restyling the old chat layout.
        inner = Document(original.inner(root))
        form = inner.outer(inner.find(ident='dp-form')).replace('class="dp-form"','class="dp-form command-bar"')
        form = form.replace('class="dp-send"','class="dp-send command-go"')
        # The whole text composer handles hold-to-talk in v4. Classic Studio keeps its mic.
        formdoc = Document(form)
        mic = formdoc.outer(formdoc.find(ident='dp-mic'))
        form = form.replace(mic, '').replace('placeholder="Что нужно сделать?"', 'placeholder="Нажмите — текст · удерживайте — голос"', 1)
        # An empty, non-selectable touch surface intercepts Android's native
        # long-press text selection, while a short tap still focuses the editor.
        form = form.replace('</textarea>',
                            '</textarea><span class="voice-hold-hitbox" id="dp-voice-hitbox" aria-hidden="true"></span>', 1)
        form = form.replace('<button class="dp-send command-go"',
                            '<span class="voice-composer-status" id="dp-voice-status" role="status" hidden></span>'
                            '<button class="command-mode-mic" id="dp-mode-mic" type="button" hidden '
                            'aria-label="Скрыть клавиатуру и перейти к голосовому вводу" '
                            'title="Вернуться к голосовому вводу">'
                            '<svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                            'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
                            '<rect x="9" y="2.5" width="6" height="12" rx="3"/>'
                            '<path d="M5.5 10.5v1.5a6.5 6.5 0 0 0 13 0v-1.5M12 18.5V22M8.5 22h7"/>'
                            '</svg></button>'
                            '<button class="dp-send command-go"', 1)
        attrs = ' '.join(f'{k}="{html.escape(v or "",quote=True)}"' for k,v in root[1].items() if k!='class')
        content = (f'<section class="dp-home empty-hero animate-in" {attrs}>'
                   '<div class="hero-intro"><div class="hero-eyebrow">ServGo · ваш AI-помощник</div>'
                   '<h1 class="hero-h">Добрый день</h1><p class="hero-desc">Скажите, что нужно сделать. '
                   'Помогу создать контент, запустить работу команды или разобраться в показателях бизнеса.</p></div>'
                   +inner.outer(inner.find(ident='dp-feed'))+
                   '<div class="command-dock">'
                   '<div class="voice-hold-overlay vg" id="dp-voice-overlay" aria-hidden="true">'
                   '<div class="vg__glow"></div>'
                   '<div class="vg__label" id="dp-voice-overlay-text">Отпустите, чтобы отправить</div>'
                   '<canvas class="vg__bars" id="vgBars" aria-hidden="true"></canvas>'
                   '<div class="vg__knob" id="vgKnob" aria-hidden="true"></div>'
                   '</div>'+inner.outer(inner.find(ident='dp-live'))+
                   inner.outer(inner.find(ident='dp-voice-note'))+
                   '<div class="command-topicbar">'
                   '<button class="dp-new" id="dp-new" type="button" aria-label="Новая тема" title="Начать новый диалог">'
                   f'{icon("plus")}<span class="dp-new-label">Новая тема</span></button>'
                   '</div>'+form+
                   '<div class="command-tools">'
                   '<div class="command-hints" id="dp-chips" aria-label="Подсказки"></div>'
                   '</div>'
                   '<div class="home-hero-subnote">Результаты и следующие шаги появятся после запроса</div></div></section>')
    if pid and current == base+'/create':
        if original.find(ident='sg-create-form'):
            warning = original.outer(original.find(cls='sg-warning'))
            config = original.find(cls='sg-create-voice-config')
            config_attrs = config[1] if config else {}
            from app.core.config import get_settings
            from app.api.dispatcher import dispatcher_storage_scope
            content = create_workspace_v4(
                pid, warning,
                voice_project=config_attrs.get('data-voice-project') or '',
                voice_max=int(config_attrs.get('data-voice-max') or 300),
                motion_lite=get_settings().motion_lite_enabled,
                storage_scope=dispatcher_storage_scope(request),
            )
    if pid and current == base+'/seo':
        steps = [
            ('Поисковые вопросы', 'Подсказки Яндекса и Google'),
            ('Семантическое ядро', 'Группировка запросов'),
            ('Контент-план', 'Темы и даты публикации'),
            ('Написание статьи', 'Текст для блога'),
            ('ИИ-критик', 'Проверка содержания и фактов'),
            ('Публикация', 'После допуска — в блог'),
        ]
        pipeline = (
            '<details class="seo-process-overview">'
            '<summary>Как создаётся статья <span>6 этапов</span></summary>'
            '<ol class="seo-steps">'
            + ''.join(f'<li><strong>{html.escape(name)}</strong>'
                      f'<small>{html.escape(description)}</small></li>'
                      for name, description in steps)
            + '</ol></details>'
        )
        # Status and the enable button come first. The production steps are
        # optional reference information, not a giant card above the controls.
        at = content.find('<section class="panel seo-activation"')
        after = content.find('</section>', at) if at >= 0 else -1
        if after >= 0:
            after += len('</section>')
            content = content[:after] + pipeline + content[after:]
    # The same reviewed card styles frame the real forms, reports and permissions.
    if pid and current == base+'/seo':
        content = content.replace('class="panel"', 'class="surface panel"')
    else:
        content = content.replace('class="panel"', 'class="surface module-card panel"')
    if pid and current == base+'/materials':
        content = content.replace('class="material-grid route-material-grid"', 'class="materials-grid"')
        content = content.replace('class="material-card"', 'class="material-card surface animate-in"')
    if task_detail_route:
        # A regular link remains usable when JavaScript/storage is disabled.
        content = (
            f'<a class="sg-task-return" href="{base}/work">'
            'К заданиям</a>' + content
        )
    # One real notification widget shared by mobile and desktop, before scripts run.
    from app.api.content_studio_activity import notice_html
    from app.api.content_studio_work_ui import CSS as notice_css, JS as notice_js
    notice = original.find(cls='sg-global-status')
    if notice:
        content = content.replace(original.outer(notice), '')
    title_tag = original.outer(original.find(tag='title')) or '<title>Growth OS</title>'
    styles = ''.join(m.group() for m in re.finditer(r'<link\b[^>]*rel="stylesheet"[^>]*>', page))
    styles = re.sub(r'<link[^>]*dispatcher\.css[^>]*>', '', styles)
    # V4 keeps its own layout. Import only the post preview / UI SDK controls.
    if pid and (home or current == base + '/create'):
        styles += '<link rel="stylesheet" href="/studio/assets/dispatcher-review.css?v=2">'
        if '/studio/assets/resource-widgets.css' not in styles:
            styles += '<link rel="stylesheet" href="/studio/assets/resource-widgets.css?v=6">'
    # Page-specific form styles and scripts belong to their original modules.
    styles += ''.join(original.outer(e) for e in original.elements if e[0]=='style')
    # Only Tasks gets a contextual desktop rail. Other routes keep the same
    # helper; on mobile the shared CSS already hides the entire rail.
    if pid and current == base + '/work':
        rail_markup = (
            '<div class="rail-head"><h2>Задание</h2><span>Быстрый просмотр</span></div>'
            '<section class="sg-work-preview" data-sg-work-preview aria-label="Быстрый просмотр задания">'
            '<p class="sg-work-preview-hint" data-sg-preview-hint>'
            'Выберите задание в списке — здесь появятся результат и ход выполнения.</p>'
            '<span class="sg-work-preview-announcement" data-sg-preview-announcement '
            'role="status" aria-live="polite" aria-atomic="true"></span>'
            '<div class="sg-work-preview-detail" id="sgWorkPreviewDetail" data-sg-preview-detail hidden>'
            '<span class="sg-work-preview-kind" data-sg-preview-kind></span>'
            '<h3 data-sg-preview-title></h3>'
            '<span class="sg-work-preview-status" data-sg-preview-status></span>'
            '<p data-sg-preview-summary></p>'
            '<p class="sg-work-preview-date" data-sg-preview-date></p>'
            '<div class="sg-work-preview-extra" aria-live="polite" hidden></div>'
            f'<a class="btn blue" data-sg-preview-link href="{base}/work">'
            'Открыть задание</a></div></section>'
        )
    else:
        rail_markup = (
            '<div class="rail-head"><h2>Ваш помощник</h2><span>ServGo AI</span></div>'
            '<div class="assistant-box"><div class="assistant-avatar">'+icon('spark')+'</div><h3>Что нужно сделать?</h3>'
            '<p>Опишите задачу обычными словами. Команда предложит следующий шаг.</p>'
            f'<a class="btn blue" href="{base}">Открыть помощника</a>'
            + (f'<a class="btn" style="margin-top:8px" href="/studio/chat?product_id={pid}">Открыть ИИ-чат</a>' if pid else '<a class="btn" style="margin-top:8px" href="/studio/chat">Открыть ИИ-чат</a>')
            + '</div>'
        )
    replacements = [
        (doc.find(ident='main'), content),
        (doc.find(ident='leftNav'), ''.join(link(r) for r in links)),
        (doc.find(ident='crumbTitle'), html.escape(label)),
        (doc.find(ident='rail'), rail_markup),
    ]
    # Offsets belong to the pristine document: apply before title/styles edits.
    pristine = template
    for e,value in sorted(replacements,key=lambda x:x[0][3],reverse=True):
        pristine = pristine[:e[3]]+value+pristine[e[4]:]
    template = re.sub(r'<title>.*?</title>', lambda _:title_tag, pristine,count=1,flags=re.S)
    template = template.replace('<style>', styles+'<style>',1)
    # Resolve the theme before the stylesheet cascade and first body paint.
    template = template.replace('<head>', (
        '<head><meta name="theme-color" content="#ffffff">'
        '<script src="/studio/assets/servgo-air-theme.js?v=1"></script>'
    ), 1)
    by_key = {r[0]: r for r in links}
    primary_keys = ('home', 'chat', 'create', 'work') if pid else ('companies', 'chat', 'team')
    nav = ''.join(link(by_key[key], True) for key in primary_keys if key in by_key)
    more_html = ''.join(
        '<section class="sg-v4-more-group"><strong>'+html.escape(title)+'</strong>'
        + ''.join(link(by_key[key]) for key in keys if key in by_key)+'</section>'
        for title,keys in STUDIO_MOBILE_GROUPS
    ) if pid else ''.join(link(r) for r in links)
    theme_button = ('<button type="button" class="nav-btn sg-theme-action" data-sg-theme>'
                    + icon('sun') + '<span>Тема оформления</span></button>')
    template = template.replace('</nav>', theme_button + '</nav>', 1)
    more_html += '<section class="sg-v4-more-group"><strong>Оформление</strong>'+theme_button+'</section>'
    nav += f'<details><summary>{icon("more")}<span>Ещё</span></summary><div class="v4-more">'+more_html+'</div></details>'
    template = template.replace('<nav class="mobile-nav" id="mobileNav"></nav>', '<nav class="mobile-nav" id="mobileNav" aria-label="Быстрая навигация">'+nav+'</nav>')
    template = template.replace('Единый интерфейс 4.0 · демоданные','Growth OS · интерфейс 4.0')
    # Shared legacy handlers still own validation and permissions, but their
    # migration switch is no longer part of the new owner interface.
    template = re.sub(r'<span class="chip"[^>]*>Демо · API не подключены</span>', '', template, count=1)
    for control_id in ('themeTop', 'openSearch'):
        controls = Document(template)
        template = template.replace(controls.outer(controls.find(ident=control_id)), '', 1)
    template = template.replace('</defs>',
        '<symbol id="i-more" viewBox="0 0 24 24"><circle cx="5" cy="12" r="1"/>'
        '<circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/></symbol></defs>', 1)
    company_link = original.find(cls='sg-mobile-project')
    company = (company_link[1].get('aria-label', '').removeprefix('Сменить компанию: ')
               if company_link else ('Выберите компанию' if pid is None and current == '/studio' else 'Моя компания'))
    template = template.replace('Студия «Мята»',html.escape(company)).replace('<span class="avatar">М</span>',
                     '<span class="avatar">'+html.escape(company[:1])+'</span>')
    # Keep the header switch in place; populate a scoped dropdown on click.
    template = template.replace('<button class="biz-switch" id="bizBtn">',
        '<div class="sg-org-wrapper" id="sgOrgWrapper">'
        '<button class="biz-switch" id="bizBtn" type="button" '
        'aria-label="Сменить компанию" aria-haspopup="true" aria-expanded="false" '
        'aria-controls="sgOrgMenu">', 1)
    template = template.replace('<svg class="icon sm"><use href="#i-down"/></svg></button>',
        '<svg class="icon sm"><use href="#i-down"/></svg></button>'
        '<div class="sg-org-menu" id="sgOrgMenu" hidden></div></div>', 1)
    # Always display the active company name on mobile, not only an initial.
    template = template.replace('</head>',
        '<style>@media(max-width:780px){'
        '.biz-switch{min-height:38px;max-width:min(33vw,165px)}'
        '.biz-switch .avatar{display:none}'
        '.biz-switch>span:not(.avatar){display:block;min-width:0;max-width:100%}'
        '.biz-switch strong{display:block;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}'
        '.biz-switch small{display:none}.biz-switch .icon{display:block}'
        '}</style></head>', 1)
    template = template.replace('data-page="home"',f'onclick="location.href=\'{base}\'"')
    template = template.replace('<body>', '<body data-growth-design="v4"'+(' class="home-page home-empty"' if home else '')+'>')
    # The head bootstrap has resolved the root theme; synchronize the legacy
    # body class before any visible descendants, without changing CSS specificity.
    template = template.replace('data-growth-design="v4"'+(' class="home-page home-empty"' if home else '')+'>',
        'data-growth-design="v4"'+(' class="home-page home-empty"' if home else '')+'>'
        '<script>document.body.classList.toggle("dark",document.documentElement.dataset.theme==="dark");</script>', 1)
    # Retain scripts and outside-main dialogs, avoiding duplicate inline scripts.
    extras = ''.join(original.outer(e) for e in original.elements if
                     e[0]=='script' and (not main or not main[3] <= e[2] < main[4]))
    extras += ''.join(original.outer(e) for e in original.elements if e[0]=='dialog' and not main[3] <= e[2] < main[4])
    extras += original.outer(original.find(ident='authOverlay'))
    # Home and Create share the same dispatcher asset; invalidate both caches.
    if home:
        extras = re.sub(r'(/studio/assets/dispatcher\.js\?v=)[^"&]+',
                        lambda match: match.group(1) + DISPATCHER_ASSET_VERSION, extras)
    create_init = ''
    if pid and current == base+'/create':
        # The server's post form is a usable default, but a remembered format
        # can differ. Set a paint gate in the head, before that form is parsed.
        # Preload the initializer and run it ahead of unrelated footer scripts.
        # Only the Create workspace is gated; the shell remains visible.
        create_asset = '/studio/assets/create-studio.js?v=create-network-20261214-r2'
        template = template.replace('</head>', (
            f'<link rel="preload" as="script" href="{create_asset}">'
            '<style>html[data-sg-create-boot="pending"] .sg-create-screen'
            '{visibility:hidden!important;opacity:0!important;pointer-events:none!important}</style>'
            '<script>(function(){try{'
            'var key="sg-create-preferences-v1:"+location.pathname.replace(/\\/create$/, "");'
            'var saved=JSON.parse(localStorage.getItem(key)||"null");'
            'if(saved&&typeof saved.lastFormat==="string"&&saved.lastFormat!=="post"'
            '&&saved.video&&typeof saved.video==="object"){'
            'document.documentElement.dataset.sgCreateBoot="pending";}'
            '}catch(_){}})();</script></head>'
        ), 1)
        # Parser-blocking initialization is synchronous. The adjacent script
        # releases the gate even if the asset fails to load or throws, rather
        # than leaving the owner on a permanently hidden page.
        create_init = (
            f'<script src="{create_asset}"></script>'
            '<script>delete document.documentElement.dataset.sgCreateBoot;</script>'
        )
        extras += f'<script src="{DISPATCHER_ASSET_URL}"></script>'
    if pid and (home or current == base+'/create'):
        if '/studio/assets/resource-widgets.js' not in extras:
            extras += '<script src="/studio/assets/resource-widgets.js?v=2"></script>'
        # The glow measures the existing recorder stream; load before dispatcher.js.
        extras = '<script src="/studio/assets/voice-glow.js?v=2"></script>' + extras
    if pid:
        button = Document(template).find(ident='notifyBtn')
        template = template.replace(Document(template).outer(button), notice_html(pid).replace('<span aria-hidden="true">🔔</span>', icon('bell')))
        template = template.replace('</head>', '<style>'+notice_css+'</style></head>')
        if '/studio/assets/studio.js' not in extras:
            extras += '<script>'+notice_js+'</script>'
    # ServGo is one same-origin installed PWA (manifest scope="/"), not a
    # second Growth-specific worker or a cache for private Studio pages.
    template = template.replace('</head>', (
        '<meta name="apple-mobile-web-app-capable" content="yes">'
        '<meta name="apple-mobile-web-app-status-bar-style" content="default">'
        '<meta name="apple-mobile-web-app-title" content="ServGo">'
        '<link rel="manifest" href="/manifest.webmanifest">'
        '<link rel="apple-touch-icon" href="/apple-touch-icon.png">'
        '<link rel="stylesheet" href="/studio/assets/growth-daily.css?v=6">'
        '</head>'
    ), 1)
    if home:
        drawer = (
            '<button id="sgDailyHandle" class="sg-daily-handle" type="button" '
            'aria-label="Сводка на сегодня" aria-controls="sgDailyDrawer" aria-expanded="false">'
            '<span class="sg-daily-tab" aria-hidden="true">'
            + icon('calendar') + '<span>Сегодня</span></span></button>'
            '<div id="sgDailyBackdrop" class="sg-daily-backdrop" aria-hidden="true"></div>'
            '<aside id="sgDailyDrawer" class="sg-daily-drawer" role="dialog" '
            'aria-modal="true" aria-label="Ежедневная сводка" aria-hidden="true" inert tabindex="-1">'
            '<div class="sg-daily-heading"><div><h2>Сводка на сегодня</h2>'
            '<small id="sgDailyCompany"></small></div>'
            '<button id="sgDailyClose" class="sg-daily-close" type="button" '
            'aria-label="Свернуть сводку" title="Свернуть">×</button></div>'
            '<div id="sgDailyContent" class="sg-daily-content"></div>'
            '<p class="sg-daily-hint">Нажмите вне панели, чтобы свернуть.</p></aside>'
        )
        template = template.replace('</body>', drawer+'</body>', 1)
    extras += '<script src="/studio/assets/servgo-organisations.js?v=3"></script>'
    extras += '<script src="/studio/assets/growth-daily.js?v=5"></script>'
    template = template.replace('</head>', (
        '<link rel="stylesheet" href="/studio/assets/growth-live.css?v=38-decorative-links">'
        '<link rel="stylesheet" href="/studio/assets/servgo-air-tokens.css?v=1">'
        '<link rel="stylesheet" href="/studio/assets/servgo-soft-tokens.css?v=1">'
        '<style>html[data-theme]{background:var(--s-bg)}</style>'
        '<link rel="stylesheet" href="/studio/assets/growth-servgo-air.css?v=35-decorative-links-video-cards-soft-p2-review-mobile-p3-p4-p5-p6-layout-vk-inset">'
        '</head>'
    ))
    # Inline the small shared read transport before consumers, with no extra
    # parser-blocking network request on the first-paint path.
    network_init = '<script>'+ (ASSETS/'studio-network.js').read_text(encoding='utf-8') +'</script>'
    template = template.replace('</body>', network_init+create_init+extras+'<script src="/studio/assets/growth-live.js?v=16-task-board-authority"></script></body>')
    return template
