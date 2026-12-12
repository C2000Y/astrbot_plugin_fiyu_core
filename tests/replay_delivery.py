"""Replay delivery scenarios on fresh loops with the same trace checks as R4-B."""
from replay_turns import main
from test_delivery import PublishedWaitingTests, SubmissionTests


if __name__ == "__main__":
    main((SubmissionTests, PublishedWaitingTests))
