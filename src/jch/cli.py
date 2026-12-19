"""Command line interface.

    eae run path/to/experiment.toml --out results/local
    eae check path/to/experiment.toml results/local   # rerun and compare
    eae demo                                                     # one episode, step by step
    eae llm-episode --base-url URL --model NAME [--seed 1]       # one episode with LLM agents
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

from .experiment import load_experiment, run_experiment
from .runner import Condition, run_episode
from .world import generate_scenario


def _print_episode(record: dict) -> None:
    keys = ("condition", "success", "steps_correct", "questions", "duplicate_questions", "context_losses",
            "utility", "parse_errors")
    print(json.dumps({k: record[k] for k in keys}))
    for step in record["steps"]:
        print(f"  step {step['step'] + 1} ({step['role']}, impact {step['impact']}): "
              f"{'correct' if step['correct'] else 'wrong'}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="eae", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("run", help="run an experiment file")
    pr.add_argument("experiment")
    pr.add_argument("--out", required=True)
    pc = sub.add_parser("check", help="rerun an experiment and compare with stored results")
    pc.add_argument("experiment")
    pc.add_argument("results")
    pd = sub.add_parser("demo", help="run one scripted episode per condition")
    pd.add_argument("--seed", type=int, default=7)
    pt = sub.add_parser("trace", help="compare two scripted context mechanisms with decision traces")
    pt.add_argument("--seed", type=int, default=7)
    pt.add_argument("--policy", choices=("never", "always", "threshold", "voi"), default="voi")
    pt.add_argument("--format", choices=("markdown", "json"), default="markdown")
    pl = sub.add_parser("llm-episode", help="run one episode with LLM agents (API key from env)")
    pl.add_argument("--base-url", required=True)
    pl.add_argument("--model", required=True)
    pl.add_argument("--api-key-env", default="JCH_API_KEY")
    pl.add_argument("--max-calls", type=int, default=20, help="maximum model request attempts per episode")
    pl.add_argument("--max-tokens", type=int, default=64, help="requested output token ceiling per call")
    pl.add_argument("--timeout", type=float, default=60, help="socket timeout in seconds")
    pl.add_argument("--seed", type=int, default=7)
    pl.add_argument("--context", choices=("ledger", "message"), default="ledger")
    pl.add_argument("--policy", choices=("never", "always", "threshold", "voi"), default="voi")
    tool = sub.add_parser("tool-episode", help="run a synthetic IT workflow with native model tool calls")
    tool.add_argument("--base-url", required=True)
    tool.add_argument("--model", required=True)
    tool.add_argument("--api-key-env", default="JCH_API_KEY")
    tool.add_argument("--max-calls", type=int, default=6)
    tool.add_argument("--max-tokens", type=int, default=256)
    tool.add_argument("--timeout", type=float, default=60)
    tool.add_argument("--review-db", help="persist the synthetic request in a local SQLite database")
    for action in ("prepare", "show", "revise", "decide", "audit"):
        rp = sub.add_parser(f"review-{action}", help=f"local operator review: {action}")
        rp.add_argument("--db", required=True)
        if action in ("revise", "decide"):
            rp.add_argument("--version", type=int, required=True)
            rp.add_argument("--digest", required=True)
            rp.add_argument("--reviewer", required=True, help="local operator label (not authenticated)")
        if action == "revise":
            rp.add_argument("--justification", required=True)
        if action == "decide":
            rp.add_argument("--decision", choices=("approve", "reject"), required=True)
    pe = sub.add_parser("eval", help="run a versioned offline agent regression evaluation")
    pe.add_argument("--suite", required=True)
    pe.add_argument("--out", required=True)
    pe.add_argument("--timing", action="store_true", help="include local wall time, not model latency")
    ps = sub.add_parser("serve", help="start the local synthetic agent engineering dashboard")
    ps.add_argument("--db", default="eae-demo.sqlite")
    ps.add_argument("--suite", default="evals/onboarding_v1.json")
    ps.add_argument("--host", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    ps.add_argument("--port", type=int, default=8080)
    pp = sub.add_parser("support-pilot", help="synthetic industrial support pilot; offline by default")
    mode = pp.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="estimate bounded pilot, no model calls")
    mode.add_argument("--live", action="store_true", help="explicitly request external model calls")
    pp.add_argument("--authorize-live", action="store_true", help="affirm the selected paid pilot")
    pp.add_argument("--budget-usd", help="explicitly approved local spending envelope (maximum 5 USD)")
    pp.add_argument("--cases", type=int, default=5, choices=range(1, 6))
    pp.add_argument("--repeats", type=int, default=2, choices=(1, 2))
    args = ap.parse_args(argv)

    if args.cmd == "support-pilot":
        from .pilot_budget import MODEL, PRICE_DATE, MAX_INPUT_ESTIMATE, MAX_COMPLETION, MAX_TURNS, planned_cost, validate_budget
        from .support_pilot import offline_pilot, live_pilot

        try:
            if args.plan:
                result = {"mode": "plan_no_calls", "model": MODEL, "price_date": PRICE_DATE,
                          "cases": args.cases, "repeats": args.repeats,
                          "max_calls": args.cases * args.repeats * MAX_TURNS,
                          "input_estimate_per_call": MAX_INPUT_ESTIMATE, "max_completion_tokens": MAX_COMPLETION,
                          "planning_reserve_usd_including_margin": str(planned_cost(args.cases, args.repeats))}
            elif args.live:
                if not args.authorize_live or args.budget_usd is None:
                    raise ValueError("Live pilot requires --authorize-live and an explicitly approved --budget-usd.")
                result = live_pilot(args.cases, args.repeats, validate_budget(args.budget_usd))
            else:
                result = offline_pilot()
            print(json.dumps(result, indent=2))
            if args.plan:
                return 0
            return 0 if all(case["passed"] for case in result["cases"]) and not result.get("stopped") else 1
        except ValueError as error:
            print(f"Pilot stopped: {error}", file=sys.stderr)
            return 2
    if args.cmd == "serve":
        import os
        import sqlite3
        from .demo_server import serve
        from .reviews import ReviewError

        try:
            serve(args.db, args.suite, args.host, args.port, os.environ.get("EAE_OPERATOR_TOKEN"))
        except (ValueError, OSError, ReviewError, sqlite3.Error):
            print("Dashboard could not start; check token, port, database and suite configuration.", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "eval":
        from .agent_evals import EvalConfigError, evaluate, load_suite, render_eval

        try:
            report = evaluate(load_suite(args.suite), measure_timing=args.timing)
            out = Path(args.out)
            out.mkdir(parents=True, exist_ok=True)
            (out / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n",
                                             encoding="utf-8")
            (out / "report.md").write_text(render_eval(report), encoding="utf-8")
        except (EvalConfigError, OSError) as error:
            print(f"Evaluation failed: {error}", file=sys.stderr)
            return 2
        metrics = report["metrics"]
        print(f"{metrics['passed']}/{metrics['cases']} regression cases passed -> {out}")
        return 1 if metrics["failed"] else 0
    if args.cmd == "run":
        result = run_experiment(load_experiment(args.experiment), args.out)
        print(f"{len(result['conditions'])} conditions x {result['episodes']} episodes -> {args.out}")
        return 0
    if args.cmd == "check":
        stored = json.loads((Path(args.results) / "summary.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            run_experiment(load_experiment(args.experiment), tmp)
            fresh = json.loads((Path(tmp) / "summary.json").read_text())
        stored.pop("jch_version", None)
        fresh.pop("jch_version", None)
        if stored != fresh:
            print("Results differ from the stored summary.", file=sys.stderr)
            return 1
        print("Stored results reproduced exactly.")
        return 0
    if args.cmd == "demo":
        scenario = generate_scenario(args.seed)
        print(f"Scenario {scenario.scenario_id}: {len(scenario.steps)} steps")
        for context in ("message", "ledger"):
            for policy in ("never", "threshold", "voi"):
                _print_episode(run_episode(scenario, Condition(context=context, policy=policy), args.seed))
        return 0
    if args.cmd == "trace":
        from .trace import render_report

        scenario = generate_scenario(args.seed)
        records = [run_episode(scenario, Condition(context=context, policy=args.policy),
                               args.seed, trace=True) for context in ("message", "ledger")]
        if args.format == "json":
            print(json.dumps(records, indent=2))
        else:
            print(render_report(records), end="")
        return 0
    if args.cmd.startswith("review-"):
        import sqlite3
        from .reviews import PersistentITService, ReviewError, ReviewStore

        try:
            if args.cmd != "review-prepare" and not Path(args.db).is_file():
                raise ReviewError("Review database does not exist; prepare a request first.")
            store = ReviewStore(args.db)
            if args.cmd == "review-prepare":
                result = PersistentITService(store).execute("create_access_request",
                                                           '{"profile":"analyst_readonly"}')
            elif args.cmd == "review-show":
                result = store.get()
                if result is None:
                    raise ReviewError("No review request exists.")
            elif args.cmd == "review-audit":
                result = store.audit()
            elif args.cmd == "review-revise":
                result = store.revise(version=args.version, digest=args.digest,
                                      justification=args.justification, reviewer=args.reviewer)
            else:
                result = store.decide(version=args.version, digest=args.digest,
                                      decision=args.decision, reviewer=args.reviewer)
            print(json.dumps(result, indent=2))
            return 0
        except ReviewError as error:
            print(f"Review rejected: {error}", file=sys.stderr)
            return 1
        except sqlite3.Error:
            print("Local database operation failed.", file=sys.stderr)
            return 1
    if args.cmd == "tool-episode":
        from .backends import BackendError, OpenAICompatibleBackend
        from .enterprise_tools import MockITService
        from .tool_agent import run_tool_episode

        try:
            backend = OpenAICompatibleBackend(args.base_url, args.model, args.api_key_env,
                                              max_tokens=args.max_tokens, timeout=args.timeout,
                                              max_calls=args.max_calls)
        except BackendError as error:
            print(f"Episode aborted: {error}", file=sys.stderr)
            return 1
        import sqlite3
        from .reviews import PersistentITService, ReviewError, ReviewStore

        try:
            service = PersistentITService(ReviewStore(args.review_db)) if args.review_db else MockITService()
            result = run_tool_episode(backend, service, "Prepare access for the assigned case.")
        except (sqlite3.Error, ReviewError):
            print("Local review persistence failed; inspect the database before retrying.", file=sys.stderr)
            print(json.dumps({"model_usage": backend.usage.summary()}), file=sys.stderr)
            return 1
        result["model_usage"] = backend.usage.summary()
        print(json.dumps(result, indent=2))
        return 0 if result["status"] == "finished" and result["draft_exists"] else 1
    if args.cmd == "llm-episode":
        from .agents import LLMAgent
        from .backends import BackendError, OpenAICompatibleBackend

        backend = None
        try:
            backend = OpenAICompatibleBackend(args.base_url, args.model, args.api_key_env,
                                              max_tokens=args.max_tokens, timeout=args.timeout,
                                              max_calls=args.max_calls)
            scenario = generate_scenario(args.seed)
            record = run_episode(scenario, Condition(context=args.context, policy=args.policy), args.seed,
                                 agent_factory=lambda role: LLMAgent(role, backend, role))
        except BackendError as error:
            print(f"Episode aborted: {error}", file=sys.stderr)
            if backend is not None:
                print(json.dumps({"model_usage": backend.usage.summary()}), file=sys.stderr)
            return 1
        # No calibration claim: the confidence is model-reported.
        record["condition"] = f"{args.context}/{args.policy}/model-reported"
        _print_episode(record)
        print(json.dumps({"model_usage": backend.usage.summary()}))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
