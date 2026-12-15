from .cli import main

# Guarded so a spawned crawl process re-importing this module does not
# run the CLI again (see fnscraper/gui/__main__.py).
if __name__ == "__main__":
    raise SystemExit(main())
