"""Korean item names from Fortnite's own localization files (via FN Api).

Fortnite ships its translations as Unreal ``.locres`` files inside the game
paks, and FN Api serves them through ``/v1/assets/raw``. An item's display
name is an FText whose (Namespace, Key) points into those files, so the
official Korean name is found by:

1. downloading every ``FortniteGame/**/ko/*.locres`` for the current build
   (about 1,000 files / 45 MB, only when a name is missing from the cache),
2. parsing them into a {(namespace, key): text} table,
3. reading the item asset's ``ItemName`` (Namespace, Key) and looking it up.

Resolved names are cached in ``data/ko_names.json`` so later runs need no
downloads. Probe usage::

    python -m scripts.ko_names WID_Assault_CoreAR_Athena_C "Flapjack Rifle"
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import struct
import sys
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

from scripts.fnapi import FnApi

log = logging.getLogger(__name__)

LOCRES_MAGIC = bytes.fromhex("0E147475674A03FC4A15909DC3377F1B")
SUPPORTED_LOCRES_VERSION = 3  # Optimized_CityHash64_UTF16 (UE 4.24+ and UE5)

LocTable = dict[tuple[str, str], str]


# --------------------------------------------------------------------------- #
# .locres parsing
# --------------------------------------------------------------------------- #
class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def _unpack(self, fmt: str) -> Any:
        value = struct.unpack_from(fmt, self.data, self.pos)[0]
        self.pos += struct.calcsize(fmt)
        return value

    def u8(self) -> int:
        return self._unpack("<B")

    def i32(self) -> int:
        return self._unpack("<i")

    def u32(self) -> int:
        return self._unpack("<I")

    def i64(self) -> int:
        return self._unpack("<q")

    def fstring(self) -> str:
        length = self.i32()
        if length == 0:
            return ""
        if length < 0:  # UTF-16LE, length counts characters incl. terminator
            size = -length * 2
            text = self.data[self.pos : self.pos + size].decode("utf-16-le", errors="replace")
        else:  # ANSI/UTF-8, length counts bytes incl. terminator
            size = length
            text = self.data[self.pos : self.pos + size].decode("utf-8", errors="replace")
        self.pos += size
        return text[:-1] if text.endswith("\x00") else text


def parse_locres(data: bytes) -> LocTable:
    """Parse an Unreal .locres file into {(namespace, key): localized text}."""
    r = _Reader(data)
    version = 0
    if data[:16] == LOCRES_MAGIC:
        r.pos = 16
        version = r.u8()
        if version > SUPPORTED_LOCRES_VERSION:
            raise ValueError(f"unsupported locres version {version}")

    strings: list[str] | None = None
    if version >= 1:
        strings_offset = r.i64()
        if strings_offset != -1:
            resume = r.pos
            r.pos = strings_offset
            strings = []
            for _ in range(r.i32()):
                strings.append(r.fstring())
                if version >= 2:
                    r.i32()  # reference count
            r.pos = resume

    if version >= 2:
        r.u32()  # total entry count

    table: LocTable = {}
    for _ in range(r.u32()):
        if version >= 2:
            r.u32()  # namespace hash
        namespace = r.fstring()
        for _ in range(r.u32()):
            if version >= 2:
                r.u32()  # key hash
            key = r.fstring()
            r.u32()  # source string hash
            if version >= 1:
                index = r.i32()
                text = strings[index] if strings is not None and 0 <= index < len(strings) else ""
            else:
                text = r.fstring()
            table[(namespace, key)] = text
    return table


# --------------------------------------------------------------------------- #
# Localization table for one build
# --------------------------------------------------------------------------- #
def list_locres_paths(api: FnApi, lang: str = "ko") -> list[str]:
    text = api.get(
        "assets/paths", prefix="FortniteGame", q=f"/{lang}/", extension="locres", limit=0, format="text"
    ).text
    return sorted({line.strip() for line in text.splitlines() if line.strip().endswith(".locres")})


def safe_dir_name(build: str) -> str:
    return "".join(c if c.isalnum() or c in "-._" else "_" for c in build)


def load_loc_table(api: FnApi, cache_dir: Path, build: str, lang: str = "ko") -> LocTable:
    """Download (once per build, older builds are pruned) and merge every locres for ``lang``."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    build_dir = cache_dir / safe_dir_name(build)
    for old in cache_dir.iterdir():
        if old.is_dir() and old != build_dir:
            shutil.rmtree(old, ignore_errors=True)
    lang_dir = build_dir / lang
    lang_dir.mkdir(parents=True, exist_ok=True)

    paths = list_locres_paths(api, lang)
    log.info("Loading %d %s locres files for %s", len(paths), lang, build)
    table: LocTable = {}
    downloaded = 0
    for path in paths:
        local = lang_dir / path.replace("/", "__")
        if not local.exists():
            local.write_bytes(api.get("assets/raw", path=path).content)
            downloaded += 1
            if downloaded % 100 == 0:
                log.info("  downloaded %d locres files", downloaded)
        try:
            table.update(parse_locres(local.read_bytes()))
        except Exception as exc:  # one bad file should not sink the table
            log.warning("Could not parse %s: %s", path, exc)
    log.info("  %d new downloads, %d %s strings", downloaded, len(table), lang)
    return table


# --------------------------------------------------------------------------- #
# Item name lookup with a persistent cache
# --------------------------------------------------------------------------- #
def find_ftext(node: Any, prop: str) -> dict | None:
    if isinstance(node, dict):
        value = node.get(prop)
        if isinstance(value, dict) and "Key" in value:
            return value
        for child in node.values():
            found = find_ftext(child, prop)
            if found:
                return found
    elif isinstance(node, list):
        for child in node:
            found = find_ftext(child, prop)
            if found:
                return found
    return None


class KoNameResolver:
    """Resolve and cache official localized item names.

    Cache format (``data/ko_names.json``)::

        {"WID_...": {"en": "Ranger Assault Rifle", "ko": "원거리 돌격소총", "checked": "<build>"}}

    ``ko`` is null when the build had no translation; it is retried when the build changes.
    """

    def __init__(
        self,
        api: FnApi,
        cache_path: Path,
        locres_dir: Path,
        build: str,
        lang: str = "ko",
        table_loader: Callable[[], LocTable] | None = None,
    ) -> None:
        self.api = api
        self.cache_path = cache_path
        self.locres_dir = locres_dir
        self.build = build
        self.lang = lang
        self._table: LocTable | None = None
        self._table_loader = table_loader or (lambda: load_loc_table(api, locres_dir, build, lang))
        try:
            self.cache: dict[str, dict[str, Any]] = json.loads(cache_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.cache = {}
        self.dirty = False

    def cached(self, item_id: str) -> str | None:
        entry = self.cache.get(item_id) or {}
        return entry.get(self.lang)

    def resolve(self, items: dict[str, dict[str, Any]]) -> dict[str, str | None]:
        """``items``: {item_id: {"name": english, "path": asset path or None}}."""
        out: dict[str, str | None] = {}
        for item_id, info in items.items():
            entry = self.cache.get(item_id)
            if entry and (entry.get(self.lang) or entry.get("checked") == self.build):
                out[item_id] = entry.get(self.lang)
                continue
            # Rarity variants share one display name; reuse a translation already found for it.
            sibling = self._by_english(info.get("name"))
            if sibling:
                self.cache[item_id] = {"en": info.get("name"), self.lang: sibling, "checked": self.build}
                self.dirty = True
                out[item_id] = sibling
                continue
            out[item_id] = self._lookup(item_id, info)
        return out

    def _by_english(self, english: str | None) -> str | None:
        if not english:
            return None
        for entry in self.cache.values():
            if entry.get("en") == english and entry.get(self.lang):
                return entry[self.lang]
        return None

    def _lookup(self, item_id: str, info: dict[str, Any]) -> str | None:
        text = None
        try:
            path = info.get("path")
            if not path:
                path = self.api.data(f"weapons/{quote(item_id, safe='')}")["path"]
            ref = find_ftext(self.api.json("assets/json", path=path), "ItemName")
            if ref and ref.get("Key"):
                if self._table is None:
                    self._table = self._table_loader()
                text = self._table.get((ref.get("Namespace") or "", ref["Key"])) or None
        except Exception as exc:
            log.warning("Korean name lookup failed for %s: %s", item_id, exc)
            return None  # do not cache transient failures
        self.cache[item_id] = {"en": info.get("name"), self.lang: text, "checked": self.build}
        self.dirty = True
        return text

    def save(self) -> None:
        if self.dirty:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            ordered = dict(sorted(self.cache.items()))
            self.cache_path.write_text(json.dumps(ordered, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.dirty = False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("items", nargs="+", help="weapon ids or exact display names")
    parser.add_argument("--cache", type=Path, default=Path(".cache/locres"), help="locres download cache")
    parser.add_argument("--names", type=Path, default=None, help="optional ko_names.json cache to read/update")
    parser.add_argument("--lang", default="ko")
    args = parser.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    api = FnApi()
    build = api.json("version")["gameVersion"]
    names_path = args.names or (args.cache / "probe_names.json")
    resolver = KoNameResolver(api, names_path, args.cache, build, args.lang)
    results = []
    for item in args.items:
        try:
            data = api.data(f"weapons/{quote(item, safe='')}")
        except Exception as exc:
            results.append({"query": item, "error": str(exc)})
            continue
        name = resolver.resolve({data["id"]: {"name": data["name"], "path": data.get("path")}})[data["id"]]
        results.append({"query": item, "id": data["id"], "en": data["name"], args.lang: name})
    resolver.save()
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all(r.get(args.lang) for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
