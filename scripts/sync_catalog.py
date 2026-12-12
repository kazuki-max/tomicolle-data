#!/usr/bin/env python3
"""タカラトミー公式サイトからトミカのカタログを収集し、catalog.json と画像を更新する。

収集元:
  - レギュラー/ロングタイプ現行ラインナップ: lineup/regular/ , 021-040.htm … 141-150.htm
  - ドリームトミカ現行ラインナップ:          lineup/dream/
  - トミカワールド（トミカタウン等）現行:     lineup/world/
  - 月別新製品ページ（2020年1月〜）:           new/YYMM.htm  （全シリーズ・入れ替え前商品も含む）

方針:
  - JAN(productCode) をキーに「一度取得した商品は決して消さない」（過去分・廃盤も残す）
  - seed/catalog_seed.json（アプリ同梱の解説付きカタログ）の内容を優先し、空欄だけを埋める
  - seed/details.json（商品番号 → 説明文。人が書いて足していく）を、説明文の正本として合わせる
  - seed/power.json（商品番号 → 電池・電動の情報。公式の取扱説明書などで確かめて足していく）を合わせる
    （merge_power。あそび場・ロボなど、電池の有無が大事な商品だけ）
  - seed/notices.json（商品番号 → メーカーからの大事なお知らせ。自主回収など）を合わせる（merge_notices）
  - この2つの正本は、無い・書きまちがいがあるときはカタログを書き出さずに止まる（check_seed_tables）
  - レギュラーの isCurrent は現行ラインナップと入れ替え情報から自動判定
  - 公式がページを直したとき・リンク先の番号を付け替えたときは、公式の今の記載に合わせる
    （follow_official・merge_ghosts）。そのとき付く項目：
      nameOld / seriesOld / actionOld / releaseDateOld … 直す前の値の目印（detail_mark と同じ作り）
      imageRev … 画像を取り直した回数（2 以上なら画像は images/<番号>_<回数>.jpg）
      formerCodes … 同じ商品が前に持っていた別の番号
    アプリ 1.7 から、これを見て端末の古い値を直す（CatalogSeeder）。1.6 は空欄を埋めるだけ。

2026-12-09 に直した不具合：月別ページの商品ブロックを class="category_tomica" だけで区切っていたので、
2020〜2022年のページにある category_premium・category_tacaratomymall などの商品（146件）を取りこぼし、
その前の商品が、後ろの商品のアクション（20件）や番号（1件）を自分の物として取っていた。
"""
import json, re, sys, os, time, html, datetime, hashlib, io, unicodedata
from urllib.request import Request, urlopen
from urllib.parse import urlsplit
from urllib.error import HTTPError, URLError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = "https://www.takaratomy.co.jp/products/tomica/"
UA = "Mozilla/5.0 (Macintosh) TomiColleCatalogSync/1.0"
CACHE = os.path.join(ROOT, ".cache")
OUT = os.path.join(ROOT, "catalog.json")
IMG_DIR = os.path.join(ROOT, "images")
SEED = os.path.join(ROOT, "seed", "catalog_seed.json")
DETAILS = os.path.join(ROOT, "seed", "details.json")
POWER = os.path.join(ROOT, "seed", "power.json")
NOTICES = os.path.join(ROOT, "seed", "notices.json")
TODAY = datetime.date.today()

os.makedirs(CACHE, exist_ok=True)
os.makedirs(IMG_DIR, exist_ok=True)


def fetch(url, binary=False, cache_days=0):
    key = hashlib.sha1(url.encode()).hexdigest()
    path = os.path.join(CACHE, key)
    if os.path.exists(path) and cache_days:
        age = time.time() - os.path.getmtime(path)
        if age < cache_days * 86400:
            data = open(path, "rb").read()
            return data if binary else data.decode("utf-8", "ignore")
    for attempt in range(3):
        try:
            req = Request(url, headers={"User-Agent": UA})
            with urlopen(req, timeout=30) as r:
                data = r.read()
            open(path, "wb").write(data)
            time.sleep(0.4)
            return data if binary else data.decode("utf-8", "ignore")
        except HTTPError as e:
            if e.code == 404:
                return None
            time.sleep(2 * (attempt + 1))
        except URLError:
            time.sleep(2 * (attempt + 1))
    return None


def clean(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    s = s.replace("　", " ")
    return re.sub(r"\s+", " ", s).strip()


def resolve(url, page_url):
    if url.startswith("http"):
        return url
    base = page_url.rsplit("/", 1)[0] + "/"
    while url.startswith("../"):
        url = url[3:]
        base = base.rstrip("/").rsplit("/", 1)[0] + "/"
    return base + url


def series_for_number(n):
    return "ロングタイプ" if n and n >= 121 else "レギュラー"


NUMBER_RE = re.compile(r"No\.\s*(\d{1,3})", re.I)
JAN_RE = re.compile(r"takaratomymall\.jp/shop/g/g(\d{13})")
# 商品ブロックの終わり（次のシリーズ見出し・フッター）。
# ここで切らないと、見出しの直前の商品やページ最後の商品が、後ろの物まで抱え込む。
# 注意書き（new_attention…）は商品ブロックの中にもあるので、目印にしない。
BLOCK_END_RE = re.compile(r'<h2 class="series-titles|<div class="l-footer|<footer')
# 月別の新製品ページの商品ブロック。class は category_tomica のほか、category_premium・category_dream3・
# category_tacaratomymall・category_so_toysrus など年によって色々ある（2020〜2022年に多い）。
# category_tomica だけで区切ると、ほかの class の商品が前の商品のブロックに飲み込まれて、
# 取りこぼしと取り違え（アクション・画像）が起きる。先頭が category_ の物をすべて商品ブロックとして読む。
MONTHLY_BLOCK = "category_"


def parse_blocks(page_html, page_url, block_class):
    """block_class（lineup-box / category_tomica）ごとに分割し、直前の h2 見出しをシリーズ名として付ける。"""
    items = []
    pattern = re.compile(r'<div class="%s[^"]*">' % block_class)
    positions = [m.start() for m in pattern.finditer(page_html)]
    headings = [(m.start(), clean(m.group(1))) for m in
                re.finditer(r'<h2 class="series-titles[^"]*"[^>]*>(.*?)</h2>', page_html, re.S)]
    for i, start in enumerate(positions):
        end = positions[i + 1] if i + 1 < len(positions) else len(page_html)
        cut = BLOCK_END_RE.search(page_html, start + 1, end)
        if cut:
            end = cut.start()
        block = page_html[start:end]
        series = ""
        for pos, title in headings:
            if pos < start:
                series = title
        name_m = re.search(r'class="CarName[^"]*"[^>]*>(.*?)</(?:p|h3|h4)>', block, re.S)
        if not name_m:
            continue
        name = clean(name_m.group(1))
        num_m = NUMBER_RE.search(name)
        # 入れ替え前商品（mark-irekae）のリンクは除いてから本商品のJANを拾う
        irekae = None
        ire_m = re.search(r'mark-irekae[^>]*>\s*<a[^>]*href="[^"]*g(\d{13})[^"]*"[^>]*>(.*?)</a>', block, re.S)
        if ire_m:
            irekae = {"productCode": ire_m.group(1), "name": clean(ire_m.group(2))}
            block_wo = block[:ire_m.start()] + block[ire_m.end():]
        else:
            block_wo = block
        jan_m = JAN_RE.search(block_wo)
        jan = jan_m.group(1) if jan_m else None
        imgs = [resolve(u, page_url) for u in re.findall(r'<img[^>]+src="([^"]+\.(?:jpg|jpeg|png|webp))"', block)
                if "/mark/" not in u and "btn_" not in u and "/img/" not in u]
        action_m = re.search(r'class="mark-action"[^>]*>(.*?)</p>', block, re.S)
        price_m = re.search(r'class="CarPrice"[^>]*>(.*?)</(?:p|div)>', block, re.S)
        price = clean(price_m.group(1)) if price_m else ""
        rel_m = re.search(r"(\d{4})年(\d{1,2})月", price)
        release = f"{rel_m.group(1)}年{int(rel_m.group(2))}月" if rel_m else ""
        # 「No.6 マツダ CX-5」→「マツダ CX-5」（アプリ側が No. を付けて表示する）
        display_name = re.sub(r"^\s*No\.\s*\d{1,3}\s*", "", name, flags=re.I).strip() or name
        items.append({
            "name": display_name,
            "productCode": jan,
            "number": int(num_m.group(1)) if num_m else None,
            "series": series,
            "images": imgs,
            "action": clean(action_m.group(1)) if action_m else "",
            "releaseDate": release,
            "replaces": irekae,
        })
    return items


# 見出しの書き方のゆれ → カタログで使っているシリーズ名。
# アプリはシリーズ名を最初に入れたまま持ち続けるので、新しい商品は、すでにある棚の名前にそろえて出す。
SERIES_ALIASES = {
    "トミカワールド！": "トミカワールド",
    "トミカ その他": "トミカその他",
}


def normalize_series(title, number, name=""):
    t = title.replace(" ", "")
    if t in ("トミカシリーズ", "トミカ", ""):
        return series_for_number(number)
    title = title.strip()
    if "予約対象" in title:
        # 「予約対象商品（2023年3月発売）」のような見出しはシリーズ名ではない。商品名の頭から決める。
        folded = unicodedata.normalize("NFKC", name)
        for prefix, series in (("トミカプレミアムunlimited", "トミカプレミアムｕｎｌｉｍｉｔｅｄ"),
                               ("トミカプレミアム", "トミカプレミアム"),
                               ("ドリームトミカ", "ドリームトミカ")):
            if folded.startswith(prefix):
                return series
        return "トミカその他"
    if title == "トミカプレゼンツ" and "ブラーゴ" in name:
        return "トミカプレゼンツ ブラーゴ"
    return SERIES_ALIASES.get(title, title)


def load_store():
    store = {}
    if os.path.exists(OUT):
        prev = json.load(open(OUT, encoding="utf-8"))
        for it in prev.get("items", []):
            if it.get("productCode"):
                store[it["productCode"]] = it
    seed = json.load(open(SEED, encoding="utf-8"))
    for it in seed:
        jan = it.get("productCode")
        if not jan:
            continue
        cur = store.get(jan, {})
        merged = dict(it)
        # power / notice の ""（取り消しの印）は残す。消すと、取り消しを受け取りそこねた端末に古い内容が残る
        merged.update({k: v for k, v in cur.items()
                       if v not in (None, "", []) or (k in ("power", "notice") and v == "")})
        # seed の解説・仕様など「人が書いた情報」は seed を優先
        for k in ("name", "detail", "action", "color", "releaseDate", "packageSize", "productCode"):
            if it.get(k):
                merged[k] = it[k]
        merged.setdefault("source", "seed")
        store[jan] = merged
    return store


def fill(store, jan, **fields):
    it = store.setdefault(jan, {"productCode": jan, "source": "official"})
    for k, v in fields.items():
        if v in (None, "", []):
            continue
        if k == "images":
            it["imageSources"] = list(dict.fromkeys((it.get("imageSources") or []) + v))
        elif not it.get(k):
            it[k] = v
    return it


def observe(observed, it, with_action=True, series="", release="", page=""):
    """公式ページで見えた名前・アクションなどを覚える（follow_official / merge_ghosts が使う）。"""
    o = observed.setdefault(it["productCode"], {"names": [], "actions": [], "series": [], "release": [], "pages": []})
    if it.get("name"):
        o["names"].append(it["name"])
    if with_action:
        o["actions"].append(it.get("action") or "")
    if series:
        o["series"].append(series)
    if release:
        o["release"].append(release)
    if page:
        o["pages"].append(page)


def _fold(s):
    """表記のゆれ（全角・半角、空白）を除いた形"""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or ""))


def _remember(it, key, old):
    """直す前の値の目印を残す（アプリ 1.7 から、端末に入っている古い値を見分けて直すのに使う）。"""
    marks = it.get(key) or []
    m = detail_mark(old)
    if m not in marks:
        marks.append(m)
    it[key] = marks[-8:]


def follow_official(store, observed, log):
    """名前とアクションを、公式ページの今の記載に合わせる。

    fill() は「空欄だけを埋める」ので、公式がページを直しても、最初に入った値が残り続ける。
    カタログの値が、いまの公式ページのどこにも書かれていない物だけを直す。
    seed（人が書いたカタログ）が持っている値は触らない。

    名前は、書き方が変わっただけ（片方がもう片方を含む。例「リラックマカー」と
    「ドリームトミカ No.155 リラックマカー」）なら直さない。直すのは、別の商品の名前が入っていたときだけ。
    そのときは、同じページから取った物（シリーズ・発売月・画像）も取り直し、直す前の値の目印
    （nameOld など）を付ける。アプリ 1.7 は、利用者が何も記録していない項目だけを新しい内容に入れ替える。
    """
    seed = {it.get("productCode"): it for it in json.load(open(SEED, encoding="utf-8"))}
    renamed = reacted = 0
    for jan, o in observed.items():
        it = store.get(jan)
        if not it or it.get("series") == "みんなの登録":
            continue
        s = seed.get(jan) or {}
        names = o["names"]
        cur = _fold(it.get("name"))
        if names and not s.get("name") and cur and not any(cur in _fold(n) or _fold(n) in cur for n in names):
            log.append(f"  name fixed: {jan} {it['name']} → {names[-1]}")
            _remember(it, "nameOld", it["name"])
            it["name"] = names[-1]
            renamed += 1
            # 名前が公式のどこにも無かった＝この番号に、別の商品の内容が入っていたおそれがある。
            # 同じページから取った物（シリーズ・発売月・画像）も、いまの公式の記載で取り直す。
            # （fill() と同じく、最初に載ったページの値を使う）
            for key, seen in (("series", o["series"]), ("releaseDate", o["release"])):
                if seen and not s.get(key) and it.get(key) not in seen:
                    if it.get(key):
                        _remember(it, key + "Old", it[key])
                    log.append(f"    {key}: {it.get(key)} → {seen[0]}")
                    it[key] = seen[0]
            if o["pages"]:
                it["firstSeen"] = min(o["pages"])
            it["imageRev"] = int(it.get("imageRev") or 1) + 1
        acts = o["actions"]
        if acts and not s.get("action") and it.get("action") and not any(_fold(it["action"]) == _fold(a) for a in acts):
            new = next((a for a in reversed(acts) if a), "")
            log.append(f"  action fixed: {jan} {it.get('name', '')}: {it['action']} → {new or '(なし)'}")
            _remember(it, "actionOld", it["action"])
            if new:
                it["action"] = new
            else:
                it.pop("action", None)
            reacted += 1
    log.append(f"followed official: names {renamed}, actions {reacted}")


def merge_ghosts(store, observed, log):
    """公式が商品のリンク先（番号）を付け替えたあとに残る、古い番号の項目を片付ける。

    いまの公式ページのどこにも無い番号で、同じ名前・同じ発売月の商品が別の番号で1つだけ載っている物を、
    載っている側にまとめる。古い番号は、残す側の formerCodes に入れる
    （アプリ 1.7 から、端末に残った古い項目のうち利用者が何も記録していない物を消すのに使う）。
    """
    by_key = {}
    for jan in observed:
        it = store.get(jan)
        if it and it.get("name") and it.get("releaseDate"):
            by_key.setdefault((_fold(it["name"]), it["releaseDate"]), []).append(jan)
    merged = 0
    for jan in list(store):
        it = store[jan]
        if jan in observed or it.get("source") != "official" or it.get("series") == "みんなの登録":
            continue
        if not it.get("name") or not it.get("releaseDate"):
            continue
        twins = by_key.get((_fold(it["name"]), it["releaseDate"])) or []
        if len(twins) != 1:
            continue
        keep = store[twins[0]]
        former = keep.get("formerCodes") or []
        for code in [jan] + (it.get("formerCodes") or []):
            if code not in former:
                former.append(code)
        keep["formerCodes"] = former
        if it.get("detail"):
            # 古い番号の項目に入っていた説明文の目印。アプリが「利用者は書き換えていない」と見分けるのに使う
            _remember(keep, "detailOld", it["detail"])
        del store[jan]
        merged += 1
        log.append(f"  ghost merged: {jan} → {twins[0]} {keep.get('name', '')}")
    log.append(f"ghosts merged: {merged}")


def month_range():
    y, m = 2020, 1
    end = (TODAY.year, TODAY.month)
    # 3か月先まで（予告ページが先行公開される）
    ey, em = end
    em += 3
    while em > 12:
        em -= 12
        ey += 1
    while (y, m) <= (ey, em):
        yield f"{y % 100:02d}{m:02d}", (y, m)
        m += 1
        if m > 12:
            m = 1
            y += 1


def merge_community(store, log):
    """learn.py が公開した「みんなの登録」（カタログに無い名前を2端末以上が登録）をカタログへ合流"""
    path = os.path.join(ROOT, "learning", "community_published.json")
    if not os.path.exists(path):
        return
    published = json.load(open(path, encoding="utf-8"))
    for it in published:
        cur = store.setdefault(it["productCode"], {})
        for k, v in it.items():
            if k == "name" and cur.get("name"):
                continue
            cur[k] = v
        cur.setdefault("isCurrent", True)
        cur.setdefault("status", "current")
    log.append(f"community items: {len(published)}")


def detail_mark(text):
    """説明文の目印（FNV-1a 64bit を36進で）。アプリの DetailLedger.mark と同じ計算。"""
    h = 0xcbf29ce484222325
    for b in text.encode("utf-8"):
        h ^= b
        h = (h * 0x100000001b3) & 0xFFFFFFFFFFFFFFFF
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    out = ""
    while True:
        h, r = divmod(h, 36)
        out = digits[r] + out
        if h == 0:
            return out


def merge_details(store, log):
    """seed/details.json（商品番号 → 説明文）を合わせる。ここに書いた文が catalog.json の説明の正本。

    アプリ（1.7 から）は、利用者が書き換えていない説明だけをこの文に差し替える（CatalogSeeder.syncDetail）。
    1.6 は空欄を埋めるだけで、いちど入った説明は差し替わらない。
    説明がまだ無い商品は、件数と名前をログに出す（新商品が増えたら details.json に書き足す）。
    """
    details = {}
    if os.path.exists(DETAILS):
        details = json.load(open(DETAILS, encoding="utf-8"))
    applied = 0
    for jan, text in details.items():
        text = (text or "").strip()
        if text and jan in store and store[jan].get("detail") != text:
            old = store[jan].get("detail")
            if old:
                # 直す前の文の目印を残す。アプリは、利用者が書き換えていない説明（＝この目印と同じ文）だけを
                # 新しい文に差し替える。
                marks = store[jan].get("detailOld") or []
                m = detail_mark(old)
                if m not in marks:
                    marks.append(m)
                store[jan]["detailOld"] = marks[-8:]
            store[jan]["detail"] = text
            applied += 1
    missing = [it for it in store.values() if not it.get("detail") and it.get("series") != "みんなの登録"]
    log.append(f"details: {len(details)} in details.json, applied now {applied}, items without detail {len(missing)}")
    for it in sorted(missing, key=lambda x: x.get("releaseDate", ""), reverse=True)[:40]:
        log.append(f"  no detail: {it.get('productCode')} {it.get('series', '')} / {it.get('name', '')}")


POWER_KINDS = ("motor", "sound", "none")


POWER_SOURCES = ("manual", "official", "retail", "series")


def load_seed_table(path, label):
    """正本のファイル（seed/power.json・seed/notices.json）を読む。無い・形が違うときは止める。

    ファイルが無いまま進めると「全部消した」のと同じ扱いになり、全商品の取り消しを配ってしまうので、
    カタログを書き出す前に止める（個別に消したいときは、ファイルの中のその商品だけを消す）。
    """
    if not os.path.exists(path):
        raise SystemExit(f"{label} が無い: {path}（消したのでなければ戻す。全部を取り消したいなら空の {{}} を置く）")
    data = json.load(open(path, encoding="utf-8"))
    if not isinstance(data, dict):
        raise SystemExit(f"{label} の形が違う（商品番号 → 内容 の辞書にする）")
    return data


def check_seed_tables(power, notices):
    """正本の書きまちがいを、カタログを書き出す前に見つけて止める（まちがいを「取り消し」として配らない）。"""
    bad = []
    for jan, p in power.items():
        if not isinstance(p, dict):
            bad.append(f"power {jan}: 内容が辞書でない"); continue
        if p.get("power") not in POWER_KINDS:
            bad.append(f"power {jan}: power が {p.get('power')!r}（motor / sound / none のどれか。取り消すなら、その商品ごと消す）")
        for k in ("battery", "switch", "note", "source"):
            if not isinstance(p.get(k, ""), str):
                bad.append(f"power {jan}: {k} が文字でない")
        if p.get("switch", "") not in ("", "both", "motorOnly"):
            bad.append(f"power {jan}: switch が {p.get('switch')!r}")
        if p.get("source", "") not in ("",) + POWER_SOURCES:
            bad.append(f"power {jan}: source が {p.get('source')!r}")
    for jan, n in notices.items():
        if not isinstance(n, dict):
            bad.append(f"notices {jan}: 内容が辞書でない"); continue
        text, url = n.get("notice"), n.get("url", "")
        if not isinstance(text, str) or not text.strip():
            bad.append(f"notices {jan}: notice が空（取り消すなら、その商品ごと消す）")
        if not isinstance(url, str):
            bad.append(f"notices {jan}: url が文字でない")
        elif url:
            u = urlsplit(url.strip())
            if u.scheme != "https" or not u.netloc:
                bad.append(f"notices {jan}: url は https:// から始まるメーカーのページにする（{url!r}）")
    if bad:
        raise SystemExit("正本の書きまちがい（カタログは書き出していない）:\n  " + "\n  ".join(bad))


def merge_power(store, log, notices=None):
    """seed/power.json（商品番号 → 電池・電動の情報）を合わせる。ここに書いた内容が正本。

    catalog.json に出す項目（アプリ 1.7 ビルド22 から読む。それより前の版は読み飛ばす）：
      power       … "motor"＝電池で動く（電動）／"sound"＝電池は光・音だけ／"none"＝電池を使わない
      battery     … 使う電池（例：単3形アルカリ乾電池 3本（別売））。none のときは出さない
      powerSwitch … "both"＝電動と手動を切り替えできる／"motorOnly"＝電動だけ。motor のときだけ
      powerNote   … 何が電池で動くか・切り替えのしかたの説明
      powerSource … 確かめ方（manual＝公式の取扱説明書／official＝メーカーの商品紹介／retail＝販売店／series＝同じ作りの別の商品から）
    アプリは power がある商品だけ、まとめてこの値にそろえる（利用者が書き換える欄ではない）。
    power.json から消した商品は、power を "" にして配る（アプリが欄を消す）。この "" は配りつづける。
    seed/notices.json で hidePower を付けた商品（自主回収など）も、告知があるあいだは "" にする
    （回収の告知と「手動でも遊べます」を並べて出さない。power.json の中身は残るので、告知を外せば戻る）。
    出どころの細かい所（ref）は power.json にだけ残し、catalog.json には出さない。
    """
    data = load_seed_table(POWER, "seed/power.json")
    if notices is None:
        notices = load_seed_table(NOTICES, "seed/notices.json")
    check_seed_tables(data, notices)
    hidden = {jan for jan, n in notices.items() if n.get("hidePower")}
    keys = ("power", "battery", "powerSwitch", "powerNote", "powerSource")
    applied = 0
    for jan, p in data.items():
        it = store.get(jan)
        if not it or jan in hidden:
            continue
        kind = p["power"]
        new = {
            "power": kind,
            "battery": "" if kind == "none" else p.get("battery", "").strip(),
            "powerSwitch": p.get("switch", "") if kind == "motor" else "",
            "powerNote": p.get("note", "").strip(),
            "powerSource": p.get("source", ""),
        }
        if any((it.get(k) or "") != v for k, v in new.items()):
            applied += 1
        for k, v in new.items():
            if v or k == "power":
                it[k] = v
            else:
                it.pop(k, None)
    cleared = 0
    for jan, it in store.items():
        if jan in data and jan not in hidden:
            continue
        if it.get("power"):
            cleared += 1
        if "power" in it:
            it["power"] = ""
            for k in keys[1:]:
                it.pop(k, None)
    have = sum(1 for it in store.values() if it.get("power"))
    log.append(f"power: {len(data)} in power.json, applied now {applied}, cleared {cleared}, "
               f"hidden by notice {len(hidden & set(data))}, items with power {have}")


def merge_notices(store, log):
    """seed/notices.json（商品番号 → メーカーからの大事なお知らせ）を合わせる。

    自主回収など、持っている人に知らせたほうがよい公式のお知らせだけを書く（出どころの URL を必ず付ける）。
    catalog.json には notice（文）と noticeURL（メーカーのページ・https）を出す。アプリ 1.7 ビルド22 から詳細画面に出る。
    notices.json から消した商品は、notice を "" にして配る（アプリが欄を消す）。この "" は配りつづける。
    hidePower: true を付けると、告知があるあいだ、その商品の電池・電動の欄を出さない（merge_power が見る）。
    """
    data = load_seed_table(NOTICES, "seed/notices.json")
    check_seed_tables({}, data)
    for jan, n in data.items():
        it = store.get(jan)
        if not it:
            continue
        it["notice"] = n["notice"].strip()
        url = n.get("url", "").strip()
        if url:
            it["noticeURL"] = url
        else:
            it.pop("noticeURL", None)
    for jan, it in store.items():
        if jan not in data and "notice" in it:
            it["notice"] = ""
            it.pop("noticeURL", None)
    log.append(f"notices: {sum(1 for it in store.values() if it.get('notice'))}")


def main():
    store = load_store()
    log = []
    merge_only = "--merge-only" in sys.argv
    if merge_only:
        # 公式サイトへは行かず、蓄積済みデータ＋みんなの登録だけで catalog.json を書き直す
        merge_community(store, log)
        for it in store.values():
            it.setdefault("isCurrent", True)
            it.setdefault("status", "current" if it.get("isCurrent") else "discontinued")
        merge_details(store, log)
        merge_power(store, log)
        merge_notices(store, log)
        write_output(store, log)
        return

    observed = {}          # jan -> 公式ページで見えた名前・アクション（今回の巡回ぶん）

    # ── 1. 現行レギュラー/ロングタイプ
    current_regular = {}   # jan -> number
    pages = ["lineup/regular/"] + [f"lineup/regular/{a:03d}-{b:03d}.htm" for a, b in
                                   [(21, 40), (41, 60), (61, 80), (81, 100), (101, 120), (121, 140), (141, 150)]]
    for p in pages:
        url = BASE + p
        h = fetch(url)
        if not h:
            log.append(f"WARN lineup page missing: {p}")
            continue
        for it in parse_blocks(h, url, "lineup-box"):
            if not it["productCode"] or not it["number"]:
                continue
            current_regular[it["productCode"]] = it["number"]
            observe(observed, it)
            fill(store, it["productCode"], name=it["name"], number=it["number"],
                 series=series_for_number(it["number"]), action=it["action"], images=it["images"])
            store[it["productCode"]]["lineupImage"] = it["images"][0] if it["images"] else ""
    log.append(f"current regular lineup: {len(current_regular)}")

    # ── 2. ドリームトミカ現行
    url = BASE + "lineup/dream/"
    h = fetch(url)
    dream_current = set()
    if h:
        for it in parse_blocks(h, url, "lineup-box"):
            if not it["productCode"]:
                continue
            dream_current.add(it["productCode"])
            observe(observed, it, with_action=False)
            fill(store, it["productCode"], name=it["name"], series="ドリームトミカ", images=it["images"])
    log.append(f"dream lineup: {len(dream_current)}")

    # ── 2b. トミカワールド（トミカタウン・大型セット・ケースなど）現行ラインナップ
    #    月別の新製品ページ（2020年〜）には出てこない、前からある定番も拾う。
    #    シリーズ名は「トミカワールド」のまま入れる（アプリ v1.7 が、名前に「トミカタウン」とある物を
    #    「トミカタウン」の棚に分けて見せる。v1.6 までの判定は「トミカワールド」を車体の候補から下げている）。
    url = BASE + "lineup/world/"
    h = fetch(url)
    world_current = set()
    if h:
        for it in parse_blocks(h, url, "lineup-box"):
            if not it["productCode"]:
                continue
            world_current.add(it["productCode"])
            observe(observed, it, with_action=False)
            known = store.get(it["productCode"], {})
            fill(store, it["productCode"], name=it["name"],
                 series=known.get("series") or "トミカワールド", images=it["images"])
            store[it["productCode"]]["lineupImage"] = it["images"][0] if it["images"] else ""
    log.append(f"world lineup: {len(world_current)}")

    # ── 3. 月別新製品ページ（過去分含む）
    replacements = []  # (yymm, new_jan, old_jan, old_name)
    monthly_seen = 0
    for yymm, (y, m) in month_range():
        url = BASE + f"new/{yymm}.htm"
        h = fetch(url, cache_days=30 if (y, m) < (TODAY.year, TODAY.month) else 0)
        if not h:
            continue
        for it in parse_blocks(h, url, MONTHLY_BLOCK) + parse_blocks(h, url, "lineup-box"):
            if not it["productCode"]:
                continue
            monthly_seen += 1
            series = normalize_series(it["series"], it["number"], it["name"])
            observe(observed, it, series=series, release=it["releaseDate"] or f"{y}年{m}月", page=yymm)
            number = it["number"] if series in ("レギュラー", "ロングタイプ") else None
            fill(store, it["productCode"], name=it["name"], number=number, series=series,
                 action=it["action"], releaseDate=it["releaseDate"] or f"{y}年{m}月", images=it["images"])
            store[it["productCode"]].setdefault("firstSeen", yymm)
            if it["replaces"] and series in ("レギュラー", "ロングタイプ"):
                old = it["replaces"]
                onum_m = NUMBER_RE.search(old["name"])
                old_name = re.sub(r"^\s*No\.\s*\d{1,3}\s*", "", old["name"], flags=re.I).strip() or old["name"]
                fill(store, old["productCode"], name=old_name, number=int(onum_m.group(1)) if onum_m else number,
                     series=series)
                replacements.append((yymm, it["productCode"], old["productCode"], (y, m)))
    log.append(f"monthly blocks: {monthly_seen}, replacements: {len(replacements)}")

    # ── 3b. 公式の今の記載に合わせる（名前・アクションの訂正、付け替えで残った古い番号の片付け）
    follow_official(store, observed, log)
    merge_ghosts(store, observed, log)
    replacements = [r for r in replacements if r[1] in store and r[2] in store]

    # ── 4. 現行判定
    #   公式ラインナップ（20台ずつのページ）は月次の入れ替えより更新が遅れることがあるため、
    #   「発売月が今月以前の入れ替え情報」を最優先、次にラインナップ、の順で番号の持ち主を決める。
    for jan, it in store.items():
        it.setdefault("isCurrent", True)
        it.pop("status", None)
    now = (TODAY.year, TODAY.month)
    owner = {}   # number -> jan（その番号の現行商品）
    for jan, n in current_regular.items():
        owner[n] = jan
    for yymm, new_jan, old_jan, ym in replacements:
        new_it, old_it = store[new_jan], store[old_jan]
        if ym <= now:
            old_it["isCurrent"] = False
            old_it["status"] = "discontinued"
            old_it["discontinuedDate"] = f"{ym[0]}年{ym[1]}月"
            old_it["replacedBy"] = new_jan
            new_it["replaces"] = old_jan
            new_it["isCurrent"] = True
            new_it["status"] = "current"
            if new_it.get("number"):
                owner[new_it["number"]] = new_jan
        else:
            # 発売前の予告品。店頭予約・発売日にすぐ判定できるよう現行として見せる（旧品はまだ現行）
            new_it["status"] = "upcoming"
            new_it["isCurrent"] = True
            new_it["replaces"] = old_jan
    for jan, it in store.items():
        if it.get("series") not in ("レギュラー", "ロングタイプ") or not it.get("number"):
            continue
        if it.get("status") == "upcoming":
            continue
        holder = owner.get(it["number"])
        if holder == jan:
            it["isCurrent"] = True
            it["status"] = "current"
        elif holder:
            it["isCurrent"] = False
            it["status"] = "discontinued"
            if not it.get("replacedBy"):
                it["replacedBy"] = holder
    for jan, it in store.items():
        it.setdefault("status", "current" if it.get("isCurrent", True) else "discontinued")

    # ── 5. 画像ミラー（判定AIの参照用・384px）
    try:
        from PIL import Image
    except ImportError:
        Image = None
        log.append("WARN Pillow missing; images skipped")
    mirrored = 0
    for jan, it in store.items():
        sources = ([it["lineupImage"]] if it.get("lineupImage") else []) + (it.get("imageSources") or [])
        # 画像を取り直した商品（imageRev）は別の名前で置く。同じ名前のままだと、アプリが前の画像を持ち続ける。
        rev = int(it.get("imageRev") or 1)
        fname = f"{jan}.jpg" if rev <= 1 else f"{jan}_{rev}.jpg"
        target = os.path.join(IMG_DIR, fname)
        if os.path.exists(target):
            it["imageURL"] = f"images/{fname}"
            continue
        if not Image or not sources:
            continue
        for src in sources:
            data = fetch(src, binary=True, cache_days=365)
            if not data:
                continue
            try:
                im = Image.open(io.BytesIO(data)).convert("RGB")
                im.thumbnail((384, 384))
                im.save(target, "JPEG", quality=82)
                it["imageURL"] = f"images/{fname}"
                mirrored += 1
                break
            except Exception as e:  # noqa
                continue
    log.append(f"images mirrored now: {mirrored}, total: {len(os.listdir(IMG_DIR))}")

    merge_community(store, log)
    merge_details(store, log)
    merge_power(store, log)
    merge_notices(store, log)
    write_output(store, log)


def write_output(store, log):
    def sort_key(it):
        s = it.get("series", "")
        order = {"レギュラー": 0, "ロングタイプ": 1, "みんなの登録": 9}.get(s, 2)
        return (order, it.get("number") or 9999, it.get("name", ""))
    items = sorted(store.values(), key=sort_key)
    for it in items:
        it.pop("imageSources", None)
        it.pop("lineupImage", None)
    out = {
        "version": TODAY.strftime("%Y%m%d") + "." + hashlib.sha1(
            json.dumps(items, ensure_ascii=False, sort_keys=True).encode()).hexdigest()[:8],
        "generatedAt": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "count": len(items),
        "items": items,
    }
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    cur = sum(1 for i in items if i.get("isCurrent"))
    log.append(f"catalog items: {len(items)} (current {cur}, past {len(items) - cur})")
    print("\n".join(log))


if __name__ == "__main__":
    main()
