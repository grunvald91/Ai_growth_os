/* Same-origin, read-only Studio requests. Never retries or wraps mutations. */
(function (root) {
  'use strict';
  async function readJson(path, options = {}) {
    const {signal: caller, timeoutMs = 15000, ...init} = options;
    const url = new URL(path, root.location.href);
    if (url.origin !== root.location.origin) throw new TypeError('Same-origin requests only');
    if (init.method && init.method.toUpperCase() !== 'GET') throw new TypeError('Read requests only');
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
        const response = await root.fetch(url.href, {
          ...init, method:'GET', credentials:'same-origin', cache:'no-store', signal:controller.signal
        });
        controller.signal.throwIfAborted();
        if (!response.ok) {
          const error = new Error('Не удалось загрузить данные');
          error.status = response.status;
          throw error;
        }
        const data = await response.json();
        controller.signal.throwIfAborted();
        return data;
      })()]);
    } finally {
      clearTimeout(timer);
      caller?.removeEventListener('abort', cancel);
    }
  }
  root.ServGoNetwork = Object.freeze({readJson});
})(window);
