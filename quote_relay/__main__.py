"""Run the dashboard or stream one demo from the command line."""
import argparse
import asyncio
import json
import os
from pathlib import Path

import uvicorn

from .contracts import PurchaseCase, RunRequest
from .graph import run_workflow


async def print_run(request: RunRequest):
    async for entry in run_workflow(request):
        print(json.dumps(entry, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser(prog="quote-relay")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Open the local dashboard")
    serve.add_argument("--port", type=int, default=8000)
    run = commands.add_parser("run", help="Stream review events as newline-delimited JSON")
    run.add_argument("--scenario", choices=("normal", "retry", "fallback", "blocked"))
    run.add_argument("--mode", choices=("offline", "llm"), default="offline")
    run.add_argument("--purchase", type=Path, help="Path to a custom purchase JSON file")
    args = parser.parse_args()
    if args.command == "serve":
        uvicorn.run("quote_relay.web:app", host="127.0.0.1", port=args.port)
        return
    if args.mode == "llm" and not os.getenv("OPENAI_API_KEY"):
        parser.error("Set OPENAI_API_KEY to enable model mode.")
    try:
        purchase = PurchaseCase.model_validate_json(args.purchase.read_text(encoding="utf-8")) if args.purchase else None
        request = RunRequest(
            scenario=args.scenario or ("normal" if purchase else "fallback"),
            mode=args.mode, purchase=purchase,
        )
    except (OSError, ValueError) as error:
        parser.error(str(error))
    asyncio.run(print_run(request))


if __name__ == "__main__":
    main()
