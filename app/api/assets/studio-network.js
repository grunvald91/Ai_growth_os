/* Same-origin Studio transport. Deadlines include reading the response body. Never retries. */
(function (root) {
  'use strict';
  function sameOrigin(path) {
    const url = new URL(path, root.location.href);
    if (url.origin !== root.location.origin) throw new TypeError('Same-origin requests only');
    return url.href;
  }
  async function withDeadline(work, {signal: caller, timeoutMs = 15000} = {}) {
    if (!Number.isFinite(timeoutMs) || timeoutMs <= 0) throw new TypeError('Invalid timeout');
    caller?.throwIfAborted();
    const controller = new AbortController();
    let rejectAbort;
    const stopped = new Promise((_, reject) => { rejectAbort = reject; });
    function stop(reason) {
      controller.abort(reason);
      rejectAbort(reason);
    }
    const cancel = () => stop(caller.reason);
    caller?.addEventListener('abort', cancel, {once:true});
    const timer = setTimeout(() => {
      const error = new Error('Время ожидания ответа истекло');
      error.name = 'TimeoutError';
      stop(error);
    }, timeoutMs);
    try {
      return await Promise.race([stopped, (async () => {
        const value = await work(controller.signal);
        controller.signal.throwIfAborted();
        return value;
      })()]);
    } finally {
      clearTimeout(timer);
      caller?.removeEventListener('abort', cancel);
    }
  }
  async function readJson(path, options = {}) {
    const {signal, timeoutMs = 15000, ...init} = options;
    const url = sameOrigin(path);
    if (init.method && init.method.toUpperCase() !== 'GET') throw new TypeError('Read requests only');
    return withDeadline(async (signal) => {
      const response = await root.fetch(url, {
        ...init, method:'GET', credentials:'same-origin', cache:'no-store', signal
      });
      signal.throwIfAborted();
      if (!response.ok) {
        // Authorization failures must be reported immediately, without
        // depending on a body that could be malformed or never arrive.
        let data = null;
        if (response.status === 409) {
          try { data = await response.json(); } catch (_) { /* Preserve HTTP status. */ }
          signal.throwIfAborted();
        }
        const error = new Error(typeof data?.detail === 'string' ? data.detail : 'Не удалось загрузить данные');
        error.status = response.status;
        if (typeof data?.code === 'string') error.code = data.code;
        throw error;
      }
      return response.json();
    }, {signal, timeoutMs});
  }
  // HTTP 4xx is a confirmed rejection; transport failures, malformed success
  // responses and server errors cannot establish whether a mutation committed.
  async function writeJson(path, options = {}) {
    const {signal, timeoutMs = 60000, ...init} = options;
    const url = sameOrigin(path);
    const method = (init.method || 'POST').toUpperCase();
    if (!['POST','PATCH','PUT','DELETE'].includes(method)) throw new TypeError('Write requests only');
    signal?.throwIfAborted();
    try {
      return await withDeadline(async (signal) => {
        const response = await root.fetch(url, {
          ...init, method, credentials:'same-origin', cache:'no-store', signal
        });
        signal.throwIfAborted();
        let data = null;
        if (response.status !== 204) {
          if (response.ok) {
            data = await response.json();
          } else {
            data = await response.json().catch(() => null);
          }
        }
        signal.throwIfAborted();
        if (!response.ok) {
          const detail = data && (data.detail || data.message);
          const error = new Error(typeof detail === 'string' ? detail : 'Ошибка запроса (' + response.status + ')');
          error.status = response.status;
          error.httpStatus = response.status;
          if (typeof data?.code === 'string') error.code = data.code;
          if (response.status >= 500 || error.code === 'operation_key_conflict') error.outcomeUnknown = true;
          throw error;
        }
        return data;
      }, {signal, timeoutMs});
    } catch (error) {
      if (signal?.aborted) throw error;
      if (error.status >= 400 && error.status < 500 && error.status !== 408) throw error;
      const unknown = new Error('Ответ не подтверждён. Проверьте состояние операции перед повтором.');
      unknown.name = error.name || 'Error';
      unknown.status = error.status;
      unknown.httpStatus = error.httpStatus;
      unknown.code = error.code;
      unknown.outcomeUnknown = true;
      throw unknown;
    }
  }
  // A journal contains opaque operation keys and salted fingerprints only.
  // Never persist request bodies, attachments, transcripts or responses here.
  function operationJournal(namespace) {
    if (!namespace || namespace.includes('unscoped-disabled')) throw new TypeError('Missing operation scope');
    const prefix = 'servgo:operation:v1:' + namespace + ':';
    const name = scope => prefix + encodeURIComponent(scope);
    const unavailable = () => {
      const error = new Error('Не удалось сохранить идентификатор операции. Отправка не начата. Проверьте настройки хранения браузера.');
      error.outcomeUnknown = true;
      return error;
    };
    function read(scope) {
      let raw;
      try { raw = root.localStorage.getItem(name(scope)); } catch (_) { throw unavailable(); }
      if (raw === null) return null;
      try {
        const record = JSON.parse(raw);
        if (!record || typeof record.key !== 'string' || record.key.length > 100 ||
            !record.key || !/^[0-9a-f]{64}$/.test(record.fingerprint) ||
            !Number.isSafeInteger(record.attempts) || record.attempts < 1 ||
            (record.context != null && (typeof record.context !== 'string' || record.context.length > 200))) throw Error('Invalid record');
        return record;
      } catch (_) { throw unavailable(); }
    }
    function locked(scope, work) {
      const locks = root.navigator?.locks;
      return locks ? locks.request(name(scope), work) : work();
    }
    function canonical(value) {
      if (Array.isArray(value)) return value.map(canonical);
      if (value !== null && typeof value === 'object') {
        return Object.fromEntries(Object.keys(value).sort().map(key => [key, canonical(value[key])]));
      }
      return value;
    }
    async function fingerprint(key, payload) {
      if (!root.crypto?.subtle) throw unavailable();
      const bytes = new TextEncoder().encode(key + '\\n' + JSON.stringify(canonical(payload)));
      const digest = await root.crypto.subtle.digest('SHA-256', bytes);
      return Array.from(new Uint8Array(digest), b => b.toString(16).padStart(2, '0')).join('');
    }
    async function begin(scope, payload, newKey, context = null) {
      return locked(scope, async () => {
        let previous = read(scope);
        let key = previous?.key || newKey();
        let hash = await fingerprint(key, payload);
        // Re-read after the asynchronous digest. With Web Locks the entire
        // read/compare/write transaction is serialized across tabs.
        const latest = read(scope);
        previous = latest;
        if (latest && latest.key !== key) {
          key = latest.key;
          hash = await fingerprint(key, payload);
          const checked = read(scope);
          if (!checked || checked.key !== latest.key || checked.attempts !== latest.attempts) {
            const error = new Error('Операция изменилась в другой вкладке. Повторите проверку.');
            error.outcomeUnknown = true;
            throw error;
          }
        }
        if (previous && previous.fingerprint !== hash) {
          const error = new Error('Есть неподтверждённая операция. Сначала проверьте её состояние.');
          error.outcomeUnknown = true;
          error.pendingOperation = true;
          throw error;
        }
        try {
          root.localStorage.setItem(name(scope), JSON.stringify({
            key, fingerprint:hash, context, attempts: (previous?.attempts || 0) + 1
          }));
        } catch (_) { throw unavailable(); }
        return key;
      });
    }
    async function finish(scope, key, error) {
      if (!key || error?.outcomeUnknown) return;
      return locked(scope, () => {
        // An older request may not erase another tab's newer operation.
        try {
          const record = read(scope);
          if (record?.key !== key) return;
          // A rejection on a later attempt does not establish that the earlier
          // attempt failed. Only a confirmed receipt can release that marker.
          if (error && (record.attempts !== 1 || !(error.status >= 400 && error.status < 500))) return;
          root.localStorage.removeItem(name(scope));
        } catch (_) { /* Keep the key if storage is unavailable. */ }
      });
    }
    return Object.freeze({begin, finish, read});
  }
  root.ServGoNetwork = Object.freeze({readJson, writeJson, withDeadline, operationJournal});
})(window);
