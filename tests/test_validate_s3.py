import json
import os

import pytest

from pactbot.batch import _warnings
from pactbot.validate import validate_game

PATH = os.environ.get("PACT_S3_FIXTURE")


@pytest.mark.skipif(not PATH, reason="PACT_S3_FIXTURE not set")
def test_real_season_is_clean():
    games = json.load(open(PATH))
    known = {p["p"] for g in games for s in g["sides"] for p in s["players"]}
    for g in games:
        assert validate_game(g, known) == ([], []), g.get("id")
        assert _warnings(g) == [], g.get("id")
