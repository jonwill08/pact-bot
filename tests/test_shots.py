from pactbot.batch import is_box_channel, is_box_request, usable_image


def test_only_box_score_requests_sweep_the_channel():
    for q in ["add the games", "add these box scores", "read the screenshots from tonight", "upload last night's games",
              "box scores", "can you log the 3 games we played", "post the scores"]:
        assert is_box_request(q), q
    for q in ["who's the champion?", "what's Sam's 3 point %", "roast Mace", "who won the finals", "lol", ""]:
        assert not is_box_request(q), q


def test_box_channels():
    assert is_box_channel("pebl-box-scores")
    assert not is_box_channel("the-city")
    assert is_box_channel("the-city", "the-city,pebl-box-scores")
    assert not is_box_channel("pebl-box-scores", "results")


def test_gifs_and_tiny_images_are_skipped():
    assert usable_image("image/png", 1179, 2556)
    assert usable_image("image/jpeg", None, None)
    assert not usable_image("image/gif", 1200, 800)
    assert not usable_image("image/png", 128, 128)
    assert not usable_image("video/mp4", 1920, 1080)
