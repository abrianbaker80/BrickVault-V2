"""Exercise Workbench on the installed opening valuation and settled order."""

from pathlib import Path
from tempfile import TemporaryDirectory

from verify_opening_financials import isolated_instance, local_port, probe_listener, verify
from verify import run_workbench_tests


if __name__ == "__main__":
    with TemporaryDirectory(prefix="bv-m8-opening-valuation-") as root:
        with isolated_instance(Path(root), "workbench", local_port(probe_listener)) as instance:
            verify(instance, complete_terms=True, workbench=run_workbench_tests)
    print("Opening valuation, unassigned amounts and settlement evidence verified in Workbench.")
