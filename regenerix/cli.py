"""Command line.

python -m regenerix run   sut --provider rules            # generate, run, measure, report
python -m regenerix heal  runs/<id> --ui-version v2 --accept
python -m regenerix graph                                  # print the agent graph (Mermaid)

Exit codes: 0 success, 1 the run finished but produced no report, 2 bad input or configuration
(missing folder, invalid spec, provider without an API key, app failed to start), 130 interrupted.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .config import REPO_ROOT, get_settings
from .llm import PROVIDERS


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="regenerix", description="Generate, run and measure tests from an OpenAPI spec and user stories."
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="full pipeline")
    r.add_argument("project", type=Path, help="folder containing regenerix.yaml")
    r.add_argument("--provider", choices=PROVIDERS, default="rules")
    r.add_argument("--out", type=Path, default=None, help="run directory (default: runs/<timestamp>)")
    r.add_argument("--no-ui", action="store_true")
    r.add_argument("--no-mutation", action="store_true")
    r.add_argument("--no-strengthen", action="store_true")
    r.add_argument("--no-compare", action="store_true", help="skip the hand-written suite")

    h = sub.add_parser("heal", help="run a generated suite against a changed UI")
    h.add_argument("run_dir", type=Path)
    h.add_argument("--project", type=Path, default=REPO_ROOT / "sut")
    h.add_argument("--ui-version", default="v2")
    h.add_argument("--accept", action="store_true", help="write proven heals into locators.json")
    h.add_argument("--no-compare", action="store_true")
    h.add_argument("--heal-llm", choices=["anthropic", "openai"], default=None, help="LLM tie-breaker for low-confidence heals")

    sub.add_parser("graph", help="print the pipeline graph as Mermaid")

    args = ap.parse_args(argv)
    if args.cmd == "run" and not args.project.is_dir():
        ap.error(f"project folder not found: {args.project}")
    if args.cmd == "heal" and not (args.run_dir / "suite").is_dir():
        ap.error(f"{args.run_dir} is not a run folder (no suite/ inside); pass runs/<id>")

    try:
        return _dispatch(args)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except (ValueError, RuntimeError, OSError) as exc:
        # Known failure modes (ProjectError, SpecError, ProviderNotConfigured, LLMError, ServerError, bad settings)
        # are reported as one readable line instead of a traceback.
        print(f"error: {exc}", file=sys.stderr)
        return 2


def _dispatch(args: argparse.Namespace) -> int:
    settings = get_settings()

    if args.cmd == "graph":
        from .pipeline import graph_mermaid

        print(graph_mermaid())
        return 0

    if args.cmd == "heal":
        import os

        from .heal import run_heal

        if args.heal_llm:
            os.environ["REGENERIX_HEAL_LLM"] = args.heal_llm
        res = run_heal(args.project, args.run_dir.resolve(), args.ui_version, args.accept, settings, compare=not args.no_compare)
        print(json.dumps({k: v for k, v in res.items() if k != "heals"}, indent=2))
        return 0

    from .pipeline import RunOptions, run_pipeline

    run_dir = (args.out or settings.runs_dir / datetime.now().strftime("%Y%m%d-%H%M%S")).resolve()
    opts = RunOptions(
        provider=args.provider,
        include_ui=not args.no_ui,
        mutation=not args.no_mutation,
        strengthen=not args.no_strengthen,
        compare_handwritten=not args.no_compare,
    )
    report = run_pipeline(args.project, run_dir, opts, replace(settings))
    print(f"\nReport: {run_dir / 'report.md'}")
    print(f"Suite:  {run_dir / 'suite'}")
    return 0 if report else 1


if __name__ == "__main__":
    sys.exit(main())
