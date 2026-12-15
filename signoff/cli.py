"""Signoff command line.

    python -m signoff.cli load                 reset Cognee memory to the seed files in data/
    python -m signoff.cli ask "<question>"     answer from Cognee memory, with sources
    python -m signoff.cli extract --pr 1       decisions in a PR's Entire checkpoint
    python -m signoff.cli review --pr 1 [--no-memory]   verdict per decision
    python -m signoff.cli signoff --pr 1 --decision PR1-D5 --reviewer k.mude
    python -m signoff.cli audit --pr 1 [--markdown FILE]
    python -m signoff.cli graph --decision PR1-D4
"""

from __future__ import annotations

import argparse
import sys

from signoff.models import SignoffError


def _load(args: argparse.Namespace) -> None:
    from signoff import memory

    if args.dataset:
        print(f"  {args.dataset:<12} {memory.load_dataset(args.dataset)} item(s)")
        print("Loaded into Cognee. Other datasets and sign-offs were not touched.")
        return
    counts = memory.load_all()
    for dataset, n in counts.items():
        print(f"  {dataset:<12} {n} item(s)")
    print("Loaded into Cognee. Memory is on disk in .cache/cognee/; you can exit now.")


def _ask(args: argparse.Namespace) -> None:
    from signoff import core

    question = " ".join(args.question)
    result = core.ask(question)
    print(f"Q: {question}\n\n{result.answer}\n")
    print("Sources (Cognee recall + Entire search): "
          + (", ".join(f"{s.id} [{s.type}]" for s in result.sources) or "none"))


def _why(args: argparse.Namespace) -> None:
    from signoff import core

    info = core.why(args.target)
    print(f"{info['file']}:{info.get('line_number')}  {str(info.get('content') or '').strip()[:100]}\n")
    if not info.get("checkpoint_id"):
        print(f"No Entire checkpoint behind this line (status: {info.get('status') or 'unknown'}).")
        return
    print(f"Commit      {info.get('short_commit_sha')}  {info.get('commit_subject') or ''}")
    print(f"Checkpoint  {info['checkpoint_id']}  ({info.get('agent')}, {info.get('model')}, {info.get('author_time')})")
    print("Team memory (live Cognee recall):")
    for m in info["memory"]:
        print(f"  {m['id']:<28} [{m['type']}] {m['title'][:70]}")


def _extract(args: argparse.Namespace) -> None:
    from signoff import core

    if args.checkpoint:
        checkpoint, title = args.checkpoint, f"checkpoint {args.checkpoint}"
    else:
        pr = core.get_pr(args.pr)
        checkpoint, title = pr.checkpoint, f"PR #{pr.pr_id} {pr.title} ({pr.lines_changed} lines)"
    decisions = core.extract(checkpoint, refresh=args.refresh)
    print(f"{title}: {len(decisions)} decisions\n")
    for d in decisions:
        print(f"{d.id:<8} {d.decision}")
        print(f"{'':<8} why:   {d.why}")
        print(f"{'':<8} files: {', '.join(d.files) or '-'}\n")


def _review(args: argparse.Namespace) -> None:
    from signoff import core

    pr = core.get_pr(args.pr)
    results = core.check(core.extract(pr.checkpoint), memory=not args.no_memory)
    mode = "memory OFF" if args.no_memory else "memory ON (live Cognee recall)"
    print(f"PR #{pr.pr_id} {pr.title}: {pr.lines_changed} lines, {len(results)} decisions, {mode}\n")
    print(f"{'ID':<8} {'VERDICT':<9} {'EVIDENCE':<22} {'SNYK':<7} DECISION")
    for v in results:
        evidence = ", ".join(e.id for e in v.evidence) or "-"
        snyk = v.snyk.severity if v.snyk else "-"
        print(f"{v.id:<8} {v.verdict:<9} {evidence:<22} {snyk:<7} {v.decision}")
    counts = {k: sum(1 for v in results if v.verdict == k) for k in ("cleared", "conflict", "new")}
    print(f"\n{counts['cleared']} cleared, {counts['conflict']} conflict, {counts['new']} new: "
          f"a human signs off {counts['new']} of {len(results)} decisions.")
    if not args.no_memory:
        from signoff import llm

        provider, note = llm.last_provider()
        if provider:
            print(f"Verdicts by {provider}" + (f"; {note}" if note else "") + ".")


def _signoff(args: argparse.Namespace) -> None:
    from signoff import core

    v = core.sign_off(args.pr, args.decision, args.reviewer)
    print(f"{v.id} signed off by {args.reviewer}: saved to Cognee as precedent {v.precedent_id}.")
    print(f"  {v.decision}")


def _audit(args: argparse.Namespace) -> None:
    from signoff import core

    text = core.audit_markdown(args.pr)
    if args.markdown:
        with open(args.markdown, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(f"Wrote {args.markdown}")
    else:
        print(text)


def _graph(args: argparse.Namespace) -> None:
    from signoff import core

    g = core.graph(args.decision)
    labels = {n.id: n.label for n in g.nodes}
    print(f"{len(g.nodes)} nodes, {len(g.edges)} edges")
    for e in g.edges:
        print(f"  {labels[e.source]}  --{e.label}-->  {labels[e.target]}")


def _metrics(args: argparse.Namespace) -> None:
    from signoff import metrics

    if args.reset:
        metrics.reset()
        print("Review metrics cleared (local mirror and Hotdata).")
        return
    if args.load_sample:
        count, store = metrics.load_sample()
        print(f"Loaded {count} sample reviews (synthetic history, flagged sample=1) into {store}.\n")
    m, source = metrics.load()
    samples = sum(r.sample for r in m.reviews)
    print(f"Review metrics from {source}. Numbers only; never used to decide verdicts.")
    print(f"Weekly trend, aggregated by {'Hotdata SQL' if source == 'hotdata' else 'SQLite'}:\n")
    print(f"{'WEEK OF':<11} {'REVIEWS':>7} {'DECISIONS':>9} {'CLEARED':>8} {'AUTO %':>7} {'HUMAN MIN':>9}  NOTE")
    for w in m.weekly:
        note = "sample" if w.sample_reviews == w.reviews else ("live" if not w.sample_reviews else "mixed")
        bar = "#" * round(w.auto_cleared_pct / 5)
        print(f"{w.week:<11} {w.reviews:>7} {w.decisions:>9} {w.cleared:>8} {w.auto_cleared_pct:>6.1f}% "
              f"{w.human_seconds / 60:>9.0f}  {note:<6} {bar}")
    live = [r for r in m.reviews if not r.sample]
    if live:
        print(f"\nLive reviews:\n{'PR':<4} {'AT':<21} {'DECISIONS':>9} {'CLEARED':>8} {'CONFLICT':>9} {'NEW':>4} {'HUMAN_S':>8}")
        for r in live:
            print(f"{r.pr_id:<4} {r.at:<21} {r.decisions:>9} {r.cleared:>8} {r.conflict:>9} {r.new:>4} {r.human_seconds:>8}")
    print(f"\n{len(m.reviews)} reviews ({samples} sample, {len(live)} live), {m.auto_cleared_pct}% of decisions "
          f"cleared without a human.\nHuman time is an estimate ({metrics.HUMAN_SECONDS_PER_DECISION} s per "
          f"decision not cleared).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m signoff.cli", description="Signoff backend CLI")
    sub = parser.add_subparsers(dest="command", required=True)
    ld = sub.add_parser("load", help="reset Cognee memory to the seed files in data/")
    ld.add_argument("--dataset", help="reload only this dataset (e.g. checkpoints); sign-offs are kept")
    ld.set_defaults(func=_load)
    ask = sub.add_parser("ask", help="ask a question answered from Cognee memory")
    ask.add_argument("question", nargs="+")
    ask.set_defaults(func=_ask)

    ext = sub.add_parser("extract", help="list the decisions in a checkpoint")
    target = ext.add_mutually_exclusive_group(required=True)
    target.add_argument("--pr", type=int, help="PR number from data/prs.json")
    target.add_argument("--checkpoint", help="Entire checkpoint ID")
    ext.add_argument("--refresh", action="store_true", help="ignore the cached result")
    ext.set_defaults(func=_extract)

    rev = sub.add_parser("review", help="check a PR's decisions against team memory")
    rev.add_argument("--pr", type=int, required=True)
    rev.add_argument("--no-memory", action="store_true", help="skip Cognee: every decision is new")
    rev.set_defaults(func=_review)

    so = sub.add_parser("signoff", help="approve a 'new' decision; it becomes a precedent in Cognee")
    so.add_argument("--pr", type=int, required=True)
    so.add_argument("--decision", required=True)
    so.add_argument("--reviewer", required=True)
    so.set_defaults(func=_signoff)

    au = sub.add_parser("audit", help="change-review evidence for a PR")
    au.add_argument("--pr", type=int, required=True)
    au.add_argument("--markdown", help="write the Markdown record to this file")
    au.set_defaults(func=_audit)
    gr = sub.add_parser("graph", help="decision -> evidence -> related items")
    gr.add_argument("--decision", required=True)
    gr.set_defaults(func=_graph)
    wh = sub.add_parser("why", help="why a line exists: Entire checkpoint behind it + Cognee memory about it")
    wh.add_argument("target", help="file:line in this repo, e.g. signoff/verdicts.py:20")
    wh.set_defaults(func=_why)
    me = sub.add_parser("metrics", help="logged reviews and the share cleared without a human (Hotdata)")
    me.add_argument("--reset", action="store_true", help="clear the review log (demo reset)")
    me.add_argument("--load-sample", action="store_true",
                    help="add 6 weeks of synthetic review history (data/sample_reviews.csv, flagged sample)")
    me.set_defaults(func=_metrics)

    args = parser.parse_args(argv)
    try:
        args.func(args)
    except SignoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
