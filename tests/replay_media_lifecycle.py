"""Replay ownership, cancellation and usage on fresh event loops."""
from replay_turns import main
from test_media_lifecycle import AuthorizationTests, CleanupTests, ProviderTests, WaitTests


if __name__ == "__main__":
    main((WaitTests, CleanupTests, AuthorizationTests, ProviderTests))
