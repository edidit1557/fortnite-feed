"""Static Korean pages: the front page (newest item in full, older ones picked by version),
one page per feed item at /updates/v<version>/<n>/, and a per-version list at /updates/v<version>/.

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
# Only balance changes get a tag: whether a value moving up or down helps is not obvious
# from the numbers. Up/down (loot added, odds raised) still colour the text and values.
EFFECT_LABELS = {"buff": "버프", "nerf": "너프"}
SOURCE_LABELS = {
    "auto": "게임 데이터 자동 감지",
    "fortnitegg": "Fortnite.GG 기록 (자동 추적 이전)",
}

CSS = """\
/* Two subsets (KS X 1001 Hangul + site characters) of licensed AsiaSoft fonts:
   SiteFont (medium) for titles and tags, SiteBody (light) for running text.
   The weight range keeps browsers from faking bold on these single-weight faces. */
@font-face{font-family:"SiteFont";src:url("fonts/site-font.woff2") format("woff2");font-weight:100 900;font-style:normal;font-display:swap}
@font-face{font-family:"SiteBody";src:url("fonts/site-body.woff2") format("woff2");font-weight:100 900;font-style:normal;font-display:swap}
:root{color-scheme:dark;--bg:#101318;--panel:#151a21;--line:#2a313c;--text:#f2f4f8;--muted:#a8b0bd;--accent:#78b7ff;
--buff:#5fd38a;--nerf:#ff7a7a;--up:#7cc4ff;--down:#f0b061;
--r-common:#9aa3ad;--r-uncommon:#5dbb3a;--r-rare:#3b9cff;--r-epic:#b25df0;--r-legendary:#f0a33a;--r-mythic:#f2d04b;--r-exotic:#39d6e8}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--text);font:19px/1.65 "SiteBody","SiteFont",system-ui,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;word-break:keep-all}
a{color:var(--accent)}
main{max-width:960px;margin:0 auto;padding:32px 16px 64px}
.crumbs{font-size:17px;color:var(--muted);margin-bottom:20px}
.crumbs a{text-decoration:none}
.eyebrow{display:flex;flex-wrap:wrap;gap:8px;align-items:center;font-size:16px;color:var(--muted)}
.badge{border:1px solid var(--line);border-radius:999px;padding:2px 10px;background:var(--panel)}
h1{font-size:clamp(25px,4vw,33px);line-height:1.35;margin:10px 0 6px}
.date{color:var(--muted);font-size:17px}
.notes{margin:20px 0;padding:14px 16px;border-left:3px solid var(--accent);background:var(--panel);border-radius:0 8px 8px 0}
.notes p{margin:4px 0}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin:24px 0 8px}
.filters button{font:inherit;font-size:17px;color:var(--text);background:var(--panel);border:1px solid var(--line);border-radius:999px;padding:6px 14px;cursor:pointer}
.filters button[aria-pressed=true]{background:var(--accent);border-color:var(--accent);color:#0b1220;font-weight:600}
section{margin-top:28px}
section h2{font-size:21px;margin:0 0 12px;display:flex;gap:8px;align-items:baseline}
section h2 small{font-size:16px;color:var(--muted);font-weight:400}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,360px),1fr));gap:12px}
.card{display:flex;gap:14px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px;min-width:0}
.icon{flex:none;width:72px;height:72px;border-radius:10px;display:grid;place-items:center;
background:radial-gradient(circle at 50% 35%,color-mix(in srgb,var(--tier) 55%,transparent),color-mix(in srgb,var(--tier) 18%,#0c0f14) 75%);
border:1px solid color-mix(in srgb,var(--tier) 60%,transparent)}
.icon img{width:64px;height:64px;object-fit:contain}
.icon span{font-size:29px;color:var(--muted)}
.card>div:last-child{flex:1;min-width:0}
.card h3{margin:0;font-size:19px;line-height:1.4;overflow-wrap:anywhere}
.tiers{display:flex;flex-wrap:wrap;gap:4px;margin:6px 0 8px}
.tier{font-size:15px;line-height:1;padding:4px 7px;border-radius:6px;color:#0b0e13;font-weight:600;background:var(--tier)}
.changes{list-style:none;margin:0;padding:0;font-size:17px}
.changes li{display:flex;flex-wrap:wrap;justify-content:space-between;gap:2px 10px;align-items:baseline;padding:4px 0;border-top:1px dashed var(--line)}
.changes li:first-child{border-top:0}
.changes .label{color:var(--muted);flex:1 1 5em}
.changes .value{font-variant-numeric:tabular-nums;white-space:nowrap;display:flex;gap:6px;align-items:baseline;margin-left:auto}
.changes .after{font-weight:700}
.tag{font-size:14px;line-height:1.4;padding:0 6px;border-radius:5px;border:1px solid currentColor;white-space:nowrap}
.changes .lt{white-space:nowrap}
.tier.sm{font-size:14px;padding:2px 5px;margin-left:5px;vertical-align:1px}
.changes .label .tier.sm+.tier.sm{margin-left:3px}
.delta{font-size:15px;opacity:.85}
.changes .note{flex-basis:100%;font-size:15px;color:var(--muted);opacity:.8}
.buff{color:var(--buff)}.nerf{color:var(--nerf)}.up{color:var(--up)}.down{color:var(--down)}
.foot{margin-top:40px;padding-top:16px;border-top:1px solid var(--line);font-size:16px;color:var(--muted)}
.foot p{margin:6px 0}
.pager{display:flex;justify-content:space-between;gap:12px;margin-top:32px;font-size:17px}
.pager-btn{display:inline-flex;align-items:center;padding:8px 18px;border-radius:999px;border:1px solid var(--line);background:var(--panel);
color:var(--text);font-weight:600;text-decoration:none}
a.pager-btn:hover{border-color:var(--accent);color:var(--accent)}
a.pager-btn:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.pager-btn[aria-disabled=true]{opacity:.35}
.list{list-style:none;padding:0}
.list li{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin:10px 0}
.list a{text-decoration:none;font-weight:600}
.intro{color:var(--muted);margin:4px 0 28px}
.section-title{font-size:17px;letter-spacing:.04em;color:var(--muted);font-weight:600;margin:0 0 10px}
.home-latest{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:20px 18px 8px}
.home-latest .card{background:var(--bg)}
.latest-title a{color:inherit;text-decoration:none}
.latest-title a:hover{text-decoration:underline}
.more{margin:20px 0 12px;font-weight:600}
.versions{margin-top:36px}
.vpick{background:var(--panel);border:1px solid var(--line);border-radius:14px;padding:0 16px}
.vpick summary{list-style:none;cursor:pointer;display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;padding:12px 26px 12px 0;position:relative;font-size:17px;font-weight:700}
.vpick summary::-webkit-details-marker{display:none}
.vpick summary::after{content:"";position:absolute;right:4px;top:50%;width:8px;height:8px;margin-top:-6px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);transform:rotate(45deg);transition:transform .15s}
.vpick[open] summary::after{transform:rotate(-135deg);margin-top:-2px}
.vpick summary:hover::after{border-color:var(--text)}
.vpick summary:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:6px}
.vcurrent{font-size:15px;padding:2px 10px;border-radius:6px;background:var(--accent);color:#0b1220;transform:skewX(-10deg)}
.vpick summary small{font-size:15px;font-weight:400;color:var(--muted)}
.vgroups{display:grid;gap:14px;padding:4px 0 16px;border-top:1px solid var(--line);padding-top:14px}
.vgroup h3{margin:0 0 8px;font-size:15px;letter-spacing:.08em;color:var(--muted);font-weight:700}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chip{font:inherit;font-size:16px;font-weight:700;line-height:1.3;color:var(--text);background:#0c0f14;border:1px solid var(--line);border-radius:8px;
padding:5px 13px;cursor:pointer;transform:skewX(-10deg)}
.chip>span{display:inline-block;transform:skewX(10deg)}
.chip small{font-size:13px;font-weight:600;color:var(--muted);margin-left:6px}
.chip:hover{border-color:var(--accent)}
.chip[aria-pressed=true]{background:var(--accent);border-color:var(--accent);color:#0b1220}
.chip[aria-pressed=true] small{color:#0b1220;opacity:.7}
.chip:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.vlist{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,260px),1fr));gap:12px;margin-top:14px}
.update-card{display:flex;flex-direction:column;gap:8px;padding:14px;border-radius:12px;
background:var(--panel);border:1px solid var(--line);color:var(--text);text-decoration:none}
.update-card:hover{border-color:var(--accent)}
.update-card .badge{align-self:flex-start;font-size:15px;color:var(--muted)}
.update-card strong{font-size:18px;line-height:1.45;display:-webkit-box;-webkit-line-clamp:3;-webkit-box-orient:vertical;overflow:hidden}
.update-card .strip{display:flex;gap:6px;margin-top:auto}
.update-card .strip img{width:40px;height:40px;object-fit:contain;border-radius:8px;background:#0c0f14;border:1px solid var(--line)}
.vlink{display:inline-block;margin-top:14px;font-size:17px;font-weight:600}
h1,h2,h3,.badge,.tag,.tier,.vcurrent,.chip,.filters button,.vpick summary,.section-title,.more,.list a,.vlink,.update-card strong,.changes .after{font-family:"SiteFont","SiteBody",system-ui,"Apple SD Gothic Neo","Malgun Gothic",sans-serif}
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
// Front page: show the updates of one version at a time. Without script every card stays visible.
document.querySelectorAll('[data-versions]').forEach(function (wrap) {
  var chips = wrap.querySelectorAll('.chip');
  var cards = wrap.querySelectorAll('.vlist [data-version]');
  var link = wrap.querySelector('.vlink');
  var current = wrap.querySelector('.vcurrent');
  var count = wrap.querySelector('.vcount');
  function pick(version) {
    if (current) { current.textContent = 'v' + version; }
    chips.forEach(function (c) {
      if (c.dataset.version === version && count) { count.textContent = '업데이트 ' + c.dataset.count + '개'; }
    });
    chips.forEach(function (c) { c.setAttribute('aria-pressed', String(c.dataset.version === version)); });
    cards.forEach(function (c) { c.hidden = c.dataset.version !== version; });
    if (link) {
      link.href = link.dataset.base + 'v' + version + '/';
      link.textContent = 'v' + version + ' 전체 목록 →';
      link.hidden = false;
    }
  }
  chips.forEach(function (c) { c.addEventListener('click', function () { pick(c.dataset.version); }); });
  pick(wrap.dataset.versions);
});
"""

e = html.escape


def _date_ko(value: str) -> str:
    moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return f"{moment.year}년 {moment.month}월 {moment.day}일"


def _tier_var(rarity: str | None) -> str:
    return f"var(--r-{rarity.lower()})" if rarity in RARITY_KO else "var(--line)"


def _sorted_rarities(rarities: list[str]) -> list[str]:
    return sorted(rarities, key=lambda r: RARITY_ORDER.index(r) if r in RARITY_ORDER else 99)


def _percent_change(before: Any, after: Any) -> str:
    """'-8%' for plain numbers (units like 초/% allowed); '' for ranges or text."""
    def number(value: Any) -> float | None:
        text = str(value).strip().rstrip("%").removesuffix("초").strip()
        try:
            return float(text)
        except ValueError:
            return None
    old, new = number(before), number(after)
    if old is None or new is None or old == 0 or old == new:
        return ""
    return f"{(new - old) / abs(old) * 100:+.0f}%".replace("-", "−")


def _merge_text_rows(changes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Join text rows that say the same thing for different tiers.

    Sources split e.g. "added Uncommon/Rare/Legendary to BR + Blitz" and "added Epic to
    BR + Reload + Blitz"; once only Battle Royale is kept both read "전리품에 추가"."""
    merged: list[dict[str, Any]] = []
    index: dict[tuple, dict[str, Any]] = {}
    for change in changes:
        if change.get("label") and change.get("before") is not None:
            merged.append(change)
            continue
        key = (change.get("text") or change.get("label"), change.get("note"), change.get("effect"))
        if key in index:
            row = index[key]
            row["rarities"] = _sorted_rarities(sorted(set(row.get("rarities") or []) | set(change.get("rarities") or [])))
            continue
        row = dict(change)
        index[key] = row
        merged.append(row)
    return merged


def _card(card: dict[str, Any]) -> str:
    rarities = _sorted_rarities(card.get("rarities") or [])
    top = rarities[-1] if rarities else None
    icon = (f'<img src="{e(card["icon"])}" alt="" loading="lazy" referrerpolicy="no-referrer">'
            if card.get("icon") else "<span>?</span>")
    tiers = "".join(f'<span class="tier" style="--tier:{_tier_var(r)}">{e(RARITY_KO.get(r, r))}</span>' for r in rarities)
    changes = []
    for change in _merge_text_rows(card.get("changes") or []):
        effect = change.get("effect")
        tag = f'<span class="tag {e(effect)}">{e(EFFECT_LABELS[effect])}</span>' if effect in EFFECT_LABELS else ""
        row_tiers = "".join(
            f'<span class="tier sm" style="--tier:{_tier_var(r)}">{e(RARITY_KO.get(r, r))}</span>'
            for r in _sorted_rarities(change.get("rarities") or []))
        note = f'<span class="note">{e(change["note"])}</span>' if change.get("note") else ""
        if change.get("label") and change.get("before") is not None:
            delta = _percent_change(change["before"], change["after"])
            delta_html = f'<span class="delta {e(effect or "")}">{delta}</span>' if delta else ""
            changes.append(
                f'<li><span class="label"><span class="lt">{e(change["label"])}</span>{row_tiers}</span>'
                f'<span class="value"><span>{e(str(change["before"]))} → '
                f'<span class="after {e(effect or "")}">{e(str(change["after"]))}</span></span>{delta_html}{tag}</span>{note}</li>')
        else:
            text = change.get("text") or change.get("label") or ""
            if set(change.get("rarities") or []) == set(rarities):
                row_tiers = ""  # same tiers as the card header; repeating them only crowds the row
            changes.append(f'<li><span class="label {e(effect or "")}">{e(text)}{row_tiers}</span>'
                           f'<span class="value">{tag}</span>{note}</li>')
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
        f"<link rel=\"icon\" type=\"image/png\" sizes=\"32x32\" href=\"{up}assets/favicon-32.png\">\n"
        f"<link rel=\"icon\" type=\"image/png\" sizes=\"192x192\" href=\"{up}assets/favicon-192.png\">\n"
        f"<link rel=\"apple-touch-icon\" href=\"{up}assets/apple-touch-icon.png\">\n"
        f"<link rel=\"alternate\" type=\"application/rss+xml\" title=\"포트나이트 패치 피드\" href=\"{up}feed.xml\">\n"
        f"</head>\n<body>\n<main>\n{body}\n</main>\n<script src=\"{up}assets/site.js\"></script>\n</body>\n</html>\n"
    )


def _item_content(item: dict[str, Any], title_html: str) -> list[str]:
    """Badges, title, date, notes, filters and weapon-card sections of one item."""
    detail = item.get("detail") or {}
    groups = [g for g in detail.get("groups") or [] if g.get("cards")]
    kinds = [k for k in KIND_LABELS if any(g.get("kind", "other") == k for g in groups)]
    badges = []
    if item.get("version") and item.get("page"):
        badges.append(f'<span class="badge">v{e(str(item["version"]))} · {int(item["page"])}번째</span>')
    badges.append(f'<span class="badge">{e(SOURCE_LABELS.get(detail.get("source"), "게임 데이터"))}</span>')
    parts = [
        '<div class="eyebrow">' + "".join(badges) + "</div>",
        title_html,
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
    return parts


def _source_footer(detail: dict[str, Any]) -> str:
    foot = [f"<p>{e(n)}</p>" for n in detail.get("footnotes") or []]
    if detail.get("source") == "fortnitegg":
        foot.append('<p>출처: <a href="https://fortnite.gg/weapons/changes">Fortnite.GG 무기 변경 기록</a>(독립 커뮤니티 트래커)을 '
                    "한국어로 요약했습니다. 이 피드가 자동 추적을 시작하기 전의 기록입니다.</p>")
    else:
        foot.append('<p>출처: <a href="https://fn-api.cc/docs">FN Api</a>가 공개하는 포트나이트 게임 파일과 Epic 핫픽스 설정을 '
                    "이전 상태와 비교해 자동으로 만든 내용입니다. 무기 이름은 게임의 공식 한국어 번역입니다.</p>")
    foot.append("<p>Epic Games와 관련이 없는 비공식 프로젝트이며, 공식 패치 노트가 아닙니다. 무기 이미지는 FN Api가 게임 파일에서 추출해 제공하는 것입니다.</p>")
    return '<footer class="foot">' + "".join(foot) + "</footer>"


def _page_order(item: dict[str, Any]) -> tuple[tuple[int, ...], int]:
    return _version_key(str(item["version"])), int(item["page"])


def render_item(item: dict[str, Any], pages: list[dict[str, Any]]) -> str:
    """One item's page. `pages` is every paged item; prev/next walk them in version then page
    order, so the last page of v43.00 leads on to the first page of v43.10."""
    version, page = item["version"], int(item["page"])
    parts = [f'<nav class="crumbs"><a href="../../../">← 전체 업데이트</a> · <a href="../">v{e(version)} 목록</a></nav>']
    parts += _item_content(item, f"<h1>{e(item['title'])}</h1>")

    ordered = sorted(pages, key=_page_order)
    index = next((n for n, s in enumerate(ordered) if _page_order(s) == _page_order(item)), None)
    def pager_button(target: dict[str, Any] | None, label: str) -> str:
        # Short buttons; the other page's title is the tooltip and the accessible name.
        if target is None:
            return f'<span class="pager-btn" aria-disabled="true">{label}</span>'
        title = e(target["title"])
        same = str(target["version"]) == str(version)
        href = f'../{int(target["page"])}/' if same else f'../../v{e(str(target["version"]))}/{int(target["page"])}/'
        return (f'<a class="pager-btn" href="{href}" title="{title}" '
                f'aria-label="{label.strip("←→ ")}: {title}">{label}</a>')

    prev_item = ordered[index - 1] if index is not None and index > 0 else None
    next_item = ordered[index + 1] if index is not None and index + 1 < len(ordered) else None
    parts.append(f'<nav class="pager">{pager_button(prev_item, "← 이전")}{pager_button(next_item, "다음 →")}</nav>')
    parts.append(_source_footer(item.get("detail") or {}))
    return _page(item["title"], "\n".join(parts), depth=3)


UPDATES_DIR = "updates"  # item pages live at /updates/v<version>/<n>/


def _item_href(item: dict[str, Any]) -> str:
    return f'{UPDATES_DIR}/v{item["version"]}/{int(item["page"])}/'


def _version_key(version: str) -> tuple[int, ...]:
    """'43.10' -> (43, 10), so versions sort by number rather than as text."""
    return tuple(int(part) if part.isdigit() else 0 for part in str(version).split("."))


def _update_card(item: dict[str, Any]) -> str:
    icons = []
    for group in (item.get("detail") or {}).get("groups") or []:
        for card in group.get("cards") or []:
            if card.get("icon") and card["icon"] not in icons:
                icons.append(card["icon"])
    strip = "".join(f'<img src="{e(src)}" alt="" loading="lazy" referrerpolicy="no-referrer">' for src in icons[:4])
    return (f'<a class="update-card" data-version="{e(str(item["version"]))}" href="{e(_item_href(item))}">'
            f'<span class="badge">v{e(str(item["version"]))} · {int(item["page"])}번째</span>'
            f'<strong>{e(item["title"])}</strong>'
            f'<span class="date">{_date_ko(item["published"])}</span>'
            f'{f"<span class=strip>{strip}</span>" if strip else ""}</a>')


def _render_versions(older: list[dict[str, Any]]) -> str:
    """Older updates, picked one version at a time: versions grouped by major number (newest
    group first, versions ascending inside a group), each a chip; the page script shows the
    picked version's cards. The newest older item's version is picked first."""
    counts: dict[str, int] = {}
    for item in older:
        counts[str(item["version"])] = counts.get(str(item["version"]), 0) + 1
    groups: dict[str, list[str]] = {}
    for version in sorted(counts, key=_version_key):
        groups.setdefault(version.split(".")[0], []).append(version)
    first = str(older[0]["version"])
    picker = "".join(
        f'<div class="vgroup"><h3>v{e(major)}</h3><div class="chips">'
        + "".join(f'<button type="button" class="chip" data-version="{e(v)}" data-count="{counts[v]}" aria-pressed="false">'
                  f'<span>v{e(v)}<small>{counts[v]}</small></span></button>' for v in versions)
        + "</div></div>"
        for major, versions in sorted(groups.items(), key=lambda kv: _version_key(kv[0]), reverse=True))
    # The whole picker folds (<details>, folded at first); its header names the picked version.
    return (f'<div class="versions" data-versions="{e(first)}">'
            '<h2 class="section-title">이전 업데이트</h2>'
            '<details class="vpick"><summary>버전 선택<span class="vcurrent">'
            f'v{e(first)}</span><small class="vcount">업데이트 {counts[first]}개</small></summary>'
            f'<div class="vgroups" role="group" aria-label="버전 선택">{picker}</div></details>'
            f'<div class="vlist">{"".join(_update_card(i) for i in older)}</div>'
            f'<a class="vlink" data-base="{UPDATES_DIR}/" href="{UPDATES_DIR}/v{e(first)}/" hidden>v{e(first)} 전체 목록 →</a>'
            "</div>")


def render_home(items: list[dict[str, Any]]) -> str:
    """Front page: the newest item in full, older items picked by version below it."""
    paged = sorted((i for i in items if i.get("version") and i.get("page")),
                   key=lambda i: (i["published"], i["guid"]), reverse=True)
    parts = [
        "<h1>포트나이트 패치 피드</h1>",
        '<p class="intro">배틀로얄 시즌 전리품에 무기가 추가되거나 제외될 때, 드롭 가중치나 무기 스탯이 바뀔 때 알려 주는 '
        '비공식 한국어 피드입니다. 스킨, 아이템 상점 같은 외형 변경은 다루지 않습니다.</p>',
    ]
    if not paged:
        parts.append('<p class="date">아직 업데이트가 없습니다.</p>')
        return _page("포트나이트 패치 피드", "\n".join(parts), depth=0)

    latest, older = paged[0], paged[1:]
    parts.append('<div class="home-latest"><h2 class="section-title">최신 업데이트</h2>')
    parts += _item_content(latest, f'<h1 class="latest-title"><a href="{e(_item_href(latest))}">{e(latest["title"])}</a></h1>')
    parts.append(f'<p class="more"><a href="{e(_item_href(latest))}">상세 페이지로 이동 →</a></p></div>')
    if older:
        parts.append(_render_versions(older))
    parts.append('<footer class="foot"><p>데이터 출처: <a href="https://fn-api.cc/docs">FN Api</a>가 공개하는 포트나이트 게임 파일과 '
                 'Epic 핫픽스 설정을 1시간마다 비교합니다. 무기 이름은 게임의 공식 한국어 번역입니다. 자동 추적 이전 기록은 '
                 '<a href="https://fortnite.gg/weapons/changes">Fortnite.GG 무기 변경 기록</a>에서 옮겨 왔습니다.</p>'
                 "<p>Epic Games와 관련이 없는 비공식 커뮤니티 프로젝트이며, 공식 패치 노트가 아닙니다.</p></footer>")
    return _page("포트나이트 패치 피드", "\n".join(parts), depth=0)


def render_version(version: str, items: list[dict[str, Any]]) -> str:
    rows = "".join(
        f'<li><a href="{int(i["page"])}/">{int(i["page"])}. {e(i["title"])}</a>'
        f'<div class="date">{_date_ko(i["published"])}</div></li>'
        for i in sorted(items, key=lambda i: int(i["page"])))
    body = (f'<nav class="crumbs"><a href="../../">← 전체 업데이트</a></nav>'
            f"<h1>포트나이트 v{e(version)} 변경 사항</h1><ul class=\"list\">{rows}</ul>")
    return _page(f"포트나이트 v{version} 변경 사항", body, depth=2)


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
            _write_if_changed(root / UPDATES_DIR / f"v{version}" / str(int(item["page"])) / "index.html",
                              render_item(item, paged))
        _write_if_changed(root / UPDATES_DIR / f"v{version}" / "index.html", render_version(version, version_items))
    _write_if_changed(root / "index.html", render_home(items))
    return len(paged)
