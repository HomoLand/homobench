"""Command-line entry point."""

import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

from .auth import login
from .bundle import build_leaderboard, pack_run, regrade_bundle, submit_bundle, write_json
from .detect import detect, format_detection
from .recipes import expand_recipe_efforts, list_recipes, load_recipe, validate_compatibility
from .report import render_markdown, write_results
from .tracks import TRACKS_DIR, discover_tracks, load_track, verify_track
from .workflows import WORKFLOWS, run_recipe

WARNING = ("Warning: coding-track regrade executes submitted Python code. "
           "Only run trusted submissions or use an isolated, secret-free environment.")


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
    discovery = sub.add_parser("detect", help="List local harnesses, model IDs and recommended recipes")
    discovery.add_argument("--json", action="store_true")
    signin = sub.add_parser("login", help="Authorize Arena submissions via GitHub device flow")
    signin.add_argument("--endpoint", required=True)
    verify = sub.add_parser("verify-tracks", help="Validate templates and golden solutions")
    verify.add_argument("--track")
    run = sub.add_parser("run", help="Benchmark a track × workflow matrix")
    run.add_argument("--tracks", required=True, help="Comma-separated track IDs")
    selection = run.add_mutually_exclusive_group(required=True)
    selection.add_argument("--workflows", help="Comma-separated v0.1 workflow IDs")
    selection.add_argument("--recipes", "--recipe", help="Comma-separated recipe IDs or JSON paths")
    run.add_argument("--efforts", help="Comma-separated effort tiers to sweep for solo --recipes (e.g. low,medium,high,xhigh)")
    run.add_argument("--mock", action="store_true")
    run.add_argument("--timeout", type=float, default=0, help="Seconds per agent call (default 0 = unlimited; pass >0 to cap)")
    run.add_argument("--out", type=Path, default=Path("results/run.json"))
    report = sub.add_parser("report", help="Render a saved leaderboard")
    report.add_argument("results", type=Path)
    report.add_argument("--out", type=Path)
    sub.add_parser("recipes", help="List built-in Arena recipes")
    pack = sub.add_parser("pack", help="Package a saved run as Bundle v1")
    pack.add_argument("results", type=Path)
    pack.add_argument("--author", required=True)
    pack.add_argument("--author-github-login")
    pack.add_argument("--author-avatar-url")
    pack.add_argument("--author-profile-url")
    pack.add_argument("--notes", default="")
    pack.add_argument("--out", type=Path, required=True)
    pack.add_argument("--allow-mock-for-test", action="store_true")
    regrade = sub.add_parser("regrade", help="Replay a submission without agents")
    regrade.add_argument("bundle", type=Path)
    regrade.add_argument("--allow-hash-mismatch", action="store_true")
    regrade.add_argument("--out", type=Path)
    submit = sub.add_parser("submit", help="Upload a submission to an Arena endpoint")
    submit.add_argument("bundle", type=Path)
    submit.add_argument("--endpoint", "--api", required=True)
    submit.add_argument("--timeout", type=float, default=30)
    submit.add_argument("--token", help="Override the saved Arena token; prefer login")
    board = sub.add_parser("build-leaderboard", help="Regrade submissions and write LeaderboardPayload v2")
    board.add_argument("paths", type=Path, nargs="*")
    board.add_argument("--submissions", type=Path, nargs="+")
    board.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "detect":
            data = detect()
            print(json.dumps(data, ensure_ascii=False) if args.json else format_detection(data))
            return 0
        if args.command == "login":
            print(f"Signed in as {login(args.endpoint)}")
            return 0
        if args.command == "recipes":
            for recipe in list_recipes():
                print(f"{recipe.id}\t{recipe.topology}\t{recipe.name}")
            return 0
        if args.command == "pack":
            pack_run(args.results, args.out, args.author, args.notes, args.allow_mock_for_test,
                     author_github_login=args.author_github_login, author_avatar_url=args.author_avatar_url,
                     author_profile_url=args.author_profile_url)
            print(f"Wrote {args.out}")
            return 0
        if args.command == "submit":
            print(json.dumps(submit_bundle(args.bundle, args.endpoint, args.timeout, args.token), ensure_ascii=False))
            return 0
        if args.command in ("regrade", "build-leaderboard"):
            print(WARNING, file=sys.stderr, flush=True)
            if args.command == "build-leaderboard":
                paths = args.paths + (args.submissions or [])
                payload = build_leaderboard(paths or [Path("submissions")], args.out)
                print(f"Wrote {len(payload['entries'])} entries to {args.out}")
                return 0
            result = regrade_bundle(args.bundle, args.allow_hash_mismatch)
            if args.out:
                write_json(args.out, result)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return int(result["trust_tier"] == "rejected")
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
        if not math.isfinite(args.timeout) or args.timeout < 0:
            raise ValueError("Timeout must be nonnegative and finite")
        choices = (_selection(args.workflows, WORKFLOWS) if args.workflows is not None
                   else dict.fromkeys(part.strip() for part in args.recipes.split(",")))
        recipes = [load_recipe(value) for value in choices]
        if args.efforts is not None:
            if args.workflows is not None:
                raise ValueError("--efforts can only be used with --recipes, not --workflows")
            efforts = [part.strip() for part in args.efforts.split(",")]
            recipes = [item for recipe in recipes for item in expand_recipe_efforts(recipe, efforts)]
        if len({r.id for r in recipes}) != len(recipes):
            raise ValueError("Different recipe selections use the same id")
        selected = [load_track(tracks[name]) for name in _selection(args.tracks, tracks)]
        matrix = [(track, recipe) for track in selected for recipe in recipes]
        for track, recipe in matrix:
            validate_compatibility(recipe, track)
        results = []
        for track, recipe in matrix:
            print(f"Running {track.id} / {recipe.id}", flush=True)
            results.append(run_recipe(track, recipe, args.timeout, args.mock))
        write_results(args.out, results, args.mock)
        print(f"Wrote {args.out} and {args.out.with_suffix('.md')}")
        return 0
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError) as error:
        print(f"homobench: {error}", file=sys.stderr)
        return 1
