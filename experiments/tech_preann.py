"""Compatibility entry point for experiments.technology.preann."""

if __name__ == "__main__":
    from runpy import run_module

    run_module("experiments.technology.preann", run_name="__main__")
else:
    import sys

    from experiments.technology import preann as implementation

    sys.modules[__name__] = implementation
