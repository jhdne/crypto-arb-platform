"""Base connector with token-bucket rate limiting, retries, and circuit breaker."""
from __future__ import annotations

from abc import ABC, abstractmethod
import json
import threading
import time
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from backend.models.market import DataSourceHealth, NormalizedQuote


class TokenBucketRateLimiter:
    """Thread-safe token bucket rate limiter."""

    def __init__(self, rate_per_min: int) -> None:
        self.capacity = max(1.0, float(rate_per_min))
        self.tokens = self.capacity
        self.refill_rate_per_sec = self.capacity / 60.0
        self.last_refill = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self, wait: bool = True) -> bool:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self.last_refill
            self.tokens = min(self.capacity, self.tokens + elapsed * self.refill_rate_per_sec)
            self.last_refill = now
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True
            if not wait:
                return False
            deficit = (1.0 - self.tokens) / self.refill_rate_per_sec
        time.sleep(min(deficit, 2.0))
        return self.acquire(wait=False)


class MarketDataConnector(ABC):
    """Abstract base class for CEX and DEX market data adapters."""

    def __init__(
        self,
        source_id: str,
        config: Dict[str, Any],
        timeout_sec: float = 8.0,
        max_retries: int = 2,
    ) -> None:
        self.source_id = source_id
        self.config = config
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.rate_limiter = TokenBucketRateLimiter(int(config.get("rate_limit_per_min", 60)))
        self._consecutive_failures = 0
        self._circuit_open_until = 0.0

    def _http_get_json(self, url: str, headers: Optional[Dict[str, str]] = None) -> Any:
        if time.monotonic() < self._circuit_open_until:
            raise RuntimeError(f"Circuit breaker open for {self.source_id}")

        self.rate_limiter.acquire(wait=True)
        req_headers = {
            "Accept": "application/json",
            "User-Agent": "CryptoArbPlatform/1.0",
        }
        if headers:
            req_headers.update(headers)

        last_err: Optional[Exception] = None
        for attempt in range(self.max_retries + 1):
            try:
                req = Request(url, headers=req_headers, method="GET")
                with urlopen(req, timeout=self.timeout_sec) as resp:
                    raw = resp.read().decode("utf-8")
                    self._consecutive_failures = 0
                    return json.loads(raw)
            except (HTTPError, URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_err = exc
                if attempt < self.max_retries:
                    time.sleep(0.25 * (2 ** attempt))

        self._consecutive_failures += 1
        if self._consecutive_failures >= 5:
            self._circuit_open_until = time.monotonic() + 30.0
        raise RuntimeError(f"HTTP GET failed for {self.source_id} ({url}): {last_err}")

    @abstractmethod
    def fetch_quotes(self, symbols: Optional[List[str]] = None) -> tuple[List[NormalizedQuote], DataSourceHealth]:
        """Fetch and normalize market quotes."""
