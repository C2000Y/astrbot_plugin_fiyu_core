"""Run deterministic Dota queries and synchronization against the tree on PYTHONPATH."""
from replay_turns import main
from test_dota_replay import DotaReplayTests


if __name__ == "__main__":
    main((DotaReplayTests,))
