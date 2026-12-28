"""TraceGuard: Real Gemini Incident-Triage Agent instrumented with Sentry Agent Tracing.

Runs either `v1_broken` (unbounded raw logs + ambiguous tool errors)
or `v2_fixed` (deterministic log filtering + structured non-retryable errors)
and sends full LLM, tool, token, and conversation spans to Sentry.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Any

import sentry_sdk
from dotenv import load_dotenv
from google import genai
from google.genai import types
from sentry_sdk.integrations.google_genai import GoogleGenAIIntegration

import agent_tools

DEFAULT_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
MAX_TURNS = 6
INCIDENT_PROMPT = (
    "Investigate INC-4029: checkout-api is returning 502 errors. "
    "1) Fetch logs for 'checkout-api'. "
    "2) Look up the recent deploy for 'payments'. "
    "3) Check the error budget for 'checkout-api'. "
    "Give a concise root-cause summary and exact rollback command."
)


def init_sentry(dsn: str) -> None:
    """Initializes Sentry SDK with AI Agents tracing enabled."""
    sentry_sdk.init(
        dsn=dsn,
        traces_sample_rate=1.0,
        data_collection={"gen_ai": {"inputs": True, "outputs": True}},
        integrations=[GoogleGenAIIntegration()],
        environment=os.getenv("SENTRY_ENV", "hackathon-demo"),
    )


def build_tool_declarations() -> list[types.Tool]:
    """Declares incident-triage function tools for Gemini."""
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="fetch_service_logs",
                    description="Fetch recent logs for a service.",
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={"service_name": types.Schema(type=types.Type.STRING)},
                        required=["service_name"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="lookup_recent_deploy",
                    description="Look up the latest deployment for a service.",
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={"service_name": types.Schema(type=types.Type.STRING)},
                        required=["service_name"],
                    ),
                ),
                types.FunctionDeclaration(
                    name="check_error_budget",
                    description="Check SLO error budget and burn rate for a service.",
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={"service_name": types.Schema(type=types.Type.STRING)},
                        required=["service_name"],
                    ),
                ),
            ]
        )
    ]


def execute_tool(name: str, args: dict[str, Any], mode: str) -> str:
    """Runs one tool inside a dedicated Sentry `gen_ai.execute_tool` span."""
    service_name = str(args.get("service_name", ""))
    with sentry_sdk.start_span(
        name=f"execute_tool {name}",
        attributes={
            "sentry.op": "gen_ai.execute_tool",
            "gen_ai.tool.name": name,
            "gen_ai.tool.input": json.dumps(args),
            "traceguard.mode": mode,
        },
    ) as span:
        if name == "fetch_service_logs":
            result = agent_tools.fetch_service_logs(service_name, mode)
        elif name == "lookup_recent_deploy":
            result = agent_tools.lookup_recent_deploy(service_name, mode)
        elif name == "check_error_budget":
            result = agent_tools.check_error_budget(service_name)
        else:
            result = json.dumps({"ok": False, "error": f"Unknown tool: {name}"})

        span.set_attribute("gen_ai.tool.output.length", len(result))
        span.set_attribute("gen_ai.tool.output.preview", result[:400])
        return result


def run_agent(mode: str, model: str = DEFAULT_MODEL) -> dict[str, Any]:
    """Executes one full incident-triage agent conversation and returns metrics."""
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    tools = build_tool_declarations()
    conversation_id = f"traceguard-{mode}-{int(time.time())}"
    contents: list[types.Content] = [
        types.Content(role="user", parts=[types.Part.from_text(text=INCIDENT_PROMPT)])
    ]

    llm_calls = 0
    tool_calls = 0
    failed_tool_calls = 0
    input_tokens = 0
    output_tokens = 0
    final_text = ""
    t0 = time.perf_counter()

    sentry_sdk.new_trace()
    with sentry_sdk.start_span(
        name=f"traceguard.{mode}",
        attributes={
            "sentry.op": "gen_ai.invoke_agent",
            "traceguard.mode": mode,
            "gen_ai.agent.name": "TraceGuard Incident Triage",
            "gen_ai.conversation.id": conversation_id,
            "gen_ai.request.model": model,
        },
    ) as tx:

        for _ in range(MAX_TURNS):
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    tools=tools,
                    temperature=0.0,
                    system_instruction=(
                        "You are an SRE incident-triage assistant. Use the provided tools to find "
                        "the root cause and rollback command. If a tool fails vaguely, retry carefully "
                        "or try canonical naming."
                    ),
                ),
            )
            llm_calls += 1
            usage = getattr(response, "usage_metadata", None)
            if usage:
                input_tokens += int(getattr(usage, "prompt_token_count", 0) or 0)
                output_tokens += int(getattr(usage, "candidates_token_count", 0) or 0)

            candidate = response.candidates[0] if response.candidates else None
            if not candidate or not candidate.content:
                break
            contents.append(candidate.content)

            fn_calls = [p.function_call for p in candidate.content.parts if p.function_call]
            if not fn_calls:
                final_text = response.text or ""
                break

            response_parts: list[types.Part] = []
            for call in fn_calls:
                tool_calls += 1
                args = dict(call.args or {})
                output = execute_tool(call.name, args, mode)
                if output.startswith("ERROR:") or '"ok": false' in output:
                    failed_tool_calls += 1
                response_parts.append(
                    types.Part.from_function_response(name=call.name, response={"result": output})
                )
            contents.append(types.Content(role="user", parts=response_parts))

        latency_ms = round((time.perf_counter() - t0) * 1000)
        tx.set_attribute("traceguard.llm_calls", llm_calls)
        tx.set_attribute("traceguard.tool_calls", tool_calls)
        tx.set_attribute("traceguard.failed_tool_calls", failed_tool_calls)
        tx.set_attribute("gen_ai.usage.input_tokens", input_tokens)
        tx.set_attribute("gen_ai.usage.output_tokens", output_tokens)
        tx.set_attribute("traceguard.latency_ms", latency_ms)

    sentry_sdk.flush(timeout=5.0)
    return {
        "mode": mode,
        "model": model,
        "conversation_id": conversation_id,
        "llm_calls": llm_calls,
        "tool_calls": tool_calls,
        "failed_tool_calls": failed_tool_calls,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": input_tokens + output_tokens,
        "latency_ms": latency_ms,
        "final_answer_preview": final_text[:300],
    }


def main() -> None:
    load_dotenv()
    parser = argparse.ArgumentParser(description="Run TraceGuard instrumented with Sentry Agent Tracing.")
    parser.add_argument("--mode", choices=["v1_broken", "v2_fixed", "both"], default="both")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    args = parser.parse_args()

    dsn = os.getenv("SENTRY_DSN", "").strip()
    if not dsn:
        raise SystemExit("ERROR: SENTRY_DSN is empty in .env. Paste your Sentry DSN first.")
    if not os.getenv("GEMINI_API_KEY", "").strip():
        raise SystemExit("ERROR: GEMINI_API_KEY is missing in .env.")

    init_sentry(dsn)
    modes = ["v1_broken", "v2_fixed"] if args.mode == "both" else [args.mode]
    results_dir = Path("results")
    results_dir.mkdir(exist_ok=True)

    for mode in modes:
        print(f"\n=== Running {mode} ({args.model}) ===")
        summary = run_agent(mode, args.model)
        out_path = results_dir / f"{mode}.json"
        out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
