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

LOOT = "/DelilahLoot/DataTables/DelilahLootPackageData_Client"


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

    def json(self, endpoint, **params):
        return self.assets[params["path"]]


class SeasonLootTests(unittest.TestCase):
    def test_live_weights_include_hotfixes_and_skip_non_weapons(self):
        asset = [{"Rows": {
            "A": {"Weight": 1.0, "ItemDefinition": {"AssetPathName": "/a/WID_A.WID_A"}},
            "B": {"Weight": 2.0, "ItemDefinition": {"AssetPathName": "/a/WID_A.WID_A"}},
            "C": {"Weight": 1.0, "ItemDefinition": {"AssetPathName": "/a/Athena_Apple.Athena_Apple"}},
            "D": {"Weight": 1.0, "ItemDefinition": {"AssetPathName": "/a/WID_D.WID_D"}},
        }}]
        ops = parse_hotfixes(f"+DataTable={LOOT};RowUpdate;D;Weight;0")
        loot = bf.season_loot(FakeApi({LOOT: asset}), ops, [{"path": LOOT}])
        self.assertEqual(loot, {"WID_A": 3.0})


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

    def test_backfill_replaces_same_guid(self):
        merged = bf.merge_backfill(
            [{"guid": "g1", "title": "old"}, {"guid": "x", "title": "keep"}],
            [{"guid": "g1", "title": "new"}, {"guid": "g2", "title": "added"}],
        )
        self.assertEqual([m["title"] for m in merged], ["new", "keep", "added"])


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
