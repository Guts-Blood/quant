"""Compatibility entry point for experiments.expectations.pilot."""

if __name__ == "__main__":
    from runpy import run_module

    run_module("experiments.expectations.pilot", run_name="__main__")
else:
    import sys

    from experiments.expectations import pilot as implementation

    sys.modules[__name__] = implementation
