from pactbot.playoffs import is_playoffs, place_game

SEEDS = ["Team Algorithm", "Team Vee", "Team EJ", "Team Cut", "Team Ahmad", "Team Tone", "Team Tre", "Team Mace"]


def meta():
    return {"regular_season_final": True, "seeds": list(SEEDS), "playoff_ids": [], "playoff_labels": {},
            "series": [{"round": "Round 1 · #1 Algorithm vs #8 Mace", "ids": [], "a": "Team Algorithm", "b": "Team Mace"},
                       {"round": "Round 1 · #4 Cut vs #5 Ahmad", "ids": [], "a": "Team Cut", "b": "Team Ahmad"}]}


def test_not_playoffs_until_final():
    assert not is_playoffs({}) and not is_playoffs(None) and is_playoffs(meta())


def test_round_one_games_join_their_series_in_order():
    m = meta()
    assert place_game(m, 351, "Team Mace", "Team Algorithm") == "Round 1 G1"
    assert place_game(m, 352, "Team Algorithm", "Team Mace") == "Round 1 G2"
    assert place_game(m, 353, "Team Ahmad", "Team Cut") == "Round 1 G1"
    assert m["playoff_ids"] == [351, 352, 353]
    assert m["playoff_labels"] == {"351": "Round 1 G1", "352": "Round 1 G2", "353": "Round 1 G1"}
    assert m["series"][0]["ids"] == [351, 352]


def test_new_pair_opens_the_next_round_with_seeds():
    m = meta()
    place_game(m, 351, "Team Algorithm", "Team Mace")
    place_game(m, 353, "Team Cut", "Team Ahmad")
    assert place_game(m, 360, "Team Ahmad", "Team Algorithm") == "Semifinals G1"
    s = m["series"][-1]
    assert s["round"] == "Semifinals · #1 Algorithm vs #5 Ahmad" and s["a"] == "Team Algorithm"
    place_game(m, 370, "Team Vee", "Team Tre")  # a round-1 pair with no series listed yet
    place_game(m, 371, "Team Vee", "Team Algorithm")
    assert m["playoff_labels"]["371"] == "Final G1"
