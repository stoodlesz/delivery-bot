"""Where the bot keeps its state: the database, the mail tokens, and the .env file.

By default this is the project folder, which suits running on your own machine.
Set DATA_DIR to put that state somewhere else, for example a mounted volume when the bot
runs in Docker. The folder must exist and must be writable by the bot.
"""
import json
import os
from pathlib import Path

PROJECT_DIR = Path(__file__).parent
DATA_DIR = Path(os.environ.get("DATA_DIR") or PROJECT_DIR)


def _load_env_file():
    """Read KEY=VALUE lines from DATA_DIR/.env into the environment. Variables that are already
    set (e.g. by Docker) win over the file. Runs at import so every module sees the settings."""
    env_file = DATA_DIR / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


_load_env_file()


# Countries that count as home. Parcels from these are not flagged as international.
# Set HOME_COUNTRIES in .env as comma-separated ISO codes, e.g. HOME_COUNTRIES=DE,AT.
HOME_COUNTRIES = {c.strip().upper() for c in os.environ.get("HOME_COUNTRIES", "").split(",") if c.strip()}


def _load_retailer_aliases():
    """Shops whose parcels are fulfilled by someone else, read from retailers.json in DATA_DIR.
    The file maps a fragment of the sender's address or the subject to the name to show.
    Example file: retailers.example.json. Missing file means no aliases."""
    path = DATA_DIR / "retailers.json"
    if not path.exists():
        return {}
    return {str(k).lower(): str(v) for k, v in json.loads(path.read_text()).items()}


RETAILER_ALIASES = _load_retailer_aliases()
