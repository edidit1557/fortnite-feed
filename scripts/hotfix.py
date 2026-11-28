"""Parse Epic cloudstorage hotfix lines and apply them to DataTable rows.

Hotfixes in DefaultGame.ini look like::

    +DataTable=/DelilahLoot/DataTables/DelilahLootPackageData_Client;RowUpdate;LIST_X_03;Weight;1.200000
    +DataTable=/Game/Athena/Playlists/...;AddRow;"{\\"Name\\":\\"PKG_X_12\\",...}"
    +DataTable=/DelilahLoot/DataTables/DelilahLootWumbaData;TableUpdate;"[{...}, ...]"

Vaulting an item is usually a ``RowUpdate`` that sets ``Weight`` to 0, and new
items are usually a ``RowUpdate`` of ``ItemDefinition`` and ``Weight``.
"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class HotfixOp:
    kind: str  # "DataTable" or "CurveTable"
    table: str  # game path, e.g. /DelilahLoot/DataTables/DelilahLootPackageData_Client
    op: str  # RowUpdate, AddRow, TableUpdate, ...
    row: str | None = None
    field: str | None = None
    value: str | None = None
    payload: str | None = None


def parse_hotfixes(text: str) -> list[HotfixOp]:
    ops: list[HotfixOp] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith(("+DataTable=", "+CurveTable=")):
            continue
        kind, _, rest = line[1:].partition("=")
        parts = rest.split(";", 2)
        if len(parts) < 3:
            continue
        table, op, tail = parts
        if op == "RowUpdate":
            pieces = tail.split(";", 2)
            if len(pieces) != 3:
                continue
            ops.append(HotfixOp(kind, table, op, row=pieces[0], field=pieces[1], value=pieces[2]))
        else:
            ops.append(HotfixOp(kind, table, op, payload=tail))
    return ops


def _decode_payload(payload: str) -> Any:
    text = payload.strip()
    if text.startswith('"'):
        try:
            text = json.loads(text)
        except ValueError:
            text = text.strip('"').replace('\\"', '"')
    return json.loads(text)


def parse_value(value: str) -> Any:
    try:
        return float(value)
    except ValueError:
        return value


def table_ops(ops: list[HotfixOp], table: str) -> list[HotfixOp]:
    key = table.lower()
    return [op for op in ops if op.kind == "DataTable" and op.table.lower() == key]


def apply_datatable_hotfixes(rows: dict[str, dict[str, Any]], ops: list[HotfixOp]) -> tuple[dict[str, dict[str, Any]], dict[str, set[str]]]:
    """Return (patched rows, {row: fields touched by hotfix}). ``rows`` is not modified."""
    patched = copy.deepcopy(rows)
    touched: dict[str, set[str]] = {}
    for op in ops:
        if op.op == "RowUpdate" and op.row and op.field:
            row = patched.setdefault(op.row, {})
            if op.field == "ItemDefinition":
                row["ItemDefinition"] = {"AssetPathName": op.value or "", "SubPathString": ""}
            else:
                row[op.field] = parse_value(op.value or "")
            touched.setdefault(op.row, set()).add(op.field)
        elif op.op in ("AddRow", "TableUpdate") and op.payload:
            try:
                decoded = _decode_payload(op.payload)
            except ValueError:
                continue
            for entry in decoded if isinstance(decoded, list) else [decoded]:
                if isinstance(entry, dict) and entry.get("Name"):
                    name = str(entry["Name"])
                    patched[name] = {k: v for k, v in entry.items() if k != "Name"}
                    touched.setdefault(name, set()).update(patched[name])
    return patched, touched


def item_definition(row: dict[str, Any]) -> str:
    """Item id (e.g. WID_Shotgun_Swing_Athena_C) referenced by a loot package row."""
    ref = row.get("ItemDefinition")
    if isinstance(ref, dict):
        ref = ref.get("AssetPathName") or ref.get("ObjectPath") or ""
    if not isinstance(ref, str) or not ref or ref == "None":
        return ""
    return ref.rsplit(".", 1)[-1].rsplit("/", 1)[-1].strip("'\"")


def datatable_rows(asset_json: Any) -> dict[str, dict[str, Any]]:
    """Extract ``Rows`` from FN Api's /assets/json output for a DataTable."""
    exports = asset_json if isinstance(asset_json, list) else [asset_json]
    for export in exports:
        if isinstance(export, dict) and isinstance(export.get("Rows"), dict):
            return export["Rows"]
    raise ValueError("asset JSON contains no DataTable rows")
