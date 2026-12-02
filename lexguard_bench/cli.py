"""Command-line entry point for the external LexGuard benchmark."""

import argparse
from collections import Counter
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from .runner import PROFILE_ERROR, SUPPORTED_PROFILES, run_profile
from .schema import load_manifest


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse diagnostics may include arbitrary tokens supplied by the caller.
        self.validation_error("invalid command-line arguments. See --help for usage.")

    def validation_error(self, message: str) -> None:
        super().error(message)


def main(argv: Sequence[str] | None = None) -> int:
    parser = _ArgumentParser(prog="python -m lexguard_bench.cli", description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("run", help="run one server profile against the benchmark corpus", allow_abbrev=False)
    run.add_argument("--base-url", required=True, help="LexGuard API base URL")
    run.add_argument("--profile", required=True, metavar="{" + ",".join(SUPPORTED_PROFILES) + "}")
    run.add_argument("--manifest", type=Path, required=True, help="benchmark corpus manifest")
    run.add_argument("--output", type=Path, required=True, help="directory for raw.json and observations.csv")
    run.add_argument("--repeats", type=int, default=3, help="measured corpus passes (default: 3)")
    run.add_argument("--warmups", type=int, default=1, help="warm-up corpus passes (default: 1)")
    run.add_argument("--timeout", type=float, default=1800, help="seconds per submitted job (default: 1800)")
    run.add_argument("--dry-run", action="store_true", help="validate the corpus and export a plan without HTTP")
    args = parser.parse_args(argv)

    if args.profile not in SUPPORTED_PROFILES:
        run.validation_error(PROFILE_ERROR)
    try:
        cases, profiles = load_manifest(args.manifest)
    except ValueError:
        run.validation_error("manifest must be valid UTF-8 JSON with supported cases and profiles")
    except OSError:
        run.validation_error("could not read the corpus manifest")
    profile = next((item for item in profiles if item.name == args.profile), None)
    if profile is None:
        run.validation_error("the selected profile is missing from the manifest")
    try:
        profile = replace(profile, base_url=args.base_url)
    except ValueError:
        run.validation_error("base URL must be HTTP(S) without credentials, query or fragment")
    try:
        rows = run_profile(profile, cases, args.repeats, args.warmups, args.output, args.timeout, args.dry_run)
    except ValueError:
        run.validation_error("check the repeat, warm-up and timeout ranges and the corpus case inputs")
    except OSError:
        run.validation_error("could not create or write the benchmark output")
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
