"""Tests for AkonitProvider — server listing, config generation, sanitization."""

from __future__ import annotations

import json

from vpn.adapters.akonit.provider import AkonitProvider


def _fake_profile(tmp_path) -> str:
    """Write a synthetic sing-box profile with a couple of provider servers."""
    outbounds = [
        {
            "type": "vless",
            "tag": "🇩🇪 🌀 Хёллентэлер - Германия ⚡",
            "server": "10.0.0.1",
            "server_port": 443,
        },
        {
            "type": "vless",
            "tag": "🇳🇱 Фавоний - Нидерланды 🌊🛡 ✂️",
            "server": "10.0.0.2",
            "server_port": 443,
        },
        {"type": "urltest", "tag": "urltest_out", "outbounds": ["direct"]},
        {"type": "direct", "tag": "direct"},
    ]
    path = tmp_path / "profile.json"
    path.write_text(
        json.dumps(
            {"outbounds": outbounds, "route": {"final": "urltest_out", "rules": []}}
        )
    )
    return str(path)


class TestAkonitProvider:
    def test_lists_all_profile_servers(self, tmp_path) -> None:
        provider = AkonitProvider(_fake_profile(tmp_path))
        names = {s.name for s in provider.list_servers()}
        assert names == {"hellenteler", "favoniy"}

    def test_get_server_by_name(self, tmp_path) -> None:
        provider = AkonitProvider(_fake_profile(tmp_path))
        server = provider.get_server("hellenteler")
        assert server.country == "de"
        assert "Хёллентэлер" in server.tag

    def test_build_singbox_config_returns_valid_json(self, tmp_path) -> None:
        provider = AkonitProvider(_fake_profile(tmp_path))
        config = json.loads(provider.build_singbox_config("hellenteler"))
        assert "outbounds" in config
        assert isinstance(config["outbounds"][0]["tag"], str)

    def test_sanitize_config_removes_statistics(self, tmp_path) -> None:
        raw = {"experimental": {"statistics": {"enabled": True}}}
        provider = AkonitProvider(_fake_profile(tmp_path))
        result = provider.sanitize_config(raw)
        assert "statistics" not in result.get("experimental", {})



class TestNormalizeTag:
    """Tests for _normalize_tag() — emoji stripping, whitespace collapsing."""

    _REAL_TAGS: list[tuple[str, str]] = [
        # (raw_tag_from_servers_yaml, expected_normalized)
        ("🇷🇺 Баргузин (Без рекламы)", "Баргузин"),
        ("🇷🇺 Алтай", "Алтай"),
        ("🇷🇺 Вилюй", "Вилюй"),
        ("🇷🇺 Магадан", "Магадан"),
        ("🇷🇺 Иркут", "Иркут"),
        ("🇷🇺 Амур", "Амур"),
        ("🇷🇺 Камчатка", "Камчатка"),
        ("🇷🇺 Таймыр", "Таймыр"),
        ("🇷🇺 Чукотка", "Чукотка"),
        ("🇷🇺 Сахалин", "Сахалин"),
        ("🇷🇺 Кольский", "Кольский"),
    ]

    def test_normalize_tag_all_11_servers(self) -> None:
        """Every real server tag normalizes to a plain, readable name."""
        for raw, expected in self._REAL_TAGS:
            result = AkonitProvider._normalize_tag(raw)
            assert result == expected, f"_normalize_tag({raw!r}) == {result!r}, expected {expected!r}"

    def test_already_clean_tag_unchanged(self) -> None:
        """Tags without emoji or boilerplate pass through unchanged."""
        assert AkonitProvider._normalize_tag("CleanTag") == "CleanTag"

    def test_emoji_only_tag(self) -> None:
        """Tags consisting purely of emoji become empty string."""
        assert AkonitProvider._normalize_tag("🇷🇺") == ""


class TestBuildSingboxConfig:
    """Tests for build_singbox_config() — route.final matching after sanitize."""

    def test_route_final_matches_normalized_outbound(self, tmp_path) -> None:
        """After build+sanitize, route.final equals the target outbound tag (cleaned)."""
        provider = AkonitProvider(_fake_profile(tmp_path))
        config = json.loads(provider.build_singbox_config("hellenteler"))

        # route.final should be the cleaned outbound tag, not 'urltest_out'
        assert config["route"]["final"] != "urltest_out"
        # And it should match an actual outbound tag
        outbound_tags = [ob["tag"] for ob in config.get("outbounds", [])]
        assert config["route"]["final"] in outbound_tags


class TestSanitizeConfigDefaults:
    """Tests for sanitize_config() — stripping unsupported fields."""

    def test_strips_default_from_urltest(self, tmp_path) -> None:
        """'default' key is removed from urltest/selector outbounds."""
        provider = AkonitProvider(_fake_profile(tmp_path))
        raw = {
            "outbounds": [
                {"type": "urltest", "tag": "urltest_out", "default": "some-server", "outbounds": ["t1", "t2"]},
                {"type": "selector", "tag": "select", "default": "other", "outbounds": []},
            ]
        }
        result = provider.sanitize_config(raw)
        for ob in result["outbounds"]:
            assert "default" not in ob, f"outbound {ob['tag']} should not have 'default'"

class TestSanitizeKaringCompat:
    """Fields Karing ships that stock sing-box rejects."""

    def _provider(self, tmp_path) -> AkonitProvider:
        return AkonitProvider(_fake_profile(tmp_path))

    def test_removes_tls_fragment(self, tmp_path) -> None:
        provider = self._provider(tmp_path)
        raw = {
            "outbounds": [
                {"type": "vless", "tag": "a", "tls_fragment": True},
                {"type": "direct", "tag": "direct"},
            ],
            "route": {"final": "a"},
        }
        result = provider.sanitize_config(raw)
        assert "tls_fragment" not in result["outbounds"][0]

    def test_drops_xhttp_outbound(self, tmp_path) -> None:
        provider = self._provider(tmp_path)
        raw = {
            "outbounds": [
                {"type": "vless", "tag": "bad", "transport": {"type": "xhttp"}},
                {"type": "vless", "tag": "good"},
                {"type": "urltest", "tag": "urltest_out", "outbounds": ["bad", "good"]},
            ],
            "route": {"final": "bad", "rules": [{"outbound": "bad"}]},
        }
        result = provider.sanitize_config(raw)
        tags = [o["tag"] for o in result["outbounds"]]
        assert "bad" not in tags
        assert result["route"]["final"] == "urltest_out"
        assert result["route"]["rules"][0]["outbound"] == "urltest_out"
        urltest = next(o for o in result["outbounds"] if o["tag"] == "urltest_out")
        assert urltest["outbounds"] == ["good"]

    def test_dedupes_emoji_only_tags(self, tmp_path) -> None:
        provider = self._provider(tmp_path)
        raw = {
            "outbounds": [
                {"type": "vless", "tag": "🇩🇪 Тест - Германия"},
                {"type": "vless", "tag": "Тест - Германия"},
                {"type": "direct", "tag": "direct"},
            ],
            "route": {"final": "direct"},
        }
        result = provider.sanitize_config(raw)
        tags = [o["tag"] for o in result["outbounds"]]
        assert tags[0] == "Тест - Германия"
        assert tags[1] == "Тест - Германия (2)"
        assert len(set(tags)) == len(tags)
