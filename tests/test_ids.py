import pytest

from spotify_graph.ids import canonical_profile_id, profile_url


@pytest.mark.parametrize(
    "value, expected",
    [
        ("abc123", "abc123"),
        ("john.doe", "john.doe"),
        ("john_smith", "john_smith"),
        ("https://open.spotify.com/user/john.doe", "john.doe"),
        ("https://open.spotify.com/user/abc123?si=deadbeef", "abc123"),
        ("https://open.spotify.com/user/abc123/followers", "abc123"),
        ("https://open.spotify.com/intl-tr/user/abc123/", "abc123"),
        ("/user/%21%21musik%21%21", "!!musik!!"),
        ("/user/a%C3%A7b?x=1", "açb"),
        ("spotify:user:abc123", "abc123"),
        ("  abc123?si=1 ", "abc123"),
    ],
)
def test_every_spelling_reduces_to_one_id(value, expected):
    assert canonical_profile_id(value) == expected


@pytest.mark.parametrize("value", ["", None, "https://open.spotify.com/artist/xyz", "/playlist/1"])
def test_non_profiles_are_rejected(value):
    assert canonical_profile_id(value) is None


def test_similar_usernames_stay_distinct():
    assert canonical_profile_id("/user/john.doe") != canonical_profile_id("/user/john_smith")


def test_profile_url_encodes_the_id():
    url = profile_url("https://open.spotify.com", "a/b?c", "followers")
    assert url == "https://open.spotify.com/user/a%2Fb%3Fc/followers"
    assert canonical_profile_id(url) == "a/b?c"
