"""Command-line entry point for the external LexGuard benchmark."""

import argparse
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from .runner import run_profile
from .schema import load_manifest


_PROFILES = ("ollama-cpu", "ollama-gpu", "groq")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run one server profile against the benchmark corpus")
    run.add_argument("--base-url", required=True, help="LexGuard API base URL")
    run.add_argument("--profile", required=True, metavar="{" + ",".join(_PROFILES) + "}")
    run.add_argument("--manifest", type=Path, required=True, help="benchmark corpus manifest")
    run.add_argument("--output", type=Path, required=True, help="directory for raw.json and observations.csv")
    run.add_argument("--repeats", type=int, default=3, help="measured corpus passes (default: 3)")
    run.add_argument("--warmups", type=int, default=1, help="warm-up corpus passes (default: 1)")
    run.add_argument("--timeout", type=float, default=1800, help="seconds per submitted job (default: 1800)")
    run.add_argument("--dry-run", action="store_true", help="validate the corpus and export a plan without HTTP")
    args = parser.parse_args(argv)

    if args.profile not in _PROFILES:
        run.error("profile must be ollama-cpu, ollama-gpu, or groq")
    try:
        cases, profiles = load_manifest(args.manifest)
    except ValueError:
        run.error("manifest must be valid UTF-8 JSON with supported cases and profiles")
    except OSError:
        run.error("could not read the corpus manifest")
    profile = next((item for item in profiles if item.name == args.profile), None)
    if profile is None:
        run.error("the selected profile is missing from the manifest")
    try:
        profile = replace(profile, base_url=args.base_url)
        rows = run_profile(profile, cases, args.repeats, args.warmups, args.output, args.timeout, args.dry_run)
    except ValueError as exc:
        run.error(str(exc))
    except OSError:
        run.error("could not create or write the benchmark output")
    if args.dry_run:
        print(f"Dry run planned {len(rows)} observations. Wrote raw.json and observations.csv.")
        return 0

    failures = Counter(row.failure_category or "unknown" for row in rows if not row.completed)
    print(f"Completed {len(rows) - sum(failures.values())}/{len(rows)} jobs. Wrote raw.json and observations.csv.")
    if failures:
        print("Failures (" + ", ".join(f"{category}={count}" for category, count in sorted(failures.items())) + ").")
        if failures["network_error"]:
            print("Check that the LexGuard API is reachable at the configured base URL.")
        if failures["timeout"]:
            print("Check server load or adjust --timeout. Timed-out jobs may still be running on the server.")
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())
