"""Compare Store returns, database fingerprints and failure boundaries on fresh databases."""
from replay_turns import main
from test_store_replay import StoreTests


if __name__ == "__main__":
    main((StoreTests,))
