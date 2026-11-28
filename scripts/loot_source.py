"""Find which loot-package DataTables the main Battle Royale playlist uses.

Fortnite injects season loot through GameFeature plugins. A plugin's root asset
(``<Plugin>/Content/<Plugin>.uasset``, class ``FortGameFeatureData``) names its
loot tables in ``DefaultLootTableData`` and says where they apply with a
``FortGameFeatureAction_AddToPlaylists`` action: a game-version range
(e.g. 43.00 ≤ v < 44.00) plus a gameplay-tag query over playlist tags
(e.g. ``ANY(Athena.Playlist.Default, Plugin.Playlist.Arena)``).

So for the current build we take every plugin whose version range contains the
build and whose tag query matches the main BR playlist's tags. A new season or a
mid-season loot plugin is picked up automatically on the next build.
"""
from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote

from scripts.fnapi import FnApi, FnApiError

log = logging.getLogger(__name__)

PLUGINS_PREFIX = "FortniteGame/Plugins/GameFeatures/"

# EGameplayTagQueryExprType
ANY_TAGS, ALL_TAGS, NO_TAGS, ANY_EXPR, ALL_EXPR, NO_EXPR, ANY_TAGS_EXACT, ALL_TAGS_EXACT = 1, 2, 3, 4, 5, 6, 7, 8


def parse_version(name: Any) -> tuple[int, ...] | None:
    if not isinstance(name, str):
        return None
    parts = re.findall(r"\d+", name)
    return tuple(int(p) for p in parts) if parts else None


def version_in_range(current: str, minimum: Any, maximum: Any) -> bool:
    cur = parse_version(current)
    if cur is None:
        return False
    lo, hi = parse_version(minimum), parse_version(maximum)  # "Future" / "" → open-ended
    return (lo is None or cur >= lo) and (hi is None or cur < hi)


def _tag_matches(query_tag: str, tags: set[str], exact: bool) -> bool:
    if exact:
        return query_tag in tags
    return any(tag == query_tag or tag.startswith(query_tag + ".") for tag in tags)


def eval_tag_query(query: dict[str, Any], tags: set[str]) -> bool:
    """Evaluate a serialized FGameplayTagQuery against a tag set (False if empty/undecodable)."""
    names = [entry.get("TagName", "") for entry in query.get("TagDictionary") or []]
    stream = list(query.get("QueryTokenStream") or [])
    if len(stream) < 3 or stream[1] == 0:
        return False
    pos = 2

    def take() -> int:
        nonlocal pos
        value = stream[pos]
        pos += 1
        return value

    def expr() -> bool:
        kind = take()
        count = take()
        if kind in (ANY_TAGS, ALL_TAGS, NO_TAGS, ANY_TAGS_EXACT, ALL_TAGS_EXACT):
            exact = kind in (ANY_TAGS_EXACT, ALL_TAGS_EXACT)
            hits = [_tag_matches(names[take()], tags, exact) for _ in range(count)]
            if kind in (ANY_TAGS, ANY_TAGS_EXACT):
                return any(hits)
            if kind in (ALL_TAGS, ALL_TAGS_EXACT):
                return all(hits)
            return not any(hits)
        results = [expr() for _ in range(count)]
        if kind == ANY_EXPR:
            return any(results)
        if kind == ALL_EXPR:
            return all(results)
        if kind == NO_EXPR:
            return not any(results)
        raise ValueError(f"unknown tag query expression type {kind}")

    try:
        return expr()
    except (IndexError, ValueError) as exc:
        log.warning("Could not evaluate tag query %s: %s", query.get("AutoDescription"), exc)
        return False


def _asset_path(ref: Any) -> str:
    """'/DelilahLoot/DataTables/X.X' → '/DelilahLoot/DataTables/X'."""
    path = (ref or {}).get("AssetPathName") if isinstance(ref, dict) else ref
    if not isinstance(path, str) or not path or path == "None":
        return ""
    return path.split(".", 1)[0]


def plugin_loot_table(exports: list[dict[str, Any]], version: str, playlist_tags: set[str]) -> str | None:
    """Loot-package table a plugin contributes to the playlist, or None."""
    gfd = next((e for e in exports if e.get("Type") == "FortGameFeatureData"), None)
    if not gfd:
        return None
    props = gfd.get("Properties") or {}
    applies = False
    for export in exports:
        if export.get("Type") != "FortGameFeatureAction_AddToPlaylists":
            continue
        for entry in ((export.get("Properties") or {}).get("Playlists") or {}).get("Entries") or []:
            span = entry.get("VersionRange") or {}
            if version_in_range(
                version,
                (span.get("InclusiveMin") or {}).get("VersionName"),
                (span.get("ExclusiveMax") or {}).get("VersionName"),
            ) and eval_tag_query(entry.get("PlaylistQuery") or {}, playlist_tags):
                applies = True
    if not applies:
        return None
    table = _asset_path((props.get("DefaultLootTableData") or {}).get("LootPackageData"))
    for override in props.get("PlaylistOverrideLootTableData") or []:
        key = ((override.get("Key") or {}).get("TagName")) or ""
        replacement = _asset_path(((override.get("Value") or {}).get("LootPackageData")))
        if key and replacement and _tag_matches(key, playlist_tags, exact=False):
            table = replacement
    return table or None


def candidate_plugins(api: FnApi) -> dict[str, str]:
    """{plugin root asset path: plugin name} for plugins that ship a loot-package table."""
    text = api.get("assets/paths", prefix=PLUGINS_PREFIX, q="LootPackage", extension="uasset", limit=0, format="text").text
    plugins: dict[str, str] = {}
    for path in text.splitlines():
        head, sep, _ = path.strip().partition("/Content/")
        if sep:
            name = head.rsplit("/", 1)[-1]
            plugins[f"{head}/Content/{name}"] = name
    return plugins


def detect_loot_tables(api: FnApi, playlist: str, version: str) -> list[dict[str, str]]:
    record = api.data(f"playlists/{quote(playlist, safe='')}")
    tags = set(record.get("gameplayTags") or [])
    if not tags:
        raise RuntimeError(f"Playlist {playlist} has no gameplay tags")
    found: list[dict[str, str]] = []
    plugins = candidate_plugins(api)
    log.info("Checking %d loot plugins for %s on v%s", len(plugins), playlist, version)
    for root, name in sorted(plugins.items()):
        try:
            data = api.json("assets/json", path=root)
        except FnApiError:
            continue  # plugin without a root GameFeatureData asset
        table = plugin_loot_table(data if isinstance(data, list) else [data], version, tags)
        if table:
            found.append({"plugin": name, "path": table})
    return sorted(found, key=lambda t: t["path"].lower())
