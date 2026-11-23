"""The per-analysis budget cap. Before every model call its estimated cost is reserved; when
the reservation would pass the cap, no new call starts and the job pauses. Calls already
running finish and their labels are kept. Thread-safe: label batches run in parallel."""

from __future__ import annotations

import threading

from ..llm.provider import Usage


class BudgetReached(Exception):
    """The next model call would pass the cap. The job pauses; a higher cap lets it resume."""

    def __init__(self, spent: float, cap: float, needed: float):
        super().__init__(f"The budget cap of ${cap:.2f} is reached (spent ${spent:.4f}; the next "
                         f"step needs about ${needed:.4f}). Raise the cap to continue.")
        self.spent, self.cap, self.needed = spent, cap, needed


class Budget:
    def __init__(self, cap: float, spent: float = 0.0):
        self.cap = float(cap)
        self.spent = float(spent)
        self.reserved = 0.0
        self._lock = threading.Lock()

    def reserve(self, estimate: float) -> bool:
        with self._lock:
            if self.spent + self.reserved + estimate > self.cap + 1e-12:
                return False
            self.reserved += estimate
            return True

    def require(self, estimate: float) -> None:
        if not self.reserve(estimate):
            raise BudgetReached(self.spent, self.cap, estimate)

    def settle(self, estimate: float, usage: Usage) -> None:
        with self._lock:
            self.reserved = max(0.0, self.reserved - estimate)
            self.spent += usage.usd if usage.usd is not None else estimate

    def release(self, estimate: float) -> None:
        with self._lock:
            self.reserved = max(0.0, self.reserved - estimate)
