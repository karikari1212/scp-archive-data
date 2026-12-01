"""SCP-JP wiki から記事を取得し、VRChat ワールド用の JSON を作るスクリプト。

使い方 (リポジトリ直下で):
    pip install requests beautifulsoup4
    python tools/fetch_articles.py tools/candidates.txt

出力:
    index.json            記事一覧 (ワールドの検索用索引)
    articles/<番号>.json  記事本文。番号は index.json の並び順で、一度付けたら変えない
                          (ワールド側は番号ごとの URL を事前定義しているため)
    tools/missing.txt     取得できなかった記事

記事は CC BY-SA 3.0。各 JSON に著者・URL・ライセンスを入れてある。
サーバーに負担をかけないよう、1 リクエストごとに数秒待つ。
"""
import json, re, sys, time
from pathlib import Path
import requests
from bs4 import BeautifulSoup, NavigableString, Tag

BASE = "https://scp-jp.wikidot.com"
WAIT = 3.0
ROOT = Path(__file__).resolve().parent.parent
# 紙面アクセス非推奨 → PC からのみ閲覧
PC_ONLY_TAGS = {"ミーム", "反ミーム", "認識災害", "情報災害", "精神影響"}
SERIES_PAGES = ["scp-series", "scp-series-2", "scp-series-3", "scp-series-jp",
                "scp-series-jp-2", "scp-series-jp-3"]

S = requests.Session()
S.headers["User-Agent"] = "scp-archive-vrc/1.0 (personal VRChat world)"
S.cookies.set("wikidot_token7", "scparchive", domain="scp-jp.wikidot.com")


def get(url, **kw):
    time.sleep(WAIT)
    r = S.get(url, timeout=30, **kw)
    return r


def esc(text):
    return text.replace("<", "<noparse><</noparse>")


INLINE = {"strong": "b", "b": "b", "em": "i", "i": "i", "s": "s", "del": "s",
          "strike": "s", "u": "u", "sup": "sup", "sub": "sub"}


def inline(node):
    """要素の中身を TMP リッチテキストに変換。"""
    out = []
    for c in node.children:
        if isinstance(c, NavigableString):
            out.append(esc(str(c)))
        elif isinstance(c, Tag):
            if c.name == "br":
                out.append("\n")
            elif c.name in INLINE:
                t = INLINE[c.name]
                out.append(f"<{t}>{inline(c)}</{t}>")
            elif c.name == "img":
                out.append("[画像省略]")
            elif c.name == "sup" and "footnoteref" in (c.get("class") or []):
                out.append(f"<sup>{c.get_text()}</sup>")
            else:
                out.append(inline(c))
    return "".join(out)


def blocks(node, out, depth=0):
    for c in node.children:
        if isinstance(c, NavigableString):
            if c.strip():
                out.append({"t": "p", "s": esc(c.strip())})
            continue
        if not isinstance(c, Tag):
            continue
        cls = c.get("class") or []
        n = c.name
        if n in ("h1", "h2", "h3", "h4", "h5", "h6"):
            out.append({"t": "h", "l": int(n[1]), "s": inline(c).strip()})
        elif n == "p":
            s = inline(c).strip()
            if s:
                out.append({"t": "p", "s": s})
        elif n == "hr":
            out.append({"t": "hr"})
        elif n == "blockquote":
            sub = []
            blocks(c, sub, depth)
            for b in sub:
                b["q"] = 1
            out.extend(sub)
        elif n in ("ul", "ol"):
            for i, li in enumerate(c.find_all("li", recursive=False), 1):
                mark = "・" if n == "ul" else f"{i}."
                out.append({"t": "li", "d": depth, "s": mark + inline(li).strip()})
        elif n == "table":
            for tr in c.find_all("tr"):
                cells = [inline(td).strip() for td in tr.find_all(["td", "th"])]
                out.append({"t": "tr", "s": " | ".join(cells)})
        elif n == "img":
            out.append({"t": "img", "s": c.get("alt", "")})
        elif "collapsible-block" in cls:
            link = c.select_one(".collapsible-block-folded a")
            out.append({"t": "fold", "s": esc(link.get_text(strip=True)) if link else "+"})
            body = c.select_one(".collapsible-block-content")
            if body:
                blocks(body, out, depth)
            out.append({"t": "unfold"})
        elif "yui-navset" in cls:
            titles = [t.get_text(strip=True) for t in c.select(".yui-nav li")]
            panes = c.select(".yui-content > div")
            for t, p in zip(titles, panes):
                out.append({"t": "h", "l": 4, "s": f"【{esc(t)}】"})
                blocks(p, out, depth)
        elif "footnotes-footer" in cls or "licensebox" in cls or "page-rate-widget-box" in cls \
                or "creditRate" in cls or "info-container" in cls:
            continue
        elif n in ("script", "style"):
            continue
        else:
            blocks(c, out, depth)


def nicknames():
    names = {}
    for page in SERIES_PAGES:
        r = get(f"{BASE}/{page}")
        if r.status_code != 200:
            continue
        soup = BeautifulSoup(r.text, "html.parser")
        for li in soup.select("#page-content li"):
            a = li.find("a", href=True)
            if not a or not a["href"].startswith("/scp-"):
                continue
            slug = a["href"][1:]
            text = li.get_text(" ", strip=True)
            nick = text.split(" - ", 1)[1] if " - " in text else ""
            names[slug] = nick
    return names


def first_author(page_id):
    """初版の作成者 (翻訳記事なら翻訳者) を取得。"""
    try:
        time.sleep(WAIT)
        r = S.post(f"{BASE}/ajax-module-connector.php", timeout=30, data={
            "moduleName": "history/PageRevisionListModule", "page_id": page_id,
            "page": 1, "perpage": 99999, "wikidot_token7": "scparchive"})
        html = r.json().get("body", "")
        users = BeautifulSoup(html, "html.parser").select("span.printuser")
        return users[-1].get_text(strip=True) if users else ""
    except Exception:
        return ""


def fetch(slug, nick):
    r = get(f"{BASE}/{slug}")
    if r.status_code != 200:
        return None
    soup = BeautifulSoup(r.text, "html.parser")
    content = soup.select_one("#page-content")
    if content is None:
        return None
    title = soup.select_one("#page-title")
    title = title.get_text(strip=True) if title else slug.upper()
    tags = [a.get_text(strip=True) for a in soup.select(".page-tags a")
            if not a.get_text(strip=True).startswith("_")]
    m = re.search(r'WIKIREQUEST\.info\.pageId\s*=\s*(\d+)', r.text)
    author = first_author(m.group(1)) if m else ""
    text = content.get_text("\n")
    cm = re.search(r"オブジェクトクラス\s*[:：]\s*([^\n]+)", text) or \
        re.search(r"Object Class\s*[:：]\s*([^\n]+)", text, re.I)
    obj_class = cm.group(1).strip() if cm else ""
    out = []
    blocks(content, out)
    url = f"{BASE}/{slug}"
    meta = {"slug": slug, "no": title, "title": nick, "cls": obj_class, "tags": tags,
            "paper": not (PC_ONLY_TAGS & set(tags)), "author": author, "url": url}
    article = dict(meta, license="CC BY-SA 3.0", blocks=out)
    return meta, article


def main():
    src = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "tools/candidates.txt")
    slugs = [l.split("#")[0].strip() for l in src.read_text(encoding="utf-8").splitlines()]
    slugs = [s for s in slugs if s]
    (ROOT / "articles").mkdir(exist_ok=True)
    # 既存の並び順を保ち、新しい記事は末尾に足す
    idx_path = ROOT / "index.json"
    old = json.loads(idx_path.read_text(encoding="utf-8"))["articles"] if idx_path.exists() else []
    order = [a["slug"] for a in old]
    for s_ in slugs:
        if s_ not in order:
            order.append(s_)
    keep = {a["slug"]: a for a in old}
    print("通称を取得中...")
    names = nicknames()
    index, missing = [], []
    for i, slug in enumerate(order):
        print(f"[{i + 1}/{len(order)}] {slug}")
        res = fetch(slug, names.get(slug, ""))
        if res is None:
            missing.append(slug)
            if slug not in keep:
                continue
            meta = keep[slug]  # 一時的な失敗なら前回のデータを残す
        else:
            meta, article = res
            meta["i"] = len(index)
            (ROOT / "articles" / f"{meta['i']}.json").write_text(
                json.dumps(article, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        meta["i"] = len(index)
        index.append(meta)
    idx_path.write_text(
        json.dumps({"v": 1, "articles": index}, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8")
    (ROOT / "tools/missing.txt").write_text("\n".join(missing), encoding="utf-8")
    print(f"完了: {len(index)} 件, 取得失敗 {len(missing)} 件")


if __name__ == "__main__":
    main()
