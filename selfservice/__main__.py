"""Allow running `python3 -m selfservice`."""

from selfservice.app import main

if __name__ == "__main__":
    raise SystemExit(main())
