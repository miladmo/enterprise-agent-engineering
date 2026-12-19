"""Run a grid of conditions over the same episode seeds and write results.

A TOML file defines the world, the costs, the grid of conditions and the
prespecified contrasts. Every condition runs on identical seeds, so contrasts
are paired. Outputs:

``episodes.jsonl``  one record per episode and condition
``summary.json``    per-condition summaries with bootstrap intervals and contrasts
``summary.md``      the same as readable tables
"""

from __future__ import annotations

import itertools
import json
import tomllib
from dataclasses import asdict, fields
from pathlib import Path

from . import __version__
from .metrics import bootstrap_ci, paired_difference, summarize
from .runner import Condition, run_episode
from .world import WorldConfig, generate_scenario

SUMMARY_KEYS = ("success_rate", "step_accuracy", "utility_per_episode", "questions_per_episode",
                "duplicate_questions_per_episode", "escalation_precision", "escalation_recall",
                "context_losses_per_episode", "brier", "ece")


def load_experiment(path: str | Path) -> dict:
    with Path(path).open("rb") as fh:
        spec = tomllib.load(fh)
    for key in ("experiment", "grid"):
        if key not in spec:
            raise ValueError(f"Missing [{key}] in experiment file.")
    return spec


def _world(spec: dict) -> WorldConfig:
    raw = dict(spec.get("world", {}))
    if "needs_per_step" in raw:
        raw["needs_per_step"] = tuple(raw["needs_per_step"])
    for key in ("roles", "domains"):
        if key in raw:
            raw[key] = tuple(raw[key])
    unknown = set(raw) - {f.name for f in fields(WorldConfig)}
    if unknown:
        raise ValueError(f"Unknown [world] keys: {sorted(unknown)}")
    return WorldConfig(**raw)


def conditions(spec: dict) -> list[Condition]:
    grid = spec["grid"]
    base = dict(spec.get("costs", {}))
    keys = list(grid)
    out = []
    for combo in itertools.product(*(grid[k] for k in keys)):
        out.append(Condition(**base, **dict(zip(keys, combo))))
    return out


def run_experiment(spec: dict, out_dir: str | Path | None = None) -> dict:
    exp = spec["experiment"]
    world = _world(spec)
    seeds = list(range(exp["seed_start"], exp["seed_start"] + exp["episodes"]))
    scenarios = {seed: generate_scenario(seed, world) for seed in seeds}
    by_condition: dict[str, list[dict]] = {}
    for cond in conditions(spec):
        by_condition[cond.label] = [run_episode(scenarios[s], cond, s, world) for s in seeds]
    n_boot = exp.get("bootstrap", 2000)
    summary = {}
    for label, records in by_condition.items():
        s = summarize(records)
        s["success_rate_ci95"] = list(bootstrap_ci([r["success"] for r in records], n_boot))
        s["utility_ci95"] = list(bootstrap_ci([r["utility"] for r in records], n_boot))
        summary[label] = s
    contrasts = []
    for c in spec.get("contrasts", []):
        for metric in c["metrics"]:
            result = paired_difference(by_condition[c["a"]], by_condition[c["b"]], metric, n_boot)
            contrasts.append({"id": c["id"], "a": c["a"], "b": c["b"], **result})
    result = {"experiment": exp["name"], "jch_version": __version__, "world": asdict(world),
              "episodes": len(seeds), "seeds": [seeds[0], seeds[-1]], "conditions": summary,
              "contrasts": contrasts}
    if out_dir is not None:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        with (out / "episodes.jsonl").open("w", encoding="utf-8") as fh:
            for records in by_condition.values():
                for r in records:
                    fh.write(json.dumps(r, sort_keys=True) + "\n")
        (out / "summary.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                          encoding="utf-8")
        (out / "summary.md").write_text(render_markdown(result), encoding="utf-8")
    return result


def _fmt(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def render_markdown(result: dict) -> str:
    lines = [f"# {result['experiment']}", "",
             f"{result['episodes']} episodes per condition, seeds {result['seeds'][0]} to {result['seeds'][1]}.", "",
             "| Condition | " + " | ".join(SUMMARY_KEYS) + " |",
             "|---|" + "---:|" * len(SUMMARY_KEYS)]
    for label, s in result["conditions"].items():
        lines.append(f"| {label} | " + " | ".join(_fmt(s[k]) for k in SUMMARY_KEYS) + " |")
    if result["contrasts"]:
        lines += ["", "## Prespecified contrasts (b minus a, paired, 95 % bootstrap interval)", "",
                  "| Id | a | b | Metric | Difference | 95 % interval |", "|---|---|---|---|---:|---|"]
        for c in result["contrasts"]:
            lines.append(f"| {c['id']} | {c['a']} | {c['b']} | {c['metric']} | {c['mean_difference']:.3f} | "
                         f"[{c['ci95'][0]:.3f}, {c['ci95'][1]:.3f}] |")
    return "\n".join(lines) + "\n"
