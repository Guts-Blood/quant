"""Seal or replay a paired forecast experiment, without contacting any model or data provider."""

import argparse
from pathlib import Path

from ..hypothesis_daily import encoded, read
from .ledger import append, load, register, replay


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path("research/forecasts"))
    parser.add_argument("action", choices=["register", "predict", "resolve", "score"])
    parser.add_argument(
        "input", help="draft JSON path, or a batch identifier for score"
    )
    args = parser.parse_args()
    try:
        if args.action == "score":
            print(encoded(replay(*load(args.root, args.input))), end="")
        elif args.action == "register":
            print(register(args.root, read(args.input)))
        else:
            print(append(args.root, args.action, read(args.input)))
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
