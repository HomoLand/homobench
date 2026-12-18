"""Command-line entry point."""

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

from .report import render_markdown, write_results
from .tracks import TRACKS_DIR, discover_tracks, load_track, verify_track
from .workflows import WORKFLOWS, run_workflow


def _selection(csv: str, choices) -> list[str]:
    names = list(dict.fromkeys(part.strip() for part in csv.split(",")))
    for name in names:
        if name not in choices:
            raise ValueError(f"Unknown selection {name!r}. Choices: {', '.join(choices)}")
    return names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="homobench")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("list", help="List track and workflow IDs")
    verify = sub.add_parser("verify-tracks", help="Validate templates and golden solutions")
    verify.add_argument("--track")
    run = sub.add_parser("run", help="Benchmark a track × workflow matrix")
    run.add_argument("--tracks", required=True, help="Comma-separated track IDs")
    run.add_argument("--workflows", required=True, help="Comma-separated workflow IDs")
    run.add_argument("--mock", action="store_true")
    run.add_argument("--timeout", type=float, default=240, help="Seconds per agent call")
    run.add_argument("--out", type=Path, default=Path("results/run.json"))
    report = sub.add_parser("report", help="Render a saved leaderboard")
    report.add_argument("results", type=Path)
    report.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "report":
            text = render_markdown(json.loads(args.results.read_text(encoding="utf-8")))
            if args.out:
                args.out.parent.mkdir(parents=True, exist_ok=True)
                args.out.write_text(text, encoding="utf-8")
            print(text, end="")
            return 0
        tracks = discover_tracks(TRACKS_DIR)
        if args.command == "list":
            print("Tracks:", *tracks, sep="\n  ")
            print("Workflows:", *WORKFLOWS, sep="\n  ")
            return 0
        if not tracks:
            raise ValueError("No tracks discovered")
        if args.command == "verify-tracks":
            names = _selection(args.track, tracks) if args.track else list(tracks)
            failed = False
            for name in names:
                try:
                    details = verify_track(load_track(tracks[name]))
                    print(f"PASS {name}: {details}")
                except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
                    print(f"FAIL {name}: {error}", file=sys.stderr)
                    failed = True
            return int(failed)
        if not math.isfinite(args.timeout) or args.timeout <= 0:
            raise ValueError("Timeout must be positive and finite")
        workflows = _selection(args.workflows, WORKFLOWS)
        selected = [load_track(tracks[name]) for name in _selection(args.tracks, tracks)]
        results = []
        for track in selected:
            for workflow in workflows:
                print(f"Running {track.id} / {workflow}", flush=True)
                results.append(run_workflow(track, workflow, args.timeout, args.mock))
        write_results(args.out, results, args.mock)
        print(f"Wrote {args.out} and {args.out.with_suffix('.md')}")
        return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"homobench: {error}", file=sys.stderr)
        return 1
