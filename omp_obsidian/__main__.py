"""Entry point for both omp-obsidian and python -m omp_obsidian."""

import argparse
import os
from pathlib import Path
import sys

from . import core, integration, librarian, search


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="omp-obsidian", description="Local Markdown knowledge tools")
    parser.add_argument(
        "--vault", type=Path, default=os.getenv("OMP_OBSIDIAN_VAULT") or "~/Documents/OMP Knowledge",
        help="vault path (default: $OMP_OBSIDIAN_VAULT or ~/Documents/OMP Knowledge)",
    )
    commands = parser.add_subparsers(required=True)
    for module in (core, search, librarian, integration):
        module.register(commands)
    args = parser.parse_args(argv)
    try:
        args.vault = core.vault_path(args.vault)
        if getattr(args, "requires_vault", True):
            core.require_vault(args.vault)
        return args.func(args)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"{parser.prog}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
