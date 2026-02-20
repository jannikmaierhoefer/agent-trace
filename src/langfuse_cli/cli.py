from __future__ import annotations

import argparse

from .app import disable_command, enable_command, status_command, traces_command


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="langfuse")
    subparsers = parser.add_subparsers(dest="command", required=True)

    enable = subparsers.add_parser("enable", help="Enable repo-local git-linked Langfuse tracing.")
    enable.add_argument("--host", type=str, help="Langfuse host URL.")
    enable.add_argument("--project", type=str, help="Optional Langfuse project identifier.")
    enable.add_argument("--public-key", type=str, help="Langfuse public key.")
    enable.add_argument("--secret-key", type=str, help="Langfuse secret key.")
    enable.add_argument("--yes", action="store_true", help="Non-interactive setup.")
    enable.add_argument("--non-interactive", action="store_true", help="Non-interactive setup.")
    enable.add_argument("--write-gitignore", action="store_true", help="Append recommended .gitignore entries.")
    enable.add_argument("--dry-run", action="store_true", help="Show what would change without writing files.")
    enable.set_defaults(func=enable_command)

    disable = subparsers.add_parser("disable", help="Disable repo-local Langfuse hooks.")
    disable.add_argument("--remove-files", action="store_true", help="Remove installed hook files.")
    disable.add_argument("--purge", action="store_true", help="Delete .langfuse/traces/ manifests.")
    disable.set_defaults(func=disable_command)

    status = subparsers.add_parser("status", help="Show setup health.")
    status.add_argument("--json", action="store_true", help="JSON output.")
    status.set_defaults(func=status_command)

    traces = subparsers.add_parser("traces", help="List trace manifests in this repository.")
    traces.add_argument("--limit", type=int, default=20, help="Maximum rows to show.")
    traces.add_argument("--since", type=str, help="Filter by age (e.g. 24h, 7d) or ISO timestamp.")
    traces.add_argument("--open", type=int, help="Open trace URL by 1-based index from the list.")
    traces.add_argument("--json", action="store_true", help="JSON output.")
    traces.set_defaults(func=traces_command)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
