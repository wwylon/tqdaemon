"""F-384: Origin/Host comparison is port- and IPv6-aware."""

from tqdaemon.web.handler import origin_matches_host, split_host_port


def test_split_host_port() -> None:
    assert split_host_port("[::1]:8765") == ("::1", 8765)
    assert split_host_port("localhost") == ("localhost", None)
    assert split_host_port("LOCALHOST:80") == ("localhost", 80)


def test_origin_matches_host() -> None:
    assert origin_matches_host("http://[::1]:8765", "[::1]:8765")
    assert origin_matches_host("http://localhost:8765", "localhost:8765")
    assert not origin_matches_host("http://localhost", "localhost:8765")  # port 80 != 8765
    assert not origin_matches_host("http://localhost:3000", "localhost:8765")
    assert origin_matches_host("http://localhost", "localhost")
    assert not origin_matches_host("http://evil.example:8765", "localhost:8765")
