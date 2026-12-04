"""Akonit provider adapter — implements VpnProviderPort for Akonit VLESS Reality keys."""

from __future__ import annotations

import json
import re
import logging
from typing import Any

from vpn.adapters.akonit.catalog import build_catalog, normalize_tag
from vpn.core.ports import ServerInfo, VpnProviderPort

logger = logging.getLogger("vpn")

# Transports Karing emits but stock sing-box has no implementation for.
_UNSUPPORTED_TRANSPORTS = frozenset({"xhttp"})

_EMOJI_RE = re.compile(
    "[\U0001F1E0-\U0001F1FF"
    "\U0001F300-\U0001F5FF"
    "\U0001F600-\U0001F64F"
    "\U0001F680-\U0001F6FF"
    "\U0001F900-\U0001F9FF"
    "\U00002600-\U000027BF"
    "\U0000200D\U0000FE0F"
    "\U000000A9\U000000AE"
    "\u2800-\u28FF"
    "]+"
)



class AkonitProvider:
    """Implements VpnProviderPort for Akonit VLESS Reality keys.

    Reads server info from a sing-box profile JSON (data/profile_keys_akonit_*.json)
    and the server registry (config/servers.yaml).  Matches CLI-friendly names from the
    registry to outbound entries in the profile by substring-matching the provider tag.
    """

    @staticmethod
    def _normalize_tag(tag: str) -> str:
        """Strip emoji, '(Без рекламы)', and collapse whitespace from a tag."""
        return normalize_tag(tag)

    def __init__(self, profile_path: str) -> None:
        """Initialise the provider with the path to the sing-box profile JSON.

        Args:
            profile_path: Absolute or relative path to the profile JSON file.
        """
        self._profile_path = profile_path
        self._profile_data: dict[str, Any] | None = None

    def _load_profile(self) -> dict[str, Any]:
        """Lazily load and cache the profile JSON from disk."""
        if self._profile_data is None:
            with open(self._profile_path, encoding="utf-8") as f:
                self._profile_data = json.load(f)
        return self._profile_data

    def reload(self) -> None:
        """Drop the cached profile so the next call re-reads it from disk."""
        self._profile_data = None

    # ------------------------------------------------------------------ VpnProviderPort

    def list_servers(self) -> list[ServerInfo]:
        """Return every VPN server parsed directly from the provider profile.

        Returns:
            A list of :class:`ServerInfo` entries, one per proxy outbound in the
            provider profile (the single source of truth for available servers).
        """
        return build_catalog(self._load_profile())

    def get_server(self, name: str) -> ServerInfo:
        """Return metadata for a single server by its CLI name.

        Args:
            name: Short CLI name (e.g. ``"barguzin"``).

        Returns:
            A :class:`ServerInfo` for the requested server.

        Raises:
            KeyError: If *name* is unknown or the matching outbound is missing
                from the profile.
        """
        for server in self.list_servers():
            if server.name == name:
                return server
        raise KeyError("Server '%s' not found in profile" % name)

    def build_singbox_config(self, server_name: str) -> str:
        """Return a sing-box config.json with *server_name* as the active outbound.

        Loads the provider profile (SSOT), sets ``urltest_out.default`` to the
        matching outbound tag, sanitizes, and returns the JSON string.

        Args:
            server_name: Short CLI name of the target server (e.g. 'barguzin').

        Returns:
            Pretty-printed JSON string with the selected server active.

        Raises:
            KeyError: If *server_name* is unknown.
        """
        import copy
        config = copy.deepcopy(self._load_profile())
        server = self.get_server(server_name)
        target: str = server.tag
        if not any(ob.get("tag") == target for ob in config.get("outbounds", [])):
            raise KeyError("Server %r not found in profile" % server_name)

        # Replace urltest_out with chosen server tag in all route rules
        for rule in config.get("route", {}).get("rules", []):
            if rule.get("outbound") == "urltest_out":
                rule["outbound"] = target
        if config.get("route", {}).get("final") == "urltest_out":
            config["route"]["final"] = target

        sanitized = self.sanitize_config(config)
        return json.dumps(sanitized, indent=2)

    def sanitize_config(self, raw: dict[str, Any]) -> dict[str, Any]:
        """Remove or rewrite sing-box fields unsupported by the current runtime."""
        # Remove experimental.statistics
        experimental: dict[str, Any] = raw.get("experimental", {})
        if "statistics" in experimental:
            del experimental["statistics"]
            logger.info("Sanitized: removed experimental.statistics")

        # Sanitize DNS servers
        dns: dict[str, Any] = raw.get("dns", {})
        servers: list[dict[str, Any]] = dns.get("servers", [])
        new_servers: list[dict[str, Any]] = []
        for srv in servers:
            srv_type: str | None = srv.get("type")
            if srv_type == "predefined":
                tag: str = srv.get("tag", "unknown")
                logger.info("Sanitized: removed predefined DNS %s", tag)
                continue
            if srv_type == "batch":
                tag = srv.get("tag", "unknown")
                if tag == "dns_proxy_out":
                    srv = {
                        "tag": tag,
                        "type": "udp",
                        "server": "8.8.8.8",
                        "server_port": 53,
                    }
                else:
                    srv = {"tag": tag, "type": "local"}
                logger.info("Sanitized: converted batch DNS %s", tag)
            new_servers.append(srv)
        dns["servers"] = new_servers

        # Remove unsupported 'name' fields from rules
        for rule in dns.get("rules", []):
            rule.pop("name", None)
        for rule in raw.get("route", {}).get("rules", []):
            rule.pop("name", None)

        # Drop route-level fields unsupported by the pinned sing-box build
        route = raw.get("route", {})
        for field in ("sniff", "sniff_override_destination"):
            if field in route:
                del route[field]
                logger.info("Sanitized: removed route.%s", field)

        # Drop outbounds the pinned sing-box build cannot decode. Karing ships
        # transports and TLS options that stock sing-box rejects outright
        # (verified 2026-11-20: "unknown transport type: xhttp" and
        # "outbounds[N].tls_fragment: json: unknown field").
        dropped_tags: set[str] = set()
        kept_outbounds: list[dict[str, Any]] = []
        for outbound in raw.get("outbounds", []):
            transport = outbound.get("transport") or {}
            transport_type = transport.get("type")
            if transport_type in _UNSUPPORTED_TRANSPORTS:
                dropped_tags.add(outbound.get("tag"))
                logger.warning(
                    "Sanitized: dropped outbound %r (unsupported transport %r)",
                    outbound.get("tag"),
                    transport_type,
                )
                continue
            if "tls_fragment" in outbound:
                del outbound["tls_fragment"]
                logger.info(
                    "Sanitized: removed tls_fragment from %r", outbound.get("tag")
                )
            kept_outbounds.append(outbound)
        raw["outbounds"] = kept_outbounds

        # Normalize outbound tags and keep them unique. Karing can ship two
        # nodes whose tags differ only by emoji, which normalization collapses
        # into a duplicate tag sing-box refuses to load (2026-11-20:
        # "duplicate outbound/endpoint tag: Мару - Эстония").
        tag_map: dict[str, str] = {}
        used_tags: set[str] = set()
        for outbound in raw.get("outbounds", []):
            tag = outbound.get("tag", "")
            if not tag:
                continue
            base = self._normalize_tag(tag)
            candidate, n = base, 2
            while candidate in used_tags:
                candidate = "%s (%d)" % (base, n)
                n += 1
            used_tags.add(candidate)
            tag_map[tag] = candidate
            if candidate != tag:
                logger.info("Sanitized: tag %r -> %r", tag, candidate)
            outbound["tag"] = candidate

        route = raw.get("route", {})
        if route.get("final"):
            final = route["final"]
            if final in tag_map:
                route["final"] = tag_map[final]
            elif final in dropped_tags:
                route["final"] = "urltest_out"
            else:
                route["final"] = self._normalize_tag(final)

        # Normalize outbound references in route rules; references to dropped
        # outbounds fall back to urltest_out.
        for rule in route.get("rules", []):
            ob = rule.get("outbound", "")
            if not ob:
                continue
            if ob in tag_map:
                rule["outbound"] = tag_map[ob]
            elif ob in dropped_tags:
                rule["outbound"] = "urltest_out"
            else:
                rule["outbound"] = self._normalize_tag(ob)

        # Normalize outbound tags inside urltest/selector outbounds lists and
        # drop references to outbounds removed above.
        for outbound in raw.get("outbounds", []):
            if outbound.get("type") in ("urltest", "selector"):
                outbound["outbounds"] = [
                    tag_map[t]
                    for t in outbound.get("outbounds", [])
                    if t in tag_map and t not in dropped_tags
                ]

        # Remove unsupported 'default' from urltest/selector outbounds
        for outbound in raw.get("outbounds", []):
            out_type: str | None = outbound.get("type")
            if out_type in ("urltest", "selector", "url-test"):
                outbound.pop("default", None)

        # Convert remote rule_sets to local when .srs cache exists.
        # This prevents sing-box from trying to download geoip/geosite at startup
        # when the VPN isn't up yet (chicken-and-egg problem).
        import os
        for rset in raw.get("route", {}).get("rule_set", []):
            if rset.get("type") == "remote":
                tag: str = rset.get("tag", "")
                cache_path: str = "/var/lib/sing-box/%s.srs" % tag.replace(":", "-")
                if os.path.exists(cache_path):
                    rset["type"] = "local"
                    rset["path"] = cache_path
                    rset.pop("url", None)
                    rset.pop("download_detour", None)
                    rset.pop("update_interval", None)
                    logger.info("Sanitized: converted remote rule_set %s to local (%s)", tag, cache_path)
                # else: leave as remote — container may have direct internet or will fail gracefully

        return raw
