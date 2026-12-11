from pactbot.identity import add_pings

PEOPLE = {"omgimsobricked": (1, "Jonny Boy"), "EmanDaGawd2140": (2, "Mr. 2ndHalf"), "cutcarter": (3, "cutcarter"),
          "B Evans 4": (4, "Casper")}
NAMES = {"Jonny Boy": "omgimsobricked", "Mr. 2ndHalf": "EmanDaGawd2140", "Casper": "B Evans 4"}


def test_first_mention_pings_once():
    t, ids = add_pings("omgimsobricked dropped 22. OMGIMSOBRICKED is MVP.", PEOPLE)
    assert t == "<@1> (omgimsobricked) dropped 22. OMGIMSOBRICKED is MVP." and ids == [1]


def test_same_name_as_gamertag_is_just_the_ping():
    t, ids = add_pings("cutcarter guards the PG", PEOPLE)
    assert t == "<@3> guards the PG" and ids == [3]


def test_display_names_ping_but_only_exact_case():
    t, ids = add_pings("Mr. 2ndHalf talks a lot for EmanDaGawd2140's 31% shooting", PEOPLE, names=NAMES)
    assert t.startswith("<@2> talks a lot for EmanDaGawd2140") and ids == [2]
    t, ids = add_pings("jonny boy who?", PEOPLE, names=NAMES)
    assert ids == []


def test_skips_asker_code_links_and_partial_words():
    t, ids = add_pings("you vs cutcarter", PEOPLE, skip_ids={3})
    assert ids == []
    t, ids = add_pings("`cutcarter` and https://site/#p/cutcarter", PEOPLE)
    assert ids == []
    t, ids = add_pings("xcutcarterx", PEOPLE)
    assert ids == []


def test_multiword_gamertags_and_cap():
    t, ids = add_pings("B Evans 4, cutcarter, omgimsobricked and EmanDaGawd2140", PEOPLE, cap=2)
    assert ids == [4, 3] and t.startswith("<@4> (B Evans 4), <@3>, omgimsobricked")
