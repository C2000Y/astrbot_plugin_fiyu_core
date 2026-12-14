"""Repeat the async traces with a reproducible application clock and RNG."""
import random
import sys
from unittest.mock import patch

import replay_turns
from astrbot_plugin_fiyu_core.core.engine import Engine
from test_delivery import PublishedWaitingTests, SubmissionTests
from test_media_lifecycle import AuthorizationTests, CleanupTests, ProviderTests, WaitTests
from test_turn_control import RaceTests, TurnTests

SEED = 31405
SCENARIOS = {
    "turns": (TurnTests, RaceTests),
    "delivery": (SubmissionTests, PublishedWaitingTests),
    "media": (WaitTests, CleanupTests, AuthorizationTests, ProviderTests),
}
initialize = Engine.__init__


def seeded_engine(self, *args, **kwargs) -> None:
    initialize(self, *args, **kwargs)
    self.rng.seed(SEED)


if __name__ == "__main__":
    cases = SCENARIOS[sys.argv.pop(1)]
    random.seed(SEED)
    # Leave loop.time(), perf_counter and time.monotonic untouched. Individual
    # scenarios still control their own clock steps and delivery seed.
    with patch("time.time", return_value=1_800_000_000), patch.object(
        Engine, "__init__", seeded_engine
    ):
        replay_turns.main(cases)
