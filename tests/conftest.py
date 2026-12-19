"""Pin regression tests to the historical data they were written against."""
from pathlib import Path
from pactbot import data

data.LOCAL_FILE = Path(__file__).parent / "fixtures" / "league.json"
