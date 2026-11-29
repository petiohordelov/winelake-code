#!/usr/bin/env python3
"""The reports bot on your own computer, in the terminal.

The same agent as the cloud version (src/reports_agent: the prompt, the
knowledge, the tools, the SQL guard, the loop), without the cloud parts around
it: no login page, no per-user roles, no saved conversations. It asks Claude
through Bedrock and runs its SQL on Athena over the lake, both with your own AWS
login, and it sees only the general marts (no personal data).

Usage, from the repo root:

    aws sso login --profile winelake-dev
    python tools/local_bot/ask.py --model <bedrock inference profile id>

The model id is in the Bedrock console (Inference profiles), for example an
"eu.anthropic.claude-..." id. Type a question and press Enter; an empty line or
Ctrl-C ends it.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

AGENT = Path(__file__).resolve().parents[2] / "src" / "reports_agent"
sys.path.insert(0, str(AGENT))

import boto3  # noqa: E402

import athena  # noqa: E402
import loop  # noqa: E402
import prompt  # noqa: E402
import tools  # noqa: E402
from groups import Access  # noqa: E402

GREY, BOLD, RESET = "\033[90m", "\033[1m", "\033[0m"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--model", required=True, help="Bedrock inference profile id of a Claude model")
    p.add_argument("--profile", default="winelake-dev", help="AWS profile (default: winelake-dev)")
    p.add_argument("--region", default="eu-central-1")
    p.add_argument("--workgroup", default="reports", help="Athena workgroup for the general marts")
    args = p.parse_args()

    aws = boto3.Session(profile_name=args.profile, region_name=args.region)
    bedrock = aws.client("bedrock-runtime")
    me = aws.client("sts").get_caller_identity()["Arn"]
    print(f"{GREY}AWS: {me}\nModel: {args.model}\nAsk in Bulgarian. An empty line ends.{RESET}\n")

    held = {"text": ""}

    def show(text: str) -> None:
        # The web page turns [[контрагент:12]] into a name or "лозар 12"; here it
        # is always "лозар 12". A marker can arrive in two pieces, so hold back
        # anything after an unfinished "[[".
        text = held["text"] + text
        cut = text.rfind("[[")
        if cut != -1 and "]]" not in text[cut:]:
            text, held["text"] = text[:cut], text[cut:]
        else:
            held["text"] = ""
        print(re.sub(r"\[\[контрагент:(-?\d+)\]\]", r"лозар \1", text), end="", flush=True)

    def emit(event: dict) -> None:
        kind = event.get("type")
        if kind == "text":
            show(event["text"])
        elif kind == "status":
            print(f"{GREY}[{event.get('text', '')}]{RESET}", flush=True)
        elif kind == "text_reset":
            held["text"] = ""
            print(f"\n{GREY}[…]{RESET}", flush=True)

    session = tools.Session(email="demo@winelake.example", access=Access(general=True, personal_data=False),
                            emit=emit)
    toolbox = tools.Tools(session, session_for=lambda level: aws, run_query=athena.run_query,
                          workgroups={"general": args.workgroup, "personal_data": args.workgroup + "-pii"})
    messages: list[dict] = []
    while True:
        try:
            question = input(f"{BOLD}Въпрос:{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not question:
            break
        messages.append({"role": "user", "content": [{"text": question}]})
        try:
            used = loop.run_turn(
                bedrock=bedrock,
                model_id=args.model,
                system=prompt.system_blocks(data_as_of=None, personal_data=False),
                tool_config=tools.tool_config(),
                messages=messages,
                execute_tool=toolbox.execute,
                emit=emit,
            )
        except Exception as error:  # show it and go on: a demo shouldn't die on one question
            print(f"\n{GREY}[error: {error}]{RESET}")
            continue
        q = session.stats
        print(f"\n{GREY}[{q['queries']} queries so far, {q['bytes_scanned'] / 1e6:.1f} MB scanned; "
              f"tokens in {getattr(used, 'input_tokens', '?')}, out {getattr(used, 'output_tokens', '?')}]{RESET}\n")


if __name__ == "__main__":
    main()
