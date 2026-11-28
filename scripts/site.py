"""Static Korean pages for feed items: /v<version>/<n>/ and a per-version list /v<version>/.

Pages are written next to feed.xml so GitHub Pages serves them. Output is deterministic
(no build timestamps), so unchanged items do not produce commits.
"""
from __future__ import annotations

import html
from datetime import datetime
from pathlib import Path
from typing import Any

RARITY_KO = {"Common": "일반", "Uncommon": "고급", "Rare": "희귀", "Epic": "영웅",
             "Legendary": "전설", "Mythic": "신화", "Exotic": "이색"}
RARITY_ORDER = list(RARITY_KO)
KIND_LABELS = {"loot": "전리품", "weight": "드롭 확률", "stats": "스탯", "other": "기타"}
EFFECT_LABELS = {"buff": "버프", "nerf": "너프", "up": "증가", "down": "감소"}
SOURCE_LABELS = {
    "auto": "게임 데이터 자동 감지",
    "fortnitegg": "Fortnite.GG 기록 (자동 추적 이전)",
}

CSS = """\
:root{color-scheme:dark;--bg:#101318;--panel:#151a21;--line:#2a313c;--text:#f2f4f8;--muted:#a8b0bd;--accent:#78b7ff;
--buff:#5fd38a;--nerf:#ff7a7a;--up:#7cc4ff;--down:#f0b061;
--r-common:#9aa3ad;--r-uncommon:#5dbb3a;--r-rare:#3b9cff;--r-epic:#b25df0;--r-legendary:#f0a33a;--r-mythic:#f2d04b;--r-exotic:#39d6e8}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:16px/1.65 system-ui,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;word-break:keep-all}
a{color:var(--accent)}
main{max-width:960px;margin:0 auto;padding:32px 16px 64px}
.crumbs{font-size:14px;color:var(--muted);margin-bottom:20px}
.crumbs a{text-decoration:none}
.eyebrow{display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:13px;color:var(--muted)}
.badge{border:1px solid var(--line);border-radius:999px;padding:2px 10px;background:var(--panel)}
h1{font-size:clamp(22px,4vw,30px);line-height:1.35;margin:10px 0 6px}
.date{color:var(--muted);font-size:14px}
.notes{margin:20px 0;padding:14px 16px;border-left:3px solid var(--accent);background:var(--panel);border-radius:0 8px 8px 0}
.notes p{margin:4px 0}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin:24px 0 8px}
.filters button{font:inherit;font-size:14px;color:var(--text);background:var(--panel);border:1px solid var(--line);border-radius:999px;padding:6px 14px;cursor:pointer}
.filters button[aria-pressed=true]{background:var(--accent);border-color:var(--accent);color:#0b1220;font-weight:600}
section{margin-top:28px}
section h2{font-size:18px;margin:0 0 12px;display:flex;gap:8px;align-items:baseline}
section h2 small{font-size:13px;color:var(--muted);font-weight:400}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,360px),1fr));gap:12px}
.card{display:flex;gap:14px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px;min-width:0}
.icon{flex:none;width:72px;height:72px;border-radius:10px;display:grid;place-items:center;
background:radial-gradient(circle at 50% 35%,color-mix(in srgb,var(--tier) 55%,transparent),color-mix(in srgb,var(--tier) 18%,#0c0f14) 75%);
border:1px solid color-mix(in srgb,var(--tier) 60%,transparent)}
.icon img{width:64px;height:64px;object-fit:contain}
.icon span{font-size:26px;color:var(--muted)}
.card h3{margin:0;font-size:16px;line-height:1.4;overflow-wrap:anywhere}
.tiers{display:flex;flex-wrap:wrap;gap:4px;margin:6px 0 8px}
.tier{font-size:12px;line-height:1;padding:4px 7px;border-radius:6px;color:#0b0e13;font-weight:600;background:var(--tier)}
.changes{list-style:none;margin:0;padding:0;font-size:14px}
.changes li{display:flex;flex-wrap:wrap;justify-content:space-between;gap:2px 10px;align-items:baseline;padding:4px 0;border-top:1px dashed var(--line)}
.changes li:first-child{border-top:0}
.changes .label{color:var(--muted);flex:1 1 5em}
.changes .value{font-variant-numeric:tabular-nums;white-space:nowrap;display:flex;gap:6px;align-items:baseline;margin-left:auto}
.changes .after{font-weight:700}
.tag{font-size:11px;line-height:1.4;padding:0 6px;border-radius:5px;border:1px solid currentColor;white-space:nowrap}
.buff{color:var(--buff)}.nerf{color:var(--nerf)}.up{color:var(--up)}.down{color:var(--down)}
.foot{margin-top:40px;padding-top:16px;border-top:1px solid var(--line);font-size:13px;color:var(--muted)}
.foot p{margin:6px 0}
.pager{display:flex;justify-content:space-between;gap:12px;margin-top:32px;font-size:14px}
.list{list-style:none;padding:0}
.list li{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0}
.list a{text-decoration:none;font-weight:600}
[hidden]{display:none!important}
"""

FILTER_JS = """\
document.querySelectorAll('.filters button').forEach(function (button) {
  button.addEventListener('click', function () {
    var kind = button.dataset.kind;
    document.querySelectorAll('.filters button').forEach(function (b) { b.setAttribute('aria-pressed', String(b === button)); });
    document.querySelectorAll('section[data-kind]').forEach(function (s) { s.hidden = kind !== 'all' && s.dataset.kind !== kind; });
  });
});
"""

e = html.escape


def _date_ko(value: str) -> str:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return f"{moment.year}년 {moment.month}월 {moment.day}일"


def _tier_var(rarity: str | None) -> str:
    return f"var(--r-{rarity.lower()})" if rarity in RARITY_KO else "var(--line)"


def _card(card: dict[str, Any]) -> str:
    rarities = sorted(card.get("rarities") or [], key=lambda r: RARITY_ORDER.index(r) if r in RARITY_ORDER else 99)
    top = rarities[-1] if rarities else None
    icon = (f'<img src="{e(card["icon"])}" alt="" loading="lazy" referrerpolicy="no-referrer">'
            if card.get("icon") else "<span>?</span>")
    tiers = "".join(f'<span class="tier" style="--tier:{_tier_var(r)}">{e(RARITY_KO.get(r, r))}</span>' for r in rarities)
    changes = []
    for change in card.get("changes") or []:
        effect = change.get("effect")
        tag = f'<span class="tag {e(effect)}">{e(EFFECT_LABELS[effect])}</span>' if effect in EFFECT_LABELS else ""
        if change.get("label") and change.get("before") is not None:
            changes.append(
                f'<li><span class="label">{e(change["label"])}</span>'
                f'<span class="value"><span>{e(str(change["before"]))} → '
                f'<span class="after {e(effect or "")}">{e(str(change["after"]))}</span></span>{tag}</span></li>')
        else:
            text = change.get("text") or change.get("label") or ""
            changes.append(f'<li><span class="label {e(effect or "")}">{e(text)}</span><span class="value">{tag}</span></li>')
    return (f'<article class="card"><div class="icon" style="--tier:{_tier_var(top)}">{icon}</div>'
            f'<div><h3>{e(card.get("name") or "")}</h3>'
            f'{f"<div class=tiers>{tiers}</div>" if tiers else ""}'
            f'<ul class="changes">{"".join(changes)}</ul></div></article>')


def _page(title: str, body: str, depth: int) -> str:
    up = "../" * depth
    return (
        "<!doctype html>\n<html lang=\"ko\">\n<head>\n<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<title>{e(title)}</title>\n"
        f"<link rel=\"stylesheet\" href=\"{up}assets/site.css\">\n"
        f"<link rel=\"alternate\" type=\"application/rss+xml\" title=\"포트나이트 배틀로얄 게임플레이 업데이트\" href=\"{up}feed.xml\">\n"
        f"</head>\n<body>\n<main>\n{body}\n</main>\n<script src=\"{up}assets/site.js\"></script>\n</body>\n</html>\n"
    )


def render_item(item: dict[str, Any], siblings: list[dict[str, Any]]) -> str:
    detail = item.get("detail") or {}
    version, page = item["version"], int(item["page"])
    groups = [g for g in detail.get("groups") or [] if g.get("cards")]
    kinds = [k for k in KIND_LABELS if any(g.get("kind", "other") == k for g in groups)]

    parts = [
        f'<nav class="crumbs"><a href="../../">← 전체 업데이트</a> · <a href="../">v{e(version)} 목록</a></nav>',
        '<div class="eyebrow">'
        f'<span class="badge">v{e(version)} · {page}번째</span>'
        f'<span class="badge">{e(SOURCE_LABELS.get(detail.get("source"), "게임 데이터"))}</span></div>',
        f"<h1>{e(item['title'])}</h1>",
        f'<div class="date">{_date_ko(item["published"])}</div>',
    ]
    if detail.get("notes"):
        parts.append('<div class="notes">' + "".join(f"<p>{e(n)}</p>" for n in detail["notes"]) + "</div>")
    if len(kinds) > 1:
        buttons = ['<button type="button" data-kind="all" aria-pressed="true">전체</button>']
        buttons += [f'<button type="button" data-kind="{k}" aria-pressed="false">{KIND_LABELS[k]}</button>' for k in kinds]
        parts.append('<div class="filters" role="group" aria-label="변경 종류">' + "".join(buttons) + "</div>")
    if groups:
        for group in groups:
            cards = "".join(_card(c) for c in group["cards"])
            parts.append(
                f'<section data-kind="{e(group.get("kind", "other"))}"><h2>{e(group.get("title", ""))}'
                f' <small>{len(group["cards"])}종</small></h2><div class="grid">{cards}</div></section>')
    else:  # an item without structured detail: show its text
        parts.append(f'<div class="notes"><p style="white-space:pre-line">{e(item.get("description", ""))}</p></div>')

    ordered = sorted(siblings, key=lambda i: int(i["page"]))
    index = next((n for n, s in enumerate(ordered) if int(s["page"]) == page), None)
    prev_link = next_link = "<span></span>"
    if index is not None and index > 0:
        p = ordered[index - 1]
        prev_link = f'<a href="../{int(p["page"])}/">← 이전: {e(p["title"])}</a>'
    if index is not None and index + 1 < len(ordered):
        n = ordered[index + 1]
        next_link = f'<a href="../{int(n["page"])}/">다음: {e(n["title"])} →</a>'
    parts.append(f'<nav class="pager">{prev_link}{next_link}</nav>')

    foot = [f"<p>{e(n)}</p>" for n in detail.get("footnotes") or []]
    if detail.get("source") == "fortnitegg":
        foot.append('<p>출처: <a href="https://fortnite.gg/weapons/changes">Fortnite.GG 무기 변경 기록</a>(독립 커뮤니티 트래커)을 '
                    "한국어로 요약했습니다. 이 피드가 자동 추적을 시작하기 전의 기록입니다.</p>")
    else:
        foot.append('<p>출처: <a href="https://fn-api.cc/docs">FN Api</a>가 공개하는 포트나이트 게임 파일과 Epic 핫픽스 설정을 '
                    "이전 상태와 비교해 자동으로 만든 내용입니다. 무기 이름은 게임의 공식 한국어 번역입니다.</p>")
    foot.append("<p>Epic Games와 관련이 없는 비공식 프로젝트이며, 공식 패치 노트가 아닙니다. 무기 이미지는 FN Api가 게임 파일에서 추출해 제공하는 것입니다.</p>")
    parts.append('<footer class="foot">' + "".join(foot) + "</footer>")
    return _page(item["title"], "\n".join(parts), depth=2)


def render_version(version: str, items: list[dict[str, Any]]) -> str:
    rows = "".join(
        f'<li><a href="{int(i["page"])}/">{int(i["page"])}. {e(i["title"])}</a>'
        f'<div class="date">{_date_ko(i["published"])}</div></li>'
        for i in sorted(items, key=lambda i: int(i["page"])))
    body = (f'<nav class="crumbs"><a href="../">← 전체 업데이트</a></nav>'
            f"<h1>포트나이트 v{e(version)} 변경 사항</h1><ul class=\"list\">{rows}</ul>")
    return _page(f"포트나이트 v{version} 변경 사항", body, depth=1)


def _write_if_changed(path: Path, text: str) -> None:
    if not path.exists() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def write_site(root: Path, items: list[dict[str, Any]], base_url: str = "") -> int:
    """Write assets, one page per item with a version and page number, and version lists.

    Pages of items that rolled off the feed are left in place so their links keep working.
    """
    _write_if_changed(root / "assets" / "site.css", CSS)
    _write_if_changed(root / "assets" / "site.js", FILTER_JS)
    paged = [i for i in items if i.get("version") and i.get("page")]
    by_version: dict[str, list[dict[str, Any]]] = {}
    for item in paged:
        by_version.setdefault(str(item["version"]), []).append(item)
    for version, version_items in by_version.items():
        for item in version_items:
            _write_if_changed(root / f"v{version}" / str(int(item["page"])) / "index.html", render_item(item, version_items))
        _write_if_changed(root / f"v{version}" / "index.html", render_version(version, version_items))
    return len(paged)
