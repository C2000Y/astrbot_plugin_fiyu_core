"""Repeat the phase tests on fresh loops and compare normalized traces."""
import argparse
import json
import unittest

import test_turn_control


def main(classes=(test_turn_control.TurnTests, test_turn_control.RaceTests)):
    parser = argparse.ArgumentParser()
    parser.add_argument("--rounds", type=int, default=1)
    args = parser.parse_args()
    baseline = {}
    for _ in range(args.rounds):
        for cls in classes:
            for name in unittest.defaultTestLoader.getTestCaseNames(cls):
                case = cls(name)
                result = unittest.TestResult()
                case.run(result)
                if not result.wasSuccessful() or result.skipped:
                    raise AssertionError((name, result.errors, result.failures, result.skipped))
                line = json.dumps([name, case.snapshot], ensure_ascii=False, sort_keys=True)
                if line != baseline.setdefault(name, line):
                    raise AssertionError((baseline[name], line))
                print(line, flush=True)


if __name__ == "__main__":
    main()
