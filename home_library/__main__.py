"""Project entrypoint for Home Library."""

from .interfaces.telegram.handlers import main

if __name__ == "__main__":
    main.main()
