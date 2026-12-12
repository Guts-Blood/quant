"""Compatibility entry point for experiments.supply_chain.grid."""

if __name__ == "__main__":
    from runpy import run_module

    run_module("experiments.supply_chain.grid", run_name="__main__")
else:
    import sys

    from experiments.supply_chain import grid as implementation

    sys.modules[__name__] = implementation
