"""Deterministic incident-triage tools for TraceGuard (v1 broken vs. v2 fixed)."""

from __future__ import annotations

import json
from typing import Any

HEALTHY_NOISE_LINES = [
    f"2026-12-28T06:40:{i:02d}Z INFO  [checkout-api] GET /healthz 200 OK latency=4ms pod=checkout-7f9c-a1 req_id=hc-{i:04d} pool_idle=18 mem_mb=412"
    for i in range(60)
] + [
    f"2026-12-28T06:41:{i:02d}Z INFO  [checkout-api] GET /metrics 200 OK latency=9ms pod=checkout-7f9c-b2 req_id=mt-{i:04d} scraped_by=prometheus"
    for i in range(60)
]

ACTIONABLE_ERROR_LINES = [
    "2026-12-28T06:41:12Z ERROR [checkout-api] POST /v2/charge 502 Bad Gateway upstream=payments-api timeout_ms=5000 retry=1/3 order=ord_8821",
    "2026-12-28T06:41:18Z ERROR [checkout-api] POST /v2/charge 502 Bad Gateway upstream=payments-api timeout_ms=5000 retry=2/3 order=ord_8822",
    "2026-12-28T06:41:24Z WARN  [checkout-api] CircuitBreaker OPEN upstream=payments-api failure_rate=0.68 window=60s",
    "2026-12-28T06:41:31Z ERROR [checkout-api] RetryBudgetExceeded upstream=payments-api dropped_requests=19",
]

DEPLOY_RECORD = {
    "service": "payments-api",
    "version": "v4.12.3",
    "deployed_at": "2026-12-28T06:38:05Z",
    "change": "Reduced DB connection pool max_size from 40 to 6 during config refactor",
    "rollback_cmd": "kubectl rollout undo deploy/payments-api",
}

ERROR_BUDGET_RECORD = {
    "service": "checkout-api",
    "slo_target_pct": 99.9,
    "current_availability_pct": 94.2,
    "burn_rate_5m": 18.4,
    "page_severity": "SEV-2",
}


def fetch_service_logs(service_name: str, mode: str) -> str:
    """Fetches recent production logs for a service.

    In `v1_broken`, returns unbounded INFO health-check noise alongside errors.
    In `v2_fixed`, deterministically filters to actionable WARN/ERROR lines.
    """
    if mode == "v1_broken":
        lines = HEALTHY_NOISE_LINES + ACTIONABLE_ERROR_LINES + HEALTHY_NOISE_LINES[:30]
        return "\n".join(lines)

    return json.dumps(
        {
            "ok": True,
            "service": service_name,
            "suppressed_healthy_lines": len(HEALTHY_NOISE_LINES),
            "actionable_events": ACTIONABLE_ERROR_LINES,
        }
    )


def lookup_recent_deploy(service_name: str, mode: str) -> str:
    """Looks up the most recent deployment for a canonical service name.

    In `v1_broken`, non-canonical names return a vague un-structured string
    that triggers repeated blind retries.
    In `v2_fixed`, returns structured JSON with `retryable: false` and the canonical name.
    """
    normalized = service_name.strip().lower()
    if normalized == "payments-api":
        return json.dumps({"ok": True, "deploy": DEPLOY_RECORD})

    if mode == "v1_broken":
        return "ERROR: lookup failed (temporary issue or invalid target)"

    return json.dumps(
        {
            "ok": False,
            "retryable": False,
            "error_code": "UNKNOWN_SERVICE_ALIAS",
            "received": service_name,
            "hint": "Use canonical service name 'payments-api'.",
        }
    )


def check_error_budget(service_name: str) -> str:
    """Returns current SLO availability and error-budget burn rate."""
    data: dict[str, Any] = dict(ERROR_BUDGET_RECORD, service=service_name)
    return json.dumps({"ok": True, "error_budget": data})
