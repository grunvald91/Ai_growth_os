(function () {
  'use strict';
  var root = document.querySelector('.dp-home');
  if (!root) return;
  var api = root.getAttribute('data-api');
  var feed = document.getElementById('dp-feed');
  var chipsBox = document.getElementById('dp-chips');
  var form = document.getElementById('dp-form');
  var input = document.getElementById('dp-input');
  var sendButton = document.getElementById('dp-send');
  var newButton = document.getElementById('dp-new');
  var state = JSON.parse(document.getElementById('dp-state').textContent);
  var busy = false;
  var hydrated = false;
  var updatesRequest = null;
  var updatesEpoch = 0;
  var updatesBlocked = false;
  var resultCursor = 0;
  function advanceResultCursor(messages) {
    (messages || []).forEach(function (message) {
      if (message.task_result && Number.isInteger(message.seq)) resultCursor = Math.max(resultCursor, message.seq);
    });
  }
  function cancelUpdates() {
    updatesEpoch++;
    if (updatesRequest) updatesRequest.abort();
    updatesRequest = null;
  }
  function read(path, options) {
    return window.ServGoNetwork.readJson(api + path, options || {});
  }
  // A result may arrive after the original task message, or before it during
  // a reordered update. Keep only confirmed completion/failure events.
  var taskResults = Object.create(null);
  var submittedForms = Object.create(null);

  // Enabled by default for the current owner-led Studio pilot.
  // ?ui_sdk=0 restores the legacy form on this page, without any server changes.
  // The bundle is self-hosted and introduces no alternate dispatcher executor.
  if (new URLSearchParams(window.location.search).get('ui_sdk') !== '0') {
    var pilotScript = document.createElement('script');
    pilotScript.type = 'module';
    pilotScript.src = '/studio/assets/ui-sdk-pilot.bundle.js?v=3';
    document.head.appendChild(pilotScript);
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function newKey() {
    if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    return 'k' + Date.now().toString(36) + Math.random().toString(36).slice(2, 10);
  }

  // Bound only dispatcher messages: other confirmation requests have different budgets.
  // Keep the idempotency key in the caller so a mobile retry cannot duplicate an action.
  function post(path, body, timeoutMs) {
    if (updatesBlocked && path !== '/new' && !path.startsWith('/operation-release?')) {
      return Promise.reject(new Error('Разговор изменился в другой вкладке. Обновите страницу или начните новую тему.'));
    }
    // Never automatically replay writes. The caller retains the key/receipt
    // and decides whether a retry is safe for its operation.
    return window.ServGoNetwork.writeJson(api + path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Accept': 'application/json' },
      body: JSON.stringify(body || {}),
      timeoutMs: timeoutMs || 120000
    });
  }

  // ---- blocks: text is always set with textContent, never as markup -----------------------

  function renderChips(items, onPick) {
    var row = el('div', 'dp-chiprow');
    items.forEach(function (chip) {
      var button = el('button', 'dp-chip', chip.label);
      button.type = 'button';
      button.title = chip.label;
      button.dataset.capability = chip.capability || '';
      button.dataset.materialId = chip.params && chip.params.material_id || '';
      button.addEventListener('click', function () { onPick(chip); });
      row.appendChild(button);
    });
    return row;
  }

  // Older conversations store review videos as ordinary link blocks.
  // Keep those messages readable after deployment without changing history.
  function technicalVideoTitle(text) {
    return /^(?:WHITEBOARD-(?:JOB|VISUAL-REPAIR):\s*)?[0-9a-f-]{20,}$/i.test(
      String(text || '').replace(/[.!\s]+$/, '').trim());
  }

  function legacyVideoTitle(label) {
    var title = String(label || '').trim();
    var prefix = /^(?:(?:(?:Рисованное|Простое|Анимационное)\s+)?видео(?:\s+готово)?|Готов\s+MP4)\s*:\s*/i;
    while (prefix.test(title)) title = title.replace(prefix, '').trim();
    return !title || technicalVideoTitle(title) ? 'Видео без названия' : title;
  }

  function videoFormatLabel(format, title, kind) {
    if (format === 'motion_lite') return 'Анимационное видео';
    if (format === 'whiteboard_marker') return 'Простое видео';
    // Saved legacy cards sometimes have an incorrect generic/simple kind.
    // The title was written by the video worker and retains the actual format.
    var raw = String(title || '').trim();
    if (/^Анимационное видео(?:\s+готово)?(?:\s*:|$)/i.test(raw)) return 'Анимационное видео';
    if (/^(?:Рисованное|Простое) видео(?:\s+готово)?(?:\s*:|$)/i.test(raw)) return 'Простое видео';
    if (kind === 'Анимационное видео') return kind;
    if (kind === 'Рисованное видео') return 'Простое видео';
    return 'Видео';
  }

  function videoStatus(status) {
    return /^(?:Готово · проверить|Ждёт вашего решения)$/.test(status) ? 'На проверке' : status;
  }

  function renderLinks(items) {
    var list = el('div', 'dp-links');
    var videoCards = [];
    function flushVideos() {
      if (!videoCards.length) return;
      list.appendChild(renderResourceList({ items: videoCards }));
      videoCards = [];
    }
    // Chronology is decided by the executor. Do not invent missing previews.
    items.forEach(function (item) {
      var raw = String(item.label || '');
      if (/^(?:(?:(?:Рисованное|Простое|Анимационное) )?видео готово:|Готов MP4:)/i.test(raw)) {
        // Keep the prefixed legacy title until the resource card extracts the format.
        videoCards.push({ kind: 'video', title: raw,
                          status: 'Готово · проверить', href: item.href });
        return;
      }
      flushVideos();
      var caption = voiceHoldEnabled && raw.indexOf('Открыть: ') === 0
        ? 'Открыть: ' + friendlyTitle(raw.slice(9)) : raw;
      var link = el('a', 'dp-link', caption);
      link.href = item.href;
      list.appendChild(link);
    });
    flushVideos();
    return list;
  }

  function friendlyKind(text) {
    return ({
      whiteboard_renderer:'Простое видео',company_intake:'Профиль компании',
      distribution:'Публикация',seo_factory:'SEO-завод',content_factory:'Создание контента',
      article:'Статья',whiteboard:'Простое видео','Рисованное видео':'Простое видео'
    })[text] || (/^[a-z_]+$/.test(String(text || '')) ? 'Материал' : text);
  }

  function friendlyTitle(title) {
    var value = String(title || '');
    if (/^WHITEBOARD-JOB:\s*[a-f0-9-]{6,}$/i.test(value)) return 'Создание видео';
    if (/^WHITEBOARD-VISUAL-REPAIR:\s*[a-f0-9-]{6,}$/i.test(value)) return 'Перерисовка изображений';
    if (/^Request approval to publish own-site SEO article/i.test(value)) return 'Подтвердить публикацию статьи';
    return value.replace(/^Рисованное видео:/i, 'Простое видео:')
      .replace(/рисованное видео/gi, 'простое видео');
  }

  function chartValue(p, unit) {
    return p.value.toLocaleString('ru-RU', {maximumFractionDigits: 2}) + ' ' + unit;
  }

  function renderMetricsSummary(block) {
    var section = el('section', 'dp-chart');
    section.appendChild(el('strong', 'dp-chart-title', block.title));
    section.appendChild(el('p', 'dp-chart-caption', block.period + ' · ' + block.source));
    var grid = el('div', 'dp-metrics-grid');
    (block.points || []).forEach(function (p) {
      var item = el('div', 'dp-metric');
      item.appendChild(el('strong', 'dp-metric-value', chartValue(p, block.unit)));
      item.appendChild(el('span', 'dp-metric-label', p.label));
      grid.appendChild(item);
    });
    section.appendChild(grid);
    return section;
  }

  function renderLineChart(figure, points, unit, max) {
    var wrap = el('div', 'dp-line-chart');
    var ns = 'http://www.w3.org/2000/svg';
    var svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 320 144');
    svg.setAttribute('aria-hidden', 'true');
    var scale = max || 1;
    [12, 72, 132].forEach(function (y) {
      var line = document.createElementNS(ns, 'line');
      line.setAttribute('x1', '8'); line.setAttribute('x2', '312');
      line.setAttribute('y1', String(y)); line.setAttribute('y2', String(y));
      line.setAttribute('class', 'dp-line-grid');
      svg.appendChild(line);
    });
    var coords = points.map(function (p, i) {
      return [8 + 304 * i / Math.max(1, points.length - 1), 132 - 120 * p.value / scale];
    });
    var polyline = document.createElementNS(ns, 'polyline');
    polyline.setAttribute('points', coords.map(function (p) { return p.join(','); }).join(' '));
    polyline.setAttribute('class', 'dp-line-series');
    svg.appendChild(polyline);
    coords.forEach(function (p) {
      var dot = document.createElementNS(ns, 'circle');
      dot.setAttribute('cx', String(p[0])); dot.setAttribute('cy', String(p[1]));
      dot.setAttribute('r', '2.1'); dot.setAttribute('class', 'dp-line-point');
      svg.appendChild(dot);
    });
    wrap.appendChild(el('p', 'dp-chart-caption', 'Шкала: 0–' + scale.toLocaleString('ru-RU') + ' ' + unit));
    wrap.appendChild(svg);
    var dates = el('div', 'dp-line-dates');
    dates.appendChild(el('span', '', points[0].label));
    dates.appendChild(el('span', '', points[points.length - 1].label));
    wrap.appendChild(dates);
    figure.appendChild(wrap);
    var detail = el('details', 'dp-chart-data');
    detail.appendChild(el('summary', '', 'Все значения по датам'));
    detail.appendChild(renderTable({columns: ['Дата / интервал', 'Значение'],
      rows: points.map(function (p) { return [p.label, chartValue(p, unit)]; })}));
    figure.appendChild(detail);
  }

  function renderDonutChart(figure, points, unit) {
    var total = points.reduce(function (sum, p) { return sum + p.value; }, 0);
    if (!total || !Number.isFinite(total)) return false;
    var colors = ['#4787c9', '#a7792e', '#9969ba', '#56938c', '#a3a3a3', '#716fba', '#c37b68', '#608db4'];
    var cursor = 0;
    var stops = points.map(function (p, i) {
      var start = cursor;
      cursor += 100 * (p.value / total);
      return colors[i] + ' ' + start + '% ' + cursor + '%';
    });
    var ring = el('div', 'dp-donut-ring');
    ring.setAttribute('aria-hidden', 'true');
    ring.style.background = 'conic-gradient(' + stops.join(', ') + ')';
    ring.appendChild(el('span', 'dp-donut-center', total.toLocaleString('ru-RU')));
    figure.appendChild(ring);
    points.forEach(function (p, i) {
      var row = el('div', 'dp-chart-heading');
      var label = el('span', 'dp-donut-label');
      var swatch = el('span', 'dp-donut-swatch');
      swatch.setAttribute('aria-hidden', 'true'); swatch.style.backgroundColor = colors[i];
      label.appendChild(swatch); label.appendChild(el('span', '', p.label));
      row.appendChild(label);
      row.appendChild(el('strong', '', chartValue(p, unit) + ' · ' +
        (100 * p.value / total).toLocaleString('ru-RU', {maximumFractionDigits: 1}) + '%'));
      figure.appendChild(row);
    });
    return true;
  }

  function renderChart(block) {
    var figure = el('figure', 'dp-chart');
    figure.appendChild(el('figcaption', 'dp-chart-title', block.title));
    figure.appendChild(el('p', 'dp-chart-caption', block.period + ' · ' + block.source));
    var points = block.points || [];
    if (!points.length || points.some(function (p) {
      return typeof p.value !== 'number' || !Number.isFinite(p.value) || p.value < 0;
    })) return figure;
    var max = Math.max.apply(null, points.map(function (p) { return p.value; }));
    if (block.kind === 'line' && points.length >= 2) {
      renderLineChart(figure, points, block.unit, max);
    } else if (block.kind === 'donut' && renderDonutChart(figure, points, block.unit)) {
      // The text legend is the accessible data representation.
    } else points.forEach(function (p) {
      var row = el('div', 'dp-chart-row');
      var heading = el('div', 'dp-chart-heading');
      heading.appendChild(el('span', '', p.label));
      heading.appendChild(el('strong', '', chartValue(p, block.unit)));
      row.appendChild(heading);
      var track = el('div', 'dp-chart-track');
      track.setAttribute('aria-hidden', 'true');
      var bar = el('div', 'dp-chart-bar');
      bar.style.width = (max ? 100 * p.value / max : 0) + '%';
      track.appendChild(bar);
      row.appendChild(track);
      figure.appendChild(row);
    });
    if (block.note) figure.appendChild(el('p', 'dp-chart-caption', block.note));
    return figure;
  }

  function renderCalendar(block) {
    var section = el('section', 'dp-calendar');
    section.setAttribute('aria-label', block.title);
    section.appendChild(el('strong', 'dp-chart-title', block.title));
    section.appendChild(el('p', 'dp-chart-caption', block.source + ' · Время московское'));
    var days = el('div', 'dp-calendar-days');
    (block.days || []).forEach(function (day, index) {
      var details = el('details', 'dp-calendar-day');
      details.open = index === 0;
      var summary = el('summary', 'dp-calendar-summary');
      summary.appendChild(el('strong', '', day.label));
      summary.appendChild(el('span', '', day.summary));
      details.appendChild(summary);
      if (day.rows && day.rows.length) {
        details.appendChild(renderTable({columns: block.columns, rows: day.rows}));
      } else {
        details.appendChild(el('p', 'dp-calendar-empty', 'Нет записей для отображения.'));
      }
      days.appendChild(details);
    });
    section.appendChild(days);
    return section;
  }

  function renderTable(block) {
    var wrap = el('div', 'dp-tablewrap');
    var table = el('table', 'dp-table');
    var head = el('tr');
    block.columns.forEach(function (name) { head.appendChild(el('th', '', name)); });
    var thead = el('thead'); thead.appendChild(head); table.appendChild(thead);
    var body = el('tbody');
    // Executors send oldest-to-newest rows for the bottom-anchored dispatcher.
    var isWorkList = voiceHoldEnabled && block.columns.indexOf('Задание') >= 0 &&
      block.columns.indexOf('Статус') >= 0;
    block.rows.forEach(function (row) {
      var tr = el('tr');
      row.forEach(function (cell, index) {
        var td = el('td', '', index === 0 && isWorkList ? friendlyTitle(cell) : cell);
        td.setAttribute('data-label', block.columns[index]);
        tr.appendChild(td);
      });
      body.appendChild(tr);
    });
    table.appendChild(body); wrap.appendChild(table);
    return wrap;
  }

  // One visual item = one accessible link. No duplicate table/link sections.
  function renderResourceList(block) {
    var list = el('div', 'dp-resource-list');
    var entries = [];
    var kinds = {
      video: { label: 'Видео', glyph: '▶' },
      post: { label: 'Пост', glyph: '✎' },
      plan: { label: 'Контент-план', glyph: '▦' },
      task: { label: 'Задание', glyph: '◷' },
      material: { label: 'Материал', glyph: '▤' },
      publication: { label: 'Публикация', glyph: '▤' }
    };
    block.items.forEach(function (item) {
      var kind = kinds[item.kind] ? item.kind
        : /\/whiteboard\//.test(String(item.href || '')) ? 'video' : 'material';
      var meta = kinds[kind];
      var card = el('a', 'dp-resource dp-resource--' + kind);
      card.href = item.href;
      var visual = el('span', 'dp-resource-visual', meta.glyph);
      visual.setAttribute('aria-hidden', 'true');
      card.appendChild(visual);
      var content = el('span', 'dp-resource-copy');
      content.appendChild(el('span', 'dp-resource-kind',
        kind === 'video' ? videoFormatLabel(item.video_format, item.title) : meta.label));
      content.appendChild(el('strong', 'dp-resource-title',
        kind === 'video' ? legacyVideoTitle(item.title)
          : voiceHoldEnabled ? friendlyTitle(item.title) : item.title));
      if (item.status) content.appendChild(el('span', 'dp-resource-status',
        kind === 'video' ? videoStatus(item.status) : item.status));
      if (item.detail) content.appendChild(el('span', 'dp-resource-detail', item.detail));
      if (item.link_label) content.appendChild(el('span', 'dp-resource-link-label', item.link_label));
      card.appendChild(content);
      list.appendChild(card);
      entries.push({card: card, search: [item.title, content.textContent, item.status, item.detail].join(' ').toLocaleLowerCase('ru-RU')});
    });
    if (!block.filterable) return list;
    var section = el('section', 'dp-resource-filter');
    if (block.title) section.appendChild(el('strong', 'dp-chart-title', block.title));
    var label = el('label', 'dp-resource-search');
    label.appendChild(el('span', '', 'Поиск на этой странице'));
    var input = el('input', '');
    input.type = 'search';
    input.maxLength = 120;
    label.appendChild(input);
    section.appendChild(label);
    var count = el('p', 'dp-chart-caption');
    count.setAttribute('aria-live', 'polite');
    section.appendChild(count);
    section.appendChild(list);
    function filter() {
      var value = input.value.trim().toLocaleLowerCase('ru-RU');
      var visible = 0;
      entries.forEach(function (entry) {
        var match = !value || entry.search.indexOf(value) !== -1;
        entry.card.hidden = !match;
        if (match) visible++;
      });
      count.textContent = visible ? 'Показано на странице: ' + visible + ' из ' + entries.length
        : 'На этой странице совпадений нет.';
    }
    input.addEventListener('input', filter);
    filter();
    return section;
  }

  function resourceDetails(label, description, note) {
    var details = el('details', 'sg-resource-details');
    details.setAttribute('data-sg-resource-details', '');
    var summary = el('summary', '', label);
    var body = el('div', 'sg-resource-details-body');
    body.appendChild(el('p', 'sg-resource-description', description));
    if (note) body.appendChild(el('p', 'sg-resource-note', note));
    details.appendChild(summary);
    details.appendChild(body);
    return details;
  }

  function wrapResourceCard(kind, primary, label, description, note) {
    var wrapper = el('article', 'sg-resource-widget');
    wrapper.setAttribute('data-sg-resource-widget', kind);
    wrapper.appendChild(primary);
    if (label) wrapper.appendChild(resourceDetails(label, description, note));
    return wrapper;
  }

  function compactSoftResources() {
    return document.body.getAttribute('data-growth-design') === 'v4' &&
      !document.querySelector('.sg-create-screen');
  }

  // Shared workflow disclosure: pure reads stay static; durable workflows
  // fetch their latest state from the server and approve each write separately.
  function renderClarification(block) {
    var wrapper = el('article', 'sg-resource-widget');
    wrapper.setAttribute('data-sg-resource-widget', 'clarification');
    var details = resourceDetails('Варианты ответа', 'Выберите вариант или напишите свой. Ответ можно изменить перед отправкой.');
    details.open = true;
    var body = details.querySelector('.sg-resource-details-body');
    (block.options || []).forEach(function (option) {
      var button = el('button', 'dp-btn ghost', option);
      button.type = 'button';
      button.classList.add('dp-clarification-option');
      button.addEventListener('click', function () {
        if (busy) return;
        var existing = input.value.trim();
        if (!existing) input.value = option;
        else if (existing !== option && !existing.endsWith('\n' + option))
          input.value = input.value.trimEnd() + '\n' + option;
        grow();
        input.focus();
      });
      body.appendChild(button);
    });
    wrapper.appendChild(details);
    return wrapper;
  }

  function renderNewBookingContact() {
    var wrapper = el('article', 'sg-resource-widget dp-mail-widget');
    wrapper.setAttribute('data-sg-resource-widget','new_booking_contact');
    var details = resourceDetails('Новый клиент', 'Имя и телефон отправляются только в CRM, не в историю чата.');
    details.open = true;
    var body = details.querySelector('.sg-resource-details-body');
    var form = el('form', 'dp-tool-form');
    form.autocomplete = 'off';
    var name = el('input', '');
    name.type = 'text'; name.required = true; name.maxLength = 160; name.autocomplete = 'off';
    var phone = el('input', '');
    phone.type = 'tel'; phone.required = true; phone.maxLength = 32; phone.autocomplete = 'off';
    phone.placeholder = '+7 999 000-00-00';
    [['Имя клиента', name], ['Телефон с кодом страны', phone]].forEach(function (pair) {
      var label = el('label', 'dp-tool-field');
      label.appendChild(el('span','',pair[0]));
      label.appendChild(pair[1]); form.appendChild(label);
    });
    var save = el('button', 'dp-chip', 'Сохранить клиента в CRM');
    save.type = 'submit';
    var note = el('p', 'dp-create-note');
    note.setAttribute('role','status');
    form.appendChild(save); form.appendChild(note);
    var busy = false;
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      if (busy || save.disabled) return;
      if (!window.confirm('Создать контакт в CRM? Запись на услугу будет подтверждена отдельно.')) return;
      busy = true; save.disabled = true; name.disabled = true; phone.disabled = true;
      note.textContent = 'Сохранение…';
      post('/booking-contacts/new', {name:name.value.trim(),phone:phone.value.trim()}, 30000).then(function (data) {
        if (!data || !/^m:[1-9][0-9]{0,17}$/.test(data.contact_key)) throw new Error('Результат неизвестен');
        name.value = ''; phone.value = '';
        note.textContent = 'Контакт сохранён. Запись ещё не создана.';
        var next = el('button','dp-chip','Подобрать услугу и время');
        next.type = 'button';
        next.addEventListener('click',function () {
          sendChip({label:'Подобрать услугу и время',capability:'find_booking_options',
                    params:{contact_key:data.contact_key}});
        });
        form.appendChild(next);
      }).catch(function (error) {
        if (error && error.httpStatus === 422) {
          note.textContent = 'Проверьте имя и телефон.';
          save.disabled = false; name.disabled = false; phone.disabled = false;
        } else {
          name.value = ''; phone.value = '';
          note.textContent = 'Контакт не подтверждён. Сначала найдите клиента в CRM, не повторяйте ввод.';
          var search = el('button','dp-chip','Найти клиента в CRM');
          search.type = 'button';
          search.addEventListener('click',function () {
            input.value = 'Найди клиента в CRM по имени '; grow(); input.focus();
          });
          form.appendChild(search);
        }
      }).finally(function () {busy = false;});
    });
    body.appendChild(form); wrapper.appendChild(details);
    return wrapper;
  }

  function renderMailDrafts(block) {
    var wrapper = el('article', 'sg-resource-widget dp-mail-widget');
    var heading = el('p', 'dp-create-note', 'Письма загружаются из Mail по запросу. Сохранение не согласует и не отправляет письмо.');
    var load = el('button', 'dp-chip', 'Открыть готовые письма');
    load.type = 'button';
    var note = el('p', 'dp-create-note');
    note.setAttribute('role', 'status');
    var panel = el('div', 'dp-tool-form');
    var active = false;
    var dirty = false;
    var query = '?campaign_id=' + encodeURIComponent(block.campaign_id) + '&request_id=' + encodeURIComponent(block.request_id);
    function refresh(selected) {
      if (!block.request_id) return;
      if (active || (dirty && !window.confirm('Отменить несохранённые изменения?'))) return;
      active = true;
      load.disabled = true;
      panel.replaceChildren();
      dirty = false;
      note.textContent = 'Загрузка…';
      read('/mail-drafts' + query, {headers:{Accept:'application/json'}}).then(function (data) {
        var drafts = data.drafts || [];
        note.textContent = drafts.length ? 'Готовых писем: ' + drafts.length : 'Готовых писем пока нет.';
        if (!drafts.length) return;
        var selector = el('select', '');
        drafts.forEach(function (draft, index) {
          var option = el('option', '', (draft.company || 'Организация') + ' — ' + (draft.status === 'approved' ? 'согласовано' : 'на проверке'));
          option.value = String(index);
          selector.appendChild(option);
          if (draft.id === selected) selector.value = String(index);
        });
        var label = el('label', 'dp-tool-field', 'Выберите письмо');
        label.appendChild(selector);
        panel.appendChild(label);
        var editor = el('form', 'dp-tool-form');
        var subject = el('input', '');
        subject.type = 'text'; subject.required = true; subject.minLength = 3; subject.maxLength = 180;
        var body = el('textarea', '');
        body.required = true; body.minLength = 30; body.maxLength = 12000; body.rows = 12;
        [['Тема', subject], ['Текст письма', body]].forEach(function (pair) {
          var field = el('label', 'dp-tool-field', pair[0]);
          field.appendChild(pair[1]); editor.appendChild(field);
        });
        var status = el('p', 'dp-create-note');
        var save = el('button', 'dp-btn', 'Сохранить черновик');
        save.type = 'submit';
        var approve = el('button', 'dp-btn', 'Согласовать письмо');
        approve.type = 'button';
        editor.appendChild(status); editor.appendChild(save); editor.appendChild(approve); panel.appendChild(editor);
        var current = selector.value;
        var selectedDrafts = new Map();
        var selectForBatch = el('input', '');
        selectForBatch.type = 'checkbox';
        var batchLabel = el('label', 'dp-tool-field', 'Включить просмотренное письмо в список согласования');
        batchLabel.appendChild(selectForBatch);
        editor.appendChild(batchLabel);
        var batchSummary = el('p', 'dp-create-note');
        var batchList = el('ul', '');
        var batchApprove = el('button', 'dp-btn', 'Согласовать выбранные письма');
        batchApprove.type = 'button';
        editor.appendChild(batchSummary); editor.appendChild(batchList); editor.appendChild(batchApprove);
        function updateBatch() {
          var draft = drafts[Number(current)];
          selectForBatch.checked = selectedDrafts.has(draft.id);
          selectForBatch.disabled = active || dirty || !data.editable || draft.status !== 'review';
          batchApprove.disabled = active || dirty || !data.editable || !selectedDrafts.size;
          batchSummary.textContent = 'Выбрано: ' + selectedDrafts.size + '. После обновления выбор сбрасывается.';
          batchList.replaceChildren();
          selectedDrafts.forEach(function (item) {
            batchList.appendChild(el('li', '', (item.company || 'Организация') + ' — ' + item.subject));
          });
        }
        selectForBatch.addEventListener('change', function () {
          var draft = drafts[Number(current)];
          if (active || dirty || !data.editable || draft.status !== 'review') { updateBatch(); return; }
          if (selectForBatch.checked) selectedDrafts.set(draft.id, draft);
          else selectedDrafts.delete(draft.id);
          updateBatch();
        });
        batchApprove.addEventListener('click', function () {
          if (active || dirty || !data.editable || !selectedDrafts.size) return;
          var selected = Array.from(selectedDrafts.values());
          if (!window.confirm('Согласовать выбранные сохранённые версии писем (' + selected.length + ')? Отправка не начнётся.')) return;
          active = true;
          approve.disabled = save.disabled = load.disabled = selector.disabled = true;
          subject.readOnly = body.readOnly = true;
          updateBatch();
          post('/mail-drafts/approve-batch', {campaign_id:block.campaign_id, request_id:block.request_id,
            selections:selected.map(function (draft) { return {recipient_id:draft.id, revision:draft.revision}; })})
            .then(function (result) {
              if (result.approved !== selected.length || result.status !== 'approved') throw new Error('Согласование не подтверждено.');
              active = false; refresh(drafts[Number(current)].id);
            }).catch(function (error) {
              active = false; load.disabled = false;
              status.textContent = error.message + ' Загрузите актуальные версии перед повторным согласованием.';
            });
        });
        function show() {
          var draft = drafts[Number(current)];
          subject.value = draft.subject; body.value = draft.body;
          subject.readOnly = body.readOnly = !data.editable;
          save.disabled = !data.editable;
          approve.disabled = !data.editable || draft.status !== 'review';
          status.textContent = data.editable ? 'Ручная правка возвращает письмо на проверку. ИИ-критик повторно не запускается.' : 'Кампания недоступна для редактирования.';
          dirty = false;
          updateBatch();
        }
        selector.addEventListener('change', function () {
          if (dirty && !window.confirm('Отменить несохранённые изменения?')) { selector.value = current; return; }
          current = selector.value; show();
        });
        function markDirty() {
          dirty = true; approve.disabled = true;
          selectedDrafts.delete(drafts[Number(current)].id);
          updateBatch();
        }
        subject.addEventListener('input', markDirty);
        body.addEventListener('input', markDirty);
        approve.addEventListener('click', function () {
          var draft = drafts[Number(current)];
          if (active || dirty || !data.editable || draft.status !== 'review') return;
          if (!window.confirm('Согласовать выбранную сохранённую версию письма? Отправка не начнётся.')) return;
          active = true; approve.disabled = save.disabled = load.disabled = selector.disabled = true;
          subject.readOnly = body.readOnly = true;
          updateBatch();
          post('/mail-drafts/approve', {campaign_id:block.campaign_id, request_id:block.request_id,
            recipient_id:draft.id, revision:draft.revision}).then(function (result) {
              if (result.approved !== true || result.status !== 'approved') throw new Error('Согласование не подтверждено.');
              active = false; refresh(draft.id);
            }).catch(function (error) {
              active = false; load.disabled = false;
              status.textContent = error.message + ' Загрузите актуальную версию письма.';
            });
        });
        editor.addEventListener('submit', function (event) {
          event.preventDefault();
          if (active || !data.editable) return;
          var draft = drafts[Number(current)];
          active = true; save.disabled = true; approve.disabled = true; load.disabled = true; selector.disabled = true;
          subject.readOnly = body.readOnly = true;
          updateBatch();
          post('/mail-drafts/edit', {campaign_id:block.campaign_id, request_id:block.request_id,
            recipient_id:draft.id, revision:draft.revision, subject:subject.value, body:body.value})
            .then(function (result) {
              if (result.saved !== true || result.status !== 'review') throw new Error('Сохранение не подтверждено.');
              dirty = false; active = false; refresh(draft.id);
            }).catch(function (error) {
              status.textContent = error.message + ' Проверьте актуальную версию перед повторным сохранением.';
              active = false; save.disabled = false; load.disabled = false; selector.disabled = false;
              subject.readOnly = body.readOnly = false;
              updateBatch();
            });
        });
        active = false;
        show();
      }).catch(function (error) { note.textContent = error.message; })
        .finally(function () { active = false; load.disabled = false; });
    }
    load.addEventListener('click', function () { refresh(); });
    var launchOpen = el('button', 'dp-chip', 'Подготовить запуск или возобновление');
    launchOpen.type = 'button';
    var launchPanel = el('div', 'dp-tool-form');
    var launchBusy = false;
    var launchQuery = '?campaign_id=' + encodeURIComponent(block.campaign_id);
    var pendingLaunch = null;
    var pendingStored = false;
    // Opaque operation identity only, scoped to the Studio product and campaign.
    // A rerender or reload must not lose the receipt after an uncertain POST.
    var launchStorageKey = 'servgo-mail-launch:' + api + ':' + block.campaign_id;
    function restorePendingLaunch() {
      try {
        var saved = JSON.parse(window.sessionStorage.getItem(launchStorageKey) || 'null');
        if (saved && /^[0-9a-f]{32}$/.test(saved.request_id) &&
            Number.isInteger(saved.approved) && saved.approved >= 1 && saved.approved <= 25) {
          pendingLaunch = saved;
          pendingStored = true;
        } else if (pendingStored) {
          // Another widget for the same campaign may have reconciled the receipt.
          pendingLaunch = null;
          pendingStored = false;
        }
      } catch (_) { /* Receipt lookup remains available while this widget is alive. */ }
      return pendingLaunch;
    }
    function rememberPendingLaunch(value) {
      pendingLaunch = value;
      try {
        if (value) window.sessionStorage.setItem(launchStorageKey,JSON.stringify(value));
        else window.sessionStorage.removeItem(launchStorageKey);
        pendingStored = Boolean(value);
      } catch (_) { /* Never store recipient data; server remains authoritative. */ }
    }
    restorePendingLaunch();
    var statusOpen = el('button','dp-chip','Обновить статистику кампании');
    statusOpen.type = 'button';
    var statusPanel = el('div','dp-tool-form');
    var statusBusy = false;
    var stateNames = {draft:'Черновик',running:'Запущена',paused:'Приостановлена',finished:'Завершена'};
    var countNames = {new:'Новые',research_queued:'В очереди подготовки',researching:'Подготовка',
      draft_error:'Ошибка подготовки',review:'На проверке',approved:'Ожидают отправки',
      sending:'Отправляются',accepted:'Приняты SMTP',rejected:'Отказ SMTP',unknown:'Неизвестный результат',
      excluded:'Исключены'};
    function statusNote(message) {
      statusPanel.replaceChildren(el('p','dp-create-note',message));
    }
    function refreshCampaignStatus() {
      if (statusBusy || launchBusy) return;
      statusBusy = true; statusOpen.disabled = true;
      statusNote('Загрузка статистики…');
      readLaunch('/mail-campaign-status' + launchQuery).then(function (data) {
        if (data.campaign_id !== block.campaign_id) throw new Error('Не совпала кампания.');
        statusNote(data.name + ' — ' + (stateNames[data.status] || data.status));
        var rows = el('ul','');
        function add(label,value) { rows.appendChild(el('li','',label + ': ' + value)); }
        add('Всего адресатов',data.total);
        Object.keys(data.status_counts || {}).forEach(function (key) {
          add(countNames[key] || key,data.status_counts[key]);
        });
        add('Принято SMTP (не подтверждение доставки)',data.smtp_accepted);
        add('Ответы',data.replies);
        add('Отмечены заинтересованными',data.interested);
        add('Неизвестный результат SMTP',data.delivery_unknown);
        add('Автоматизация',data.automation_enabled ? 'включена' : 'выключена');
        add('Исполнитель',data.worker_alive ? 'недавно активен' : 'активность не подтверждена');
        if (data.not_before) add('Не ранее',data.not_before);
        statusPanel.appendChild(rows);
        if (data.status === 'running') {
          var pause = el('button','dp-btn','Приостановить рассылку');
          pause.type = 'button';
          pause.addEventListener('click',function () {
            if (statusBusy || launchBusy || active || dirty) return;
            if (!window.confirm('Приостановить новые отправки? Уже начатая отправка может завершиться.')) return;
            statusBusy = true; pause.disabled = statusOpen.disabled = launchOpen.disabled = true;
            var paused = false;
            post('/mail-campaign-pause',{campaign_id:block.campaign_id,revision:data.revision})
              .then(function (result) {
                if (result.campaign_id !== block.campaign_id || result.status !== 'paused') throw new Error('Пауза не подтверждена.');
                paused = true;
              }).catch(function () {
                statusNote('Приостановка не подтверждена. Обновите статистику, не повторяйте действие вслепую.');
              }).finally(function () {
                statusBusy = false; statusOpen.disabled = launchOpen.disabled = false;
                if (paused) refreshCampaignStatus();
              });
          });
          statusPanel.appendChild(pause);
        } else if (data.status === 'paused') {
          statusPanel.appendChild(el('p','dp-create-note','Для возобновления проверьте оставшиеся согласованные письма. Неизвестные и уже обработанные отправки не повторяются.'));
        }
      }).catch(function () { statusNote('Не удалось подтвердить статистику Mail.'); })
        .finally(function () { statusBusy = false; statusOpen.disabled = false; });
    }
    statusOpen.addEventListener('click',refreshCampaignStatus);
    function readLaunch(path) {
      return read(path, {headers:{Accept:'application/json'}});
    }
    function launchNote(message) {
      launchPanel.replaceChildren();
      launchPanel.appendChild(el('p','dp-create-note',message));
    }
    function showReceipt(result) {
      if (result.launched !== true || result.campaign_id !== block.campaign_id ||
          !pendingLaunch || result.request_id !== pendingLaunch.request_id ||
          result.approved !== pendingLaunch.approved) throw new Error('Квитанция не совпала.');
      rememberPendingLaunch(null);
      launchNote('Mail подтвердил запуск кампании: ' + result.approved + ' согласованных писем. Это не подтверждение доставки.');
      if (!active && !dirty) refresh();
    }
    function recoverLaunch() {
      launchNote('Результат запуска не подтверждён. Не повторяйте запуск; проверьте квитанцию.');
      var recover = el('button','dp-chip','Проверить квитанцию запуска');
      recover.type = 'button';
      recover.addEventListener('click',function () {
        if (launchBusy) return;
        if (!restorePendingLaunch()) {
          launchNote('Квитанция уже проверена в другой карточке. Обновите статистику кампании.');
          return;
        }
        launchBusy = true; recover.disabled = true;
        readLaunch('/mail-launch/result' + launchQuery + '&request_id=' + encodeURIComponent(pendingLaunch.request_id))
          .then(function (result) {
            if (result.found === true) showReceipt(result);
            else if (result.found === false) {
              launchNote('Квитанция пока не найдена. Проверьте состояние кампании перед новым решением.');
              launchPanel.appendChild(recover);
              var retryPreview = el('button','dp-chip','Начать новую проверку');
              retryPreview.type = 'button';
              retryPreview.addEventListener('click',function () {
                if (launchBusy || statusBusy || active || dirty) return;
                if (!window.confirm('Квитанция не найдена. Загрузить актуальный состав кампании? Отправка не начнётся без нового подтверждения.')) return;
                rememberPendingLaunch(null);
                launchOpen.click();
              });
              launchPanel.appendChild(retryPreview);
            } else throw new Error('Некорректная квитанция.');
          }).catch(function () { recoverLaunch(); })
          .finally(function () { launchBusy = false; recover.disabled = false; });
      });
      launchPanel.appendChild(recover);
    }
    launchOpen.addEventListener('click',function () {
      if (launchBusy || statusBusy || active || dirty) return;
      if (restorePendingLaunch()) { recoverLaunch(); return; }
      launchBusy = true; launchOpen.disabled = true;
      launchNote('Проверяю состояние кампании…');
      readLaunch('/mail-launch' + launchQuery).then(function (data) {
        launchNote('Кампания: ' + data.name + '. Согласовано: ' + data.approved + '.');
        launchPanel.appendChild(el('p','dp-create-note','Отправитель: ' + (data.sender || 'не настроен') +
          '. Автоматическая отправка: ' + (data.automation_enabled ? 'включена' : 'выключена') +
          '. Исполнитель: ' + (data.worker_alive ? 'недавно активен' : 'активность не подтверждена') + '.'));
        var recipients = el('ul','');
        (data.recipients || []).forEach(function (item) {
          recipients.appendChild(el('li','',(item.company || 'Организация') + ' — ' + item.email + ' — ' + item.subject));
        });
        launchPanel.appendChild(recipients);
        if (!data.eligible) {
          launchPanel.appendChild(el('p','dp-create-note','Запуск или возобновление недоступны: нужны 1–25 согласованных писем, подходящее состояние кампании, отсутствие незавершённой подготовки и отправки, настроенный отправитель и включённая автоматизация.'));
          return;
        }
        var legal = el('input',''); legal.type = 'checkbox';
        var label = el('label','dp-tool-field','Подтверждаю законное основание связи со всеми указанными адресатами');
        label.appendChild(legal); launchPanel.appendChild(label);
        var resuming = data.status === 'paused';
        var launch = el('button','dp-btn',resuming ? 'Возобновить кампанию' : 'Запустить кампанию');
        launch.type = 'button'; launch.disabled = true;
        legal.addEventListener('change',function () { launch.disabled = !legal.checked; });
        launch.addEventListener('click',function () {
          if (launchBusy || statusBusy || active || dirty || !legal.checked) return;
          if (restorePendingLaunch()) { recoverLaunch(); return; }
          if (!window.confirm((resuming ? 'Возобновить рассылку оставшихся ' : 'Запустить рассылку ') + data.approved + ' согласованных писем?')) return;
          if (!window.crypto || !window.crypto.randomUUID) { launchNote('Не удалось создать ключ поручения.'); return; }
          rememberPendingLaunch({request_id:window.crypto.randomUUID().replace(/-/g,''),approved:data.approved});
          launchBusy = true; launch.disabled = legal.disabled = launchOpen.disabled = true;
          panel.inert = true; load.disabled = true;
          post('/mail-launch',{campaign_id:block.campaign_id,request_id:pendingLaunch.request_id,
            fingerprint:data.fingerprint,legal_basis_confirmed:true})
            .then(showReceipt).catch(function (error) {
              if ([403,404,409,422].indexOf(error.httpStatus) !== -1) {
                rememberPendingLaunch(null);
                launchNote('Mail отклонил запуск. Обновите данные и подтвердите заново. ' + error.message);
              } else recoverLaunch();
            })
            .finally(function () { launchBusy = false; launchOpen.disabled = false; panel.inert = false; load.disabled = false; });
        });
        launchPanel.appendChild(launch);
      }).catch(function () { launchNote('Не удалось получить состояние кампании.'); })
        .finally(function () { launchBusy = false; launchOpen.disabled = false; });
    });
    if (block.request_id) {
      wrapper.appendChild(heading); wrapper.appendChild(load); wrapper.appendChild(note); wrapper.appendChild(panel);
    }
    wrapper.appendChild(statusOpen); wrapper.appendChild(statusPanel);
    wrapper.appendChild(launchOpen); wrapper.appendChild(launchPanel);
    if (pendingLaunch) recoverLaunch();
    return wrapper;
  }

  function renderToolForm(block, messageId) {
    var wrapper = el('article', 'sg-resource-widget');
    wrapper.setAttribute('data-sg-resource-widget', 'tool_form');
    var preparing = block.submit_label === 'Подготовить подтверждение';
    var details = resourceDetails(block.title, preparing ? 'Заполните параметры. Запуск только после отдельного подтверждения.' : 'Настройте параметры просмотра.');
    details.open = true;
    var body = details.querySelector('.sg-resource-details-body');
    var fields = el('form', 'dp-tool-form');
    var controls = [];
    (block.fields || []).forEach(function (field) {
      var label = el('label', 'dp-tool-field');
      label.appendChild(el('span', '', field.label));
      var control;
      if (block.capability === 'whiteboard_video' && field.name === 'science_mode') {
        control = el('input', '');
        control.type = 'checkbox';
        control.checked = field.value === 'scientific';
      } else if (field.kind === 'select') {
        control = el('select', '');
        (field.options || []).forEach(function (option) {
          var entry = el('option', '', option.label);
          entry.value = option.value;
          control.appendChild(entry);
        });
      } else {
        control = el(field.max_length > 400 ? 'textarea' : 'input', '');
        if (control.tagName === 'INPUT') control.type = field.kind === 'integer' ? 'number' : 'text';
        if (field.minimum != null) control.min = String(field.minimum);
        if (field.maximum != null) control.max = String(field.maximum);
        if (field.min_length != null) control.minLength = field.min_length;
        if (field.max_length != null) control.maxLength = field.max_length;
        if (field.kind === 'integer') control.step = '1';
        if (field.kind === 'integer' && !field.required) control.placeholder = 'По умолчанию';
      }
      control.name = field.name;
      control.required = control.type !== 'checkbox' && field.required;
      control.value = field.value;
      label.appendChild(control);
      fields.appendChild(label);
      controls.push(control);
    });
    if (block.capability === 'list_tasks' || block.capability === 'list_publications') {
      var pageControl = controls.find(function (control) { return control.name === 'page'; });
      if (pageControl) controls.forEach(function (control) {
        if (['tab','kind','query','channel','status'].indexOf(control.name) !== -1)
          control.addEventListener('change', function () { pageControl.value = '1'; });
      });
    }
    var submit = el('button', 'dp-btn primary', block.submit_label);
    submit.type = 'submit';
    fields.appendChild(submit);
    function lockSubmitted() {
      submit.disabled = true;
      submit.textContent = 'Форма отправлена';
      controls.forEach(function (control) { control.disabled = true; });
    }
    if (preparing && submittedForms[messageId]) lockSubmitted();
    var submissionKey = null, previousValues = null;
    fields.addEventListener('submit', function (event) {
      event.preventDefault();
      if (busy || (preparing && submittedForms[messageId]) || !fields.reportValidity()) return;
      var params = Object.create(null);
      controls.forEach(function (control) {
        if (control.type === 'checkbox' && control.name === 'science_mode') {
          params[control.name] = control.checked ? 'scientific' : 'general';
        } else if (control.value !== '') params[control.name] = control.value;
      });
      var signature = JSON.stringify(params);
      if (signature !== previousValues || !submissionKey) submissionKey = newKey();
      previousValues = signature;
      submit.disabled = true;
      var accepted = send({mode:'chip', client_key:submissionKey,
        form_submission:{message_id:messageId, revision:block.revision || 0, params:params}}, block.title, false, function (ok) {
        if (ok) {
          submissionKey = null;
          if (preparing) {
            submittedForms[messageId] = true;
            lockSubmitted();
            return;
          }
        }
        submit.disabled = false;
      });
      if (!accepted) submit.disabled = false;
    });
    body.appendChild(fields);
    wrapper.appendChild(details);
    return wrapper;
  }

  function renderWorkflow(block, synchronized) {
    var main = el('section', 'sg-workflow-main');
    main.appendChild(el('strong', 'sg-workflow-title', block.title));
    var list = el('ol', 'sg-workflow-list');
    var statuses = {
      pending: 'Ожидает', waiting_approval: 'Нужно решение',
      completed: block.workflow_id ? 'Шаг выполнен' : 'Проверено',
      no_data: 'Данных нет', failed: 'Ошибка',
      declined: 'Отклонено', skipped: 'Пропущено'
    };
    function statusLabel(step) {
      // Generation may finish before the owner has approved the material.
      if (step.status === 'completed' && step.kind === 'queued_post' &&
          step.review_href && step.task_status === 'completed') return 'Ждёт проверки';
      if (step.status === 'completed' && step.kind === 'queued_post' && step.task_status) {
        return ({
          queued: 'В очереди', running: 'Создаётся',
          waiting_approval: 'Ждёт проверки', completed: 'Задание выполнено',
          failed: 'Ошибка создания', cancelled: 'Отменено',
          unavailable: 'Задание недоступно'
        })[step.task_status] || 'Статус неизвестен';
      }
      if (step.status === 'completed' && block.workflow_id)
        return step.kind === 'queued_post' ? 'Пост в очереди' : 'Проверено';
      return statuses[step.status] || 'Неизвестно';
    }
    block.steps.forEach(function (step, index) {
      var item = el('li', 'sg-workflow-step sg-workflow-' + step.status);
      item.appendChild(el('span', 'sg-workflow-index', String(index + 1)));
      item.appendChild(el('span', 'sg-workflow-step-title', step.title));
      item.appendChild(el('span', 'sg-workflow-state', statusLabel(step)));
      list.appendChild(item);
    });
    main.appendChild(list);
    // Workflow dispatch and content generation are distinct states. Only
    // verified Task records supplied by the owner-scoped server are counted.
    if (block.task_summary && block.task_summary.total) {
      var counts = block.task_summary;
      var parts = [];
      [
        ['queued', 'в очереди'], ['running', 'создаются'],
        ['waiting_approval', 'ждут проверки'], ['completed', 'завершены'],
        ['failed', 'с ошибкой'], ['cancelled', 'отменены'],
        ['unavailable', 'недоступны']
      ].forEach(function (entry) {
        if (counts[entry[0]]) parts.push(counts[entry[0]] + ' ' + entry[1]);
      });
      if (counts.review_pending) parts.push('из них ' + counts.review_pending + ' ждут согласования');
      main.appendChild(el('p', 'sg-workflow-activity',
        'Задания на материалы (' + counts.total + '): ' + parts.join(' · ')));
    }
    var note = block.workflow_id
      ? 'Создание черновиков запускается только после отдельного подтверждения. Публикации не выполняются.'
      : 'Каждое действие выполнено последовательно и только на чтение.';
    var widget = wrapResourceCard('workflow', main, 'Результаты по шагам',
      'Данные получены из подключённых разделов ServGo.', note);
    var body = widget.querySelector('.sg-resource-details-body');
    block.steps.forEach(function (step, index) {
      var group = el('section', 'sg-workflow-result');
      group.appendChild(el('h4', 'sg-workflow-result-title',
        String(index + 1) + '. ' + step.title + ' — ' + statusLabel(step)));
      group.appendChild(el('p', 'sg-workflow-result-detail', step.detail));
      (step.blocks || []).forEach(function (item) {
        if (item.type === 'text') group.appendChild(el('p', 'dp-text', item.text));
        else if (item.type === 'links') group.appendChild(renderLinks(item.items));
        else if (item.type === 'calendar') group.appendChild(renderCalendar(item));
        else if (item.type === 'chart') group.appendChild(renderChart(item));
        else if (item.type === 'metrics_summary') group.appendChild(renderMetricsSummary(item));
        else if (item.type === 'table') group.appendChild(renderTable(item));
        else if (item.type === 'resource_list') group.appendChild(renderResourceList(item));
        else if (item.type === 'task') group.appendChild(renderTask(item));
        else if (item.type === 'material') group.appendChild(renderMaterial(item));
        else if (item.type === 'chips') group.appendChild(renderChips(item.items, sendChip));
      });
      body.appendChild(group);
    });
    if (block.workflow_id) {
      widget.dataset.workflowId = block.workflow_id;
      var actions = el('div', 'sg-workflow-actions');
      var path = '/workflows/' + encodeURIComponent(block.workflow_id);
      var refreshing = false, acting = false;
      function replaceFromServer(data) {
        if (!data || !data.workflow || !widget.isConnected) return;
        var next = data.workflow;
        if (next.revision < block.revision || JSON.stringify(next) === JSON.stringify(block)) return;
        var replacement = renderWorkflow(next, true);
        var oldDetails = widget.querySelector('details');
        var newDetails = replacement.querySelector('details');
        if (oldDetails && newDetails) newDetails.open = oldDetails.open;
        widget.replaceWith(replacement);
      }
      function reload(showError) {
        if (refreshing || acting) return Promise.resolve();
        refreshing = true;
        return read(path, {headers:{Accept:'application/json'}})
          .then(function (data) { if (!acting) replaceFromServer(data); })
          .catch(function () {
            // Hydration is silent; a user-initiated refresh must report failure.
            if (showError) notify('Не удалось обновить статус. Проверьте подключение и попробуйте ещё раз.');
          }).finally(function () { refreshing = false; });
      }
      function doAction(route, payload, buttons) {
        if (acting) return;
        acting = true;
        buttons.forEach(function (button) { button.disabled = true; });
        post(path + route, payload).then(replaceFromServer).catch(function (error) {
          notify(error.message);
          acting = false;
          reload(); // A lost response must never invite a duplicate confirmation.
        }).finally(function () {
          acting = false;
          buttons.forEach(function (button) {
            if (button.isConnected) button.disabled = false;
          });
        });
      }
      if (block.status === 'running') {
        widget.dataset.workflowRunning = '1';
        widget.refreshWorkflow = function () { return reload(false); };
      }
      if (block.status === 'waiting_approval' && block.approval) {
        var preview = el('section', 'sg-workflow-approval');
        preview.appendChild(el('strong', '', block.approval.title));
        (block.approval.details || []).forEach(function (line) {
          preview.appendChild(el('p', '', line));
        });
        if (block.approval.paid)
          preview.appendChild(el('strong', 'dp-badge', 'Платно'));
        var choices = el('div', 'sg-workflow-buttons');
        var yes = el('button', 'dp-btn primary',
          block.approval.confirm_label || 'Подтвердить');
        var no = el('button', 'dp-btn ghost', 'Отменить остальные шаги');
        yes.type = no.type = 'button';
        var payload = {position:block.approval.position,revision:block.revision};
        yes.addEventListener('click', function () {
          doAction('/decision', Object.assign({accept:true},payload), [yes,no]);
        });
        no.addEventListener('click', function () {
          doAction('/decision', Object.assign({accept:false},payload), [yes,no]);
        });
        choices.append(yes,no);
        preview.appendChild(choices);
        actions.appendChild(preview);
      } else if (block.status === 'running') {
        var resume = el('button','dp-btn ghost','Продолжить проверку');
        resume.type = 'button';
        resume.addEventListener('click',function () {
          doAction('/resume',{},[resume]); // Only read actions, never pending writes.
        });
        actions.appendChild(resume);
      } else if (block.can_retry_read && block.status === 'failed') {
        var retry = el('button','dp-btn ghost','Повторить просмотр');
        retry.type = 'button';
        retry.addEventListener('click',function () {
          doAction('/retry-read',{revision:block.revision},[retry]);
        });
        actions.appendChild(retry);
      }
      // Review navigation is a server-validated link, never an action that
      // automatically approves or publishes content.
      block.steps.forEach(function (step, index) {
        if (!step.review_href || step.status !== 'completed') return;
        var reviewLink = el('a', 'dp-btn ghost sg-workflow-review-link',
          'Проверить готовый пост №' + String(index + 1));
        reviewLink.href = step.review_href;
        actions.appendChild(reviewLink);
      });
      if (block.task_summary && block.task_summary.total) {
        var refresh = el('button', 'dp-btn ghost sg-workflow-refresh', 'Обновить статус материалов');
        refresh.type = 'button';
        refresh.addEventListener('click', function () {
          refresh.disabled = true;
          reload(true).finally(function () {
            if (refresh.isConnected) refresh.disabled = false;
          });
        });
        actions.appendChild(refresh);
      }
      if (actions.childNodes.length) widget.appendChild(actions);
      // Persisted chat blocks are snapshots, not a source of truth after
      // an approval on another device. Always reconcile once on hydration.
      if (!synchronized) reload();
    }
    return widget;
  }

  function renderTask(block) {
    var taskId = String(block.task_id || '');
    var result = taskResults[taskId];
    var status = result ? result.status : block.status;
    var card = el('a', 'dp-task');
    card.href = block.href;
    card.appendChild(el('span', 'dp-task-title', voiceHoldEnabled ? friendlyTitle(block.title) : block.title));
    var compact = compactSoftResources();
    card.appendChild(el('span', 'dp-task-status',
      (compact && !result ? 'При создании: ' : '') + statusWord(status)));
    var wrapper = wrapResourceCard('task', card, compact ? null : 'Сведения о задании',
      (result ? 'Последний результат: ' : 'Статус при создании: ') + statusWord(status) + '.',
      'Актуальный ход работы и повторные запуски проверяйте на странице задания.');
    wrapper.dataset.taskId = taskId;
    return wrapper;
  }

  // A ready material: kind and status on top, a short text, a link to the full view. Its buttons come as chips.
  function renderMaterial(block) {
    var productBase = api.replace(/\/dispatch\/?$/, '');
    var videoPath = String(block.href || '').slice(productBase.length);
    var isVideo = voiceHoldEnabled && String(block.href || '').indexOf(productBase) === 0 &&
      /^\/whiteboard\/[0-9a-f-]{36}$/i.test(videoPath);
    var card = el(isVideo ? 'a' : 'div', 'dp-material' + (isVideo ? ' dp-material--video' : ''));
    card.dataset.artifactId = String(block.artifact_id || "");
    if (isVideo) card.href = block.href;
    var top = el('div', 'dp-material-top');
    var kindLabel = isVideo ? videoFormatLabel(block.video_format, block.title, block.kind)
      : voiceHoldEnabled ? friendlyKind(block.kind) : block.kind;
    var compact = compactSoftResources();
    var versionLabel = compact && Number(block.version) > 1 ? ' · версия ' + String(block.version) : '';
    top.appendChild(el('span', 'dp-material-kind', kindLabel + versionLabel));
    var status = el('span', 'dp-material-status',
      isVideo ? videoStatus(block.status) :
      voiceHoldEnabled && block.status === 'Ждёт вашего решения' ? 'На проверке' : block.status);
    status.dataset.state = ({'Утверждён':'approved','Опубликован':'published',
      'Ждёт вашего решения':'review','На проверке':'review','Готово · проверить':'review','Отклонён':'rejected'})[block.status] || 'draft';
    top.appendChild(status);
    card.appendChild(top);
    var title = voiceHoldEnabled ? friendlyTitle(block.title) : block.title;
    if (isVideo || (voiceHoldEnabled && /^(Простое видео|Анимационное видео|Видео)$/.test(friendlyKind(block.kind))))
      title = legacyVideoTitle(title);
    card.appendChild(el('strong', 'dp-material-title', title));
    if (!block.body && block.excerpt && !(isVideo && block.excerpt === 'Видео готово к просмотру.'))
      card.appendChild(el('p', 'dp-material-text', block.excerpt));
    if (block.body) {
      // The real stored text from this company's artifact, never an AI guess or HTML.
      var preview = el('section', 'dp-post-preview');
      preview.setAttribute('aria-label', 'Текст готового поста');
      preview.appendChild(el('span', 'dp-post-preview-label', block.truncated ?
        'Текст поста · показано начало' : 'Текст поста · можно выделить фрагмент'));
      var bodyText = el('div', 'dp-post-body', block.body);
      bodyText.setAttribute('tabindex', '0');
      preview.appendChild(bodyText);
      if (block.truncated) {
        preview.appendChild(el('p', 'dp-post-preview-hint',
          'Пост слишком длинный для карточки. Перед утверждением откройте полный текст.'));
      } else if (block.can_revise && block.artifact_id) {
        var controls = el('div', 'dp-post-actions');
        var reviseButton = el('button', 'dp-btn ghost dp-post-revise-button', 'Изменить фрагмент');
        reviseButton.type = 'button';
        var reviseForm = el('form', 'dp-post-revise-form');
        reviseForm.hidden = true;
        var quote = el('blockquote', 'dp-post-quote'); quote.hidden = true;
        var label = el('label', 'dp-post-feedback-label');
        label.appendChild(el('span', '', 'Что нужно изменить?'));
        var feedback = el('textarea', '');
        feedback.required = true; feedback.minLength = 8; feedback.maxLength = 1250;
        feedback.rows = 3;
        feedback.setAttribute('aria-label', 'Инструкция редактору');
        feedback.setAttribute('placeholder', 'Например: убери обещание результата, сохрани остальной текст');
        label.appendChild(feedback);
        var submit = el('button', 'dp-btn primary', 'Отправить правку');
        submit.type = 'submit';
        var cancel = el('button', 'dp-btn ghost', 'Отмена'); cancel.type = 'button';
        var row = el('div', 'dp-post-revise-actions');
        row.appendChild(submit); row.appendChild(cancel);
        reviseForm.appendChild(quote); reviseForm.appendChild(label); reviseForm.appendChild(row);
        var selectedFragment = '';
        var selectionTooLong = false;
        var lastRequestSignature = '';
        var lastRequestKey = '';
        var selectionWarning = el('p', 'dp-post-selection-warning');
        selectionWarning.setAttribute('role', 'status');
        selectionWarning.hidden = true;
        // A selection can disappear when the edit button receives focus,
        // especially after long-press on Android. Remember it on the body.
        function rememberSelection() {
          var selection = window.getSelection && window.getSelection();
          if (!selection || !selection.rangeCount || selection.isCollapsed) return;
          var range = selection.getRangeAt(0);
          if (!bodyText.contains(range.commonAncestorContainer)) return;
          var text = selection.toString().trim();
          if (!text) return;
          if (text.length > 380) {
            selectedFragment = '';
            selectionTooLong = true;
            selectionWarning.textContent = 'Выделено больше 380 символов. Выберите фрагмент покороче.';
            selectionWarning.hidden = false;
            return;
          }
          selectedFragment = text;
          selectionTooLong = false;
          selectionWarning.hidden = true;
        }
        bodyText.addEventListener('pointerup', rememberSelection);
        bodyText.addEventListener('keyup', rememberSelection);
        bodyText.addEventListener('touchend', function () {
          setTimeout(rememberSelection, 100);
        });
        reviseButton.addEventListener('pointerdown', rememberSelection);
        reviseButton.addEventListener('click', function () {
          rememberSelection();
          if (selectionTooLong) {
            selectionWarning.hidden = false;
            return;
          }
          quote.textContent = selectedFragment ? 'Выделенный фрагмент: «' + selectedFragment + '»' : '';
          quote.hidden = !selectedFragment;
          reviseForm.hidden = false;
          feedback.focus();
        });
        cancel.addEventListener('click', function () {
          reviseForm.hidden = true;
          selectedFragment = '';
          selectionTooLong = false;
          selectionWarning.hidden = true;
          lastRequestSignature = '';
          lastRequestKey = '';
        });
        reviseForm.addEventListener('submit', function (event) {
          event.preventDefault();
          if (busy || !reviseForm.reportValidity()) return;
          if (selectionTooLong) {
            selectionWarning.hidden = false;
            return;
          }
          var instruction = feedback.value.trim();
          if (instruction.length < 8) return;
          var params = { material_id: block.artifact_id, feedback: instruction,
            source_version: String(block.version || 1) };
          if (selectedFragment) params.fragment = selectedFragment;
          var signature = JSON.stringify(params);
          if (lastRequestSignature !== signature) {
            lastRequestSignature = signature;
            lastRequestKey = newKey();
          }
          // Preserve the idempotency key only for ambiguous transport failures.
          // Once the server responds, even with a declined confirmation later,
          // this is a new user action and must use a new key.
          sendChip({ label: 'Доработать этот пост', capability: 'revise_material',
            params: params }, lastRequestKey, function (receivedResponse) {
              if (receivedResponse) {
                lastRequestSignature = '';
                lastRequestKey = '';
              }
            });
        });
        controls.appendChild(reviseButton);
        controls.appendChild(selectionWarning);
        controls.appendChild(reviseForm);
        preview.appendChild(controls);
      }
      card.appendChild(preview);
    }
    // Use the existing protected file route only for a completed video's scoped
    // job URL. Never infer a thumbnail for an arbitrary material or another company.
    if (isVideo) {
      card.setAttribute('aria-label', 'Посмотреть видео: ' + title);
      var preview = el('span', 'dp-video-preview');
      var image = el('img', '');
      image.alt = ''; image.loading = 'lazy'; image.decoding = 'async';
      image.addEventListener('error', function () {
        preview.remove(); card.classList.add('dp-material--no-preview');
      });
      image.src = block.href + '/files/video.png';
      var play = el('span', 'dp-video-play');
      play.setAttribute('aria-hidden','true'); play.appendChild(el('span', '', '▶'));
      preview.appendChild(image); preview.appendChild(play); card.appendChild(preview);
    }
    var open = el(isVideo ? 'span' : 'a', 'dp-link', isVideo ? 'Посмотреть видео' :
      block.truncated ? 'Проверить полный текст на странице материала' : 'Открыть полностью');
    if (!isVideo) open.href = block.href;
    card.appendChild(open);
    if (block.body && !block.truncated && !isVideo) {
      card.__sgPostReview = { version: block.version || 1 };
      document.dispatchEvent(new CustomEvent('sg:dispatcher:post-ready', { detail: { card: card } }));
    }
    return wrapResourceCard('material', card, compact ? null : 'Сведения о материале',
      'Тип: ' + kindLabel +
        '. Состояние: ' + status.textContent + '.',
      'Версия ' + String(block.version || 1) +
        (block.truncated ? '. Перед утверждением проверьте полный текст на странице.' :
          '. Окончательное решение принимается отдельно.'));
  }

  function statusWord(status) {
    return ({
      queued: 'В очереди', running: 'Готовится', waiting_approval: 'Ждёт подтверждения',
      completed: 'Готово', failed: 'Ошибка', cancelled: 'Отменено'
    })[status] || status;
  }

  var createFormatNames = {
    post: 'Пост', story: 'Stories', short_video: 'Видеосценарий',
    static_image: 'Изображение', package: 'Полный пакет'
  };
  var createChannels = {
    post: [['telegram','Telegram'],['vk','ВКонтакте'],['dzen','Дзен'],['vc_ru','vc.ru'],['tenchat','TenChat']],
    story: [['telegram','Telegram Stories'],['vk','Истории ВК'],['instagram_reels','Instagram Stories']],
    short_video: [['youtube_shorts','YouTube Shorts'],['instagram_reels','Instagram Reels'],['vk_clips','VK Клипы']],
    static_image: [['telegram','Telegram'],['vk','ВКонтакте'],['dzen','Дзен'],['vc_ru','vc.ru'],['tenchat','TenChat'],['instagram_reels','Instagram']],
    package: []
  };
  var createDefaultChannels = {post:'telegram',story:'telegram',short_video:'youtube_shorts',
    static_image:'telegram',package:''};

  function editableRow(label, value) {
    var row = el('div', 'dp-create-detail');
    row.appendChild(el('span', 'dp-create-detail-label', label));
    row.appendChild(el('strong', 'dp-create-detail-value', value));
    return row;
  }

  function renderCreationEditor(block, card, details, actions) {
    var data = block.editable;
    if (!data) return;
    var editButton = el('button', 'dp-btn ghost dp-edit-create', 'Изменить');
    editButton.type = 'button';
    actions.insertBefore(editButton, actions.firstChild);
    editButton.addEventListener('click', function () {
      var form = el('form', 'dp-create-editor');
      var status = el('p', 'dp-create-editor-error');
      status.setAttribute('role', 'alert'); status.hidden = true;
      function field(label, control) {
        var wrapper = el('label', 'dp-create-edit-field');
        wrapper.appendChild(el('span', '', label));
        wrapper.appendChild(control);
        return wrapper;
      }
      var kind = el('select', '');
      kind.setAttribute('aria-label', 'Тип материала');
      (data.formats || []).forEach(function (code) {
        var item = el('option', '', createFormatNames[code] || code);
        item.value = code; kind.appendChild(item);
      });
      kind.value = data.format;
      var topic = el('textarea', '');
      topic.value = data.topic || '';
      topic.rows = 2; topic.maxLength = 300; topic.required = true;
      topic.minLength = 3; topic.setAttribute('aria-label','Тема');
      var audience = el('input', '');
      audience.value = data.audience || ''; audience.maxLength = 300;
      var brief = el('textarea', '');
      brief.value = data.editorial_brief || ''; brief.maxLength = 3500; brief.rows = 2;
      var model = el('select','');
      [['none','Без изображения'],['auto','Автоматически · одна модель'],['gemini','Gemini'],['openai','ChatGPT Image']]
        .forEach(function (entry) {
          var opt=el('option','',entry[1]);opt.value=entry[0];model.appendChild(opt);
        });
      model.value=(data.format==='post' ? (data.image_model||'none')
                    : data.image_model && data.image_model!=='none' ? data.image_model : 'auto');
      var modelField=field('Модель изображения',model);
      var aspect=el('select','');
      [['','По площадке'],['1:1','1:1 · квадрат'],['4:5','4:5 · вертикальный пост'],
        ['9:16','9:16 · сторис'],['16:9','16:9 · горизонтальный']]
        .forEach(function(entry){var item=el('option','',entry[1]);item.value=entry[0];aspect.appendChild(item);});
      aspect.value=data.aspect_ratio || '';
      var aspectField=field('Пропорции изображения',aspect);
      var count = el('select','');
      var auto = el('option','','Автоматически (3–10)'); auto.value = ''; count.appendChild(auto);
      for (var i=3; i<=10; i++){
        var opt = el('option','',String(i)); opt.value=String(i); count.appendChild(opt);
      }
      count.value = data.frame_count == null ? '' : String(data.frame_count);
      var platform = el('select','');
      var countField = field('Количество экранов',count);
      var platformField = field('Площадка', platform);
      function refreshOptions() {
        var fmt = kind.value;
        countField.hidden = fmt !== 'story';
        modelField.hidden = fmt !== 'story' && fmt !== 'static_image'
          && !(fmt==='post' && platform.value==='vk');
        aspectField.hidden = fmt !== 'static_image' && !(fmt==='post' && platform.value==='vk');
        platformField.hidden = fmt === 'package';
        var previous = platform.value || data.platform || '';
        platform.replaceChildren();
        (createChannels[fmt] || []).forEach(function (entry) {
          var opt=el('option','',entry[1]);opt.value=entry[0];platform.appendChild(opt);
        });
        var choices=(createChannels[fmt] || []).map(function (x) {return x[0];});
        platform.value = choices.indexOf(previous) >= 0 ? previous : createDefaultChannels[fmt];
        const vkPost=fmt==='post' && platform.value==='vk';
        modelField.hidden=fmt!=='story' && fmt!=='static_image' && !vkPost;
        aspectField.hidden=fmt!=='static_image' && !vkPost;
        Array.from(aspect.options).forEach(option=>{
          option.disabled=vkPost && !['','4:5','1:1'].includes(option.value);
        });
        if(vkPost && !['1:1','4:5'].includes(aspect.value)) aspect.value='4:5';
      }
      platform.addEventListener('change',refreshOptions);
      kind.addEventListener('change',function(){
        aspect.value=''; model.value=kind.value==='post'?'none':'auto';refreshOptions();
      });
      form.appendChild(field('Тип материала',kind));
      form.appendChild(field('Тема',topic));
      form.appendChild(countField);
      form.appendChild(platformField);
      form.appendChild(modelField);
      form.appendChild(aspectField);
      var audienceField = field('Аудитория (необязательно)', audience);
      audienceField.setAttribute('data-ui-sdk-advanced', '');
      form.appendChild(audienceField);
      var briefField = field('Дополнительные требования', brief);
      briefField.setAttribute('data-ui-sdk-advanced', '');
      form.appendChild(briefField);
      refreshOptions();
      form.appendChild(status);
      var buttons = el('div','dp-create-edit-actions');
      var discard = el('button','dp-btn ghost','Отменить правку');
      discard.type='button';
      var save = el('button','dp-btn primary','Сохранить');
      save.type='submit';
      discard.addEventListener('click',function(){
        form.remove();details.hidden=false;actions.hidden=false;
      });
      buttons.append(discard,save);form.appendChild(buttons);
      details.hidden=true; actions.hidden=true; card.appendChild(form);
      // Only enhances presentation; the existing form and /dispatch/edit remain authoritative.
      document.dispatchEvent(new CustomEvent('sg:dispatcher:editor-ready', { detail: { form: form } }));
      form.addEventListener('submit',function (event) {
        event.preventDefault();
        if (!topic.value.trim() || topic.value.trim().length < 3) {
          status.textContent='Введите тему не короче трёх символов.';
          status.hidden=false;return;
        }
        save.disabled=true; discard.disabled=true; status.hidden=true;
        post('/edit', {
          confirmation_id:block.confirmation_id, revision:block.revision || 0,
          format:kind.value, topic:topic.value.trim(),
          frame_count:kind.value === 'story' && count.value ? Number(count.value) : null,
          platform:kind.value === 'package' ? null : platform.value,
          audience:audience.value.trim(), editorial_brief:brief.value.trim(),
          image_model:kind.value==='story'||kind.value==='static_image'
            ||(kind.value==='post'&&platform.value==='vk') ? model.value : 'none',
          aspect_ratio:kind.value==='story' ? '9:16'
            : kind.value==='static_image' ? (aspect.value || null)
            : kind.value==='post' && platform.value==='vk' ? (aspect.value || '4:5') : null
        }).then(applyResult).catch(function (error) {
          status.textContent=error.message;status.hidden=false;
          save.disabled=false;discard.disabled=false;
        });
      });
      kind.focus();
    });
  }

  function recoverableConfirmation(block) {
    return Boolean(block.paid || ['post','package','story','static_image','short_video'].includes(block.editable?.format));
  }

  function renderConfirm(block) {
    var bookingAction = ['Записать клиента','Перенести запись','Отменить запись','Изменить услугу'].includes(block.confirm_label);
    var card = el('div', 'dp-confirm' + (block.paid ? ' paid' : '') + (bookingAction ? ' dp-booking-confirm' : ''));
    if (bookingAction && block.confirm_label === 'Отменить запись') card.classList.add('dp-booking-cancel');
    card.appendChild(el('strong', 'dp-confirm-title', voiceHoldEnabled ? friendlyTitle(block.title) : block.title));
    if (block.paid) card.appendChild(el('span', 'dp-badge', 'Платно'));
    var details = el('div', block.editable ? 'dp-create-details' : 'dp-confirm-list');
    if (block.editable) {
      var data = block.editable;
      details.appendChild(editableRow('Тип',createFormatNames[data.format] || data.format));
      if (data.format === 'story')
        details.appendChild(editableRow('Экранов', data.frame_count == null ? 'Автоматически' : String(data.frame_count)));
      details.appendChild(editableRow('Тема',data.topic));
      if (data.format==='story'||data.format==='static_image'
          ||(data.format==='post' && data.platform==='vk' && data.image_model!=='none'))
        details.appendChild(editableRow('Пропорции',data.aspect_ratio ||
          (data.format==='story'?'9:16':(data.format==='post'?'4:5'
            :(data.platform==='instagram_reels'?'4:5':'1:1')))));
      if ((data.format==='story'||data.format==='static_image'
           ||(data.format==='post'&&data.platform==='vk')) && data.image_model!=='none')
        details.appendChild(editableRow('Изображения', {'auto':'Автоматически',
          'gemini':'Gemini','openai':'ChatGPT Image'}[data.image_model]||'Автоматически'));
      if (data.audience) details.appendChild(editableRow('Аудитория', data.audience));
      if (data.editorial_brief) details.appendChild(editableRow('Требования',
        data.editorial_brief.slice(0,170) + (data.editorial_brief.length>170 ? '…' : '')));
      if (data.platform)
        details.appendChild(editableRow('Площадка',
          ((createChannels[data.format] || []).find(function (row) { return row[0]===data.platform; }) || [null,data.platform])[1]));
      (block.details || []).filter(function (line) {
        return !/^(Тема|Формат|Экранов|Площадка|Аудитория|Требования|Пропорции):/.test(line);
      }).forEach(function (line) {details.appendChild(el('p','dp-create-note',line));});
    } else {
      var list = el('ul', 'dp-confirm-list');
      (block.details || []).forEach(function (line) {list.appendChild(el('li','',line));});
      details.appendChild(list);
    }
    if (block.change_preview && Array.isArray(block.change_preview.rows)) {
      var preview = el('div', 'dp-plan-change-preview');
      preview.setAttribute('aria-label', 'Предпросмотр изменений');
      var previewBody = preview;
      if (new URLSearchParams(window.location.search).get('ui_sdk') !== '0') {
        // SDK registers this custom element from the already pinned self-hosted bundle.
        // Native preview rows remain visible before/without the bundle.
        var section = document.createElement('ui-collapsible');
        section.className = 'dp-plan-change-collapsible';
        section.setAttribute('default-open', '');
        var trigger = document.createElement('ui-collapsible-trigger');
        var triggerButton = el('button', '', 'Изменения · было → станет');
        triggerButton.type = 'button';
        trigger.appendChild(triggerButton);
        var panel = document.createElement('ui-collapsible-panel');
        panel.className = 'dp-plan-change-panel';
        section.append(trigger, panel);
        preview.appendChild(section);
        previewBody = panel;
      }
      block.change_preview.rows.forEach(function (entry) {
        var row = el('div', 'dp-plan-change-row');
        row.appendChild(el('strong', 'dp-plan-change-label', String(entry.label || 'Поле')));
        row.appendChild(el('div', 'dp-plan-change-before', 'Было: ' + String(entry.before || '—')));
        row.appendChild(el('div', 'dp-plan-change-after', 'Станет: ' + String(entry.after || '—')));
        previewBody.appendChild(row);
      });
      details.appendChild(preview);
    }
    card.appendChild(details);
    if (block.state === 'pending') {
      var actions = el('div', 'dp-confirm-actions');
      var no = el('button', 'dp-btn ghost', block.editable ? 'Отменить задание' : block.cancel_label); no.type='button';
      var yes = el('button', 'dp-btn primary', block.confirm_label); yes.type='button';
      no.addEventListener('click',function(){answer(block,false,no,yes);});
      yes.addEventListener('click',function(){answer(block,true,no,yes);});
      actions.appendChild(yes);
      if (block.editable) renderCreationEditor(block,card,details,actions);
      actions.appendChild(no);
      card.appendChild(actions);
    } else {
      card.appendChild(el('span','dp-confirm-state',block.state === 'confirmed' ? 'Подтверждено' : 'Отменено'));
      if (recoverableConfirmation(block) && block.state === 'confirmed') {
        var check = el('button', 'dp-btn ghost', 'Проверить результат');
        check.type = 'button';
        check.addEventListener('click', async function () {
          if (busy) return;
          check.disabled = true;
          var topic = state.conversation_id;
          setBusy(true);
          try { await recoverConfirmation(block, topic); }
          catch (error) { notify(error.message); }
          finally { check.disabled = false; setBusy(false); }
        });
        card.appendChild(check);
      }
    }
    return card;
  }

  async function recoverConfirmation(block, topic) {
    var params = new URLSearchParams({confirmation_id:block.confirmation_id});
    var receipt = await read('/confirmation-receipt?' + params, {});
    if (!topic || state.conversation_id !== topic || receipt.conversation_id !== topic ||
        receipt.confirmation_id !== block.confirmation_id ||
        !['pending','confirmed','declined'].includes(receipt.decision) ||
        !Array.isArray(receipt.messages) || !receipt.messages.length) {
      throw new Error('Не удалось подтвердить карточку в текущей теме. Обновите страницу.');
    }
    feed.querySelectorAll('[data-confirmation-receipt]').forEach(function (old) {
      if (old.dataset.confirmationReceipt === block.confirmation_id) old.remove();
    });
    applyResult(receipt);
    if (receipt.decision === 'pending') {
      notify('Подтверждение пока не зарегистрировано. Проверьте карточку перед повторным подтверждением.');
    } else if (!receipt.result_saved) {
      var task = receipt.task_receipt;
      var base = api.replace(/\/dispatch\/?$/, '');
      if (receipt.decision === 'confirmed' && task &&
          /^[0-9a-f-]{36}$/i.test(task.task_id || '') &&
          [base + '/whiteboard/' + task.task_id, base + '/tasks/' + task.task_id].includes(task.href) &&
          ['queued','running','completed','failed','cancelled'].includes(task.status)) {
        notify('Найдено связанное задание. Проверьте его текущий статус; повторный запуск не выполнен.');
        var recovered = renderTask({task_id:task.task_id, title:'Сохранённое задание',
          status:task.status, href:task.href});
        recovered.dataset.confirmationReceipt = block.confirmation_id;
        feed.appendChild(recovered);
        syncConversationLayout();
        toBottom();
      } else {
        notify('Решение зарегистрировано, но результат пока не сохранён. Проверьте поручения. Не запускайте задание повторно.');
      }
    }
    return receipt.decision;
  }

  function answer(block, accept, no, yes) {
    var recoverable = recoverableConfirmation(block);
    if (recoverable && busy) return;
    var topic = state.conversation_id;
    if (recoverable) setBusy(true);
    no.disabled = yes.disabled = true;
    return post('/confirm', { confirmation_id: block.confirmation_id, accept: accept,
      via: 'button', revision: block.revision || 0 })
      .then(function (data) {
        if (state.conversation_id !== topic) return;
        try {
          // A replay contains the saved card, not proof of a new decision.
          // Reconcile recoverable operations through the read-only receipt.
          if (recoverable && data?.replayed === true) {
            throw new Error('Проверка сохранённого подтверждения');
          }
          if (recoverable && (!Array.isArray(data?.messages) || !data.messages.length)) {
            throw new Error('Ответ подтверждения неполный');
          }
          applyResult(data);
        } catch (error) {
          error.outcomeUnknown = true;
          throw error;
        }
        if (data?.replayed === true) return;
        if (root.classList.contains('sg-create-dispatch')) {
          root.dispatchEvent(new CustomEvent('sg:dispatcher:response',
            {detail:{source:'confirm',confirmed:accept}}));
        }
        if (!accept && root.classList.contains('sg-create-dispatch') &&
            block.editable && !input.value.trim()) {
          // A declined confirmation should not destroy the previous topic.
          input.value = block.editable.topic || '';
          grow();
        }
      })
      .catch(async function (error) {
        if (state.conversation_id !== topic) return;
        if (recoverable && error.outcomeUnknown) {
          try {
            await recoverConfirmation(block, topic);
            return;
          } catch (receiptError) {
            if (state.conversation_id !== topic) return;
            notify('Результат не подтверждён. Проверьте его перед повторной отправкой.');
            var actions = no.parentNode;
            if (actions && !actions.querySelector('.dp-confirm-receipt')) {
              var check = el('button', 'dp-btn ghost dp-confirm-receipt', 'Проверить результат');
              check.type = 'button';
              check.addEventListener('click', async function () {
                if (busy) return;
                check.disabled = true;
                setBusy(true);
                try { await recoverConfirmation(block, topic); }
                catch (failure) { notify(failure.message); }
                finally { check.disabled = false; setBusy(false); }
              });
              actions.appendChild(check);
            }
            return;
          }
        }
        no.disabled = yes.disabled = false;
        notify(error.message);
      }).finally(function () { if (recoverable) setBusy(false); });
  }

  function renderMessage(message) {
    var bubble = el('div', 'dp-msg ' + (message.role === 'user' ? 'user' : 'bot'));
    bubble.setAttribute('data-id', message.id);
    if (message.role === 'user') {
      bubble.appendChild(el('p', 'dp-text', message.text));
      return bubble;
    }
    var blocks = message.blocks || [];
    var progressPattern = /^Запустил (рисованное|простое|анимационное) видео\. Оно появится в ленте, когда будет готово\.$/;
    var shortProgress = voiceHoldEnabled && blocks.some(function (block) {
      return block.type === 'text' && progressPattern.test(block.text);
    }) && blocks.some(function (block) {
      return block.type === 'links' && block.items.some(function (item) { return item.label === 'Ход создания'; });
    });
    if (shortProgress) bubble.classList.add('dp-msg--progress');
    var materials = blocks.filter(function (block) { return block.type === 'material'; });
    function topic(text) {
      var value = friendlyTitle(text).replace(/^Готово:\s*/i, '')
        .replace(/^(?:Пост|Статья):\s*/i, '');
      return legacyVideoTitle(value).replace(/[.!\s]+$/, '').trim();
    }
    blocks.forEach(function (block) {
      if (block.type === 'text') {
        // Suppress only an exact redundant completion caption. Keep instructions,
        // warnings and any other text, including messages from saved conversations.
        var duplicate = voiceHoldEnabled && /^Готово:\s*/i.test(block.text) &&
          materials.some(function (item) {
            var raw = String(block.text).replace(/^Готово:\s*/i, '');
            return topic(block.text) === topic(item.title) ||
              (/\/whiteboard\/[0-9a-f-]{36}$/i.test(String(item.href || '')) && technicalVideoTitle(raw));
          });
        var started = progressPattern.exec(block.text);
        var progressLabel = started && started[1] === 'анимационное'
          ? 'Анимационное видео создаётся' : 'Простое видео создаётся';
        if (!duplicate) bubble.appendChild(el('p', 'dp-text', shortProgress && started ? progressLabel : voiceHoldEnabled ?
          String(block.text).replace(/^Запустил рисованное видео\./, 'Запустил простое видео.') : block.text));
      }
      else if (block.type === 'new_booking_contact') bubble.appendChild(renderNewBookingContact());
      else if (block.type === 'mail_drafts' || block.type === 'mail_campaign') bubble.appendChild(renderMailDrafts(block));
      else if (block.type === 'tool_form') bubble.appendChild(renderToolForm(block, message.id));
      else if (block.type === 'clarification') bubble.appendChild(renderClarification(block));
      else if (block.type === 'chips') bubble.appendChild(renderChips(block.items, sendChip));
      else if (block.type === 'links') {
        var items = voiceHoldEnabled ? block.items.filter(function (item) {
          return !materials.some(function (material) {
            return material.href === item.href && /^(Открыть|Открыть полностью)$/.test(item.label);
          });
        }) : block.items;
        if (items.length) bubble.appendChild(renderLinks(items));
      }
      else if (block.type === 'calendar') bubble.appendChild(renderCalendar(block));
      else if (block.type === 'chart') bubble.appendChild(renderChart(block));
      else if (block.type === 'metrics_summary') bubble.appendChild(renderMetricsSummary(block));
      else if (block.type === 'table') bubble.appendChild(renderTable(block));
      else if (block.type === 'resource_list') bubble.appendChild(renderResourceList(block));
      else if (block.type === 'workflow') bubble.appendChild(renderWorkflow(block));
      else if (block.type === 'task') bubble.appendChild(renderTask(block));
      else if (block.type === 'material') bubble.appendChild(renderMaterial(block));
      else if (block.type === 'confirm') bubble.appendChild(renderConfirm(block));
    });
    return bubble;
  }

  function markSupersededPost(message) {
    (message.blocks || []).forEach(function (block) {
      if (block.type !== 'material' || !block.revision_of) return;
      Array.from(feed.querySelectorAll('.dp-material')).forEach(function (old) {
        if (old.dataset.artifactId !== block.revision_of) return;
        old.classList.add('dp-material--superseded');
        var status = old.querySelector('.dp-material-status');
        if (status) status.textContent = 'Есть новая версия';
        var oldEdit = old.querySelector('.dp-post-actions');
        if (oldEdit) oldEdit.remove();
        // Do not leave a live "Утвердить" chip for a rejected draft.
        var bubble = old.closest('.dp-msg');
        if (bubble) Array.from(bubble.querySelectorAll('.dp-chip')).forEach(function (button) {
          if (button.dataset.capability !== 'approve_material' ||
              button.dataset.materialId !== block.revision_of) return;
          button.disabled = true;
          button.title = 'Эта версия устарела. Утвердите новую версию ниже.';
          button.textContent = 'Есть новая версия';
        });
      });
    });
  }

  function reconcileTaskResult(message) {
    var result = message.task_result;
    if (!result || !result.task_id ||
        (result.status !== 'completed' && result.status !== 'failed')) return;
    var id = String(result.task_id);
    var seq = Number(message.seq);
    var previous = taskResults[id];
    if (previous && Number.isFinite(seq) && seq < previous.seq) return;
    taskResults[id] = { status: result.status, seq: Number.isFinite(seq) ? seq : 0 };
    Array.from(feed.querySelectorAll('[data-sg-resource-widget="task"]')).forEach(function (card) {
      if (card.dataset.taskId !== id) return;
      var status = card.querySelector('.dp-task-status');
      if (status) status.textContent = statusWord(result.status);
      var description = card.querySelector('.sg-resource-description');
      if (description) description.textContent = 'Последний результат: ' + statusWord(result.status) + '.';
    });
  }

  function rememberSubmittedForm(message) {
    if (message.role !== 'user' || !message.submitted_form_id) return;
    submittedForms[message.submitted_form_id] = true;
    var source = Array.from(feed.children).find(function (node) {
      return node.getAttribute('data-id') === message.submitted_form_id;
    });
    if (!source) return;
    source.querySelectorAll('.dp-tool-form input, .dp-tool-form textarea, .dp-tool-form select, .dp-tool-form button').forEach(function (control) {
      control.disabled = true;
      if (control.tagName === 'BUTTON') control.textContent = 'Форма отправлена';
    });
  }

  function upsert(message) {
    rememberSubmittedForm(message);
    var node = renderMessage(message);
    var existing = feed.querySelector('[data-id="' + message.id + '"]');
    if (Number.isInteger(message.seq)) node.setAttribute('data-seq', String(message.seq));
    if (existing) {
      feed.replaceChild(node, existing);
      markSupersededPost(message);
      reconcileTaskResult(message);
      return;
    }
    if (hydrated && voiceHoldEnabled) node.classList.add('dp-enter');
    // Requests and update polling can finish out of order. Keep the
    // conversation oldest -> newest, with the newest next to the composer.
    var following = Array.from(feed.children).find(function (child) {
      var seq = Number(child.getAttribute('data-seq'));
      return child.hasAttribute('data-seq') && Number.isInteger(message.seq) && seq > message.seq;
    });
    if (following) feed.insertBefore(node, following);
    else feed.appendChild(node);
    markSupersededPost(message);
    reconcileTaskResult(message);
  }

  function renderHints() {
    chipsBox.textContent = '';
    var row = renderChips(state.hints || [], sendChip);
    if (state.booking_ready && !root.classList.contains('sg-create-dispatch')) {
      var booking = el('button','dp-chip dp-booking-entry','Записать клиента');
      booking.type = 'button';
      booking.addEventListener('click',function () {
        if (busy) return;
        if (!input.value.trim()) input.value = 'Найди клиента ';
        grow(); input.focus();
        input.setSelectionRange(input.value.length,input.value.length);
      });
      row.prepend(booking);
    }
    if (row.children.length) chipsBox.appendChild(row);
  }

  function toBottom() { feed.scrollTop = feed.scrollHeight; }
  function syncConversationLayout() {
    var hasMessages = feed.children.length > 0;
    root.classList.toggle('has-feed', hasMessages);
    // v4's empty-home CSS centers the welcome hero. It must be disabled as
    // soon as a conversation begins, otherwise an empty stripe persists.
    if (document.body.getAttribute('data-growth-design') === 'v4' &&
        document.body.classList.contains('home-page') && !root.classList.contains('sg-create-dispatch')) {
      document.body.classList.toggle('home-empty', !hasMessages);
    }
  }

  function setBusy(value) {
    busy = value;
    sendButton.disabled = value;
    root.classList.toggle('busy', value);
    var pending = feed.querySelector('.dp-typing');
    if (value && !pending) {
      var dots = el('div', 'dp-msg bot dp-typing',
        root.classList.contains('sg-create-dispatch')
          ? (['whiteboard','motion_lite'].includes(root.getAttribute('data-create-format')) ? 'Подготавливаю видео…' : 'Готовлю параметры задания…')
          : 'Думаю…');
      dots.setAttribute('role', 'status');
      feed.appendChild(dots);
    }
    if (!value && pending) pending.remove();
    if (root.classList.contains('sg-create-dispatch')) syncConversationLayout();
    if (!value && voiceDispatchPending) {
      voiceDispatchPending = false;
      hideLive();
      setVoiceState('idle');
    }
    toBottom();
  }

  function notify(text) {
    var note = el('div', 'dp-msg bot dp-error', text);
    if (root.classList.contains('sg-create-dispatch')) {
      Array.from(feed.querySelectorAll('.dp-error')).forEach(function (old) { old.remove(); });
    }
    feed.appendChild(note);
    syncConversationLayout();
    toBottom();
    if (root.classList.contains('sg-create-dispatch')) {
      root.dispatchEvent(new CustomEvent('sg:dispatcher:response',
        {detail:{source:'error'}}));
    }
  }

  function applyResult(data) {
    if (root.classList.contains('sg-create-dispatch')) {
      (data.messages || []).forEach(rememberSubmittedForm);
      // Keep only the current assistant response, not the conversation log.
      var assistantMessages = (data.messages || []).filter(function (message) {
        return message.role === 'assistant';
      });
      var latest = assistantMessages[assistantMessages.length - 1];
      if (latest && (latest.intent === 'edit_card' || latest.intent === 'edit_form')) {
        latest = assistantMessages.find(function (message) {
          return (message.blocks || []).some(function (block) { return block.type === 'confirm' || block.type === 'tool_form'; });
        }) || latest;
      }
      if (latest) {
        Array.from(feed.children).forEach(function (child) {
          if (!child.classList.contains('dp-typing')) child.remove();
        });
        upsert(latest);
      }
    } else (data.messages || []).forEach(upsert);
    if (data.hints) { state.hints = data.hints; renderHints(); }
    syncConversationLayout();
    toBottom();
  }

  // ---- sending ----------------------------------------------------------------------------

  // Home and Create share one account/company journal. The unresolved
  // marker retains the original topic even if another tab starts a new one.
  function dispatcherJournal() {
    if (!state.storage_scope) throw new Error('Не удалось определить аккаунт. Обновите страницу.');
    return window.ServGoNetwork.operationJournal('dispatcher:' + state.storage_scope + ':' + api);
  }
  async function messageScope() {
    if (!state.conversation_id || !state.storage_scope) {
      // Create intentionally does not hydrate the conversation feed at boot.
      // Obtain only the authorized topic ID before the first write.
      var binding = await read('/operation-scope', {});
      if (!binding?.conversation_id || !binding.storage_scope) throw new Error('Не удалось определить текущую тему. Отправка не начата.');
      if ((state.storage_scope && state.storage_scope !== binding.storage_scope) ||
          (state.conversation_id && state.conversation_id !== binding.conversation_id)) {
        var changed = new Error('Аккаунт или разговор изменился. Обновите страницу.');
        changed.code = 'conversation_changed';
        throw changed;
      }
      state.conversation_id = binding.conversation_id;
      state.storage_scope = binding.storage_scope;
    }
    return 'send';
  }
  async function reconcileMessage(journal, scope, conversationId) {
    var pending = journal.read(scope);
    if (!pending) return false;
    var previousTopic = pending.context || conversationId;
    var params = new URLSearchParams({conversation_id:previousTopic, client_key:pending.key});
    var receipt = await read('/operation-receipt?' + params, {});
    if (state.conversation_id !== conversationId) return false;
    if (!receipt.accepted || !(receipt.messages || []).some(function (message) { return message.role === 'assistant'; })) return false;
    // Never insert a response from a closed topic into a new topic.
    if (previousTopic === conversationId) applyResult(receipt);
    await journal.finish(scope, pending.key);
    notify(previousTopic === conversationId ?
      'Предыдущая команда найдена. Новый запрос не отправлен.' :
      'Предыдущая команда найдена в другой теме. Новый запрос не отправлен.');
    return true;
  }
  async function canStartNewTopic(journal, conversationId) {
    var pending = journal.read('send');
    if (!pending) return true;
    // A recovered result stays visible; never start new work automatically.
    if (await reconcileMessage(journal, 'send', conversationId)) return false;
    var current = journal.read('send');
    if (state.conversation_id !== conversationId || !current ||
        current.key !== pending.key || current.context !== pending.context ||
        !pending.context) {
      notify('Состояние команды изменилось. Проверьте его ещё раз.');
      return false;
    }
    if (!window.confirm('Проверить и закрыть старую тему, только если сервер не принял предыдущую команду? Принятая команда не будет повторена или отменена.')) return false;
    // A negative read-only receipt is insufficient. The server must fence
    // the exact original topic against late bound POSTs before key removal.
    var params = new URLSearchParams({conversation_id:pending.context, client_key:pending.key});
    var result = await post('/operation-release?' + params, {}, 55000);
    if (!result || result.released !== true || result.conversation_id !== pending.context) {
      notify('Предыдущая команда уже принята или её результат не подтверждён. Проверьте поручения; не запускайте её повторно.');
      return false;
    }
    await journal.finish('send', pending.key);
    if (state.conversation_id !== conversationId || journal.read('send')) {
      notify('Состояние темы изменилось. Обновите страницу для проверки.');
      return false;
    }
    return true;
  }
  function send(body, echo, voiceRequest, onSettled) {
    if (busy) return false;
    if (updatesBlocked) {
      notify('Разговор изменился в другой вкладке. Обновите страницу или начните новую тему.');
      return false;
    }
    cancelUpdates();
    var createPage = root.classList.contains('sg-create-dispatch');
    var journal, scope, conversationId, key, echoNode = null, previousCreateNodes = null;
    var acknowledged = false;
    // Lock before hashing or resolving scope: double taps cannot start writes.
    setBusy(true);
    function restoreCreateDraft() {
      if (!previousCreateNodes) return;
      previousCreateNodes.forEach(function (node) { feed.appendChild(node); });
      previousCreateNodes = null;
      syncConversationLayout();
    }
    (async function () {
      scope = await messageScope();
      journal = dispatcherJournal();
      conversationId = state.conversation_id;
      var payload = Object.assign({}, body);
      delete payload.client_key;
      payload.conversation_id = conversationId;
      key = await journal.begin(scope, payload, function () { return body.client_key || newKey(); }, conversationId);
      if (updatesBlocked || state.conversation_id !== conversationId) {
        var changed = new Error('Разговор изменился. Обновите страницу.');
        changed.outcomeUnknown = true;
        throw changed;
      }
      body.client_key = key;
      if (createPage) root.dispatchEvent(new CustomEvent('sg:dispatcher:outgoing'));
      previousCreateNodes = createPage ? Array.from(feed.children).filter(node => !node.classList.contains('dp-typing')) : null;
      if (previousCreateNodes) {
        feed.replaceChildren();
        setBusy(true);
      }
      if (echo && !createPage) {
        echoNode = renderMessage({id:'local-' + key, role:'user', text:echo});
        feed.appendChild(echoNode);
        syncConversationLayout();
      }
      var data = await post('/messages', Object.assign({}, body, {conversation_id:conversationId}), 55000);
      if (echoNode) echoNode.remove();
      if (!(data?.messages || []).some(function (message) { return message.role === 'assistant'; })) {
        var unknown = new Error('Ответ ещё не получен. Повторите запрос с теми же параметрами.');
        unknown.outcomeUnknown = true;
        throw unknown;
      }
      try { applyResult(data); }
      catch (error) { error.outcomeUnknown = true; throw error; }
      await journal.finish(scope, key);
      acknowledged = true;
      if (body.creation?.direct_video_launch &&
          (data.messages || []).some(function (message) { return message.role === 'assistant' && message.video_launch_accepted === true; })) {
        root.dispatchEvent(new CustomEvent('sg:create:video-submitted', {detail:body.creation.video}));
      }
      if (createPage) root.dispatchEvent(new CustomEvent('sg:dispatcher:response',
        {detail:{source:'create',hasConfirmation:Array.from(feed.querySelectorAll('.dp-confirm'))
          .some(card=>card.querySelector('.dp-confirm-actions'))}}));
      if (onSettled) onSettled(true);
      if (voiceRequest) showNote('');
    })().catch(async function (error) {
      if (acknowledged) { notify(error.message); return; }
      if (journal && scope && key) await journal.finish(scope, key, error);
      if (echoNode) echoNode.remove();
      restoreCreateDraft();
      if (onSettled) onSettled(false);
      if (error.code === 'conversation_changed') updatesBlocked = true;
      var reconciled = false;
      if ((error.pendingOperation || error.code === 'operation_key_conflict') && journal && scope) {
        try { reconciled = await reconcileMessage(journal, scope, conversationId); }
        catch (receiptError) {
          if (receiptError.code === 'conversation_changed') updatesBlocked = true;
          notify('Не удалось проверить прошлую команду. Ключ сохранён.');
        }
      }
      if (!reconciled) notify(error.message);
      if (voiceRequest && reconciled) {
        // Preserve the unsent transcript as a draft, not as a retry button
        // carrying the old operation key. Review before explicit submission.
        var unsent = echo || body.text || '';
        if (unsent && input.value.trim() !== unsent) {
          input.value = unsent + (input.value.trim() ? '\n' + input.value : '');
          grow();
        }
        showNote('Предыдущая команда найдена. Новая не отправлена. Проверьте текст команды.', true);
      } else if (voiceRequest) {
        var retry = el('button', 'dp-voice-undo', 'Отправить ещё раз');
        retry.type = 'button';
        retry.addEventListener('click', function () {
          if (busy) return;
          showNote('');
          voiceDispatchPending = true;
          setVoiceState('sending');
          showLive('Повторно передаю команду…', '', true);
          send(body, echo, true);
        });
        showNote('Голосовая команда сохранена, отправка не удалась.', true, retry);
      } else if (body.mode === 'text') {
        var restored = createPage && echo ? echo : body.text;
        if (input.value.trim() !== restored) input.value = restored + (input.value.trim() ? '\n' + input.value : '');
        grow();
      }
    }).finally(function () { setBusy(false); });
    return true;
  }

  function sendChip(chip, clientKey, onSettled) {
    return send({ mode: 'chip', client_key: clientKey,
      chip: { label: chip.label, capability: chip.capability, params: chip.params || {} } }, chip.label,
      false, onSettled);
  }

  function isExplicitInstruction(text) {
    // A user command must override an old selected Create card. Bare questions
    // such as "Зачем мне CRM?" are valid post topics, not dispatcher questions.
    return /^(?:пожалуйста\s+)?(?:сделай|создай|напиши|подготовь|сгенерируй|нарисуй|оформи|составь|покажи|найди|открой|расскажи|объясни|проверь|посмотри|опубликуй|размести|удали|отмени|запусти|перейди|не\s+(?:создавай|делай|публикуй))(?=$|[^\p{L}\p{N}])/iu.test(text);
  }

  function createCommand(text) {
    if (!root.classList.contains('sg-create-dispatch')) return text;
    if (isExplicitInstruction(text)) return text;
    // Explicitly spoken/written format always wins over an older format chip.
    // A selected chip is only a fallback for a bare subject like "про волосы".
    if (/(?:^|[^\p{L}\p{N}])(?:сторис|истори(?:и|й|ю|я|ями|ях)|пост(?:ы|а|у|е|ом|ов|ам|ами|ах)?|видеосценари\p{L}*|сценари\p{L}*|видео|видеоролик\p{L}*|ролик\p{L}*|анимаци\p{L}*|изображени\p{L}*|картин\p{L}*|стать(?:я|ю|и|е|ей|ёй|ями|ях)|пакет)(?=$|[^\p{L}\p{N}])/iu.test(text)) return text;
    var format = root.getAttribute('data-create-format');
    var lead = ({
      post: 'Подготовь пост по следующей задаче: ',
      story: 'Создай Stories по следующей задаче: ',
      static_image: 'Подготовь изображение по следующей задаче: ',
      short_video: 'Подготовь видеосценарий по следующей задаче: ',
      whiteboard: 'Создай простое рисованное анимированное видео по следующей задаче: ',
      motion_lite: 'Создай анимационное видео по следующей задаче: ',
      package: 'Подготовь полный контент-пакет по следующей задаче: '
    })[format];
    if (!lead) return text;
    if (format === 'story') {
      var count = document.getElementById('sg-create-count');
      if (count && count.value) {
        lead = 'Создай ' + count.value + ' сторис по следующей задаче: ';
      }
    }
    return lead + text;
  }

  function creationHints() {
    if (!root.classList.contains('sg-create-dispatch')) return null;
    var chosen=root.getAttribute('data-create-format');
    var selected=/^(post|story|short_video|static_image|whiteboard|motion_lite|package)$/.test(chosen||'') ? chosen : null;
    var platform=document.getElementById('sg-create-platform');
    var count=document.getElementById('sg-create-count');
    var audience=document.getElementById('sg-create-audience');
    var brief=document.getElementById('sg-create-brief');
    var imageModel=document.getElementById('sg-create-image-model');
    var vkImageModel=document.getElementById('sg-create-vk-model-choice');
    var vkRatio=document.getElementById('sg-create-vk-image-ratio');
    var aspect=document.getElementById('sg-create-aspect');
    function videoField(id, fallback) {
      var field=document.getElementById('sg-create-video-'+id);
      return field ? field.value.trim() : fallback;
    }
    var a=audience ? audience.value.trim() : '';
    var b=brief ? brief.value.trim() : '';
    if (!selected && !a && !b) return null;
    return {
      format:selected,
      ...((selected==='whiteboard'||selected==='motion_lite') ? {video:{
        length:videoField('length','30'),
        profile:videoField('profile','gemini_ru'),
        image_model:videoField('image','gemini-3.1-flash-image'),
        visual_review:videoField('review','off')==='once',
        science_mode:document.getElementById('sg-create-video-science')?.checked ? 'scientific' : 'general',
        max_api_calls:['auto','robust'].includes(videoField('budget','auto')) ? null : Number(videoField('budget','auto')),
        recovery_budget:videoField('budget','auto')==='robust',
        cta_position:videoField('cta-position','end'),
        logo_position:videoField('logo-position','off'),
        call_to_action:videoField('cta-position','end')==='off' ? null : videoField('cta','') || null,
        source_script:videoField('script',''),
        background_notes:videoField('notes',''),
        reference_materials:videoField('references','')
      }} : {}),
      platform:selected && selected!=='package' && (selected!=='whiteboard'&&selected!=='motion_lite') && platform ? platform.value : null,
      frame_count:selected==='story' && count && count.value ? Number(count.value) : null,
      audience:(selected==='whiteboard'||selected==='motion_lite') ? null : a || null,
      editorial_brief:(selected==='whiteboard'||selected==='motion_lite') ? null : b || null,
      image_model:selected==='story'||selected==='static_image'
        ? (imageModel && imageModel.value || 'auto')
        : selected==='post' && platform && platform.value==='vk'
        ? (vkImageModel && vkImageModel.value || 'none') : null,
      aspect_ratio:selected==='story' ? '9:16'
        : selected==='static_image' && aspect && aspect.value ? aspect.value
        : selected==='post' && platform && platform.value==='vk'
        ? (vkRatio && vkRatio.value || '4:5') : null
    };
  }

  function creationRequest(text, explicitSubmit=false) {
    var hints = creationHints();
    if (hints && hints.format) {
      // Create is a form, not a free-form command box. Once a material type is
      // chosen, all text (including a topic starting with "Создай") is its
      // subject. General dispatcher commands belong in the separate AI chat.
      var min = (hints.format === 'whiteboard' || hints.format === 'motion_lite') ? 8 : 3;
      var length = Array.from(text).length;
      if (length < min) {
        return {validation_error:'Уточните тему: для этого материала нужно не менее '
          + min + ' символов.'};
      }
      if (length > 300) {
        return {validation_error:(hints.format === 'whiteboard' || hints.format === 'motion_lite')
          ? 'Сократите тему видео до 300 символов. Подробные настройки доступны в разделе «Видео».'
          : 'Сократите тему до 300 символов. Подробности можно указать в дополнительных требованиях.'};
      }
      if (hints.video?.call_to_action && Array.from(hints.video.call_to_action).length < 6) {
        return {validation_error:'Призыв должен содержать не менее 6 символов. Измените его в настройке «Призыв».'};
      }
      hints.topic = text;
      if (explicitSubmit && (hints.format==='whiteboard'||hints.format==='motion_lite')) {
        hints.direct_video_launch = true;
      }
      return {text:text, creation:hints};
    }
    return {text:createCommand(text), creation:hints};
  }

  function markCreateTopicInvalid(invalid) {
    if (!root.classList.contains('sg-create-dispatch')) return;
    input.setAttribute('aria-invalid', invalid ? 'true' : 'false');
    var describedBy=['sg-create-context'];
    if(document.getElementById('sg-create-voice-hint'))
      describedBy.push('sg-create-voice-hint');
    if(invalid)describedBy.push('dp-voice-note');
    input.setAttribute('aria-describedby', describedBy.join(' '));
  }
  function createVoicePending() {
    return root.classList.contains('sg-create-dispatch') && (voiceWorking || recorder || micOpening || activeHold);
  }
  function sendText() {
    if (createVoicePending()) return;
    var text = input.value.trim();
    if (!text || busy) return;
    var request = creationRequest(text,true);
    if (request.validation_error) {
      markCreateTopicInvalid(true);
      showNote(request.validation_error, true);
      input.focus();
      return; // Keep the original editable draft in the composer.
    }
    markCreateTopicInvalid(false);
    showNote('');
    input.value = '';
    grow();
    if (!send(Object.assign({mode:'text'}, request), text)) {
      input.value = text;
      grow();
    }
  }

  function grow() {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 160) + 'px';
  }

  form.addEventListener('submit', function (event) { event.preventDefault(); sendText(); });
  input.addEventListener('input', function () {
    grow();
    if (root.classList.contains('sg-create-dispatch') &&
        input.getAttribute('aria-invalid') === 'true') {
      markCreateTopicInvalid(false);
      showNote('');
    }
  });
  input.addEventListener('keydown', function (event) {
    if (event.key === 'Enter' && !event.shiftKey) {
      if (root.classList.contains('sg-create-dispatch') &&
          ['whiteboard','motion_lite'].includes(root.getAttribute('data-create-format'))) return;
      // Safari may report the IME confirmation Enter after compositionend.
      // keyCode 229 complements isComposing so unfinished text is not submitted.
      event.preventDefault();
      if (event.isComposing || event.keyCode === 229) return;
      sendText();
    }
  });
  newButton.addEventListener('click', function () {
    if (busy || createVoicePending()) return;
    cancelUpdates();
    // Start a new conversation without opening the Android keyboard.
    if (voiceHoldEnabled) input.blur();
    // A new conversation and a paid submit must not race each other.
    var createPage = root.classList.contains('sg-create-dispatch');
    busy = true;
    sendButton.disabled = true;
    newButton.disabled = true;
    (async function () {
      // Home and Create must retain an unresolved operation across topic
      // changes. Only a verified receipt can release its journal marker.
      await messageScope();
      var journal = dispatcherJournal();
      if (!(await canStartNewTopic(journal, state.conversation_id))) return;
      var data = await post('/new', {});
      if (!data?.conversation_id) {
        var unknown = new Error('Создание темы не подтверждено. Обновите страницу.');
        unknown.outcomeUnknown = true;
        throw unknown;
      }
      feed.textContent = ''; submittedForms = Object.create(null); syncConversationLayout();
      state.conversation_id = data.conversation_id || null;
      resultCursor = 0; updatesBlocked = false;
      if (createPage) root.dispatchEvent(new CustomEvent('sg:create:new-topic'));
      state.hints = data.hints || []; renderHints();
      if (voiceHoldEnabled || createPage) {
        input.value = '';
        grow();
        showNote('');
      }
      if (voiceHoldEnabled) input.blur();
      else input.focus();
    })().catch(function (error) {
      if (error.outcomeUnknown) {
        updatesBlocked = true;
        notify('Создание темы не подтверждено. Обновите страницу, чтобы восстановить актуальный разговор.');
      } else notify(error.message);
    }).finally(function () {
      busy = false;
      sendButton.disabled = false;
      newButton.disabled = false;
    });
  });

  // The classic Studio mic remains click-to-record; v4 uses the entire composer as hold-to-talk.

  var micButton = document.getElementById('dp-mic');
  var voiceNote = document.getElementById('dp-voice-note');
  var voiceUrl = root.getAttribute('data-voice-url');
  var voiceHoldEnabled = form.classList.contains('command-bar');
  var voiceDispatchPending = false, discardRecording = false, activeHold = null, holdTimer = null;
  // Recognise a hold quickly, but leave short taps free for keyboard editing.
  var VOICE_HOLD_START_MS = 120;
  var previewUrl = root.getAttribute('data-voice-preview-url');
  var voiceHitbox = document.getElementById('dp-voice-hitbox');
  var modeMicButton = document.getElementById('dp-mode-mic');
  var typingPlaceholder = 'Введите команду…';
  var voiceOverlay = document.getElementById('dp-voice-overlay');
  // A fixed layer inside the animated home section is clipped to its
  // transformed ancestor on Android. Portal it to <body> instead.
  if (voiceHoldEnabled && voiceOverlay) document.body.appendChild(voiceOverlay);
  var voiceOverlayText = document.getElementById('dp-voice-overlay-text');
  var voiceStatus = document.getElementById('dp-voice-status');
  var overlayExitTimer = null;
  var liveBox = document.getElementById('dp-live');
  var liveLabel = document.getElementById('dp-live-label');
  var liveText = document.getElementById('dp-live-text');
  var previewTimer = null, previewAbort = null, previewOff = false, lastLive = '', recordingId = 0;
  var voiceProject = root.getAttribute('data-voice-project') || '';
  var voiceMax = parseInt(root.getAttribute('data-voice-max'), 10) || 300;
  var defaultPlaceholder = input.getAttribute('placeholder');
  function restingPlaceholder(typing) {
    // Create owns format-specific copy; the shared recorder must not restore
    // the initial post placeholder after focus, blur or transcription.
    if (root.classList.contains('sg-create-dispatch') && input.dataset.createTopicPlaceholder) {
      return input.dataset.createTopicPlaceholder;
    }
    return typing ? typingPlaceholder : defaultPlaceholder;
  }
  var recorder = null, recordStream = null, recordChunks = [], recordStarted = 0, recordTimer = null;
  var voiceWorking = false, micOpening = false;
  var recordingCreateFormat = null;
  var lastInsert = null;

  function mimeCandidate() {
    var list = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
    for (var i = 0; i < list.length; i++) {
      if (MediaRecorder.isTypeSupported && MediaRecorder.isTypeSupported(list[i])) return list[i];
    }
    return '';
  }

  function extensionFor(type) {
    if (type.indexOf('mp4') >= 0) return 'm4a';
    if (type.indexOf('ogg') >= 0) return 'ogg';
    return 'webm';
  }

  var voiceNoteTimer = null;
  function showNote(text, bad, undo, lifetime) {
    if (voiceNoteTimer !== null) { clearTimeout(voiceNoteTimer); voiceNoteTimer = null; }
    voiceNote.textContent = '';
    voiceNote.classList.toggle('bad', !!bad);
    if (!text) { voiceNote.hidden = true; return; }
    voiceNote.appendChild(el('span', '', text));
    if (undo) voiceNote.appendChild(undo);
    voiceNote.hidden = false;
    // Never auto-dismiss a real error or an actionable retry/undo control.
    if (lifetime && !bad && !undo) {
      voiceNoteTimer = setTimeout(function () { voiceNoteTimer = null; showNote(''); }, lifetime);
    }
  }

  function showPermissionRetryHint(granted) {
    var create = root.classList.contains('sg-create-dispatch');
    showNote(create
      ? (granted ? 'Микрофон готов. Удерживайте поле ещё раз.' : 'После разрешения микрофона удерживайте поле ещё раз.')
      : 'После разрешения микрофона удерживайте строку ещё раз.',
      false, null, create ? 5000 : 0);
  }

  function clock(seconds) {
    var m = Math.floor(seconds / 60), s = seconds % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function recentLines() {
    var lines = [];
    var nodes = feed.querySelectorAll('.dp-msg:not(.dp-typing):not(.dp-error)');
    for (var i = Math.max(0, nodes.length - 3); i < nodes.length; i++) {
      var parts = nodes[i].querySelectorAll('.dp-text');
      var text = Array.prototype.map.call(parts, function (p) { return p.textContent; }).join(' ').trim();
      if (text) lines.push(text);
    }
    return lines;
  }

  function setVoiceState(mode) {
    var recording = mode === 'recording';
    if (micButton) {
      micButton.classList.toggle('recording', recording);
      micButton.setAttribute('aria-pressed', recording ? 'true' : 'false');
      micButton.setAttribute('aria-label', recording ? 'Закончить запись' : 'Надиктовать голосом');
      micButton.disabled = mode === 'processing' || mode === 'sending';
    }
    if (voiceHoldEnabled) {
      var entering = mode === 'connecting' || recording;
      form.classList.toggle('voice-recording', recording);
      form.classList.toggle('voice-processing', mode === 'processing');
      form.classList.toggle('voice-sending', mode === 'sending');
      root.classList.toggle('voice-connecting', mode === 'connecting');
      root.classList.toggle('voice-recording', recording);
      root.classList.toggle('voice-processing', mode === 'processing' || mode === 'sending');
      // VoiceGlow owns transitions and uses the same stream as MediaRecorder.
      if (window.VoiceGlow) {
        if (mode === 'connecting') window.VoiceGlow.connecting();
        else if (mode === 'processing') window.VoiceGlow.recognize();
        else if (mode === 'sending' || mode === 'idle') window.VoiceGlow.hide();
      }
      if (voiceStatus) {
        voiceStatus.hidden = mode !== 'processing' && mode !== 'sending';
        voiceStatus.textContent = mode === 'processing' ? 'Распознаю и редактирую запись…'
          : mode === 'sending' ? 'Обрабатываю команду…' : '';
      }
      input.readOnly = mode !== 'idle';
      form.setAttribute('aria-busy', mode === 'processing' || mode === 'sending' ? 'true' : 'false');
      sendButton.disabled = busy || mode !== 'idle';
      input.setAttribute('placeholder',
        restingPlaceholder(form.classList.contains('voice-text-editing')));
    } else {
      var message = mode === 'processing' ? 'Распознаю…'
        : mode === 'recording' ? 'Говорите…' : restingPlaceholder(false);
      input.setAttribute('placeholder', message);
    }
  }

  function releaseStream() {
    window.ServGoTinyASR.stop();
    if (recordTimer) { clearInterval(recordTimer); recordTimer = null; }
    if (recordStream) { recordStream.getTracks().forEach(function (t) { t.stop(); }); recordStream = null; }
  }

  // ---- live view: while the person speaks, the words recognised so far appear in a box above the line ----

  function showLive(label, text, working) {
    liveBox.hidden = false;
    liveBox.classList.toggle('working', !!working);
    liveLabel.textContent = label;
    liveText.textContent = text || '';
    liveBox.scrollTop = liveBox.scrollHeight;
  }

  function hideLive() { liveBox.hidden = true; liveText.textContent = ''; lastLive = ''; }

  function stopPreview() {
    if (previewTimer) { clearTimeout(previewTimer); previewTimer = null; }
    if (previewAbort) { previewAbort.abort(); previewAbort = null; }
  }

  function schedulePreview(delay, id) {
    if (previewOff || !previewUrl) return;
    previewTimer = setTimeout(function () { runPreview(id); }, delay);
  }

  // Each request carries the whole recording so far (the next one starts only after the last answered),
  // so every answer replaces the previous text and the words never jump around between pieces.
  function runPreview(id) {
    previewTimer = null;
    if (id !== recordingId || !recorder || recorder.state === 'inactive') return;
    if (!recordChunks.length) { schedulePreview(1000, id); return; }
    var type = recorder.mimeType || 'audio/webm';
    var form = new FormData();
    form.append('audio', new Blob(recordChunks, { type: type }), 'preview.' + extensionFor(type));
    form.append('duration_ms', String(Date.now() - recordStarted));
    if (voiceProject) form.append('project', voiceProject);
    var controller = new AbortController();
    previewAbort = controller;
    window.ServGoTinyASR.preview(form, { method: 'POST', headers: { 'Accept': 'application/json' },
                        body: form, signal: controller.signal, timeoutMs: 15000 })
      .then(function (data) {
        if (id !== recordingId || !recorder) return;
        if (data && data.text) { lastLive = data.text; showLive('Слушаю…', data.text, false); }
      })
      .catch(function (error) { if (error.status === 503) previewOff = true; })
      .then(function () {
        if (previewAbort === controller) previewAbort = null;
        if (id === recordingId && recorder && recorder.state !== 'inactive') schedulePreview(1500, id);
      });
  }

  function startRecording() {
    if (voiceWorking || recorder || micOpening || busy || (voiceHoldEnabled && !activeHold)) return;
    var intent = activeHold;
    recordingCreateFormat = root.classList.contains('sg-create-dispatch')
      ? root.getAttribute('data-create-format') : null;
    discardRecording = false;
    showNote('');
    if (voiceHoldEnabled) input.blur(); // close the keyboard before showing the recording glow
    micOpening = true;
    // Start opening the device before updating the UI: do not make browser
    // microphone acquisition wait for layout, glow or live-caption work.
    var microphoneRequest;
    try { microphoneRequest = navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (error) { microphoneRequest = Promise.reject(error); }
    if (voiceHoldEnabled) {
      setVoiceState('connecting');
      showLive('Подключаю микрофон…', '', true);
    }
    microphoneRequest.then(function (stream) {
      micOpening = false;
      if (voiceHoldEnabled && (!intent || intent !== activeHold || intent.cancelled)) {
        stream.getTracks().forEach(function (track) { track.stop(); });
        hideLive();
        setVoiceState('idle');
        // A slow system permission dialog may outlast the first hint.
        // Re-show it only after an intentional release, never after cancellation.
        if (intent && intent.retryPermission && root.classList.contains('sg-create-dispatch')) {
          showPermissionRetryHint(true);
        }
        return;
      }
      recordStream = stream;
      var type = mimeCandidate();
      try { recorder = type ? new MediaRecorder(stream, { mimeType: type }) : new MediaRecorder(stream); }
      catch (error) { releaseStream(); hideLive(); setVoiceState('idle'); showNote('Этот браузер не умеет записывать звук.', true); return; }
      recordChunks = [];
      recorder.addEventListener('dataavailable', function (event) { if (event.data && event.data.size) recordChunks.push(event.data); });
      recorder.addEventListener('stop', onRecorded);
      try { recorder.start(1000); }
      catch (error) { recorder = null; releaseStream(); hideLive(); setVoiceState('idle'); showNote('Не получилось включить запись.', true); return; }
      recordStarted = Date.now();
      if (intent && typeof intent.pressedAt === 'number') {
        try { performance.measure('servgo:voice-startup', { start: intent.pressedAt, end: performance.now() }); }
        catch (ignored) {}
      }
      if (voiceHoldEnabled && window.VoiceGlow) window.VoiceGlow.start(stream);
      window.ServGoTinyASR.start(stream, voiceHoldEnabled ? window.VoiceGlow?.audioContext?.() : null);
      recordingId += 1; lastLive = '';
      showLive(voiceHoldEnabled ? (['whiteboard','motion_lite'].includes(recordingCreateFormat)
        ? 'Говорите · отпустите, чтобы добавить тему' : 'Говорите · отпустите, чтобы отправить') : 'Слушаю…', '', false);
      schedulePreview(2500, recordingId);
      setVoiceState('recording');
      var tick = function () {
        var seconds = Math.floor((Date.now() - recordStarted) / 1000);
        input.setAttribute('placeholder', 'Идёт запись ' + clock(seconds));
        if (seconds >= voiceMax) stopRecording();
      };
      tick();
      recordTimer = setInterval(tick, 250);
    }).catch(function (error) {
      micOpening = false;
      releaseStream();
      hideLive();
      setVoiceState('idle');
      var denied = error && (error.name === 'NotAllowedError' || error.name === 'SecurityError');
      showNote(denied ? 'Нет доступа к микрофону. Разрешите его для этого сайта в настройках браузера.'
                      : 'Микрофон не найден или занят другим приложением.', true);
    });
  }

  function stopRecording() {
    if (recorder && recorder.state !== 'inactive') {
      if (voiceHoldEnabled && window.VoiceGlow) {
        if (discardRecording) window.VoiceGlow.hide();
        else window.VoiceGlow.recognize();
      }
      recorder.stop();
    }
  }

  function onRecorded() {
    var type = (recorder && recorder.mimeType) || 'audio/webm';
    var millis = Date.now() - recordStarted;
    stopPreview();
    recordingId += 1;
    recorder = null;
    releaseStream();
    if (discardRecording) {
      discardRecording = false;
      recordChunks = [];
      hideLive();
      setVoiceState('idle');
      return;
    }
    showLive('Распознаю и редактирую запись…', lastLive, true);
    var blob = new Blob(recordChunks, { type: type });
    recordChunks = [];
    voiceWorking = true;
    setVoiceState('processing');
    var form = new FormData();
    form.append('audio', blob, 'dictation.' + extensionFor(type));
    form.append('duration_ms', String(millis));
    form.append('context', JSON.stringify(recentLines()));
    if (voiceProject) form.append('project', voiceProject);
    window.ServGoTinyASR.dictate(voiceUrl, form, { method: 'POST', headers: { 'Accept': 'application/json' },
      body: form, timeoutMs: 120000 })
      .then(function (data) {
        hideLive();
        if (voiceHoldEnabled) {
          if (data.empty || !data.text) {
            showNote(emptyReasons[data.empty_reason] || emptyReasons.silence, true);
            return;
          }
          // Voice requests are independent of a typed draft already in the field.
          var transcript = String(data.text).trim();
          if (data.fallback_reason) {
            showNote('Редактор не завершил правку: передаю распознанный текст.', false);
          }
          // A format switch during microphone acquisition or recognition must
          // not turn a dictated video topic into another material request.
          if (recordingCreateFormat && recordingCreateFormat !== root.getAttribute('data-create-format')) {
            insertText(transcript);
            showNote('Формат изменился. Текст сохранён в теме.', false);
            return;
          }
          var request = creationRequest(transcript);
          if (request.validation_error) {
            // Preserve the recognized text for editing instead of issuing a
            // classifier call that could return "unsupported" again.
            insertText(transcript);
            showNote(request.validation_error, true);
            hideLive();
            setVoiceState('idle');
            return;
          }
          if (request.creation && (request.creation.format==='whiteboard'||request.creation.format==='motion_lite')) {
            // Voice fills the topic. The paid action is the visible Create button.
            insertText(transcript);
            showNote('');
            setVoiceState('idle');
            return;
          }
          voiceDispatchPending = true;
          setVoiceState('sending');
          showLive('Обрабатываю запрос…', '', true);
          send(Object.assign({mode:'text'}, request), transcript, true);
        } else {
          applyDictation(data);
        }
      })
      .catch(function (error) {
        // The words already seen on screen are not lost: they go into the field as recognised.
        var kept = lastLive;
        hideLive();
        if (kept) insertText(kept);
        showNote(error.message + (kept ? ' Вставил распознанное без правки.' : ''), true);
      })
      .then(function () {
        voiceWorking = false;
        if (!voiceDispatchPending) {
          setVoiceState('idle');
          if (!voiceHoldEnabled) input.focus();
        }
      });
  }

  var emptyReasons = {
    too_short: 'Запись слишком короткая. Попробуйте ещё раз.',
    silence: 'Речи не слышно. Попробуйте ещё раз.',
    too_long: 'Запись длиннее ' + Math.round(voiceMax / 60) + ' минут. Надиктуйте по частям.',
    stt_error: 'Не получилось распознать. Попробуйте ещё раз.'
  };

  function insertText(text) {
    var before = input.value;
    var glue = before && !/\s$/.test(before) ? ' ' : '';
    var inserted = glue + text;
    input.value = before + inserted;
    grow();
    return { before: before, glue: glue, inserted: inserted };
  }

  function applyDictation(data) {
    if (data.empty || !data.text) {
      showNote(emptyReasons[data.empty_reason] || emptyReasons.silence, true);
      return;
    }
    var done = insertText(data.text);
    var glue = done.glue;
    lastInsert = { before: done.before, inserted: done.inserted, raw: glue + data.raw_text };
    var changes = (data.replacements || []).map(function (item) { return item.from + ' → ' + item.to; });
    if (data.cleaned && changes.length && data.raw_text !== data.text) {
      var undo = el('button', 'dp-voice-undo', 'Вернуть как сказано');
      undo.type = 'button';
      undo.addEventListener('click', function () {
        if (lastInsert && input.value === lastInsert.before + lastInsert.inserted) {
          input.value = lastInsert.before + lastInsert.raw; grow();
        }
        showNote('');
        input.focus();
      });
      showNote('Поправил: ' + changes.join(', '), false, undo);
    } else if (data.fallback_reason) {
      showNote('Вставил как распознано: правка не получилась.', false);
    } else {
      showNote('');
    }
  }

  var supportedVoice = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia && window.MediaRecorder && voiceUrl);
  if (micButton && supportedVoice) {
    micButton.hidden = false;
    micButton.addEventListener('click', function () { if (recorder) stopRecording(); else startRecording(); });
  }
  if (voiceHoldEnabled && !supportedVoice) {
    defaultPlaceholder = 'Напишите команду';
    input.setAttribute('placeholder', restingPlaceholder(false));
    form.classList.add('voice-unavailable');
  }
  if (voiceHoldEnabled && supportedVoice) {
    // Typed editing and hold-to-talk are deliberately distinct on Android.
    // The mic is a keyboard-dismiss / mode-switch action, NOT a record button.
    function enterTypingMode() {
      if (busy || voiceWorking || recorder || micOpening) return;
      form.classList.add('voice-text-editing');
      if (modeMicButton) modeMicButton.hidden = false;
      input.setAttribute('placeholder', restingPlaceholder(true));
    }
    function leaveTypingMode() {
      input.blur();
      form.classList.remove('voice-text-editing');
      if (modeMicButton) modeMicButton.hidden = true;
      input.setAttribute('placeholder', restingPlaceholder(false));
    }
    input.addEventListener('focus', enterTypingMode);
    input.addEventListener('blur', function () {
      form.classList.remove('voice-text-editing');
      if (modeMicButton) modeMicButton.hidden = true;
      input.setAttribute('placeholder', restingPlaceholder(false));
    });
    if (modeMicButton) {
      modeMicButton.addEventListener('pointerdown', function (event) {
        // Complete the action before Android's automatic blur can remove
        // the button from the layout and swallow the subsequent click.
        if (event.button !== 0) return;
        event.preventDefault();
        event.stopPropagation();
        leaveTypingMode();
      });
      modeMicButton.addEventListener('click', function (event) {
        event.preventDefault();
        event.stopPropagation();
        leaveTypingMode(); // keyboard/assistive-technology activation
      });
    }
    if (document.activeElement === input) enterTypingMode();
    if (voiceHitbox) {
      voiceHitbox.addEventListener('touchstart', function (event) {
        // Android otherwise opens selection/callout and emits pointercancel
        // while a finger is held over the placeholder.
        if (event.cancelable) event.preventDefault();
      }, { passive: false });
    }
    form.addEventListener('pointerdown', function (event) {
      // Create embeds settings and a summary inside this form. A touch on an
      // accordion, label or select must never arm the voice recorder.
      if (event.target !== input && event.target !== voiceHitbox) return;
      if (event.button !== 0 || event.target.closest('button') ||
          form.classList.contains('voice-text-editing') || activeHold || recorder ||
          micOpening || voiceWorking || busy || voiceDispatchPending) return;
      // Defer the Android keyboard/text-selection gesture until a short tap is known.
      if (event.pointerType === 'touch') event.preventDefault();
      activeHold = { id: event.pointerId, x: event.clientX, y: event.clientY, pressedAt: performance.now(), cancelled: false, started: false };
      // Arm the timer before constructing AudioContext; that work must not
      // increase the gesture's mandatory wait time.
      form.classList.add('voice-arming');
      holdTimer = setTimeout(function () {
        holdTimer = null;
        if (!activeHold || activeHold.cancelled) return;
        activeHold.started = true;
        startRecording();
      }, VOICE_HOLD_START_MS);
      if (window.VoiceGlow) {
        window.VoiceGlow.setKnobX(event.clientX);
        window.VoiceGlow.arm(); // Safari/iOS needs AudioContext resumed in a real pointer gesture.
      }
      // Keep the pointer stream attached to the non-selectable surface.
      if (event.pointerType === 'touch' && event.target.setPointerCapture) {
        try { event.target.setPointerCapture(event.pointerId); } catch (error) {}
      }
    });
    function endHold(event, cancelled) {
      if (!activeHold || (event && event.pointerId !== activeHold.id)) return;
      var intent = activeHold;
      intent.cancelled = true;
      activeHold = null;
      if (holdTimer) { clearTimeout(holdTimer); holdTimer = null; }
      form.classList.remove('voice-arming');
      if (recorder) {
        discardRecording = cancelled;
        stopRecording();
      } else if (micOpening) {
        // Releasing during the first permissions prompt must not silently discard intent.
        hideLive();
        setVoiceState('idle');
        if (!cancelled) {
          intent.retryPermission = true;
          showPermissionRetryHint(false);
        }
      } else if (!intent.started && !cancelled) {
        if (window.VoiceGlow) window.VoiceGlow.hide(); // Close context armed by a short tap.
        input.focus();
      } else {
        hideLive();
        setVoiceState('idle');
      }
    }
    document.addEventListener('pointermove', function (event) {
      if (activeHold && event.pointerId === activeHold.id && window.VoiceGlow) {
        window.VoiceGlow.setKnobX(event.clientX);
      }
    });
    document.addEventListener('pointerup', function (event) { endHold(event, false); });
    document.addEventListener('pointercancel', function (event) { endHold(event, true); });
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) endHold(null, true);
    });
    form.addEventListener('contextmenu', function (event) {
      if (event.target === voiceHitbox || activeHold || recorder) event.preventDefault();
    });
    form.addEventListener('selectstart', function (event) {
      if (activeHold || event.target === voiceHitbox) event.preventDefault();
    });
  }

  // Finished work comes back into the conversation by itself: ask now and then while the page is open.
  var workflowPollOffset = 0;
  function checkUpdates() {
    if (document.hidden || busy || updatesRequest || updatesBlocked || root.classList.contains('sg-create-dispatch')) return;
    // Independently refresh a bounded set of running workflows. Completion
    // need not create a new chat message, and GET never approves an action.
    var running = Array.from(root.querySelectorAll('[data-workflow-running="1"]'));
    if (running.length) {
      for (var i = 0; i < Math.min(4, running.length); i++) {
        var widget = running[(workflowPollOffset + i) % running.length];
        if (widget.refreshWorkflow) widget.refreshWorkflow();
      }
      workflowPollOffset = (workflowPollOffset + 4) % running.length;
    }
    var controller = new AbortController();
    var epoch = updatesEpoch;
    updatesRequest = controller;
    var query = state.conversation_id
      ? '?conversation_id=' + encodeURIComponent(state.conversation_id) + '&after_seq=' + resultCursor : '';
    return read('/updates' + query, {headers:{Accept:'application/json'},signal:controller.signal})
      .then(function (data) {
        if (updatesRequest === controller && updatesEpoch === epoch && !busy && !controller.signal.aborted &&
            data && data.messages && data.messages.length) {
          applyResult(data);
          advanceResultCursor(data.messages);
        }
      }).catch(function (error) {
        if (updatesRequest === controller && error.status === 409) {
          updatesBlocked = true;
          notify('Разговор изменился в другой вкладке. Обновите страницу для получения результатов.');
        }
      })
      .finally(function () { if (updatesRequest === controller) updatesRequest = null; });
  }
  if (!root.classList.contains('sg-create-dispatch')) {
    setInterval(checkUpdates, 8000);
    document.addEventListener('visibilitychange', function () { if (document.hidden) cancelUpdates(); else checkUpdates(); });
  }

  (state.messages || []).forEach(upsert);
  advanceResultCursor(state.messages);
  // An interrupted request can persist a workflow before its chat reply.
  // Surface scoped unfinished workflows even when a new topic was started.
  var seenWorkflows = new Set();
  (state.messages || []).forEach(function (message) {
    (message.blocks || []).forEach(function (block) {
      if (block.type === 'workflow' && block.workflow_id) seenWorkflows.add(block.workflow_id);
    });
  });
  (state.workflows || []).forEach(function (block) {
    if (!block.workflow_id || seenWorkflows.has(block.workflow_id)) return;
    upsert({id:'recovered-' + block.workflow_id,role:'assistant',text:'Незавершённое поручение',
      blocks:[{type:'text',text:'Незавершённое поручение'},block]});
  });
  hydrated = true;
  syncConversationLayout();
  renderHints();
  toBottom();

})();
