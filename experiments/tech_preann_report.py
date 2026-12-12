"""Compatibility entry point for experiments.technology.preann_report."""

if __name__ == "__main__":
    from runpy import run_module

    run_module("experiments.technology.preann_report", run_name="__main__")
else:
    import sys

    from experiments.technology import preann_report as implementation

    sys.modules[__name__] = implementation
