import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

from scripts import build_feed as bf
from scripts.hotfix import apply_datatable_hotfixes, item_definition, parse_hotfixes, table_ops
from scripts.ko_names import KoNameResolver, LOCRES_MAGIC, parse_locres
from scripts.loot_source import eval_tag_query, plugin_loot_table, version_in_range

LOOT = "/DelilahLoot/DataTables/DelilahLootPackageData_Client"


def turbo(value):
    """Encode like React Router's single fetch (turbo-stream), enough for the news tests."""
    flat, keys = [], {}

    def ref(v):
        if v is None:
            return -5
        if isinstance(v, (str, int, float, bool)) and not isinstance(v, dict):
            key = (type(v).__name__, v)
            if key not in keys:
                keys[key] = len(flat)
                flat.append(v)
            return keys[key]
        index = len(flat)
        flat.append(None)
        if isinstance(v, dict):
            flat[index] = {f"_{ref(k)}": ref(x) for k, x in v.items()}
        else:
            flat[index] = [ref(x) for x in v]
        return index

    ref(value)
    return json.dumps(flat, ensure_ascii=False) + "\n"


class HotfixTests(unittest.TestCase):
    INI = "\n".join([
        "[AssetHotfix]",
        f"+DataTable={LOOT};RowUpdate;LIST_Shotgun_01;Weight;0.000000",
        f"+DataTable={LOOT};RowUpdate;LIST_Shotgun_02;ItemDefinition;/Pap/WID_Shotgun_Auto_Paprika_HS_Athena_C.WID_Shotgun_Auto_Paprika_HS_Athena_C",
        f"+DataTable={LOOT};RowUpdate;LIST_Shotgun_02;Weight;1.000000",
        f'+DataTable={LOOT};AddRow;"{{\\"Name\\":\\"LIST_New_01\\",\\"Weight\\":0.5,\\"ItemDefinition\\":\\"/X/WID_New_Athena_R.WID_New_Athena_R\\"}}"',
        "+CurveTable=/Game/Athena/Balance/DataTables/AthenaGameData;RowUpdate;Foo;0;1.0",
        "; comment",
    ])

    def test_parse_hotfixes(self):
        ops = parse_hotfixes(self.INI)
        self.assertEqual(len(ops), 5)
        self.assertEqual(ops[0].row, "LIST_Shotgun_01")
        self.assertEqual(ops[0].field, "Weight")
        self.assertEqual(ops[3].op, "AddRow")
        self.assertEqual(len(table_ops(ops, LOOT.lower())), 4)

    def test_apply_vaults_swaps_and_adds_rows(self):
        rows = {
            "LIST_Shotgun_01": {"Weight": 1.0, "ItemDefinition": {"AssetPathName": "/S/WID_Shotgun_CoreDPS_Athena_C.WID_Shotgun_CoreDPS_Athena_C"}},
            "LIST_Shotgun_02": {"Weight": 0.0, "ItemDefinition": {"AssetPathName": ""}},
        }
        patched, touched = apply_datatable_hotfixes(rows, table_ops(parse_hotfixes(self.INI), LOOT))
        self.assertEqual(patched["LIST_Shotgun_01"]["Weight"], 0.0)
        self.assertEqual(item_definition(patched["LIST_Shotgun_02"]), "WID_Shotgun_Auto_Paprika_HS_Athena_C")
        self.assertEqual(item_definition(patched["LIST_New_01"]), "WID_New_Athena_R")
        self.assertEqual(rows["LIST_Shotgun_01"]["Weight"], 1.0, "input rows must not be modified")
        self.assertIn("Weight", touched["LIST_Shotgun_01"])

    def test_item_definition_handles_empty_and_none(self):
        self.assertEqual(item_definition({"ItemDefinition": {"AssetPathName": ""}}), "")
        self.assertEqual(item_definition({"ItemDefinition": "None"}), "")
        self.assertEqual(item_definition({}), "")


class FakeApi:
    def __init__(self, assets):
        self.assets = assets
        self.calls = []

    def json(self, endpoint, **params):
        self.calls.append(params.get("path"))
        return self.assets[params["path"]]


class RecordApi:
    """FN Api stand-in for status/version and weapons/<id> records."""

    def __init__(self, records=None, status=None):
        self.records = records or {}
        self.status = status or {"ready": True, "dataset": {"complete": True}}

    def json(self, endpoint, **params):
        if endpoint == "status":
            return self.status
        if endpoint == "version":
            return {"gameVersion": "++Fortnite+Release-44.00-CL-1", "cleanBuild": "44.00"}
        raise KeyError(endpoint)

    def data(self, endpoint, **params):
        item = endpoint.split("/", 1)[1]
        if item not in self.records:
            raise bf.FnApiError(f"{endpoint} returned 404")
        return self.records[item]


class PartialDatasetTests(unittest.TestCase):
    """FN Api still loading a new build (complete=False): use what is there, fill in the rest later."""

    def test_incomplete_dataset_runs_partial_but_not_ready_still_skips(self):
        build = bf.current_build(RecordApi(status={"ready": True, "dataset": {"complete": False}}))
        self.assertEqual((build["version"], build["partial"]), ("44.00", True))
        self.assertFalse(bf.current_build(RecordApi())["partial"])
        with self.assertRaises(bf.SkipRun):
            bf.current_build(RecordApi(status={"ready": False, "dataset": {}}))

    def test_missing_records_are_not_final_while_partial(self):
        old = {"name": "Old", "icon": "o.png", "weapon": True, "stat_table": "T", "stat_row": "R", "build": "B43"}
        api = RecordApi({"WID_Known": {"name": "Known", "images": {"icon": "k.png"}, "category": "Rifle", "stats": {}}})
        infos = bf.weapon_infos(api, {"WID_Known", "WID_Old", "WID_New"}, {"WID_Old": old}, "B44", partial=True)
        self.assertTrue(infos["WID_Known"]["weapon"])
        self.assertEqual(infos["WID_Old"]["build"], "B43", "keeps last build's record, so it is not reported as vaulted")
        self.assertTrue(infos["WID_Old"]["weapon"])
        self.assertTrue(infos["WID_New"]["pending"])
        self.assertNotIn("icon", infos["WID_New"], "a pending item is fetched again next run")
        again = bf.weapon_infos(api, {"WID_New"}, infos, "B44", partial=False)
        self.assertEqual(again["WID_New"], {"name": "WID_New", "weapon": False, "icon": None, "build": "B44"},
                         "once FN Api is complete, a missing record is final")

    def test_fill_ins_join_the_builds_update_entry(self):
        build = {"build": "B44", "version": "44.00", "label": "44.00", "partial": False}
        infos = {
            "WID_A": {"name": "A", "icon": "a.png", "rarity": "Rare", "weapon": True},
            "WID_B": {"name": "B", "icon": "b.png", "rarity": "Epic", "weapon": True},
        }
        names = {"WID_A": "무기 A", "WID_B": "무기 B"}
        loot_diff = {"added": ["WID_A"], "removed": [], "weight": []}
        title, description = bf.build_item_text("44.00", loot_diff, [], infos, names, None, "update")
        item = bf.make_item(title, description, "2026-12-06T00:00:00Z", "k", "44.00", 1,
                            bf.build_item_detail(loot_diff, [], infos, names), "update")
        state = {"page_counters": {"44.00": 1},
                 "update_entry": bf.update_record("44.00", item["guid"], loot_diff, [], None, infos, names)}
        items = [item]
        fill = {"added": ["WID_B"], "removed": [], "weight": []}
        bf.merge_into_update(state, items, build, fill, [], None, infos, names, "2026-12-06T01:00:00Z")
        self.assertEqual(len(items), 1, "no separate hotfix entry")
        self.assertIn("전리품 추가 2종", items[0]["title"])
        self.assertEqual(items[0]["guid"], item["guid"])
        self.assertEqual(items[0]["published"], "2026-12-06T00:00:00Z")
        self.assertEqual({c["name"] for c in items[0]["detail"]["groups"][0]["cards"]}, {"무기 A", "무기 B"})

        other = {"page_counters": {}}
        fresh: list = []
        bf.merge_into_update(other, fresh, build, fill, [], None, infos, names, "2026-12-06T01:00:00Z")
        self.assertEqual((fresh[0]["kind"], fresh[0]["page"]), ("update", 1), "no update entry yet: one is written")
        self.assertEqual(other["update_entry"]["guid"], fresh[0]["guid"])


class LiveVersionTests(unittest.TestCase):
    """Entries are filed under Epic's live version when FN Api's game files lag a release."""

    def test_entry_version_prefers_the_newer_live_version(self):
        self.assertEqual(bf.entry_version("44.00", "44.10", "44.00"), "44.10")
        self.assertEqual(bf.entry_version("44.10", "44.10", "44.10"), "44.10")
        self.assertEqual(bf.entry_version("44.00", None, "44.00"), "44.00", "Epic unreachable: FN Api's version")
        self.assertEqual(bf.entry_version("44.00", "44.00", "44.10"), "44.10", "never goes back to an older version")
        self.assertEqual(bf.entry_version("44.10", "44.9", "44.9"), "44.10", "compared as numbers")

    def test_live_version_reads_epics_endpoint_and_tolerates_failure(self):
        class Resp:
            def __init__(self, body): self.body = body
            def raise_for_status(self): pass
            def json(self): return self.body

        class Session:
            def __init__(self, body): self.body = body
            def get(self, url, **kw):
                if self.body is None:
                    raise OSError("offline")
                return Resp(self.body)

        self.assertEqual(bf.live_version(Session({"version": "44.10", "cln": "61708448"})), "44.10")
        self.assertIsNone(bf.live_version(Session(None)))
        self.assertIsNone(bf.live_version(Session({"version": "unknown"})))

    def test_later_parts_fold_into_the_versions_update(self):
        infos = {i: {"name": i, "icon": None, "rarity": "Rare", "weapon": True} for i in ("W1", "W2", "W3")}
        names = {i: i for i in infos}
        build = {"build": "B44.00", "version": "44.00", "label": "44.10", "partial": False}
        state = {"page_counters": {"44.00": 3}}
        items: list = []
        # Epic released 44.10 while FN Api still serves 44.00 files: the hotfix-borne balance change
        first = bf.merge_into_update(state, items, build, {"added": [], "removed": [], "weight": []},
                                     [("W1", "DmgPB", 30.0, 28.0)], None, infos, names, "2026-12-17T10:00:00Z")
        self.assertEqual((items[0]["version"], items[0]["page"], items[0]["kind"]), ("44.10", 1, "update"))
        self.assertTrue(first.startswith("포트나이트 v44.10 업데이트"))
        # FN Api catches up with the 44.10 files: more changes, the same entry
        build["build"] = "B44.10"
        bf.merge_into_update(state, items, build, {"added": ["W2"], "removed": [], "weight": [("W3", 1.0, 2.0)]},
                             [("W1", "DmgPB", 28.0, 27.0)], None, infos, names, "2026-12-17T20:00:00Z")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["published"], "2026-12-17T10:00:00Z")
        record = state["update_entry"]
        self.assertEqual(record["stats"], [["W1", "DmgPB", 30.0, 27.0]], "first before, last after")
        self.assertEqual(record["loot"], {"added": ["W2"], "removed": [], "weight": [["W3", 1.0, 2.0]]})
        self.assertIn("전리품 추가 1종", items[0]["title"])

    def test_merge_cancels_and_drops_no_ops(self):
        record = {"loot": {"added": ["A"], "removed": ["R"], "weight": [["W", 1.0, 2.0]]},
                  "stats": [["S", "DmgPB", 10.0, 12.0]], "sources": {"added": [], "removed": []}}
        bf.merge_diffs(record, {"added": ["R"], "removed": ["A"], "weight": [("W", 2.0, 1.0)]},
                       [("S", "DmgPB", 12.0, 10.0)], None)
        self.assertEqual(record["loot"], {"added": [], "removed": [], "weight": []})
        self.assertEqual(record["stats"], [])


class SeasonLootTests(unittest.TestCase):
    def test_live_weights_include_hotfixes_and_skip_non_weapons(self):
        asset = [{"Rows": {
            "A": {"Weight": 1.0, "ItemDefinition": {"AssetPathName": "/a/WID_A.WID_A"}},
            "B": {"Weight": 2.0, "ItemDefinition": {"AssetPathName": "/a/WID_A.WID_A"}},
            "C": {"Weight": 1.0, "ItemDefinition": {"AssetPathName": "/a/Athena_Apple.Athena_Apple"}},
            "D": {"Weight": 1.0, "ItemDefinition": {"AssetPathName": "/a/WID_D.WID_D"}},
            "E": {"Weight": 1.0, "ItemDefinition": {"AssetPathName": ""}, "LootPackageCall": "WorldList.X"},
        }}]
        compact = bf.fetch_loot_rows(FakeApi({LOOT: asset}), LOOT)
        self.assertEqual(compact["A"], ["WID_A", 1.0])
        ops = parse_hotfixes("\n".join([
            f"+DataTable={LOOT};RowUpdate;D;Weight;0",
            f"+DataTable={LOOT};RowUpdate;E;ItemDefinition;/n/WID_E.WID_E",  # keeps E's shipped weight
        ]))
        self.assertEqual(bf.live_loot({LOOT: compact}, ops), {"WID_A": 3.0, "WID_E": 1.0})

    def test_stat_tables_are_downloaded_only_when_a_row_is_missing(self):
        table = "/Game/Athena/Items/Weapons/AthenaRangedWeapons"
        api = FakeApi({table: [{"Rows": {"R1": {"DmgPB": 30.0, "Name": "x"}, "R2": {"DmgPB": 40.0}}}]})
        infos = {"W1": {"weapon": True, "stat_table": table, "stat_row": "R1"}}
        ops = parse_hotfixes(f"+DataTable={table};RowUpdate;R1;DmgPB;32.0")
        cache = {}
        self.assertEqual(bf.weapon_stats(api, ops, infos, cache)["W1"]["DmgPB"], 32.0)
        self.assertEqual(cache, {table: {"R1": {"DmgPB": 30.0}}}, "only numeric shipped values are cached")
        self.assertEqual(bf.weapon_stats(api, [], infos, cache)["W1"]["DmgPB"], 30.0)
        self.assertEqual(api.calls, [table], "second run served from cache")

        infos["W9"] = {"weapon": True, "stat_table": table, "stat_row": "Missing"}
        bf.weapon_stats(api, [], infos, cache)
        bf.weapon_stats(api, [], infos, cache)
        self.assertEqual(len(api.calls), 2, "a row the table lacks is remembered, not refetched every run")


DELILAH_GFD = [
    {
        "Type": "FortGameFeatureAction_AddToPlaylists",
        "Properties": {"Playlists": {"Entries": [{
            "VersionRange": {"InclusiveMin": {"VersionName": "43.00"}, "ExclusiveMax": {"VersionName": "44.00"}},
            "PlaylistQuery": {
                "TagDictionary": [{"TagName": "Athena.Playlist.Default"}, {"TagName": "Plugin.Playlist.Arena"}],
                "QueryTokenStream": [0, 1, 5, 1, 1, 2, 0, 1],
            },
        }]}},
    },
    {
        "Type": "FortGameFeatureData",
        "Properties": {
            "DefaultLootTableData": {"LootPackageData": {"AssetPathName": f"{LOOT}.DelilahLootPackageData_Client"}},
            "PlaylistOverrideLootTableData": [{
                "Key": {"TagName": "Plugin.Playlist.ZeroBuild"},
                "Value": {"LootPackageData": {"AssetPathName": "/DelilahLoot/DataTables/NoBuild.NoBuild"}},
            }],
        },
    },
]
BR_TAGS = {"Athena.Playlist.Default", "Athena.Playlist.Core", "Athena.Playlist.Solo"}


class RateLimitTests(unittest.TestCase):
    def test_reset_header_is_a_timestamp_and_waits_are_capped(self):
        from scripts.fnapi import reset_delay
        now = 1_795_868_000.0
        self.assertEqual(reset_delay("1795868030", now=now), 30.0)  # X-RateLimit-Reset: epoch
        self.assertEqual(reset_delay("1795867990", now=now), 0.0)   # already passed
        self.assertEqual(reset_delay("12", now=now), 12.0)          # Retry-After: seconds
        self.assertEqual(reset_delay("99999", now=now), 65.0)       # never sleep past one window
        self.assertEqual(reset_delay(None), 5.0)
        self.assertEqual(reset_delay("soon"), 5.0)


class LootSourceTests(unittest.TestCase):
    def test_version_range(self):
        self.assertTrue(version_in_range("43.11", "43.00", "44.00"))
        self.assertFalse(version_in_range("44.00", "43.00", "44.00"))
        self.assertTrue(version_in_range("43.11", "40.00", "Future"))
        self.assertFalse(version_in_range("39.50", "40.00", "Future"))

    def test_tag_query(self):
        all_any = {"TagDictionary": DELILAH_GFD[0]["Properties"]["Playlists"]["Entries"][0]["PlaylistQuery"]["TagDictionary"],
                   "QueryTokenStream": [0, 1, 5, 1, 1, 2, 0, 1]}
        self.assertTrue(eval_tag_query(all_any, BR_TAGS))
        self.assertFalse(eval_tag_query(all_any, {"Athena.Playlist.Creative"}))
        # ALL( ANY(Athena.Playlist), NONE(Athena.Playlist.Solo) ) — parent tags match children
        none_query = {"TagDictionary": [{"TagName": "Athena.Playlist"}, {"TagName": "Athena.Playlist.Solo"}],
                      "QueryTokenStream": [0, 1, 5, 2, 1, 1, 0, 3, 1, 1]}
        self.assertFalse(eval_tag_query(none_query, BR_TAGS))
        self.assertTrue(eval_tag_query(none_query, {"Athena.Playlist.Duos"}))
        self.assertFalse(eval_tag_query({"QueryTokenStream": [0, 0]}, BR_TAGS))

    def test_plugin_table_for_current_season_only(self):
        self.assertEqual(plugin_loot_table(DELILAH_GFD, "43.11", BR_TAGS), LOOT)
        self.assertIsNone(plugin_loot_table(DELILAH_GFD, "44.00", BR_TAGS), "next season: plugin no longer applies")
        self.assertEqual(
            plugin_loot_table(DELILAH_GFD, "43.11", BR_TAGS | {"Plugin.Playlist.ZeroBuild"}),
            "/DelilahLoot/DataTables/NoBuild",
        )

    def test_source_change_and_item_text(self):
        old = [{"plugin": "DelilahLoot", "path": LOOT}, {"plugin": "BetterFishing", "path": "/B/T"}]
        new = [{"plugin": "NextLoot", "path": "/NextLoot/T"}, {"plugin": "BetterFishing", "path": "/B/T"}]
        change = bf.source_change(old, new)
        self.assertEqual(change, {"added": ["NextLoot"], "removed": ["DelilahLoot"]})
        infos = {"W": {"name": "Gun", "rarity": "Rare"}}
        title, body = bf.build_item_text("44.00", {"added": ["W"], "removed": [], "weight": []}, [], infos, {}, change)
        self.assertTrue(title.startswith("포트나이트 v44.00 배틀로얄 — 전리품 구성 변경, 전리품 추가 1종"))
        self.assertIn("- 새로 적용: NextLoot", body)
        self.assertIn("- 적용 종료: DelilahLoot", body)


class DiffTests(unittest.TestCase):
    def test_diff_loot(self):
        diff = bf.diff_loot({"a": 1.0, "b": 1.0, "c": 1.0}, {"a": 1.0, "c": 2.0, "d": 1.0})
        self.assertEqual(diff["added"], ["d"])
        self.assertEqual(diff["removed"], ["b"])
        self.assertEqual(diff["weight"], [("c", 1.0, 2.0)])

    def test_diff_stats_ignores_fields_missing_on_one_side(self):
        changes = bf.diff_stats({"w": {"DmgPB": 90.0, "Extra": 1.0}}, {"w": {"DmgPB": 83.0}, "new": {"DmgPB": 1.0}})
        self.assertEqual(changes, [("w", "DmgPB", 90.0, 83.0)])

    def test_data_gap_guard(self):
        old = {f"w{i}": 1.0 for i in range(40)}
        with self.assertRaises(bf.SkipRun):
            bf.check_data_gap(old, {}, same_build=False)
        with self.assertRaises(bf.SkipRun):
            bf.check_data_gap(old, {"w0": 1.0}, same_build=True)
        bf.check_data_gap(old, {"w0": 1.0}, same_build=False)  # a new build may legitimately reshuffle loot

    def test_rarity_and_weapon_detection(self):
        self.assertEqual(bf.rarity_of({}, "WID_Pistol_Flintlock_Athena_X"), "Exotic")
        self.assertEqual(bf.rarity_of({}, "WID_Pistol_Scavenger_Athena_UR_Ore_T03"), "Mythic")
        self.assertEqual(bf.rarity_of({"rarity": "Rare"}, "WID_X_C"), "Rare")
        self.assertTrue(bf.is_weapon({"category": "Shotgun", "tags": []}))
        self.assertTrue(bf.is_weapon({"category": None, "type": "FortWeaponMeleeItemDefinition"}))
        self.assertFalse(bf.is_weapon({"category": None, "type": "FortWeaponRangedItemDefinition", "tags": ["Item.Consumable.Apple"]}))


class KoreanTextTests(unittest.TestCase):
    def test_item_text_groups_rarities_and_uses_korean_names(self):
        infos = {
            "WID_F_C": {"name": "Flapjack Rifle", "rarity": "Common"},
            "WID_F_R": {"name": "Flapjack Rifle", "rarity": "Rare"},
            "WID_A_C": {"name": "Auto Shotgun", "rarity": "Common"},
            "WID_G_UR": {"name": "Usopp's Galaxy Slingshot", "rarity": "Mythic"},
            "WID_N_C": {"name": "Untranslated Gun", "rarity": "Common"},
        }
        names = {"WID_F_C": "플랩잭 소총", "WID_F_R": "플랩잭 소총", "WID_A_C": "자동 산탄총", "WID_G_UR": "우솝의 갤럭시 새총"}
        loot = {"added": ["WID_F_R", "WID_F_C", "WID_N_C"], "removed": ["WID_A_C"], "weight": []}
        stats = [("WID_G_UR", "DmgPB", 90.0, 83.0), ("WID_G_UR", "MaxChargeTime", 0.7, 1.0)]
        title, body = bf.build_item_text("43.11", loot, stats, infos, names)
        self.assertEqual(title, "포트나이트 v43.11 배틀로얄 — 전리품 추가 2종, 전리품 제외 1종, 스탯 변경 1종")
        self.assertIn("- 플랩잭 소총 (일반·희귀)", body)
        self.assertIn("- Untranslated Gun (일반)", body)
        self.assertIn("- 자동 산탄총 (일반)", body)
        self.assertIn("우솝의 갤럭시 새총 [신화]: 근거리 피해량 90 → 83, 최대 충전 시간 0.7 → 1", body)

    def test_feed_is_valid_korean_rss(self):
        item = bf.make_item("제목", "본문", "2026-11-26T12:00:00Z", "k")
        root = ET.fromstring(bf.make_feed([item]))
        self.assertEqual(root.findtext("./channel/language"), "ko-kr")
        self.assertEqual(root.findtext("./channel/item/title"), "제목")
        self.assertTrue(root.findtext("./channel/item/guid").startswith("fnkr-"))

    def test_every_item_gets_a_distinct_link(self):
        # Millennium's External Data Sources drops items whose <link> repeats.
        items = [
            {"guid": "a", "title": "A", "link": "https://same", "published": "2026-11-22T00:00:00Z", "description": ""},
            {"guid": "b", "title": "B", "link": "https://same", "published": "2026-11-17T00:00:00Z", "description": ""},
        ]
        links = [n.text for n in ET.fromstring(bf.make_feed(items)).iter("link")][1:]
        self.assertEqual(len(set(links)), 2)
        self.assertTrue(links[0].endswith("#a"))

    def test_items_get_the_key_art_of_their_season(self):
        seasons = [
            {"season": 42, "start": "2026-09-01T00:00:00Z", "end": "2026-11-01T00:00:00Z", "image": "https://cdn/42.jpg"},
            {"season": 43, "start": "2026-11-01T15:30:00Z", "end": "2026-12-05T04:58:00Z", "image": "https://cdn/43.jpg"},
        ]
        items = [
            {"guid": "a", "title": "A", "published": "2026-11-22T00:00:00Z", "description": ""},
            {"guid": "b", "title": "B", "published": "2026-10-10T00:00:00Z", "description": ""},
            {"guid": "c", "title": "C", "published": "2026-12-20T00:00:00Z", "description": ""},  # gap: latest started
        ]
        root = ET.fromstring(bf.make_feed(items, seasons))
        art = {i.findtext("guid"): i.find("enclosure").attrib for i in root.iter("item")}
        self.assertEqual(art["a"], {"url": "https://cdn/43.jpg", "type": "image/jpeg", "length": "0"})
        self.assertEqual(art["b"]["url"], "https://cdn/42.jpg")
        self.assertEqual(art["c"]["url"], "https://cdn/43.jpg")
        self.assertIsNone(ET.fromstring(bf.make_feed(items)).find("./channel/item/enclosure"), "no seasons → no image")

    def test_version_picks_the_season_before_the_date(self):
        seasons = [
            {"season": 42, "start": "2026-09-01T00:00:00Z", "end": "2026-11-01T15:00:00Z", "image": "https://cdn/42.jpg"},
            {"season": 43, "start": "2026-11-01T15:30:00Z", "end": "2026-12-05T04:58:00Z", "image": "https://cdn/43.jpg"},
        ]
        # The v43.00 update is dated Nov 1 00:00, before season 43 starts at 15:30.
        self.assertEqual(bf.season_image("2026-11-01T00:00:00Z", seasons, "43.00"), "https://cdn/43.jpg")
        self.assertEqual(bf.season_image("2026-11-01T00:00:00Z", seasons), "https://cdn/42.jpg")
        self.assertEqual(bf.season_image("2026-10-15T00:00:00Z", seasons, "42.40"), "https://cdn/42.jpg")
        self.assertEqual(bf.season_image("2026-12-06T00:00:00Z", seasons, "44.00"), "https://cdn/43.jpg", "unknown season → by date")
        with mock.patch.object(bf, "fetch_seasons", return_value=seasons) as fetch:
            bf.refresh_seasons_if_needed(None, seasons, [{"published": "2026-11-20T00:00:00Z", "version": "44.00"}])
        fetch.assert_called_once()

    def test_season_list_is_refetched_only_for_items_after_the_last_season(self):
        s43 = {"season": 43, "start": "2026-11-01T15:30:00Z", "end": "2026-12-05T04:58:00Z", "image": "https://cdn/43.jpg"}
        s44 = {"season": 44, "start": "2026-12-05T09:00:00Z", "end": "2027-02-01T00:00:00Z", "image": "https://cdn/44.jpg"}
        old = {"guid": "a", "published": "2026-11-22T00:00:00Z"}
        new = {"guid": "b", "published": "2026-12-06T00:00:00Z"}
        with mock.patch.object(bf, "fetch_seasons", return_value=[s43, s44]) as fetch:
            self.assertEqual(bf.refresh_seasons_if_needed(None, [s43], [old]), [s43])
            fetch.assert_not_called()
            refreshed = bf.refresh_seasons_if_needed(None, [s43], [old, new])
        fetch.assert_called_once()
        self.assertEqual(bf.season_image(new["published"], refreshed), "https://cdn/44.jpg")
        self.assertEqual(bf.season_image(old["published"], refreshed), "https://cdn/43.jpg", "old items keep their art")
        with mock.patch.object(bf, "fetch_seasons", return_value=[]):  # FN Api not updated yet
            self.assertEqual(bf.refresh_seasons_if_needed(None, [s43], [new]), [s43])

    def test_update_and_hotfix_categories(self):
        items = [
            {"guid": "fortnitegg-2026-11-12-v4310-update", "title": "u", "published": "2026-11-12T00:00:00Z", "description": ""},
            {"guid": "fortnitegg-2026-11-13-v4310-hotfixes", "title": "h", "published": "2026-11-13T00:00:00Z", "description": ""},
            bf.make_item("auto", "", "2026-11-30T00:00:00Z", "k", "44.00", 1, None, "update"),
        ]
        root = ET.fromstring(bf.make_feed(items))
        cats = {i.findtext("title"): [c.text for c in i.findall("category")] for i in root.iter("item")}
        self.assertEqual(cats["u"], ["배틀로얄 게임플레이", "업데이트", "steam-card-type:13"])
        self.assertEqual(cats["h"], ["배틀로얄 게임플레이", "핫픽스", "steam-card-type:12"])
        self.assertEqual(cats["auto"][1:], ["업데이트", "steam-card-type:33"], "v44.00 update: season update card")
        title, _ = bf.build_item_text("44.00", {"added": [], "removed": [], "weight": []},
                                      [("W", "DmgPB", 1.0, 2.0)], {"W": {"name": "Gun"}}, {}, None, "hotfix")
        self.assertTrue(title.startswith("포트나이트 v44.00 핫픽스 — "))

    def test_major_version_card_types(self):
        def item(guid, version):
            return {"guid": guid, "title": guid, "published": "2026-11-01T00:00:00Z", "description": "", "version": version, "page": 1}
        items = [item("fortnitegg-2026-11-01-v4300-update", "43.00"), item("fortnitegg-2026-11-02-v4300-hotfix", "43.00"),
                 item("fortnitegg-2026-11-12-v4310-update", "43.10"), item("fortnitegg-2026-11-13-v4310-hotfixes", "43.10")]
        root = ET.fromstring(bf.make_feed(items))
        cats = {i.findtext("title"): [c.text for c in i.findall("category")][1:] for i in root.iter("item")}
        self.assertEqual(cats["fortnitegg-2026-11-01-v4300-update"], ["업데이트", "steam-card-type:33"])
        self.assertEqual(cats["fortnitegg-2026-11-02-v4300-hotfix"], ["핫픽스", "steam-card-type:12"])
        self.assertEqual(cats["fortnitegg-2026-11-12-v4310-update"], ["업데이트", "steam-card-type:13"], "minor update: 일반 업데이트")
        self.assertEqual(cats["fortnitegg-2026-11-13-v4310-hotfixes"], ["핫픽스", "steam-card-type:12"], "minor hotfix too")
        self.assertTrue(bf.is_major_version("44.00"))
        self.assertFalse(bf.is_major_version("44.10"))
        self.assertFalse(bf.is_major_version(None))

    def test_fortnite_news_is_feed_only_with_excerpt(self):
        from scripts import fortnite_news as fn
        page = turbo({"routes/news._index": {"data": {
            "heroNewsItem": None,
            "featuredNewsItems": [{"slug": "/news/teto", "heading": "테토  뮤직 패스 ", "imgSrc": "https://cms/teto",
                                   "external": False}],
            "recentNewsItems": {"newsItems": [
                {"slug": "/news/crew", "heading": "크루 변경", "imgSrc": "https://cms/crew", "external": False},
                {"slug": "/news/teto", "heading": "dup", "imgSrc": None, "external": False},
                {"slug": "https://elsewhere", "heading": "외부", "external": True},
            ]},
        }}})
        listed = fn.parse_news_list(fn.decode_turbo_stream(page))
        self.assertEqual([(e["slug"], e["title"]) for e in listed], [("/news/teto", "테토 뮤직 패스"), ("/news/crew", "크루 변경")])

        def para(*texts):
            return {"type": "paragraph", "children": [{"text": t} for t in texts]}
        sections = [
            {"__typename": "ElementRichText", "text": {"raw": {"children": [
                para("첫 줄 ", "이어짐"), para(""),
                {"type": "paragraph", "children": [{"text": "링크 "}, {"type": "link", "children": [{"text": "여기"}]}]}]}}},
            {"__typename": "ElementArticleImage", "image": {"url": "https://cms/img"}},
            {"__typename": "ElementRichText", "text": {"raw": {"children": [
                {"type": "heading-two", "children": [{"text": "제목"}]},
                {"type": "bulleted-list", "children": [{"type": "list-item", "children": [
                    {"type": "list-item-child", "children": [para("항목")]}]}]},
                para("다섯째 줄은 빠짐")]}}},
        ]
        article = turbo({"routes/news.$": {"data": {"newsArticle": {
            "publishedDate": "2026-11-11", "title": "테토", "asset": {"url": "https://cms/1920/teto"}, "sections": sections}}}})
        parsed = fn.parse_article(fn.decode_turbo_stream(article))
        self.assertEqual(parsed["lines"], ["첫 줄 이어짐", "링크 여기", "제목", "- 항목"], "first 4 non-empty lines")
        self.assertEqual(parsed["date"], "2026-11-11")

        fetched = []
        def fetch(slug):
            fetched.append(slug)
            return None if slug == "/news/crew" else parsed
        news = fn.update_site_news({}, listed, "2026-11-29T00:00:00Z", fetch)
        self.assertEqual(list(news), ["/news/teto"], "a failed article read is retried next run")
        self.assertEqual(news["/news/teto"], {"title": "테토 뮤직 패스", "image": "https://cms/1920/teto",
                                              "published": "2026-11-11T03:00:00Z", "excerpt": parsed["lines"]})
        fetched.clear()
        again = fn.update_site_news(news, listed, "2026-11-29T01:00:00Z", lambda slug: dict(parsed, date="2026-11-29"))
        self.assertEqual(again["/news/teto"], news["/news/teto"], "known articles are not refetched")
        self.assertEqual(again["/news/crew"]["published"], "2026-11-29T00:59:59Z", "today, before noon KST: now, page order")
        self.assertIs(fn.update_site_news(news, None, "2026-11-29T01:00:00Z", fetch), news)

        seasons = [{"season": 43, "start": "2026-11-01T00:00:00Z", "end": "2026-12-05T00:00:00Z", "image": "https://cdn/43.jpg"}]
        root = ET.fromstring(bf.make_feed(fn.site_news_items(news), seasons))
        node = {i.findtext("guid"): i for i in root.iter("item")}["fortnite-news-teto"]
        self.assertEqual(node.findtext("link"), "https://www.fortnite.com/news/teto?lang=ko")
        self.assertEqual(node.find("enclosure").get("url"), "https://cms/1920/teto", "article image, not key art")
        self.assertEqual([c.text for c in node.findall("category")], ["배틀로얄 게임플레이", "뉴스", "steam-featured"],
                         "plain news card; the newest news is featured")
        older = dict(fn.site_news_items(news)[0], guid="fortnite-news-older", published="2026-11-01T00:00:00Z")
        update = {"guid": "u-update", "title": "u", "published": "2026-11-20T00:00:00Z", "description": "", "kind": "update"}
        root = ET.fromstring(bf.make_feed(fn.site_news_items(news) + [older, update]))
        featured = [i.findtext("guid") for i in root.iter("item") if "steam-featured" in [c.text for c in i.findall("category")]]
        self.assertEqual(featured, ["fortnite-news-teto"], "only the newest news, never an update")
        self.assertEqual(node.findtext("description"), "첫 줄 이어짐\n링크 여기\n제목\n- 항목")

        with tempfile.TemporaryDirectory() as tmp:
            from scripts.site import write_site
            self.assertEqual(write_site(Path(tmp), []), 0)
            self.assertNotIn("테토", (Path(tmp) / "index.html").read_text(encoding="utf-8"))

    def test_items_with_a_page_link_to_it(self):
        with mock.patch.object(bf, "SITE_URL", "https://example.github.io/feed"):
            item = bf.make_item("t", "d", "2026-11-29T00:00:00Z", "k", "43.20", 2, {"groups": []})
        self.assertEqual(item["link"], "https://example.github.io/feed/updates/v43.20/2/")

    def test_page_numbers_continue_and_are_never_reused(self):
        counters = {}
        items = [{"version": "43.10", "page": 5}, {"version": "43.10", "page": 2}]
        self.assertEqual(bf.next_page(items, counters, "43.10"), 6)
        self.assertEqual(bf.next_page([], counters, "43.10"), 7, "old items rolled off; the counter remembers")
        self.assertEqual(bf.next_page(items, counters, "43.20"), 1)

    def test_item_detail_cards(self):
        infos = {
            "WID_G_UR": {"name": "Usopp's Galaxy Slingshot", "rarity": "Mythic", "icon": "https://cdn/g.png"},
            "WID_F_C": {"name": "Flapjack Rifle", "rarity": "Common", "icon": "https://cdn/f.png"},
            "WID_F_R": {"name": "Flapjack Rifle", "rarity": "Rare", "icon": None},
        }
        names = {"WID_G_UR": "우솝의 갤럭시 새총", "WID_F_C": "플랩잭 소총", "WID_F_R": "플랩잭 소총"}
        loot = {"added": ["WID_F_R", "WID_F_C"], "removed": [], "weight": []}
        stats = [("WID_G_UR", "DmgPB", 90.0, 83.0), ("WID_G_UR", "ReloadTime", 2.0, 1.8)]
        detail = bf.build_item_detail(loot, stats, infos, names)
        added = detail["groups"][0]["cards"][0]
        self.assertEqual((added["name"], added["rarities"], added["icon"]), ("플랩잭 소총", ["Common", "Rare"], "https://cdn/f.png"))
        changes = detail["groups"][1]["cards"][0]["changes"]
        self.assertEqual([(c["label"], c["before"], c["after"], c["effect"]) for c in changes],
                         [("근거리 피해량", "90", "83", "nerf"), ("재장전 시간", "2", "1.8", "buff")])

    def test_backfill_replaces_same_guid(self):
        merged = bf.merge_backfill(
            [{"guid": "g1", "title": "old"}, {"guid": "x", "title": "keep"}],
            [{"guid": "g1", "title": "new"}, {"guid": "g2", "title": "added"}],
        )
        self.assertEqual([m["title"] for m in merged], ["new", "keep", "added"])


class SiteTests(unittest.TestCase):
    def test_pages_are_written_escaped_and_stable(self):
        from scripts.site import write_site
        detail = {"source": "auto", "notes": ["<b>메모</b>"], "groups": [
            {"kind": "stats", "title": "무기 스탯 변경", "cards": [
                {"name": "새총 <script>", "icon": "https://cdn/x.png", "rarities": ["Mythic"],
                 "changes": [{"label": "근거리 피해량", "before": "90", "after": "83", "effect": "nerf"}]}]},
            {"kind": "loot", "title": "전리품에 추가된 무기", "cards": [
                {"name": "총", "icon": None, "rarities": [], "changes": [{"text": "추가", "effect": "up"}]}]},
        ]}
        items = [
            {"guid": "a", "title": "첫 업데이트", "published": "2026-11-12T00:00:00Z", "description": "", "version": "43.10", "page": 1},
            {"guid": "b", "title": "둘째 & 셋째", "published": "2026-11-13T00:00:00Z", "description": "", "version": "43.10", "page": 2, "detail": detail},
            {"guid": "c", "title": "앵커만", "published": "2026-11-14T00:00:00Z", "description": ""},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.assertEqual(write_site(root, items), 2)
            page = (root / "updates" / "v43.10" / "2" / "index.html").read_text(encoding="utf-8")
            self.assertIn("새총 &lt;script&gt;", page)
            self.assertIn("&lt;b&gt;메모&lt;/b&gt;", page)
            self.assertIn('data-kind="stats"', page)
            self.assertIn('90 → <span class="after nerf">83</span></span><span class="delta nerf">−8%</span>'
                          '<span class="tag nerf">너프</span>', page)
            self.assertIn('<a class="pager-btn" href="../1/" title="첫 업데이트" aria-label="이전: 첫 업데이트">← 이전</a>', page,
                          "the pager is a short button; the title is only the tooltip")
            self.assertIn('<span class="pager-btn" aria-disabled="true">다음 →</span>', page, "no next page: a dimmed button")
            self.assertIn('href="../../../assets/site.css"', page)
            self.assertTrue((root / "updates" / "v43.10" / "index.html").exists())
            home = (root / "index.html").read_text(encoding="utf-8")
            latest, older = home.split('class="versions"')
            self.assertIn('<a href="updates/v43.10/2/">둘째 &amp; 셋째</a>', latest, "newest item shown in full at the top")
            self.assertIn('data-kind="stats"', latest)
            self.assertIn('href="updates/v43.10/1/"', older)
            self.assertNotIn('href="updates/v43.10/2/"', older, "the newest item is not repeated below")
            self.assertIn('data-versions="43.10"', older)
            self.assertIn('class="chip" data-version="43.10"', older)
            self.assertIn('href="assets/site.css"', home)
            self.assertNotIn('<a href="feed.xml"', home, "no visible feed link on the front page")
            stamp = (root / "updates" / "v43.10" / "2" / "index.html").stat().st_mtime_ns
            write_site(root, items)
            self.assertEqual((root / "updates" / "v43.10" / "2" / "index.html").stat().st_mtime_ns, stamp, "unchanged pages are not rewritten")


class PagerTests(unittest.TestCase):
    def test_prev_next_cross_into_the_neighbouring_version(self):
        from scripts.site import render_item

        def item(version, page):
            return {"guid": f"{version}-{page}", "title": f"v{version} #{page}", "version": version,
                    "page": page, "published": "2026-11-01T00:00:00Z", "description": ""}

        pages = [item("43.10", 1), item("43.00", 4), item("43.00", 3), item("43.9", 1)]
        last_of_4300 = render_item(pages[1], pages)
        self.assertIn('href="../3/"', last_of_4300, "previous stays in the version")
        self.assertIn('href="../../v43.9/1/" title="v43.9 #1"', last_of_4300, "next goes on to the next version (43.9 < 43.10)")
        first_of_4310 = render_item(pages[0], pages)
        self.assertIn('href="../../v43.9/1/" title="v43.9 #1" aria-label="이전', first_of_4310)
        self.assertIn('<span class="pager-btn" aria-disabled="true">다음 →</span>', first_of_4310, "newest page has no next")


class VersionPickerTests(unittest.TestCase):
    def test_versions_grouped_by_major_and_sorted_by_number(self):
        from scripts.site import _render_versions

        def item(version, page, day):
            return {"guid": f"{version}-{page}", "title": f"v{version} #{page}", "version": version,
                    "page": page, "published": f"2026-11-{day:02d}T00:00:00Z", "description": ""}

        older = [item("43.10", 2, 20), item("43.10", 1, 18), item("43.9", 1, 15), item("42.40", 1, 10)]
        out = _render_versions(older)
        self.assertIn('data-versions="43.10"', out, "the newest older item's version is picked first")
        self.assertLess(out.index("<h3>v43</h3>"), out.index("<h3>v42</h3>"), "newest major group first")
        self.assertIn('<details class="vpick"><summary>버전 선택<span class="vcurrent">v43.10</span>', out,
                      "the whole picker folds, folded at first, and names the picked version")
        self.assertIn('<small class="vcount">업데이트 2개</small>', out, "header counts only the picked version")
        self.assertLess(out.index('data-version="43.9"'), out.index('data-version="43.10"'), "43.9 sorts before 43.10")
        self.assertIn('<span>v43.10<small>2</small></span>', out, "chip shows how many updates the version has")
        self.assertEqual(out.count('class="update-card"'), 4)


class CardRowTests(unittest.TestCase):
    def test_row_rarities_notes_and_percent(self):
        from scripts.site import _card, _percent_change
        html = _card({"name": "새총", "icon": None, "rarities": ["Rare", "Uncommon"], "changes": [
            {"label": "상자 등장 확률", "rarities": ["Epic", "Uncommon"], "before": "7.7–13.4%", "after": "6–10.3%",
             "effect": "down", "note": "배틀로얄 · 랭크"}]})
        self.assertLess(html.index(">고급<"), html.index(">영웅<"), "row rarities in tier order")
        self.assertIn('<span class="note">배틀로얄 · 랭크</span>', html)
        self.assertNotIn('class="delta', html, "no percentage for ranges")
        self.assertEqual(_percent_change("0.7초", "1초"), "+43%")
        self.assertEqual(_percent_change("0.25%", "0.6%"), "+140%")
        self.assertEqual(_percent_change("3.52", "3.19"), "−9%")

    def test_text_rows_skip_tiers_already_on_the_card(self):
        from scripts.site import _card
        all5 = ["Common", "Uncommon", "Rare", "Epic", "Legendary"]
        html = _card({"name": "자동 산탄총", "icon": None, "rarities": all5,
                      "changes": [{"text": "전리품에서 제외", "rarities": all5, "effect": "down"}]})
        self.assertNotIn("tier sm", html)
        self.assertIn('<span class="label down">전리품에서 제외</span>', html)
        self.assertNotIn("감소", html, "no up/down tag next to loot rows")
        partial = _card({"name": "총", "icon": None, "rarities": ["Rare", "Epic"],
                         "changes": [{"text": "랭크에서 제외", "rarities": ["Epic"]}, {"text": "추가", "rarities": ["Rare"]}]})
        self.assertEqual(partial.count("tier sm"), 2, "rows naming only some tiers keep their chips")

    def test_split_text_rows_are_merged(self):
        from scripts.site import _card
        html = _card({"name": "도금 드라군 산탄총", "icon": None, "rarities": ["Uncommon", "Rare", "Epic", "Legendary"],
                      "changes": [{"text": "전리품에 추가", "rarities": ["Uncommon", "Rare", "Legendary"], "effect": "up"},
                                  {"text": "전리품에 추가", "rarities": ["Epic"], "effect": "up"}]})
        self.assertEqual(html.count("전리품에 추가"), 1)
        self.assertNotIn("tier sm", html, "merged row covers the card's tiers")
        kept = _card({"name": "총", "icon": None, "rarities": ["Rare", "Epic"],
                      "changes": [{"text": "전리품에 추가", "rarities": ["Rare"], "effect": "up"},
                                  {"text": "전리품에 추가", "rarities": ["Epic"], "effect": "up", "note": "배틀로얄 · 랭크"}]})
        self.assertEqual(kept.count("전리품에 추가"), 2, "different modes stay separate")

    def test_backfill_has_every_listed_rarity(self):
        backfill = json.loads((Path(__file__).resolve().parents[1] / "data" / "backfill.json").read_text(encoding="utf-8"))
        page4 = next(e for e in backfill if e["page"] == 4)
        sling = next(c for g in page4["detail"]["groups"] for c in g["cards"] if c["name"] == "우솝의 새총")
        damage = {tuple(c["rarities"]): (c["before"], c["after"]) for c in sling["changes"] if c.get("label") == "피해량"}
        self.assertEqual(damage, {("Uncommon",): ("75", "68"), ("Rare",): ("78", "72"),
                                  ("Epic",): ("82", "76"), ("Legendary",): ("86", "79")})


class StateMigrationTests(unittest.TestCase):
    def test_old_schema_drops_auto_entries_and_resets_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            path.write_text(json.dumps({
                "schema_version": 2,
                "weapons": {"x": {}},
                "items": [{"guid": "fnapi-1", "published": "2026-11-27T00:00:00Z"}, {"guid": "fortnitegg-1", "published": "2026-11-22T00:00:00Z"}],
            }), encoding="utf-8")
            with mock.patch.object(bf, "STATE_PATH", path):
                state = bf.load_state()
        self.assertEqual([i["guid"] for i in state["items"]], ["fortnitegg-1"])
        self.assertEqual(state["loot"], {})
        self.assertEqual(state["weapons"], {})


def _fstring(text: str) -> bytes:
    if text.isascii():
        raw = text.encode() + b"\x00"
        return struct.pack("<i", len(raw)) + raw
    raw = text.encode("utf-16-le") + b"\x00\x00"
    return struct.pack("<i", -(len(raw) // 2)) + raw


def make_locres_v3(entries: dict[tuple[str, str], str]) -> bytes:
    strings = list(dict.fromkeys(entries.values()))
    namespaces: dict[str, list[tuple[str, str]]] = {}
    for (ns, key), value in entries.items():
        namespaces.setdefault(ns, []).append((key, value))
    body = struct.pack("<I", len(entries)) + struct.pack("<I", len(namespaces))
    for ns, keys in namespaces.items():
        body += struct.pack("<I", 0) + _fstring(ns) + struct.pack("<I", len(keys))
        for key, value in keys:
            body += struct.pack("<I", 0) + _fstring(key) + struct.pack("<I", 0) + struct.pack("<i", strings.index(value))
    header_len = 16 + 1 + 8
    offset = header_len + len(body)
    table = struct.pack("<i", len(strings)) + b"".join(_fstring(s) + struct.pack("<i", 1) for s in strings)
    return LOCRES_MAGIC + bytes([3]) + struct.pack("<q", offset) + body + table


class LocresTests(unittest.TestCase):
    def test_parse_v3_locres(self):
        data = make_locres_v3({("", "7511E9AE"): "원거리 돌격소총", ("Fort", "K2"): "Plain"})
        self.assertEqual(parse_locres(data), {("", "7511E9AE"): "원거리 돌격소총", ("Fort", "K2"): "Plain"})


class ResolverApi:
    def __init__(self):
        self.calls = []

    def data(self, endpoint, **params):
        self.calls.append(endpoint)
        return {"path": "P"}

    def json(self, endpoint, **params):
        self.calls.append(endpoint)
        return [{"Properties": {"ItemName": {"Namespace": "", "Key": "K1", "SourceString": "Flapjack Rifle"}}}]


class ResolverTests(unittest.TestCase):
    def test_cache_sibling_and_lookup(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "ko_names.json"
            cache.write_text(json.dumps({"WID_F_C": {"en": "Flapjack Rifle", "ko": "플랩잭 소총", "checked": "b1"}}), encoding="utf-8")
            api = ResolverApi()
            loads = []
            resolver = KoNameResolver(api, cache, Path(tmp), "b2", table_loader=lambda: loads.append(1) or {("", "K1"): "해머 돌격소총"})
            names = resolver.resolve({
                "WID_F_C": {"name": "Flapjack Rifle"},
                "WID_F_R": {"name": "Flapjack Rifle"},
                "WID_H_C": {"name": "Hammer Assault Rifle", "path": "P"},
            })
            resolver.save()
            saved = json.loads(cache.read_text(encoding="utf-8"))
        self.assertEqual(names, {"WID_F_C": "플랩잭 소총", "WID_F_R": "플랩잭 소총", "WID_H_C": "해머 돌격소총"})
        self.assertEqual(loads, [1], "the locres table is loaded once, only for the unknown name")
        self.assertEqual(saved["WID_H_C"]["checked"], "b2")


if __name__ == "__main__":
    unittest.main()
