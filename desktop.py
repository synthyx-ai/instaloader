"""Source and frozen entry point. The upstream CLI remains independent."""

from instavault.main import main

if __name__ == "__main__":
    raise SystemExit(main())
