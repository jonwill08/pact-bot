import asyncio
import types
from unittest.mock import AsyncMock, MagicMock

from pactbot.identity import Identity, label, lookup

TAGS = ["omgimsobricked", "cutcarter", "EmanDaGawd2140", "jolo117", "Sam_iwnl1", "LILVEEJR"]
ALIASES = {"Jonny Boy": "omgimsobricked", "Mr. 2ndHalf": "EmanDaGawd2140", "Vee": "LILVEEJR"}


def test_lookup_order():
    links = {"by_id": {"42": "jolo117"}, "by_name": {"Big Jo": "jolo117"}}
    assert lookup(42, ["anything"], links, ALIASES, TAGS) == ("jolo117", "linked")
    assert lookup(1, ["Big Jo"], links, ALIASES, TAGS) == ("jolo117", "linked")
    assert lookup(2, ["cutcarter"], links, ALIASES, TAGS) == ("cutcarter", "gamertag")
    assert lookup(3, ["Jonny Boy", "cassiusclayed"], links, ALIASES, TAGS) == ("omgimsobricked", "alias")
    assert lookup(4, ["Mr. 2ndHalf"], links, ALIASES, TAGS) == ("EmanDaGawd2140", "alias")
    assert lookup(5, ["sam iwnl1"], links, ALIASES, TAGS) == ("Sam_iwnl1", "gamertag")
    assert lookup(6, ["Random Dude"], links, ALIASES, TAGS) == (None, "")


def test_labels():
    assert label("Jonny Boy", "omgimsobricked") == "Jonny Boy [omgimsobricked]"
    assert label("cutcarter", "cutcarter") == "cutcarter"
    assert label("Random", None) == "Random [gamertag unknown]"


def _ids():
    agent = MagicMock()
    agent.get_state = AsyncMock(return_value={})
    agent.put_state = AsyncMock(return_value=True)
    league = MagicMock()
    league.raw = {"aliases": ALIASES}
    league.all_players.return_value = TAGS
    league.resolve = lambda q: next((t for t in TAGS if t.lower() == q.lower()), None)
    return Identity(agent, league)


def test_link_then_label_and_directory():
    ids = _ids()
    user = types.SimpleNamespace(id=99, display_name="Big Jo", global_name="Jo", name="jolo_dc", nick=None)
    assert ids.label(user) == "Big Jo [gamertag unknown]"
    msg = asyncio.run(ids.link(user, "Big Jo", "jolo117"))
    assert msg == "Linked Big Jo → jolo117."
    assert ids.label(user) == "Big Jo [jolo117]"
    assert "jolo117 = Big Jo, Jo, jolo_dc" in ids.directory()
    assert "omgimsobricked = Jonny Boy" in ids.directory()
    assert "isn't a gamertag" in asyncio.run(ids.link(user, "Big Jo", "nobody123"))
    assert asyncio.run(ids.unlink(user, "Big Jo")) == "Unlinked."
    assert ids.label(user) == "Big Jo [gamertag unknown]"
