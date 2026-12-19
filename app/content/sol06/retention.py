"""Bound the disposable cache without discarding recoverable project state."""
from . import store

MAX_CACHE = 150
# Largest accepted JSON reply (12k), plus maximum dependency metadata and
# ledger/journal overhead. Reserve before dispatch, including parallel calls.
CALL_RESERVE = 22_000
JOURNAL_RESERVE = 3_000


def references(state):
    protected = set(state['heads'].values()) | set(state['pins'])
    for operation in state['operations'].values():
        if operation['state'] in ('running', 'uncertain', 'retry', 'unavailable'):
            protected.update(operation.get('dependencies', {}).values())
    todo = list(protected)
    while todo:
        entry = state['cache'].get(todo.pop(), {})
        for item in entry.get('dependencies', {}).values():
            if item not in protected:
                protected.add(item)
                todo.append(item)
    return protected


def compact(state, *, in_flight=0, additional=0):
    """Plan eviction first. A failed capacity check changes no cache or journal."""
    protected = references(state)
    candidates = sorted(
        ((k, v) for k, v in state['cache'].items() if k not in protected),
        key=lambda pair: (pair[1].get('touched', pair[1]['revision']), pair[0]),
    )
    cache = state['cache'].copy()
    journal = state['journal'][-512:]
    max_count = MAX_CACHE - in_flight - additional
    max_bytes = store.MAX_STATE - (in_flight + additional) * CALL_RESERVE - JOURNAL_RESERVE
    size = len(store.encode({**state, 'cache':cache, 'journal':journal}))
    for key, entry in candidates:
        if len(cache) <= max_count and size <= max_bytes:
            break
        del cache[key]
        size -= len(store.encode(key)) + len(store.encode(entry)) + 2
        if not cache:  # no comma after the last object entry
            size += 1
    remove = 0
    while size > max_bytes and remove < len(journal):
        size -= len(store.encode(journal[remove])) + 1
        remove += 1
        if remove == len(journal):
            size += 1
    if len(cache)>max_count or size>max_bytes:
        return False
    state['cache'] = cache
    state['journal'] = journal[remove:]
    return True
