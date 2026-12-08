#!/usr/bin/env python3
"""Run the whole cola-memo test suite: Python unittest + Node md.js tests.

Usage: python3 tests/run_tests.py
Exit code 0 = everything passed.
"""

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    loader = unittest.TestLoader()
    suite = loader.discover(os.path.join(ROOT, "tests"),
                            pattern="test_*.py")
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    py_ok = result.wasSuccessful()

    print("\n=== Node: md.js renderer tests ===")
    node = subprocess.run(["node", os.path.join(ROOT, "tests", "test_md.js")])
    node_ok = node.returncode == 0

    print("\nRESULT: %s" % (
        "ALL TESTS PASSED" if (py_ok and node_ok) else "FAILURES"))
    return 0 if (py_ok and node_ok) else 1


if __name__ == "__main__":
    sys.exit(main())
