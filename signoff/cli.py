"""Signoff command line.

    python -m signoff.cli load                 reset Cognee memory to the seed files in data/
    python -m signoff.cli ask "<question>"     answer from Cognee memory, with sources
"""

from __future__ import annotations

import argparse
import sys

from signoff.models import SignoffError


def _load(_: argparse.Namespace) -> None:
    from signoff import memory

    counts = memory.load_all()
    for dataset, n in counts.items():
        print(f"  {dataset:<12} {n} item(s)")
    print("Loaded into Cognee. Memory is on disk in .cache/cognee/; you can exit now.")


def _ask(args: argparse.Namespace) -> None:
    from signoff import memory

    question = " ".join(args.question)
    answers, items = memory.answer(question)
    print(f"Q: {question}\n")
    for dataset, text in answers:
        print(f"[{dataset}] {text}\n")
    if not answers:
        print("No answer found in team memory.\n")
    print("Closest items recalled from Cognee (distance, lower is closer):")
    for item in items:
        score = f"{item.score:.2f}" if item.score is not None else "  - "
        print(f"  {score}  [{item.type}] {item.id}: {item.title}")
    if not items:
        print("  (none)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m signoff.cli", description="Signoff backend CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("load", help="reset Cognee memory to the seed files in data/").set_defaults(func=_load)
    ask = sub.add_parser("ask", help="ask a question answered from Cognee memory")
    ask.add_argument("question", nargs="+")
    ask.set_defaults(func=_ask)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except SignoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
