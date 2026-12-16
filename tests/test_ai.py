import datetime as dt

from pactbot.channels import channel_allowed
from pactbot.memory import add_note, forget_note, render

D = dt.date(2026, 12, 10)


def test_remember_add_dedupe_replace_and_cap():
    ns, msg = add_note([], "SonSonder called Cut a guaranteed W without Cam (per SonSonder)", "cutcarter", D)
    assert msg == "Saved as note #1." and ns[0]["by"] == "cutcarter"
    ns, msg = add_note(ns, "sonsonder called cut a guaranteed W without cam (per SonSonder)!", "x", D)
    assert msg == "Already remembered." and len(ns) == 1
    ns, msg = add_note(ns, "Mace finally won a game", "cutcarter", D, replaces=1)
    assert msg == "Updated note #1." and ns[0]["text"] == "Mace finally won a game"
    many = []
    for i in range(5):
        many, _ = add_note(many, f"note {i}", "a", D, cap=3)
    assert [n["text"] for n in many] == ["note 2", "note 3", "note 4"]
    assert "#5" in render(many) and render([]) == "(nothing saved yet)"


def test_forget_rules():
    ns, _ = add_note([], "joke about jolo117 at center", "omgimsobricked", D)
    ns, _ = add_note(ns, "Sam_iwnl1 is the league's whiner", "randomguy", D)
    kept, msg = forget_note(ns, "#1", "randomguy", admin=False)
    assert len(kept) == 2 and "Only" in msg  # not his note
    kept, msg = forget_note(ns, "whiner", "randomguy", admin=False)
    assert len(kept) == 1 and msg == "Forgot #2."
    kept, msg = forget_note(ns, "1", "cutcarter", admin=True)
    assert [n["id"] for n in kept] == [2]
    assert forget_note(ns, "nothing like this", "cutcarter", True)[1] == "No note matches that."


def test_which_channels_it_may_read():
    assert channel_allowed("the-city", 1, current=True, setting="")
    assert channel_allowed("pebl-transactions", 2, current=False, setting="")
    assert channel_allowed("pebl-box-scores", 3, current=False, setting="")
    assert not channel_allowed("mod-chat", 4, current=False, setting="")
    assert channel_allowed("mod-chat", 4, current=False, setting="all")
    assert channel_allowed("the-city", 5, current=False, setting="the-city, transactions")
    assert not channel_allowed("pebl-transactions", 6, current=False, setting="the-city")
    assert channel_allowed("whatever", 77, current=False, setting="77")


def test_prompt_formats_with_memory():
    from pactbot.agent import PROMPT
    out = PROMPT.format(hidden_rule="", good="✅", today="2026-12-10", season="3", qual=5, notes="n", memory="#1 x", whos_who="jolo117 = Big Jo", snapshot="s")
    assert "MEMORY\n#1 x" in out and "jolo117 = Big Jo" in out and "[admin]" in out and "read_channel" in out


def test_admin_text_includes_ahmad():
    from pactbot.agent import PROMPT
    assert "ahmadgaming77 (Ahmad, admin)" in PROMPT
    assert "cutcarter (commissioner), omgimsobricked (site owner) and ahmadgaming77" in PROMPT
    ns, _ = add_note([], "joke about jolo117 at center", "omgimsobricked", D)
    msg = forget_note(ns, "#1", "randomguy", admin=False)[1]
    assert "ahmadgaming77" in msg
