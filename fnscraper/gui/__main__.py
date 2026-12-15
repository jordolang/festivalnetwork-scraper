import sys

from . import main

# Guarded: the crawl runs in a spawned process, and spawn re-imports the
# parent's main module (as "__mp_main__").  Unguarded, every scrape would
# open a second window.
if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
