"""Thread-safe circuit-breaker primitives for Grafana endpoints."""
from __future__ import annotations

import threading
import time
from typing import Any


class EndpointCircuitBreaker:
    """Bounded-failure circuit breaker with one half-open probe at a time."""

    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        cooldown_seconds: float = 15.0,
        max_cooldown_seconds: float = 180.0,
        auth_cooldown_seconds: float = 60.0,
        probe_timeout_seconds: float = 60.0,
    ) -> None:
        self.failure_threshold = max(1, int(failure_threshold))
        self.base_cooldown = max(1.0, float(cooldown_seconds))
        self.max_cooldown = max(self.base_cooldown, float(max_cooldown_seconds))
        self.auth_cooldown = max(self.base_cooldown, float(auth_cooldown_seconds))
        self.probe_timeout = max(5.0, float(probe_timeout_seconds))
        self._lock = threading.RLock()
        self._state = "closed"
        self._failures = 0
        self._open_count = 0
        self._opened_until = 0.0
        self._probe_in_flight = False
        self._probe_started_at = 0.0
        self._legacy_probe = False
        self._last_reason: str | None = None
        # Incremented whenever a circuit opens; it invalidates permits from
        # requests that were already in flight before the outage was detected.
        self._generation = 0

    def acquire_permit(self) -> tuple[bool, str | None, float, tuple[int, bool] | None]:
        """Authorize a request and return its generation-bound completion permit.

        The permit is (generation, is_half_open_probe). Late completions from
        an older generation cannot close or re-open a newer circuit state.
        """
        now = time.monotonic()
        with self._lock:
            if self._state == "closed":
                return True, None, 0.0, (self._generation, False)
            if self._state == "open":
                remaining = self._opened_until - now
                if remaining > 0:
                    return False, self._last_reason or "circuit open", remaining, None
                self._state = "half_open"
                self._probe_in_flight = False
            if self._state == "half_open":
                if self._probe_in_flight:
                    probe_age = max(0.0, now - self._probe_started_at)
                    if probe_age < self.probe_timeout:
                        return False, "half-open probe already in flight", self.probe_timeout - probe_age, None
                    # Expire a lost permit so an abandoned probe cannot strand the circuit.
                    self._state = "open"
                    self._opened_until = now + self.base_cooldown
                    self._generation += 1
                    self._probe_in_flight = False
                    self._probe_started_at = 0.0
                    self._legacy_probe = False
                    self._last_reason = "half-open probe permit expired"
                    return False, self._last_reason, self.base_cooldown, None
                self._probe_in_flight = True
                self._probe_started_at = now
                self._legacy_probe = False
                return True, None, 0.0, (self._generation, True)
            return False, "unknown circuit state", 0.0, None

    def allow_request(self) -> tuple[bool, str | None, float]:
        """Backward-compatible admission API; its half-open probe expires if abandoned."""
        allowed, reason, remaining, permit = self.acquire_permit()
        if allowed and permit is not None and permit[1]:
            with self._lock:
                if permit[0] == self._generation and self._state == "half_open":
                    self._legacy_probe = True
        return allowed, reason, remaining

    def record_success(self, permit: tuple[int, bool] | None = None) -> None:
        with self._lock:
            if permit is None and self._state == "half_open" and not self._legacy_probe:
                return
            if permit is not None:
                generation, is_probe = permit
                if generation != self._generation:
                    return
                # A half-open probe is the only request allowed to prove recovery.
                # A non-probe request must not close a circuit after it transitions.
                if self._state == "half_open" and not is_probe:
                    return
                if is_probe and self._state != "half_open":
                    return
            # Legacy/manual calls cannot close an open circuit either.
            if self._state == "open":
                return
            self._state = "closed"
            self._failures = 0
            self._open_count = 0
            self._opened_until = 0.0
            self._probe_in_flight = False
            self._probe_started_at = 0.0
            self._legacy_probe = False
            self._last_reason = None

    def record_neutral(
        self,
        permit: tuple[int, bool] | None,
        reason: str = "inconclusive endpoint probe",
    ) -> None:
        """Record a non-endpoint failure without falsely closing a half-open circuit.

        A panel-level timeout while the circuit is half-open does not prove that
        Grafana is healthy. Release the probe and retain a short open cooldown so
        another panel cannot immediately fan out traffic to an unhealthy endpoint.
        In the normal closed state, neutral outcomes clear the consecutive
        endpoint-failure streak but do not change circuit state.
        """
        if permit is None:
            return
        now = time.monotonic()
        with self._lock:
            generation, is_probe = permit
            if generation != self._generation:
                return
            if is_probe:
                if self._state != "half_open":
                    return
                self._state = "open"
                self._opened_until = now + self.base_cooldown
                self._generation += 1
                self._probe_in_flight = False
                self._probe_started_at = 0.0
                self._legacy_probe = False
                self._last_reason = str(reason)[:400]
                return
            if self._state == "closed":
                self._failures = 0
                self._last_reason = None

    def record_failure(
        self,
        reason: str,
        *,
        force_open: bool = False,
        cooldown_override_seconds: float | None = None,
        permit: tuple[int, bool] | None = None,
    ) -> bool:
        """Record a failed request; return True only when this call opens the circuit."""
        now = time.monotonic()
        with self._lock:
            if permit is None and self._state == "half_open" and not self._legacy_probe:
                return False
            if permit is not None:
                generation, is_probe = permit
                if generation != self._generation:
                    return False
                if self._state == "half_open" and not is_probe:
                    return False
                if is_probe and self._state != "half_open":
                    return False
            was_open = self._state == "open"
            self._failures += 1
            self._last_reason = str(reason)[:400]
            if self._state == "half_open" or force_open or self._failures >= self.failure_threshold:
                self._open_count += 1
                exponential = min(
                    self.max_cooldown,
                    self.base_cooldown * (2 ** min(max(0, self._open_count - 1), 10)),
                )
                cooldown = (
                    max(1.0, float(cooldown_override_seconds))
                    if cooldown_override_seconds is not None
                    else exponential
                )
                self._opened_until = now + min(self.max_cooldown, cooldown)
                self._state = "open"
                self._generation += 1
                self._probe_in_flight = False
                self._probe_started_at = 0.0
                self._legacy_probe = False
                return not was_open
            return False

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            remaining = max(0.0, self._opened_until - time.monotonic()) if self._state == "open" else 0.0
            return {
                "state": self._state,
                "consecutive_failures": self._failures,
                "cooldown_remaining_seconds": round(remaining, 1),
                "last_reason": self._last_reason,
                "probe_in_flight": self._probe_in_flight,
                "probe_age_seconds": round(max(0.0, time.monotonic() - self._probe_started_at), 1) if self._probe_in_flight else 0.0,
            }


_registry_lock = threading.Lock()
_registry: dict[str, EndpointCircuitBreaker] = {}


def get_endpoint_circuit(
    key: str,
    *,
    failure_threshold: int = 3,
    cooldown_seconds: float = 15.0,
    max_cooldown_seconds: float = 180.0,
    auth_cooldown_seconds: float = 60.0,
    probe_timeout_seconds: float = 60.0,
) -> EndpointCircuitBreaker:
    """Reuse circuit state across scheduled collection cycles for a given endpoint."""
    canonical = str(key or "default").strip().rstrip("/").casefold()
    with _registry_lock:
        breaker = _registry.get(canonical)
        if breaker is None:
            breaker = EndpointCircuitBreaker(
                failure_threshold=failure_threshold,
                cooldown_seconds=cooldown_seconds,
                max_cooldown_seconds=max_cooldown_seconds,
                auth_cooldown_seconds=auth_cooldown_seconds,
                probe_timeout_seconds=probe_timeout_seconds,
            )
            _registry[canonical] = breaker
        else:
            # Multiple panels can share one endpoint but declare different HTTP
            # timeouts; the shared probe lease must cover the slowest one.
            with breaker._lock:
                breaker.probe_timeout = max(
                    breaker.probe_timeout,
                    max(5.0, float(probe_timeout_seconds)),
                )
        return breaker


