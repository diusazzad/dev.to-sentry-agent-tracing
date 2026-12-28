# TraceGuard — Cutting AI Agent Token Waste by 91.9% with Sentry Agent Tracing

> Built for the **DEV.to Sentry Agent Tracing Challenge** (`#sentrychallenge`)

A focused Python SRE incident-triage agent built on **Gemini (`gemini-3.5-flash-lite`)** and instrumented end-to-end with **`sentry-sdk 3.1.0` (`GoogleGenAIIntegration`)** to expose and eliminate real LLM token bloat and ambiguous tool errors.

## Verified Before → After (Live Sentry Traces)

| Metric | `v1_broken` | `v2_fixed` | Delta |
| :--- | :---: | :---: | :---: |
| **Input Tokens** | `23,153` | `1,871` | **-91.9%** (12.4× fewer) |
| **Total Tokens** | `23,400` | `2,120` | **-90.9%** |
| **Output Tokens** | `247` | `249` | Equivalent root-cause quality |
| **LLM Calls** | `3` | `3` | Same |
| **Tool Calls** | `4` | `4` | Same |
| **Failed Tool Calls** | `1` | `1` | Structured non-retryable hint in `v2_fixed` |
| **Wall Latency** | `6,495 ms` | `7,516 ms` | Network variance on single sample |

### What Went Wrong in `v1_broken`
1. **Unbounded Raw Log Dump (`fetch_service_logs`):** Returned 150+ repetitive healthy `/healthz` and `/metrics` INFO lines alongside 4 actionable `ERROR`/`WARN` lines — ballooning `gen_ai.usage.input_tokens` across every subsequent tool-loop turn (`23,153` input tokens!).
2. **Ambiguous Tool Failure (`lookup_recent_deploy`):** Non-canonical alias `'payments'` returned a vague string (`"ERROR: lookup failed (temporary issue or invalid target)"`) instead of structured JSON with `"retryable": false` and the canonical service name `'payments-api'`.

### How `v2_fixed` Solved It
1. **Deterministic Log Filtering:** Strips healthy noise lines before returning to the LLM (`suppressed_healthy_lines: 120`, keeping only the 4 actionable `ERROR`/`WARN` events).
2. **Structured Non-Retryable Tool Errors:** Returns `{"ok": false, "retryable": false, "error_code": "UNKNOWN_SERVICE_ALIAS", "hint": "Use canonical service name 'payments-api'."}`.

## Setup & Reproduce

```bash
git clone https://github.com/diusazzad/dev.to-sentry-agent-tracing.git
cd dev.to-sentry-agent-tracing
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Create `.env` (never committed):
```env
GEMINI_API_KEY=your_gemini_api_key
SENTRY_DSN=your_sentry_python_dsn
```

Run both modes and stream traces to Sentry:
```bash
.\.venv\Scripts\python.exe traceguard_agent.py --mode both
```

Inspect results in Sentry:
- **Dashboards → AI Agents** (`Overview`, `Models`, `Tools`)
- **Traces → AI Spans** (filter `traceguard.v1_broken` vs `traceguard.v2_fixed`)
- **Conversations** (`traceguard-v1_broken-*` vs `traceguard-v2_fixed-*`)

## License

MIT
