from __future__ import annotations

from typing import Iterable, Protocol

from kalshi_bot.models import MarketSnapshot, ResearchCandidate


class Strategy(Protocol):
    def find(self, markets: Iterable[MarketSnapshot]) -> list[ResearchCandidate]:
        ...

