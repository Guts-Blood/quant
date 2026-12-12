"""Compatibility entry point for experiments.technology.sue_report."""

if __name__ == "__main__":
    from runpy import run_module

    run_module("experiments.technology.sue_report", run_name="__main__")
else:
    import sys

    from experiments.technology import sue_report as implementation

    sys.modules[__name__] = implementation
