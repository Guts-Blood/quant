"""Compatibility entry point for experiments.cash_flow.filings."""

if __name__ == "__main__":
    from runpy import run_module

    run_module("experiments.cash_flow.filings", run_name="__main__")
else:
    import sys

    from experiments.cash_flow import filings as implementation

    sys.modules[__name__] = implementation
