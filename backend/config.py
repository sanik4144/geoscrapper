import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


def load_config():
    load_dotenv(ROOT / ".env")


def data_directory():
    return Path(os.environ.get("GEOSCRAPER_DATA", ROOT / "data")).resolve()
