"""Compatibility entry point for experiments.technology.sue."""

if __name__ == "__main__":
    from runpy import run_module

    run_module("experiments.technology.sue", run_name="__main__")
else:
    import sys

    from experiments.technology import sue as implementation

    sys.modules[__name__] = implementation
