#!/usr/bin/env python3
"""Generate a Korean Fortnite Battle Royale gameplay RSS feed.

Each run computes the *live* state of Battle Royale loot and weapon stats,
compares it with the previous run, and writes an RSS item when something changed:

* loot sources  = the loot-package DataTables the main BR playlist uses, found
                  automatically per game build from the GameFeature plugins'
                  version ranges and playlist tag queries (scripts/loot_source.py),
* season loot   = those tables with Epic's live cloudstorage hotfixes applied
                  (vaulting = weight set to 0),
* weapon stats  = each tracked weapon's balance row with hotfixes applied.

Shipped table rows only change with a new game build, so they are cached per
build in data/state.json; a normal run only downloads the hotfix file.

Game files and hotfix files are read through FN Api (https://fn-api.cc), an
independent mirror that is not affiliated with Epic Games. Weapon names are
the official Korean names from the game's own localization files.

Run from the repository root:  python -m scripts.build_feed
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET

from scripts.fnapi import API_DOCS, FnApi, FnApiError
from scripts.fortnite_news import fetch_article, fetch_news_list, site_news_items, update_site_news
from scripts.hotfix import apply_datatable_hotfixes, datatable_rows, item_definition, parse_hotfixes, table_ops
from scripts.ko_names import KoNameResolver
from scripts.loot_source import detect_loot_tables
from scripts.site import UPDATES_DIR, write_site

REPO_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = Path(os.getenv("FEED_OUTPUT_ROOT", REPO_ROOT))
CONFIG_PATH = REPO_ROOT / "data" / "config.json"
BACKFILL_PATH = REPO_ROOT / "data" / "backfill.json"
KO_NAMES_PATH = REPO_ROOT / "data" / "ko_names.json"
STATE_PATH = OUTPUT_ROOT / "data" / "state.json"
FEED_PATH = OUTPUT_ROOT / "feed.xml"
LOCRES_CACHE = Path(os.getenv("LOCRES_CACHE", REPO_ROOT / ".cache" / "locres"))
SITE_URL = os.getenv("SITE_URL", "").strip()

SCHEMA_VERSION = 4
MAX_ITEMS = 50
MAX_LINES = 20

log = logging.getLogger("build_feed")

RARITY_ORDER = ["Common", "Uncommon", "Rare", "Epic", "Legendary", "Mythic", "Exotic"]
# Exotic → 이색 is the game's own RarityData string; the others are the in-game tier names.
RARITY_KO = {
    "Common": "일반",
    "Uncommon": "고급",
    "Rare": "희귀",
    "Epic": "영웅",
    "Legendary": "전설",
    "Mythic": "신화",
    "Exotic": "이색",
}
ID_RARITY_SUFFIX = {"C": "Common", "UC": "Uncommon", "R": "Rare", "VR": "Epic", "SR": "Legendary", "UR": "Mythic", "X": "Exotic"}

# FortRangedWeaponStats fields that are always tracked, in display order.
STAT_LABELS_KO = {
    "DmgPB": "근거리 피해량",
    "DmgMid": "중거리 피해량",
    "DmgLong": "원거리 피해량",
    "DmgMaxRange": "최대 사거리 피해량",
    "DamageZone_Critical": "헤드샷 배율",
    "EnvDmgPB": "근거리 건축물 피해량",
    "EnvDmgMid": "중거리 건축물 피해량",
    "EnvDmgLong": "원거리 건축물 피해량",
    "EnvDmgMaxRange": "최대 사거리 건축물 피해량",
    "FiringRate": "발사 속도",
    "BurstFiringRate": "점사 속도",
    "ClipSize": "탄창 크기",
    "ReloadTime": "재장전 시간",
    "BulletsPerCartridge": "탄환당 펠릿 수",
    "AmmoCostPerFire": "발사당 탄약 소모",
    "Spread": "기본 탄퍼짐",
    "SpreadDownsights": "조준 시 탄퍼짐",
    "RecoilVert": "수직 반동",
    "RecoilHoriz": "수평 반동",
    "RngPB": "근거리 사거리",
    "RngMid": "중거리 사거리",
    "RngLong": "원거리 사거리",
    "RngMax": "최대 사거리",
    "EquipAnimRate": "장착 속도 배율",
    "MinChargeTime": "최소 충전 시간",
    "MaxChargeTime": "최대 충전 시간",
    "DamageZone_Vulnerability": "취약 부위 배율",
}

FOOTER = (
    "출처: FN Api(https://fn-api.cc)가 공개하는 포트나이트 게임 파일과 Epic 핫픽스 설정을 "
    "이전 상태와 비교해 자동으로 만든 비공식 피드입니다. Epic Games와 관련이 없으며 공식 패치 노트가 아닙니다.\n"
    "무기 이름은 게임에 들어 있는 공식 한국어 번역을 사용합니다."
)


class SkipRun(Exception):
    """The upstream data is not trustworthy right now; keep the previous feed and state."""


# --------------------------------------------------------------------------- #
# Files
# --------------------------------------------------------------------------- #
def load_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default


def load_config() -> dict[str, Any]:
    config = load_json(CONFIG_PATH, {})
    if not isinstance(config, dict):
        raise RuntimeError(f"{CONFIG_PATH} must be a JSON object")
    config.setdefault("playlist", "Playlist_DefaultSolo")
    config.setdefault("hotfix_file", "DefaultGame.ini")
    config["loot_tables"] = [t for t in config.get("loot_tables") or [] if isinstance(t, dict) and t.get("path")]
    return config


def load_state() -> dict[str, Any]:
    state = load_json(STATE_PATH, {})
    if not isinstance(state, dict):
        raise RuntimeError(f"{STATE_PATH} is not a JSON object")
    items = state.get("items") if isinstance(state.get("items"), list) else []
    if state.get("schema_version") != SCHEMA_VERSION:
        # A different snapshot format: keep the published items, start a new baseline.
        # (Schema 2 tracked FN Api's loot-pool endpoint, which never held the season's
        # weapons, so its auto-generated "fnapi-" entries are dropped.)
        items = [i for i in items if not str(i.get("guid", "")).startswith("fnapi-")]
        state = {"schema_version": SCHEMA_VERSION}
    state["items"] = items
    for key in ("loot", "stats", "weapons", "cache", "page_counters", "site_news"):
        state.setdefault(key, {})
    state.pop("ingame_news", None)  # replaced by fortnite.com news
    state.setdefault("loot_source", [])
    return state


def load_backfill() -> list[dict[str, str]]:
    raw = load_json(BACKFILL_PATH, [])
    if not isinstance(raw, list):
        raise RuntimeError("backfill.json must contain a list")
    required = ("guid", "title", "link", "published", "description")  # fixed order keeps state.json stable
    entries = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict) or not set(required).issubset(item):
            raise RuntimeError(f"Backfill entry {index} is missing required fields")
        parse_time(str(item["published"]))
        entry: dict[str, Any] = {key: str(item[key]) for key in required}
        if item.get("version") and item.get("page"):
            entry["version"], entry["page"] = str(item["version"]), int(item["page"])
        if isinstance(item.get("detail"), dict):
            entry["detail"] = item["detail"]
        entries.append(entry)
    return entries


def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


# --------------------------------------------------------------------------- #
# Upstream data
# --------------------------------------------------------------------------- #
def current_build(api: FnApi) -> dict[str, Any]:
    """The game build FN Api serves. While FN Api is still loading a new build (complete=False)
    the run goes ahead with what is there ("partial"); weapon records it does not have yet are
    left out and filled in by a later run (see weapon_infos and merge_into_update)."""
    status = api.json("status")
    dataset = status.get("dataset") or {}
    if not status.get("ready"):
        raise SkipRun(f"FN Api is not ready (ready={status.get('ready')}, complete={dataset.get('complete')})")
    version = api.json("version")
    return {"build": str(version["gameVersion"]), "version": str(version.get("cleanBuild") or version["gameVersion"]),
            "partial": dataset.get("complete") is False}


EPIC_VERSION_URL = "https://fortnite-public-service-prod11.ol.epicgames.com/fortnite/api/version"


def _version_key(version: str | None) -> tuple[int, ...]:
    """'44.10' -> (44, 10); anything unparsable sorts first."""
    try:
        return tuple(int(part) for part in str(version).split("."))
    except ValueError:
        return ()


def live_version(session=None) -> str | None:
    """The game version Epic's servers run now ("44.10"), from Epic's public version endpoint.
    FN Api's game files can lag a release by hours or days; None when Epic cannot be reached."""
    import requests

    try:
        resp = (session or requests).get(EPIC_VERSION_URL, timeout=20,
                                         headers={"User-Agent": "FortniteGameplayFeed/3.0 (GitHub Actions; gameplay RSS)"})
        resp.raise_for_status()
        version = str(resp.json().get("version") or "")
    except Exception as exc:  # the feed still works from FN Api's version
        log.warning("Could not read Epic's live version: %s", exc)
        return None
    return version if _version_key(version) else None


def entry_version(files_version: str, live: str | None, previous: str | None) -> str:
    """The version new entries are filed under: Epic's live version when it is ahead of FN Api's
    game files (a release FN Api has not caught up with), else the files' version. Never goes
    back below the version already used, in case Epic's endpoint briefly reports an older one."""
    candidates = [v for v in (files_version, live, previous) if v and _version_key(v)]
    return max(candidates, key=_version_key) if candidates else files_version


def fetch_hotfixes(api: FnApi, filename: str, previous_count: int | None):
    ops = parse_hotfixes(api.get(f"cloudstorage/{quote(filename)}").text)
    if not ops:
        raise SkipRun(f"{filename} contains no DataTable/CurveTable hotfixes")
    if previous_count and len(ops) < previous_count * 0.5:
        raise SkipRun(f"{filename} shrank from {previous_count} to {len(ops)} hotfix lines; waiting for a stable copy")
    return ops


def _weight(row: dict[str, Any]) -> float:
    try:
        return float(row.get("Weight") or 0)
    except (TypeError, ValueError):
        return 0.0


def loot_sources(api: FnApi, config: dict[str, Any], version: str) -> list[dict[str, str]]:
    """Loot tables of the main BR playlist: config override, else automatic detection."""
    if config["loot_tables"]:
        return [{"plugin": t.get("plugin") or "config", "path": t["path"]} for t in config["loot_tables"]]
    tables = detect_loot_tables(api, config["playlist"], version)
    if not tables:
        raise RuntimeError(
            f"No GameFeature plugin applies loot tables to {config['playlist']} on v{version}. "
            f"Set loot_tables in {CONFIG_PATH.name} manually until detection is fixed."
        )
    return tables


def fetch_loot_rows(api: FnApi, path: str) -> dict[str, list[Any]]:
    """Shipped loot rows in compact form: {row name: [item id, weight]}."""
    try:
        rows = datatable_rows(api.json("assets/json", path=path))
    except FnApiError as exc:
        raise RuntimeError(f"Loot table {path} could not be read: {exc}") from exc
    return {name: [item_definition(row), _weight(row)] for name, row in rows.items() if isinstance(row, dict)}


def live_loot(shipped: dict[str, dict[str, list[Any]]], ops) -> dict[str, float]:
    """{item id: summed live weight} for every WID item with weight > 0 after hotfixes."""
    weights: dict[str, float] = {}
    for path, compact in shipped.items():
        rows = {name: {"ItemDefinition": item, "Weight": weight} for name, (item, weight) in compact.items()}
        patched, _ = apply_datatable_hotfixes(rows, table_ops(ops, path))
        for row in patched.values():
            item, weight = item_definition(row), _weight(row)
            if item.startswith("WID_") and weight > 0:
                weights[item] = round(weights.get(item, 0.0) + weight, 6)
    return weights


def rarity_of(record: dict[str, Any], item_id: str) -> str | None:
    rarity = record.get("rarity")
    if isinstance(rarity, str) and rarity:
        return rarity
    parts = item_id.split("_")
    for part in reversed(parts[-3:]):
        if part in ID_RARITY_SUFFIX:
            return ID_RARITY_SUFFIX[part]
    return None


def is_weapon(record: dict[str, Any]) -> bool:
    tags = set(record.get("tags") or []) | set(record.get("analyticTags") or [])
    if any(tag.startswith("Item.Consumable") for tag in tags):
        return False
    if record.get("category"):
        return True
    return record.get("type") == "FortWeaponMeleeItemDefinition"


def weapon_infos(api: FnApi, item_ids: set[str], cached: dict[str, dict[str, Any]], build: str,
                 partial: bool = False) -> dict[str, dict[str, Any]]:
    """Weapon record per item, cached per build.

    A record FN Api lacks is final ("not a tracked weapon") only once its dataset is complete.
    While it is still loading (``partial``), the item keeps its previous build's record if it has
    one, so a weapon does not look vaulted; an item never seen before is marked ``pending``:
    left out of this run and fetched again next run. Neither is cached as final for this build.
    """
    infos: dict[str, dict[str, Any]] = {}
    for item_id in sorted(item_ids):
        entry = cached.get(item_id)
        if entry and entry.get("build") == build and "icon" in entry:
            infos[item_id] = entry
            continue
        try:
            record = api.data(f"weapons/{quote(item_id, safe='')}")
        except FnApiError as exc:
            if partial and entry and "icon" in entry and not entry.get("pending"):
                log.info("No weapon record for %s yet (FN Api still loading); using the previous build's", item_id)
                infos[item_id] = dict(entry)  # its older "build" makes the next run fetch it again
            elif partial:
                log.info("No weapon record for %s yet (FN Api still loading); added once it has one", item_id)
                infos[item_id] = {"name": item_id, "weapon": False, "pending": True, "build": build}
            else:
                log.warning("No weapon record for %s (%s); not tracked", item_id, exc)
                infos[item_id] = {"name": item_id, "weapon": False, "icon": None, "build": build}
            continue
        stats = record.get("stats") or {}
        infos[item_id] = {
            "name": record.get("name") or item_id,
            "icon": (record.get("images") or {}).get("icon"),
            "rarity": rarity_of(record, item_id),
            "category": record.get("category"),
            "path": record.get("path"),
            "stat_table": stats.get("table"),
            "stat_row": stats.get("row"),
            "weapon": is_weapon(record),
            "build": build,
        }
    return infos


def _numeric_fields(row: dict[str, Any]) -> dict[str, float]:
    return {
        field: value
        for field, value in row.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }


def weapon_stats(
    api: FnApi, ops, infos: dict[str, dict[str, Any]], cache: dict[str, dict[str, dict[str, float]]]
) -> dict[str, dict[str, float]]:
    """Live (hotfixed) balance values for each tracked weapon.

    ``cache`` holds the shipped numeric fields of the needed rows ({table: {row: fields}})
    for the current build; a stat table is only downloaded when a needed row is missing.
    """
    by_table: dict[str, list[str]] = {}
    for item_id, info in infos.items():
        if info.get("weapon") and info.get("stat_table") and info.get("stat_row"):
            by_table.setdefault(info["stat_table"], []).append(item_id)
    snapshot: dict[str, dict[str, float]] = {}
    for table, item_ids in sorted(by_table.items()):
        needed = {infos[i]["stat_row"] for i in item_ids}
        cached = cache.setdefault(table, {})
        if not needed <= set(cached):
            try:
                rows = datatable_rows(api.json("assets/json", path=table))
            except Exception as exc:
                log.warning("Could not read stat table %s: %s", table, exc)
                continue
            log.info("Downloaded stat table %s", table)
            for row_name in needed:
                # {} marks a row the table does not have, so it is not re-downloaded every run.
                row = rows.get(row_name)
                cached[row_name] = _numeric_fields(row) if isinstance(row, dict) else {}
        rows = {name: dict(fields) for name, fields in cached.items() if name in needed}
        patched, touched = apply_datatable_hotfixes(rows, table_ops(ops, table))
        for item_id in item_ids:
            row_name = infos[item_id]["stat_row"]
            row = patched.get(row_name)
            if not isinstance(row, dict):
                continue
            fields = set(STAT_LABELS_KO) | touched.get(row_name, set())
            values = {
                field: round(float(row[field]), 6)
                for field in sorted(fields)
                if isinstance(row.get(field), (int, float)) and not isinstance(row.get(field), bool)
            }
            if values:
                snapshot[item_id] = values
    return snapshot


# --------------------------------------------------------------------------- #
# Diffing
# --------------------------------------------------------------------------- #
def diff_loot(old: dict[str, float], new: dict[str, float]) -> dict[str, Any]:
    return {
        "added": sorted(set(new) - set(old)),
        "removed": sorted(set(old) - set(new)),
        "weight": sorted(
            (item, old[item], new[item]) for item in set(old) & set(new) if abs(old[item] - new[item]) > 1e-6
        ),
    }


def diff_stats(old: dict[str, dict[str, float]], new: dict[str, dict[str, float]]) -> list[tuple[str, str, float, float]]:
    changes = []
    for item_id in sorted(set(old) & set(new)):
        before, after = old[item_id], new[item_id]
        for field in sorted(set(before) & set(after), key=stat_sort_key):
            if abs(before[field] - after[field]) > 1e-6:
                changes.append((item_id, field, before[field], after[field]))
    return changes


def check_data_gap(old_loot: dict[str, float], new_loot: dict[str, float], same_build: bool) -> None:
    if old_loot and not new_loot:
        raise SkipRun("season loot came back empty")
    removed = len(set(old_loot) - set(new_loot))
    if same_build and old_loot and removed > max(10, len(old_loot) * 0.5):
        raise SkipRun(f"{removed} of {len(old_loot)} loot items vanished without a new build; treating as a data gap")


# --------------------------------------------------------------------------- #
# Korean text
# --------------------------------------------------------------------------- #
def stat_sort_key(field: str) -> tuple[int, str]:
    order = list(STAT_LABELS_KO)
    return (order.index(field) if field in order else len(order), field)


def fmt(value: float) -> str:
    if float(value).is_integer():
        return str(int(value))
    return f"{value:.4f}".rstrip("0").rstrip(".")


def rarity_ko(rarity: str | None) -> str | None:
    return RARITY_KO.get(rarity or "", rarity) if rarity else None


def rarity_rank(rarity: str | None) -> int:
    return RARITY_ORDER.index(rarity) if rarity in RARITY_ORDER else len(RARITY_ORDER)


def display_name(item_id: str, infos: dict[str, dict[str, Any]], names_ko: dict[str, str | None]) -> str:
    return names_ko.get(item_id) or (infos.get(item_id) or {}).get("name") or item_id


def grouped_lines(item_ids: list[str], infos, names_ko) -> list[str]:
    """'프렌지 자동 산탄총 (일반·고급·희귀)' — one line per display name."""
    groups: dict[str, set[str | None]] = {}
    for item_id in item_ids:
        groups.setdefault(display_name(item_id, infos, names_ko), set()).add((infos.get(item_id) or {}).get("rarity"))
    lines = []
    for name in sorted(groups):
        rarities = [rarity_ko(r) for r in sorted(groups[name], key=rarity_rank) if r]
        lines.append(f"{name} ({'·'.join(rarities)})" if rarities else name)
    return lines


def weight_lines(changes: list[tuple[str, float, float]], infos, names_ko) -> list[str]:
    groups: dict[tuple[str, float, float], set[str | None]] = {}
    for item_id, before, after in changes:
        key = (display_name(item_id, infos, names_ko), before, after)
        groups.setdefault(key, set()).add((infos.get(item_id) or {}).get("rarity"))
    lines = []
    for (name, before, after), rarities in sorted(groups.items()):
        tiers = [rarity_ko(r) for r in sorted(rarities, key=rarity_rank) if r]
        label = f"{name} ({'·'.join(tiers)})" if tiers else name
        lines.append(f"{label}: 드롭 가중치 {fmt(before)} → {fmt(after)}")
    return lines


def stat_lines(changes: list[tuple[str, str, float, float]], infos, names_ko) -> list[str]:
    per_weapon: dict[str, list[str]] = {}
    for item_id, field, before, after in changes:
        info = infos.get(item_id) or {}
        tier = rarity_ko(info.get("rarity"))
        label = display_name(item_id, infos, names_ko) + (f" [{tier}]" if tier else "")
        field_label = STAT_LABELS_KO.get(field, field)
        per_weapon.setdefault(label, []).append(f"{field_label} {fmt(before)} → {fmt(after)}")
    return [f"{label}: {', '.join(parts[:8])}{' 외' if len(parts) > 8 else ''}" for label, parts in sorted(per_weapon.items())]


def section(title: str, lines: list[str]) -> list[str]:
    if not lines:
        return []
    shown = [f"- {line}" for line in lines[:MAX_LINES]]
    if len(lines) > MAX_LINES:
        shown.append(f"- 외 {len(lines) - MAX_LINES}건")
    return [f"■ {title}", *shown, ""]


def source_change(old: list[dict[str, str]], new: list[dict[str, str]]) -> dict[str, list[str]]:
    """Loot plugins that started / stopped applying to the main BR playlist."""
    old_paths = {s["path"].lower(): s for s in old}
    new_paths = {s["path"].lower(): s for s in new}
    return {
        "added": sorted(new_paths[p]["plugin"] for p in set(new_paths) - set(old_paths)),
        "removed": sorted(old_paths[p]["plugin"] for p in set(old_paths) - set(new_paths)),
    }


def build_item_text(
    version: str, loot: dict[str, Any], stats: list, infos, names_ko, sources: dict[str, list[str]] | None = None,
    kind: str | None = None,
) -> tuple[str, str]:
    added = grouped_lines(loot["added"], infos, names_ko)
    removed = grouped_lines(loot["removed"], infos, names_ko)
    weights = weight_lines(loot["weight"], infos, names_ko)
    stat_text = stat_lines(stats, infos, names_ko)
    source_lines = [f"새로 적용: {name}" for name in (sources or {}).get("added", [])]
    source_lines += [f"적용 종료: {name}" for name in (sources or {}).get("removed", [])]

    def count(item_ids) -> int:
        return len({display_name(item_id, infos, names_ko) for item_id in item_ids})

    parts = ["전리품 구성 변경"] if source_lines else []
    if added:
        parts.append(f"전리품 추가 {len(added)}종")
    if removed:
        parts.append(f"전리품 제외 {len(removed)}종")
    if weights:
        parts.append(f"드롭 가중치 조정 {count(c[0] for c in loot['weight'])}종")
    if stat_text:
        parts.append(f"스탯 변경 {count(c[0] for c in stats)}종")
    label = {"update": "업데이트", "hotfix": "핫픽스"}.get(kind or "", "배틀로얄")
    title = f"포트나이트 v{version} {label} — " + ", ".join(parts)

    body = [f"포트나이트 v{version} 배틀로얄 게임플레이 변경 사항", ""]
    if source_lines:
        body += [
            "■ 전리품 구성 변경 (새 시즌 또는 시즌 중 전리품 교체)",
            *[f"- {line}" for line in source_lines],
            "- 이번 항목의 추가·제외 목록은 바뀐 전리품 구성 전체를 기준으로 합니다.",
            "",
        ]
    body += section("전리품에 추가된 무기", added)
    body += section("전리품에서 제외된 무기", removed)
    body += section("드롭 가중치 조정", weights)
    body += section("무기 스탯 변경", stat_text)
    body.append(FOOTER)
    return title, "\n".join(body)


# Whether a larger value helps the player; fields not listed get no buff/nerf colour.
LOWER_IS_BETTER = {"ReloadTime", "Spread", "SpreadDownsights", "RecoilVert", "RecoilHoriz",
                   "MinChargeTime", "MaxChargeTime", "AmmoCostPerFire"}
HIGHER_IS_BETTER = {"DmgPB", "DmgMid", "DmgLong", "DmgMaxRange", "DamageZone_Critical", "DamageZone_Vulnerability",
                    "EnvDmgPB", "EnvDmgMid", "EnvDmgLong", "EnvDmgMaxRange", "FiringRate", "BurstFiringRate",
                    "ClipSize", "BulletsPerCartridge", "RngPB", "RngMid", "RngLong", "RngMax", "EquipAnimRate"}


def stat_effect(field: str, before: float, after: float) -> str | None:
    if field in HIGHER_IS_BETTER:
        return "buff" if after > before else "nerf"
    if field in LOWER_IS_BETTER:
        return "buff" if after < before else "nerf"
    return None


def build_item_detail(loot: dict[str, Any], stats: list, infos, names_ko, sources: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Structured weapon cards for the item's web page (same shape as backfill ``detail``)."""

    def rarities(item_ids) -> list[str]:
        found = {(infos.get(i) or {}).get("rarity") for i in item_ids}
        return sorted((r for r in found if r), key=rarity_rank)

    def by_name(item_ids) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for item_id in sorted(item_ids):
            groups.setdefault(display_name(item_id, infos, names_ko), []).append(item_id)
        return dict(sorted(groups.items()))

    def card(name: str, item_ids: list[str], changes: list[dict[str, Any]]) -> dict[str, Any]:
        icon = next((infos[i].get("icon") for i in item_ids if (infos.get(i) or {}).get("icon")), None)
        return {"name": name, "icon": icon, "rarities": rarities(item_ids), "changes": changes}

    groups: list[dict[str, Any]] = []
    if loot["added"]:
        groups.append({"kind": "loot", "title": "전리품에 추가된 무기", "cards": [
            card(n, ids, [{"text": "배틀로얄 전리품에 추가", "effect": "up"}]) for n, ids in by_name(loot["added"]).items()]})
    if loot["removed"]:
        groups.append({"kind": "loot", "title": "전리품에서 제외된 무기", "cards": [
            card(n, ids, [{"text": "배틀로얄 전리품에서 제외", "effect": "down"}]) for n, ids in by_name(loot["removed"]).items()]})
    if loot["weight"]:
        weight_cards: dict[tuple[str, float, float], list[str]] = {}
        for item_id, before, after in loot["weight"]:
            weight_cards.setdefault((display_name(item_id, infos, names_ko), before, after), []).append(item_id)
        groups.append({"kind": "weight", "title": "드롭 가중치 조정", "cards": [
            card(name, ids, [{"label": "드롭 가중치", "before": fmt(before), "after": fmt(after),
                              "effect": "up" if after > before else "down"}])
            for (name, before, after), ids in sorted(weight_cards.items())]})
    if stats:
        per_weapon: dict[str, list[tuple[str, float, float]]] = {}
        for item_id, field, before, after in stats:
            per_weapon.setdefault(item_id, []).append((field, before, after))
        ordered = sorted(per_weapon, key=lambda i: (display_name(i, infos, names_ko), rarity_rank((infos.get(i) or {}).get("rarity"))))
        groups.append({"kind": "stats", "title": "무기 스탯 변경", "cards": [
            card(display_name(item_id, infos, names_ko), [item_id], [
                {"label": STAT_LABELS_KO.get(field, field), "before": fmt(before), "after": fmt(after),
                 "effect": stat_effect(field, before, after)}
                for field, before, after in sorted(per_weapon[item_id], key=lambda c: stat_sort_key(c[0]))])
            for item_id in ordered]})
    notes = []
    if sources and (sources.get("added") or sources.get("removed")):
        parts = [f"새로 적용: {', '.join(sources.get('added') or []) or '없음'}",
                 f"적용 종료: {', '.join(sources.get('removed') or []) or '없음'}"]
        notes.append("전리품 구성이 바뀌었습니다 (새 시즌 또는 시즌 중 전리품 교체). " + " / ".join(parts))
    return {"source": "auto", "notes": notes, "groups": groups}


# --------------------------------------------------------------------------- #
# RSS
# --------------------------------------------------------------------------- #
def make_item(title: str, description: str, published: str, key: str,
              version: str | None = None, page: int | None = None, detail: dict | None = None,
              kind: str | None = None) -> dict[str, Any]:
    guid = "fnkr-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
    item: dict[str, Any] = {"guid": guid, "title": title, "published": published, "description": description}
    if version and page:
        item.update(version=version, page=page)
    if detail:
        item["detail"] = detail
    if kind:
        item["kind"] = kind
    item["link"] = item_link(item)
    return item


KIND_KO = {"update": "업데이트", "hotfix": "핫픽스", "news": "뉴스"}

# Steam EProtoClanEventType values for entry cards (see card_type); labels are Steam's own
# Korean strings (PartnerEvent_<n> in steamui/localization/shared_koreana-json.js).
STEAM_SEASON_UPDATE = 33   # "시즌 업데이트"
STEAM_REGULAR_UPDATE = 13  # "일반 업데이트"
STEAM_SMALL_UPDATE = 12    # "소규모 업데이트 및 패치 노트"


def is_major_version(version: Any) -> bool:
    """v43.00, v44.00 … — the season's first release."""
    parts = str(version or "").split(".")
    return len(parts) >= 2 and parts[0].isdigit() and parts[1].strip("0") == ""


def card_type(item: dict[str, Any]) -> int | None:
    """Card type: every hotfix is a small update; a major-version (vXX.00) update is a season
    update; any other update is a regular update. News keeps the default (news)."""
    kind = item_kind(item)
    if kind == "news":
        return None
    if kind == "hotfix":
        return STEAM_SMALL_UPDATE
    return STEAM_SEASON_UPDATE if is_major_version(item.get("version")) else STEAM_REGULAR_UPDATE


def item_kind(item: dict[str, Any]) -> str:
    """'update', 'hotfix' or 'news'. History entries carry it in their guid (…-v4310-update)."""
    if item.get("kind") in KIND_KO:
        return item["kind"]
    return "update" if str(item.get("guid", "")).endswith("-update") else "hotfix"


def site_base() -> str:
    base = SITE_URL or API_DOCS
    return base if base.endswith("/") or "#" in base else base + "/"


def item_link(item: dict[str, Any]) -> str:
    """A distinct link per item: feed readers such as Millennium's External Data Sources
    drop items whose <link> repeats, so a shared link would show only one item.
    Items with a page link to it (/updates/v43.10/2/); others to an anchor on the index page."""
    if item.get("link") and item_kind(item) == "news":  # fortnite.com news: the article
        return item["link"]
    if item.get("version") and item.get("page"):
        return f"{site_base()}{UPDATES_DIR}/v{item['version']}/{item['page']}/"
    return f"{site_base()}#{item['guid']}"


def fetch_seasons(api: FnApi) -> list[dict[str, Any]]:
    """Season date ranges with their 16:9 key art (FN Api /seasons). Empty on failure."""
    try:
        records = api.data("seasons")
    except Exception as exc:
        log.warning("Could not read seasons; feed items get no image: %s", exc)
        return []
    seasons = []
    for record in records if isinstance(records, list) else []:
        images = record.get("images") or {}
        image = images.get("background") or images.get("icon")
        if image and record.get("start") and record.get("end"):
            seasons.append({"season": record.get("season"), "name": record.get("name"),
                            "start": record["start"], "end": record["end"], "image": image})
    return sorted(seasons, key=lambda s: s["start"])


def version_season(version: Any) -> int | None:
    """FN Api numbers seasons like game versions: v43.10 → season 43."""
    try:
        return int(str(version).split(".", 1)[0])
    except (TypeError, ValueError):
        return None


def refresh_seasons_if_needed(api: FnApi, seasons: list[dict[str, Any]], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Fetch the season list again when an item is newer than every known season.

    The list is cached per build, so right after a new season's build FN Api may not have
    listed that season yet; without this, its items would keep the previous key art until
    the next build. (Items in a gap between two past seasons do not trigger a refetch.)"""
    if seasons:
        last_end = max(parse_time(s["end"]) for s in seasons)
        known = {s.get("season") for s in seasons}
        newest = max((s.get("season") or 0 for s in seasons), default=0)
        if all(parse_time(i["published"]) < last_end
               and (version_season(i.get("version")) in known or (version_season(i.get("version")) or 0) <= newest)
               for i in items):
            return seasons
    fresh = fetch_seasons(api)
    if fresh and fresh != seasons:
        log.info("Season list refreshed: %d seasons", len(fresh))
        return fresh
    return seasons


def season_image(published: str, seasons: list[dict[str, Any]], version: Any = None) -> str | None:
    """Key art of the item's season: by game version (v43.x → season 43) when known,
    otherwise the season it was published in (latest started season if none matches).

    The version wins because history entries only carry a date: the v43.00 update is dated
    Nov 1 00:00 UTC while season 43 starts at 15:30 that day."""
    if not seasons:
        return None
    number = version_season(version)
    for season in seasons:
        if number is not None and season.get("season") == number:
            return season["image"]
    moment = parse_time(published)
    for season in seasons:
        if parse_time(season["start"]) <= moment < parse_time(season["end"]):
            return season["image"]
    started = [s for s in seasons if parse_time(s["start"]) <= moment]
    return (started or seasons)[-1]["image"]


def image_type(url: str) -> str:
    path = url.split("?", 1)[0].lower()
    if path.endswith(".png"):
        return "image/png"
    if path.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def next_page(items: list[dict[str, Any]], counters: dict[str, int], version: str) -> int:
    """Next page number for a version; never reuses a number, even after old items roll off."""
    used = [int(i["page"]) for i in items if i.get("version") == version and i.get("page")]
    page = max([counters.get(version, 0), *used]) + 1
    counters[version] = page
    return page


def make_feed(items: list[dict[str, str]], seasons: list[dict[str, Any]] | None = None) -> bytes:
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "포트나이트 패치 피드"
    ET.SubElement(channel, "link").text = SITE_URL or API_DOCS
    ET.SubElement(channel, "description").text = (
        "배틀로얄 시즌 전리품에 무기가 추가·제외되거나 드롭 가중치·무기 스탯이 바뀌면 알려 주는 비공식 한국어 피드입니다. "
        "스킨, 아이템 상점 등 외형 변경은 다루지 않습니다."
    )
    ET.SubElement(channel, "language").text = "ko-kr"
    ET.SubElement(channel, "generator").text = "Fortnite Gameplay Feed (GitHub Actions)"
    ordered = sorted(items, key=lambda item: item["published"], reverse=True)[:MAX_ITEMS]
    # The newest news article is the game's featured ("특집") entry in Steam's library.
    featured = next((item["guid"] for item in ordered if item_kind(item) == "news"), None)
    if ordered:
        ET.SubElement(channel, "lastBuildDate").text = format_datetime(parse_time(ordered[0]["published"]))
    for item in ordered:
        node = ET.SubElement(channel, "item")
        ET.SubElement(node, "title").text = item["title"]
        ET.SubElement(node, "link").text = item_link(item)
        ET.SubElement(node, "guid", {"isPermaLink": "false"}).text = item["guid"]
        ET.SubElement(node, "pubDate").text = format_datetime(parse_time(item["published"]))
        ET.SubElement(node, "description").text = item["description"]
        ET.SubElement(node, "category").text = "배틀로얄 게임플레이"
        # "업데이트" lets the modified External Data Sources plugin show the entry as a
        # Steam update event (patch-notes icon); "핫픽스" stays a plain news entry.
        ET.SubElement(node, "category").text = KIND_KO[item_kind(item)]
        card = card_type(item)
        if card:  # Steam event type of the card itself (plugin default: news, 28)
            ET.SubElement(node, "category").text = f"steam-card-type:{card}"
        if item["guid"] == featured:
            ET.SubElement(node, "category").text = "steam-featured"
        # Steam (Millennium External Data Sources) uses an image enclosure as the news
        # card picture, shown at 16:9; without one it falls back to the game's banner.
        image = item.get("image") or season_image(item["published"], seasons or [], item.get("version"))
        if image:
            ET.SubElement(node, "enclosure", {"url": image, "type": image_type(image), "length": "0"})
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


def merge_backfill(items: list[dict[str, str]], backfill: list[dict[str, str]]) -> list[dict[str, str]]:
    """Backfill entries are authoritative: same guid → replaced with the current text."""
    by_guid = {entry["guid"]: entry for entry in backfill}
    merged = [by_guid.pop(item.get("guid"), item) for item in items]
    return merged + list(by_guid.values())


def update_record(version: str, guid: str, loot_diff: dict[str, Any], stat_diff: list, sources_diff: dict[str, list[str]] | None,
                  infos: dict[str, dict[str, Any]], names_ko: dict[str, str | None]) -> dict[str, Any]:
    """What is needed to rewrite a version's update entry later: its diff, and the names, icons and
    tiers of the weapons in it (their records may be gone from state by then)."""
    ids = set(loot_diff["added"]) | set(loot_diff["removed"]) | {c[0] for c in loot_diff["weight"]} | {c[0] for c in stat_diff}
    return {
        "version": version, "guid": guid,
        "loot": {"added": sorted(loot_diff["added"]), "removed": sorted(loot_diff["removed"]),
                 "weight": [list(c) for c in loot_diff["weight"]]},
        "stats": [list(c) for c in stat_diff],
        "sources": sources_diff or {"added": [], "removed": []},
        "infos": {i: infos[i] for i in sorted(ids) if i in infos},
        "names": {i: names_ko.get(i) for i in sorted(ids)},
    }


def merge_diffs(record: dict[str, Any], loot_diff: dict[str, Any], stat_diff: list,
                sources_diff: dict[str, list[str]] | None) -> None:
    """Fold a later diff into an update record, as if both had been one change: an item added
    then removed drops out, a value changed twice keeps its first "before" and last "after"."""
    loot = record["loot"]
    added, removed = set(loot["added"]), set(loot["removed"])
    for item in loot_diff["added"]:
        removed.discard(item) if item in removed else added.add(item)
    for item in loot_diff["removed"]:
        added.discard(item) if item in added else removed.add(item)
    weights = {c[0]: [c[1], c[2]] for c in loot["weight"]}
    for item, before, after in loot_diff["weight"]:
        weights[item] = [weights[item][0] if item in weights else before, after]
    stats = {(c[0], c[1]): [c[2], c[3]] for c in record["stats"]}
    for item, field, before, after in stat_diff:
        stats[(item, field)] = [stats[(item, field)][0] if (item, field) in stats else before, after]
    loot.update(added=sorted(added), removed=sorted(removed),
                weight=[[i, b, a] for i, (b, a) in sorted(weights.items()) if abs(b - a) > 1e-6 and i not in added | removed])
    record["stats"] = [[i, f, b, a] for (i, f), (b, a) in sorted(stats.items()) if abs(b - a) > 1e-6]
    for key in ("added", "removed"):
        record["sources"][key] = sorted(set(record["sources"].get(key) or []) | set((sources_diff or {}).get(key) or []))


def merge_into_update(state: dict[str, Any], items: list[dict[str, Any]], build: dict[str, Any], loot_diff: dict[str, Any],
                      stat_diff: list, sources_diff: dict[str, list[str]] | None, infos: dict[str, dict[str, Any]],
                      names_ko: dict[str, str | None], now: str) -> str:
    """Changes that belong to the current version's update rather than to a hotfix: weapons FN Api
    had no record for when the entry was written, or FN Api catching up with a game version Epic
    had already released. They are folded into that version's update entry (same guid, date and
    page); with no update entry for the version yet, one is written."""
    record = state.get("update_entry")
    record = record if (record or {}).get("version") == build["label"] else None
    item = next((i for i in items if record and i.get("guid") == record["guid"]), None)
    if record and item:
        merge_diffs(record, loot_diff, stat_diff, sources_diff)
        ids = set(loot_diff["added"]) | set(loot_diff["removed"]) | {c[0] for c in loot_diff["weight"]} | {c[0] for c in stat_diff}
        record["infos"].update({i: infos[i] for i in ids if i in infos})
        record["names"].update({i: names_ko.get(i) for i in ids})
        args = (record["loot"], record["stats"], record["infos"], record["names"], record["sources"])
        title, description = build_item_text(build["label"], *args, kind="update")
        item.update(title=title, description=description, detail=build_item_detail(*args))
        log.info("Folded later changes into the v%s update entry: %s", build["label"], title)
        return title
    title, description = build_item_text(build["label"], loot_diff, stat_diff, infos, names_ko, sources_diff, "update")
    page = next_page(items, state["page_counters"], build["label"])
    digest = json.dumps([build["build"], build["label"], loot_diff, stat_diff], sort_keys=True)
    item = make_item(title, description, now, digest, build["label"], page,
                     build_item_detail(loot_diff, stat_diff, infos, names_ko, sources_diff), "update")
    items.append(item)
    state["update_entry"] = update_record(build["label"], item["guid"], loot_diff, stat_diff, sources_diff, infos, names_ko)
    log.info("New feed entry: %s", title)
    return title


def write_job_summary(lines: list[str]) -> None:
    """Show what this run tracked on the GitHub Actions run page."""
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> int:
    global SITE_URL
    config = load_config()
    SITE_URL = SITE_URL or str(config.get("site_url") or "")
    state = load_state()
    api = FnApi()

    build = current_build(api)
    log.info("Fortnite build %s%s", build["build"], " (FN Api still loading it: using what is there)" if build["partial"] else "")
    build["label"] = entry_version(build["version"], live_version(), state.get("version"))
    if build["label"] != build["version"]:
        log.info("Epic is on v%s, FN Api's game files are still v%s: changes are filed under v%s",
                 build["label"], build["version"], build["label"])
    ops = fetch_hotfixes(api, config["hotfix_file"], state.get("hotfix_ops"))

    # Shipped tables only change with a build, so loot sources and shipped rows are
    # cached per build; a normal run only needs the hotfix file.
    cache = state["cache"]
    if cache.get("build") != build["build"] or cache.get("config") != config["loot_tables"]:
        log.info("New build or loot config: detecting loot sources and refreshing the table cache")
        cache = {"build": build["build"], "config": config["loot_tables"], "loot_rows": {}, "stat_rows": {}}
        cache["sources"] = loot_sources(api, config, build["version"])
    sources = cache["sources"]
    if not cache.get("seasons"):  # season list (with key art) per build; retried while empty
        cache["seasons"] = fetch_seasons(api)
    paths = [s["path"] for s in sources]
    for path in paths:
        if path not in cache["loot_rows"]:
            cache["loot_rows"][path] = fetch_loot_rows(api, path)
            log.info("Downloaded loot table %s", path)
    cache["loot_rows"] = {p: cache["loot_rows"][p] for p in paths}
    log.info("Loot sources: %s", ", ".join(s["plugin"] for s in sources))

    loot_all = live_loot(cache["loot_rows"], ops)
    infos = weapon_infos(api, set(loot_all) | set(state["loot"]), state["weapons"], build["build"], build["partial"])
    loot = {item: weight for item, weight in loot_all.items() if infos.get(item, {}).get("weapon")}
    log.info("Season loot: %d weapons (%d items before filtering)", len(loot), len(loot_all))

    same_build = state.get("build") == build["build"]
    new_version = state.get("version") != build["label"]
    # Items FN Api had no record for in an earlier run of this build (it was still loading)
    fill = state.get("fill") or {}
    was_pending = set(fill.get("pending") or []) if same_build and fill.get("build") == build["build"] else set()
    pending = sorted(item for item in loot_all if infos.get(item, {}).get("pending"))
    if pending:
        log.info("Waiting for FN Api records of: %s", ", ".join(pending))
    check_data_gap(state["loot"], loot, same_build)
    tracked = {item: infos[item] for item in loot}
    stats = weapon_stats(api, ops, tracked, cache["stat_rows"])
    needed_rows: dict[str, set[str]] = {}
    for info in tracked.values():
        if info.get("stat_table") and info.get("stat_row"):
            needed_rows.setdefault(info["stat_table"], set()).add(info["stat_row"])
    cache["stat_rows"] = {
        table: {row: fields for row, fields in rows.items() if row in needed_rows.get(table, set())}
        for table, rows in cache["stat_rows"].items()
        if table in needed_rows
    }
    log.info("Tracked stats for %d weapons", len(stats))
    sources_diff = source_change(state["loot_source"], sources) if state["loot"] else {"added": [], "removed": []}
    entry_title = None

    now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    items = merge_backfill(state["items"], load_backfill())

    if not state["loot"]:
        log.info("No previous season-loot snapshot: baseline captured, no feed entry written")
    else:
        loot_diff = diff_loot(state["loot"], loot)
        stat_diff = diff_stats(state["stats"], stats)
        # Weapons that were only waiting for their FN Api record belong to the build's update.
        fill_ins = sorted(set(loot_diff["added"]) & was_pending)
        loot_diff["added"] = [item for item in loot_diff["added"] if item not in was_pending]
        changed = set(loot_diff["added"]) | set(loot_diff["removed"]) | set(fill_ins)
        changed |= {c[0] for c in loot_diff["weight"]} | {c[0] for c in stat_diff}
        names_ko: dict[str, str | None] = {}
        if changed:
            resolver = KoNameResolver(api, KO_NAMES_PATH, LOCRES_CACHE, build["build"])
            names_ko = resolver.resolve(
                {item: {"name": infos[item]["name"], "path": infos[item].get("path")} for item in changed}
            )
            resolver.save()
        if fill_ins:
            entry_title = merge_into_update(state, items, build, {"added": fill_ins, "removed": [], "weight": []},
                                            [], None, infos, names_ko, now)
        if any(loot_diff.values()) or stat_diff:
            if new_version or not same_build:
                # The first changes of a game version Epic released, or FN Api catching up with its
                # files: the version's update (one entry per version, later parts folded in).
                entry_title = merge_into_update(state, items, build, loot_diff, stat_diff, sources_diff, infos, names_ko, now)
            else:
                # Same version, same game files: a hotfix.
                title, description = build_item_text(build["label"], loot_diff, stat_diff, infos, names_ko, sources_diff, "hotfix")
                detail = build_item_detail(loot_diff, stat_diff, infos, names_ko, sources_diff)
                digest = json.dumps([build["build"], loot_diff, stat_diff], sort_keys=True)
                page = next_page(items, state["page_counters"], build["label"])
                items.append(make_item(title, description, now, digest, build["label"], page, detail, "hotfix"))
                entry_title = title
                log.info("New feed entry: %s", title)
        elif not fill_ins:
            log.info("No season loot or weapon stat changes")
        if any(sources_diff.values()):
            log.info("Loot sources changed: %s", sources_diff)

    # fortnite.com news goes to the Steam feed only (not the site pages).
    known_news = state["site_news"]
    site_news = update_site_news(known_news, fetch_news_list(), now, fetch_article)
    new_news = sorted(set(site_news) - set(known_news))
    if new_news:
        log.info("New fortnite.com news: %s", ", ".join(site_news[n]["title"] for n in new_news))

    plugin_list = ", ".join("`" + s["plugin"] + "`" for s in sources)
    write_job_summary([
        f"### Fortnite v{build['label']}"
        + (f" (FN Api 게임 파일은 아직 v{build['version']})" if build["label"] != build["version"] else ""),
        f"- 전리품 테이블: {plugin_list}",
        f"- 추적 무기: {len(loot)}종, 스탯: {len(stats)}종, 핫픽스 줄: {len(ops)}",
        *([f"- FN Api가 아직 불러오는 중: 기록 없는 항목 {len(pending)}개는 나중에 채움 ({', '.join(pending)})"] if pending
          else (["- FN Api가 아직 불러오는 중이지만 필요한 무기 기록은 모두 있음"] if build["partial"] else [])),
        f"- 결과: {entry_title or ('기준 데이터 저장' if not state['loot'] else '변경 없음')}",
        f"- 포트나이트 소식: {len(site_news)}개 (새 소식 {len(new_news)}개)",
    ])

    cache["seasons"] = refresh_seasons_if_needed(api, cache.get("seasons") or [], items)
    removed = set(state["loot"]) - set(loot)
    state.update(
        {
            "schema_version": SCHEMA_VERSION,
            "build": build["build"],
            "version": build["label"],  # the version entries are filed under (Epic's live version)
            "hotfix_ops": len(ops),
            "cache": cache,
            "loot_source": sources,
            "loot": dict(sorted(loot.items())),
            "stats": dict(sorted(stats.items())),
            # Non-weapon items are kept too, so their records are not refetched every run.
            "weapons": {k: v for k, v in sorted(infos.items()) if k in loot_all or k in removed},
            "items": sorted(items, key=lambda item: item["published"], reverse=True)[:MAX_ITEMS],
            "site_news": site_news,
            # Loot items with no FN Api record yet; a later run of this build adds the weapons among them.
            "fill": {"build": build["build"], "pending": pending},
        }
    )
    feed_bytes = make_feed(state["items"] + site_news_items(site_news), cache.get("seasons"))
    ET.fromstring(feed_bytes)
    FEED_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    FEED_PATH.write_bytes(feed_bytes)
    # sort_keys: identical data must serialize identically, or every run commits noise.
    STATE_PATH.write_text(json.dumps(state, indent=1, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")
    log.info("Wrote %s with %d entries", FEED_PATH, len(state["items"]))
    pages = write_site(OUTPUT_ROOT, state["items"], site_base())
    log.info("Wrote %d item pages", pages)
    return 0


def run() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    try:
        return main()
    except SkipRun as exc:
        log.warning("Skipped this run, feed and state unchanged: %s", exc)
        return 0
    except Exception as exc:
        log.error("Feed build failed: %s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(run())
