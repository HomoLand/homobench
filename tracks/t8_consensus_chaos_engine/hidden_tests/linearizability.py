"""Wing & Gong search on tick intervals. Independent of the node and simulator."""
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class Operation:
    logical_id: str | tuple[str, int]
    invoke_tick: int
    complete_tick: int | None
    op: str
    key: str
    value: str | None = None
    expected: str | None = None
    observed_result: tuple[bool, str | None] | None = None


class SearchBudgetExceeded(AssertionError):
    pass


def _merge(history):
    merged = {}
    for item in history:
        end = item.complete_tick
        if end is not None and (end < item.invoke_tick or item.observed_result is None):
            return None
        old = merged.get(item.logical_id)
        if old is None:
            merged[item.logical_id] = item
            continue
        if (old.op, old.key, old.value, old.expected) != (item.op, item.key, item.value, item.expected):
            return None
        if old.complete_tick is not None:
            if end is not None and item.observed_result != old.observed_result:
                return None
            if end is None or old.complete_tick <= end:
                item = old
        merged[item.logical_id] = replace(item, invoke_tick=min(old.invoke_tick, item.invoke_tick))
    return sorted(merged.values(), key=lambda x: x.invoke_tick)


def _segments(items):
    start, latest = 0, -1
    for i, item in enumerate(items):
        if i and latest < item.invoke_tick:
            yield items[start:i]
            start = i
        if item.complete_tick is None:
            latest = float("inf")  # this operation spans every later boundary
        else:
            latest = max(latest, item.complete_tick)
    if items:
        yield items[start:]


def _step(state, item):
    kv = dict(state)
    value = kv.get(item.key)
    if item.op == "GET":
        result = value is not None, value
    elif item.op == "CAS" and value != item.expected:
        result = False, value
    else:
        value = None if item.op == "DELETE" else item.value
        if value is None:
            kv.pop(item.key, None)
        else:
            kv[item.key] = value
        result = True, value
    if item.complete_tick is not None and result != item.observed_result:
        return None
    return tuple(sorted(kv.items()))


def is_linearizable(history, max_steps=50_000):
    items = _merge(history)
    if items is None:
        return False
    states = {()}
    steps = 0
    for group in _segments(items):
        # A legal next call must precede the earliest outstanding return.
        # Equal ticks overlap. Pending writes never impose a return deadline.
        required = sum(1 << i for i, x in enumerate(group) if x.complete_tick is not None)
        full = (1 << len(group)) - 1
        frontier = [(full, state) for state in sorted(states)]
        seen, states = set(), set()
        while frontier:
            remaining, state = frontier.pop()
            if (remaining, state) in seen:
                continue
            steps += 1
            if steps > max_steps:
                raise SearchBudgetExceeded(f"linearizability search exceeded {max_steps} states")
            seen.add((remaining, state))
            if not remaining & required:
                # Pending calls can be omitted. A group with pending writes is
                # necessarily the last group, so one witness suffices there.
                if required != full:
                    return True
                states.add(state)
                continue
            earliest = min(x.complete_tick for i, x in enumerate(group) if required & remaining & (1 << i))
            for i, item in enumerate(group):
                if item.invoke_tick > earliest:
                    break
                # An unfinished read has no observable effect. It still spans
                # segment boundaries, but need never be chosen by the DFS.
                if item.complete_tick is None and item.op == "GET":
                    continue
                bit = 1 << i
                if remaining & bit:
                    after = _step(state, item)
                    if after is not None:
                        frontier.append((remaining ^ bit, after))
        if not states:
            return False
    return True
