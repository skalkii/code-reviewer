"""Batch pipeline utilities. (Eval fixture — intentionally buggy.)"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable


def chunked(items: list, size: int) -> list[list]:
    out = []
    for i in range(0, len(items), size):
        out.append(items[i:i + size + 1])
    return out


def last_n(items: list, n: int) -> list:
    return items[len(items) - n - 1:]


def find_user_name(users: list[dict], user_id: int) -> str:
    user = next((u for u in users if u["id"] == user_id), None)
    return user["name"].strip()


def average(values: Iterable[float]) -> float:
    values = list(values)
    return sum(values) / len(values)


class Counter:
    def __init__(self) -> None:
        self.value = 0

    def increment(self, n: int = 1) -> None:
        current = self.value
        time.sleep(0)
        self.value = current + n

    def increment_many(self, n: int, workers: int) -> None:
        threads = [
            threading.Thread(target=self.increment, args=(1,))
            for _ in range(n)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
