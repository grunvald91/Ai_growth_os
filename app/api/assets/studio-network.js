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
        const error = new Error('Не удалось загрузить данные');
        error.status = response.status;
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
          if (response.status >= 500) error.outcomeUnknown = true;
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
      unknown.outcomeUnknown = true;
      throw unknown;
    }
  }
  root.ServGoNetwork = Object.freeze({readJson, writeJson, withDeadline});
})(window);
