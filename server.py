"""이슈 레이더 - 게임 이슈 / 트렌드 분석 / 신제품 리뷰 실시간 모아보기 서버 (표준 라이브러리만 사용)"""
import json, re, threading, time, html, socket, hashlib, ssl
import urllib.request, urllib.parse, urllib.error, xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from email.utils import parsedate_to_datetime
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

PORT = 8787
REFRESH = 120          # 서버가 뉴스를 다시 긁어오는 주기(초)
ROOT = Path(__file__).parent / "static"
UA = {"User-Agent": "Mozilla/5.0 (IssueRadar)"}

CATS = {
    "game":   {"name": "게임 이슈",   "hint": "게임",
               "queries": ["게임 이슈", "신작 게임", "게임 논란", "게임 업데이트", "e스포츠", "게임 출시"],
               "must": ["게임", "e스포츠", "이스포츠", "닌텐도", "스위치", "플레이스테이션", "PS5", "스팀", "엑스박스",
                        "넥슨", "엔씨", "넷마블", "크래프톤", "스마일게이트", "펄어비스", "카카오게임즈", "시프트업",
                        "위메이드", "컴투스", "데브시스터즈", "TGA", "신작", "MMORPG", "RPG", "패치", "LoL", "롤 "],
               "block": [],
               "rss": [("인벤", "https://www.inven.co.kr/webzine/news/rss.php")]},
    "trend":  {"name": "트렌드 분석", "hint": "트렌드",
               "queries": ["트렌드 분석", "소비 트렌드", "트렌드 리포트", "MZ 트렌드", "요즘 뜨는", "열풍 인기"],
               "must": ["트렌드", "유행", "뜨는", "열풍", "대세", "MZ", "Z세대", "소비", "인기", "핫플", "밈", "신조어"],
               "block": ["바이러스", "독감", "인플루엔자", "감염", "확진", "코로나", "질병", "환자", "ETF", "주가", "증시"],
               "rss": []},
    "review": {"name": "신제품 리뷰", "hint": "리뷰",
               "queries": ["신제품 리뷰", "\"써보니\"", "\"사용기\" -사용기한", "\"체험기\"", "언박싱 -언박싱데이",
                           "스마트폰 리뷰", "노트북 리뷰", "이어폰 리뷰", "가전 리뷰", "IT 리뷰", "신차 시승기"],
               "must": ["리뷰", "시승기", "써보니", "써 보니", "사용기", "체험기", "언박싱", "직접 써", "만져보니", "실사용", "사용해보니", "후기"],
               "block": ["영화", "공연", "뮤지컬", "전시", "콘서트", "허위", "실형", "작품속", "인수", "사용기한", "언박싱데이", "언박싱 데이", "어워드", "수상", "판사", "병원", "챗봇", "시청", "군청"],
               "days": 3,
               "rss": []},
}

STATE = {k: {"updated": 0, "feed": [], "hot": []} for k in CATS}
TRENDS = {"updated": 0, "items": []}
SEARCH_CACHE = {}
LOCK = threading.Lock()


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=15).read()


def strip(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def parse_rss(raw, source=None):
    out = []
    for it in ET.fromstring(raw).iter("item"):
        title = strip(it.findtext("title"))
        src = source or (it.findtext("source") or "").strip()
        if not source and src and title.endswith(" - " + src):
            title = title[: -len(src) - 3]
        try:
            ts = parsedate_to_datetime(it.findtext("pubDate")).timestamp()
        except Exception:
            ts = time.time()
        desc = strip(it.findtext("description"))[:220] if source else ""
        enc = it.find("enclosure")
        out.append({"title": title, "link": (it.findtext("link") or "").strip(), "source": src or "뉴스",
                    "ts": ts, "desc": desc, "img": enc.get("url") if enc is not None else None})
    return out


def gnews(q, days=2):
    url = "https://news.google.com/rss/search?" + urllib.parse.urlencode(
        {"q": f"{q} when:{days}d", "hl": "ko", "gl": "KR", "ceid": "KR:ko"})
    try:
        return parse_rss(get(url)) + bnews(q, days)
    except Exception as e:
        print("gnews fail", q, e)
        return bnews(q, days)


def bnews(q, days=2):
    """Bing 뉴스 RSS - 기사 썸네일 이미지가 들어 있어서 카드 썸네일용으로 같이 모은다."""
    url = "https://www.bing.com/news/search?" + urllib.parse.urlencode(
        {"q": q, "format": "rss", "setlang": "ko", "cc": "KR", "qft": "sortbydate=\"1\""})
    try:
        raw = get(url).decode("utf-8", "replace")
    except Exception as e:
        print("bing fail", q, e)
        return []
    out, cut = [], time.time() - days * 86400
    for it in re.findall(r"<item>(.*?)</item>", raw, re.S):
        f = lambda tag: (re.search(rf"<{tag}>(.*?)</{tag}>", it, re.S) or [None, ""])[1]
        link = html.unescape(f("link"))
        real = urllib.parse.parse_qs(urllib.parse.urlparse(link).query).get("url", [link])[0]
        try:
            ts = parsedate_to_datetime(f("pubDate")).timestamp()
        except Exception:
            ts = time.time()
        if ts < cut:
            continue
        img = html.unescape(f("News:Image")).replace("http://", "https://")
        src = re.sub(r"\s+on MSN$", "", strip(f("News:Source"))) or "뉴스"
        src = re.sub(r"^https?://(www\.)?|/.*$", "", src) if src.startswith("http") else src
        out.append({"title": strip(f("title")), "link": real, "source": src, "ts": ts,
                    "desc": strip(f("description"))[:220],
                    "img": (img + "&w=240&h=160&c=14") if img else None})
    return out


# ---------- 기사 썸네일 (og:image) ----------
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36",
           "Accept-Language": "ko-KR,ko;q=0.9"}
IMGS = {}            # 기사 링크 -> 이미지 주소 ("" = 없음)
FILLING = threading.Lock()
_LAX = ssl.create_default_context(); _LAX.check_hostname = False; _LAX.verify_mode = ssl.CERT_NONE


def open_page(url, n=300_000):
    req = urllib.request.Request(url, headers=BROWSER)
    try:
        r = urllib.request.urlopen(req, timeout=10)
    except urllib.error.URLError as e:
        if "CERTIFICATE" not in str(e):
            raise
        r = urllib.request.urlopen(req, timeout=10, context=_LAX)   # 인증서 설정이 불완전한 언론사 (메타 태그만 읽음)
    return r.geturl(), r.read(n).decode("utf-8", "replace")


GLOCK = threading.Lock()
GPAUSE = {"until": 0.0, "last": 0.0}


class GoogleBusy(Exception):
    pass


def gnews_real(link):
    """구글 뉴스 중계 주소 -> 실제 기사 주소. 구글이 막지 않도록 한 번에 한 건, 1.5초 간격."""
    with GLOCK:
        if time.time() < GPAUSE["until"]:
            raise GoogleBusy()
        wait = GPAUSE["last"] + 1.5 - time.time()
        if wait > 0:
            time.sleep(wait)
        GPAUSE["last"] = time.time()
        try:
            return _gnews_real(link)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                GPAUSE["until"] = time.time() + 900
                print("구글 요청 과다 → 15분 쉼", flush=True)
                raise GoogleBusy()
            raise


def _gnews_real(link):
    aid = link.split("/articles/")[1].split("?")[0]
    _, h = open_page("https://news.google.com/articles/" + aid)
    sg = re.search(r'data-n-a-sg="([^"]+)"', h).group(1)
    ts = re.search(r'data-n-a-ts="([^"]+)"', h).group(1)
    inner = ('["garturlreq",[["X","X",["X","X"],null,null,1,1,"US:en",null,1,null,null,null,null,null,0,1],'
             '"X","X",1,[1,1,1],1,1,null,0,0,null,0],"%s",%s,"%s"]' % (aid, ts, sg))
    body = "f.req=" + urllib.parse.quote(json.dumps([[["Fbv4je", inner]]]))
    r = urllib.request.urlopen(urllib.request.Request(
        "https://news.google.com/_/DotsSplashUi/data/batchexecute", data=body.encode(),
        headers={**BROWSER, "Content-Type": "application/x-www-form-urlencoded;charset=UTF-8"}), timeout=15).read().decode()
    return json.loads(json.loads(r.split("\n\n")[1])[0][2])[1]


def bing_img(title):
    """구글 기사 제목을 Bing 뉴스에서 찾아 같은 기사의 썸네일을 가져온다."""
    g = grams(title)
    for it in bnews(re.sub(r"[\"'“”‘’\[\]()<>…|·]", " ", title)[:80], days=7):
        sim = len(g & grams(it["title"])) / max(1, len(g | grams(it["title"])))
        if sim >= 0.38:
            return it["img"] or og_image(it["link"])
    return ""


def og_image(link, title=None):
    if link in IMGS:
        return IMGS[link]
    if title and "news.google.com" in link:
        time.sleep(0.4)
        img = bing_img(title)
        if img or time.time() < GPAUSE["until"]:
            IMGS[link] = img
            return img
    img = ""
    try:
        url = gnews_real(link) if "news.google.com" in link else link
        base, page = open_page(url)
        m = (re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)["\'][^>]*content=["\']([^"\']+)', page, re.I)
             or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)["\']', page, re.I))
        if m:
            img = urllib.parse.urljoin(base, html.unescape(m.group(1).strip()))
            if img.startswith("http://"):
                img = "https://" + img[7:]
            if re.search(r"logo|default|noimage|no_image|og_img\.|blank", img, re.I):
                img = ""      # 언론사 기본 로고는 썸네일로 쓰지 않음
    except GoogleBusy:
        return ""             # 기록하지 않음 → 나중에 다시 시도
    except Exception:
        pass
    IMGS[link] = img
    return img


def fill_images():
    """썸네일 없는 기사(최근·인기 순)의 대표 이미지를 미리 찾아둔다."""
    if FILLING.locked():
        return
    with FILLING:
        direct, google = [], []
        for k in CATS:
            with LOCK:
                feed = list(STATE[k]["feed"])
            for i, f in enumerate(feed[:60]):
                if f.get("img") or any(IMGS.get(r["link"]) for r in f["related"]):
                    continue
                links = [f["link"]] + [r["link"] for r in f["related"][:3]]
                d = [l for l in links if "news.google.com" not in l]
                if d:
                    direct += [l for l in d if l not in IMGS]
                elif f["link"] not in IMGS:
                    google.append((i, f["link"], f["title"]))
        with ThreadPoolExecutor(10) as ex:          # 언론사 직접 주소는 병렬로
            list(ex.map(og_image, list(dict.fromkeys(direct))))
        google.sort()
        with ThreadPoolExecutor(3) as ex:           # 구글 기사는 위쪽부터, Bing에서 같은 기사 찾기
            list(ex.map(lambda t: og_image(t[1], t[2]), google[:120]))
    print(time.strftime("%H:%M:%S"), "썸네일", sum(1 for v in IMGS.values() if v), "/", len(IMGS), flush=True)


def with_img(feed):
    out = []
    for f in feed:
        if not f.get("img"):
            img = next((IMGS[l] for l in [f["link"]] + [r["link"] for r in f.get("related", [])] if IMGS.get(l)), None)
            if img:
                f = {**f, "img": img}
        out.append(f)
    return out


# ---------- 유튜브 영상 ----------
VIDEO_Q = {"game": ["게임 신작", "게임 이슈", "게임 리뷰"],
           "trend": ["요즘 유행", "트렌드", "요즘 뜨는"],
           "review": ["신제품 리뷰", "언박싱", "내돈내산 리뷰"]}
VSTATE = {k: {"updated": 0, "videos": [], "shorts": []} for k in VIDEO_Q}
VCACHE = {}


def yt_shorts(q):
    """유튜브 검색의 'Shorts' 필터 결과를 페이지 데이터에서 직접 읽는다 (yt-dlp는 쇼츠 칸을 건너뜀)."""
    try:
        _, h = open_page("https://www.youtube.com/results?search_query=" + urllib.parse.quote(q) + "&sp=EgIQCQ%253D%253D", 3_000_000)
        data = json.loads(re.search(r"var ytInitialData = (\{.*?\});</script>", h, re.S).group(1))
    except Exception as e:
        print("shorts fail", q, e)
        return []
    found = []
    def walk(o):
        if isinstance(o, dict):
            if "shortsLockupViewModel" in o:
                found.append(o["shortsLockupViewModel"])
                return
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(data)
    out = []
    for s in found:
        js = json.dumps(s, ensure_ascii=False)
        m = re.search(r'"videoId": "([\w-]{11})"', js)
        if not m:
            continue
        vid = m.group(1)
        meta = s.get("overlayMetadata", {})
        title = (meta.get("primaryText") or {}).get("content") or s.get("accessibilityText", "").split(", 조회수")[0]
        views_txt = (meta.get("secondaryText") or {}).get("content", "")
        out.append({"id": vid, "title": title, "channel": "", "views": None, "views_txt": views_txt, "dur": None,
                    "short": True, "url": f"https://www.youtube.com/shorts/{vid}",
                    "thumb": f"https://i.ytimg.com/vi/{vid}/oar2.jpg", "thumb2": f"https://i.ytimg.com/vi/{vid}/frame0.jpg"})
    return out


def yt_search(q, shorts=False, week=True):
    """유튜브 검색 결과를 yt-dlp로 가져온다 (week=True면 이번 주 업로드만, 아니면 관련도순). 없으면 빈 목록."""
    if shorts:
        return yt_shorts(q)
    try:
        import yt_dlp
    except ImportError:
        return []
    u = "https://www.youtube.com/results?search_query=" + urllib.parse.quote(q) + ("&sp=EgIIAw%3D%3D" if week else "")
    try:
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "extract_flat": True, "playlistend": 24}) as y:
            ents = y.extract_info(u, download=False).get("entries") or []
    except Exception as e:
        print("yt fail", q, e)
        return []
    out = []
    for e in ents:
        vid, dur = e.get("id"), e.get("duration")
        if not vid or len(vid) != 11 or e.get("live_status") == "is_live":
            continue
        is_short = "/shorts/" in (e.get("url") or "") or (dur is not None and dur <= 180 and shorts)
        if shorts != is_short:
            continue
        out.append({"id": vid, "title": e.get("title") or "", "channel": e.get("channel") or e.get("uploader") or "",
                    "views": e.get("view_count"), "dur": dur, "short": is_short,
                    "url": f"https://www.youtube.com/shorts/{vid}" if is_short else f"https://www.youtube.com/watch?v={vid}",
                    "thumb": f"https://i.ytimg.com/vi/{vid}/{'oar2' if is_short else 'mqdefault'}.jpg",
                    "thumb2": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"})
    return out


def relevant_v(q, lst):
    """검색어 단어가 제목에 하나도 없는 영상은 뺀다 (너무 적게 남으면 그대로 둠)."""
    ws = [w.lower() for w in q.split() if len(w) >= 2]
    keep = [v for v in lst if any(w in v["title"].lower() for w in ws)]
    return keep if len(keep) >= 4 else lst


def yt_bundle(queries, week=True):
    with ThreadPoolExecutor(6) as ex:
        vids = list(ex.map(lambda q: yt_search(q, False, week), queries))
        if not week:
            vids = [relevant_v(q, l) for q, l in zip(queries, vids)]
        shs = list(ex.map(lambda q: yt_search(q, True), queries))
    def merge(lists):
        seen, out = set(), []
        for i in range(max(map(len, lists), default=0)):     # 검색어별로 번갈아 섞기
            for l in lists:
                if i < len(l) and l[i]["id"] not in seen:
                    seen.add(l[i]["id"]); out.append(l[i])
        return out
    return {"videos": merge(vids)[:40], "shorts": merge(shs)[:24]}


def fetch_videos():
    for k, qs in VIDEO_Q.items():
        b = yt_bundle(qs)
        if b["videos"] or b["shorts"]:
            VSTATE[k] = {"updated": time.time(), **b}


def video_search(q):
    hit = VCACHE.get(q)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    b = yt_bundle([q], week=False)
    b["shorts"] = relevant_v(q, b["shorts"])
    VCACHE[q] = (time.time(), b)
    return b


def preview(url):
    """붙여넣은 유튜브/인스타 링크의 제목과 썸네일."""
    m = re.search(r"(?:youtu\.be/|v=|/shorts/|/embed/|/live/)([\w-]{11})", url)
    if m:
        vid = m.group(1)
        title = author = ""
        try:
            o = json.loads(get("https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(
                f"https://www.youtube.com/watch?v={vid}")))
            title, author = o.get("title", ""), o.get("author_name", "")
        except Exception:
            pass
        short = "/shorts/" in url
        return {"kind": "youtube", "id": vid, "title": title, "author": author, "short": short,
                "url": f"https://www.youtube.com/shorts/{vid}" if short else f"https://www.youtube.com/watch?v={vid}",
                "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"}
    if "instagram.com" in url:
        out = {"kind": "instagram", "url": url.split("?")[0], "title": "", "author": "", "thumb": "",
               "short": "/reel" in url}
        try:
            req = urllib.request.Request(out["url"], headers={"User-Agent": "facebookexternalhit/1.1"})
            page = urllib.request.urlopen(req, timeout=10).read(400_000).decode("utf-8", "replace")
            og = lambda p: html.unescape((re.search(rf'<meta[^>]+property="og:{p}"[^>]+content="([^"]*)"', page) or [None, ""])[1])
            out.update(thumb=og("image"), title=og("title") or og("description"))
        except Exception as e:
            print("ig preview fail", e)
        return out
    return {"kind": "link", "url": url, "title": "", "author": "", "thumb": ""}


def norm(t):
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>", "", t)
    return re.sub(r"[^0-9a-z가-힣]", "", t.lower())


def grams(t):
    n = norm(t)
    return {n[i:i + 2] for i in range(len(n) - 1)}


STOP = set("""써보니 써 보니 사용기 체험기 리뷰 후기 언박싱 직접 만져보니 실사용 사용해보니 시승기 단독 속보 종합 포토 영상 인터뷰
뭐 먹고 사나 하는 있는 없는 이번 올해 오늘 내일 어제 최초 공개 출시 발표 확정 예정 위해 대한 통해 가장 정말 진짜 이제 다시 모두 함께
이유 비결 근황 논란 화제 관심 인기 기자 뉴스 위한 것 수 등 및 더 또 그 이 저 한 할 된 되는 했다 한다 하고 해서 어디까지 됐나 될까
오전 오후 종료 시작 진행 개최 돌입 본격 확대 강화 선보 선보여 선봬 나선 나서 밝혀 밝혔다 제공 지원""".split())
KEEP1 = {"롤", "앱", "폰", "차", "책", "옷", "펜"}      # 한 글자지만 의미 있는 단어


def keywords(titles, df=None):
    """같은 소식을 다룬 제목들에 공통으로 나오는 핵심 단어 3개 (영상·릴스 검색어).
    df: 전체 피드에서 단어가 나온 제목 수 - 여러 기사가 다루는 단어(삼성, AI, 안경)를 우선한다."""
    df = df or {}
    lead = list(dict.fromkeys(toks(titles[0])))
    others = [" ".join(toks(t)) for t in titles[1:]]
    share = {w: sum(w in o for o in others) for w in lead}
    rank = {w: share[w] * 100 + min(df.get(w, 0), 30) + (0.5 if re.search(r"[A-Za-z0-9]", w) else 0) - i * 0.01
            for i, w in enumerate(lead)}
    best = sorted(lead, key=lambda w: -rank[w])[:3]
    return " ".join(w for w in lead if w in best) or titles[0][:20]


def toks(t):
    if True:
        t = re.sub(r"\[[^\]]*\]|<[^>]*>|[\"'“”‘’…·|,.!?~:()「」『』【】]", " ", t)
        out = []
        for w in t.split():
            w = re.sub(r"(으로|에서|에게|까지|부터|이라|라는|이란|하는|했다|한다|은|는|이|가|을|를|의|에|로|과|와|도|만)$", "", w) if len(w) > 2 else w
            if (len(w) >= 2 or w in KEEP1) and w not in STOP and not re.fullmatch(r"\d+(일|월|년|시|분|%|개|명|원|회|위)?", w):
                out.append(w)
        return out


def cluster(items):
    """제목이 비슷한 기사끼리 묶어서 '몇 개 매체가 다뤘는지'를 센다."""
    seen, uniq = set(), []
    for it in sorted(items, key=lambda x: -x["ts"]):
        key = norm(it["title"])
        if key and key not in seen and it["link"] not in seen:
            seen.update([key, it["link"]])
            uniq.append(it)
    groups = []
    for it in uniq:
        g = grams(it["title"])
        best = None
        for gr in groups:
            inter = len(g & gr["g"])
            if inter and inter / len(g | gr["g"]) >= 0.38:
                best = gr
                break
        if best:
            best["items"].append(it)
            if it.get("desc") and not best["lead"].get("desc"):
                best["lead"]["desc"] = it["desc"]
            if it.get("img") and not best["lead"].get("img"):
                best["lead"]["img"] = it["img"]
        else:
            groups.append({"g": g, "lead": dict(it), "items": [it]})
    df = {}
    for it in uniq:
        for w in set(toks(it["title"])):
            df[w] = df.get(w, 0) + 1
    out = []
    for gr in groups:
        srcs = list(dict.fromkeys(i["source"] for i in gr["items"]))
        lead = gr["lead"]
        out.append({**lead,
                    "id": hashlib.md5(norm(lead["title"]).encode()).hexdigest()[:12],
                    "count": len(srcs), "sources": srcs[:8],
                    "kw": keywords([i["title"] for i in gr["items"]], df),
                    "first_ts": min(i["ts"] for i in gr["items"]),
                    "related": [{"title": i["title"], "link": i["link"], "source": i["source"]}
                                for i in gr["items"][1:6]]})
    return out


def hot_of(feed):
    now = time.time()
    cand = [f for f in feed if f["count"] >= 2]
    # 다룬 매체 수가 많을수록, 최근일수록 위로
    cand.sort(key=lambda f: -(f["count"] * 10 - (now - f["ts"]) / 3600))
    # 여러 매체가 다룬 소식이 부족하면 최신 소식으로 채움 (화면에는 매체 수를 표시하지 않음)
    cand += [f for f in feed if f["count"] < 2][: max(0, 10 - len(cand))]
    return cand[:10]


def relevant(c, it):
    t = it["title"]
    # 자동번역된 해외 사이트(체코·아랍어 등) 제외
    if re.search(r"[^ -~가-힣ㄱ-ㅎ·・’‘“”…]", it["source"]):
        return False
    if any(b in t for b in c["block"]):
        return False
    return any(m.lower() in t.lower() for m in c["must"])


def fetch_cat(key):
    c = CATS[key]
    with ThreadPoolExecutor(8) as ex:
        news = [ex.submit(gnews, q, c.get("days", 2)) for q in c["queries"]]
        feeds = [ex.submit(lambda s=s, u=u: parse_rss(get(u), s)) for s, u in c["rss"]]
        items = []
        for j in news + feeds:
            try:
                items += [i for i in j.result() if j in feeds or relevant(c, i)]
            except Exception as e:
                print("feed fail", key, e)
    feed = cluster(items)[:150]
    if feed:
        with LOCK:
            STATE[key] = {"updated": time.time(), "feed": feed, "hot": hot_of(feed)}


def fetch_trends():
    try:
        root = ET.fromstring(get("https://trends.google.co.kr/trending/rss?geo=KR"))
        ns = {"ht": "https://trends.google.com/trending/rss"}
        items = []
        for it in root.iter("item"):
            news = it.find("ht:news_item", ns)
            items.append({"title": it.findtext("title"),
                          "traffic": it.findtext("ht:approx_traffic", "", ns),
                          "link": news.findtext("ht:news_item_url", "", ns) if news is not None else "",
                          "news": news.findtext("ht:news_item_title", "", ns) if news is not None else ""})
        TRENDS.update(updated=time.time(), items=items[:15])
    except Exception as e:
        print("trends fail", e)


def loop():
    n = 0
    while True:
        with ThreadPoolExecutor(4) as ex:
            list(ex.map(fetch_cat, CATS))
            ex.submit(fetch_trends)
        print(time.strftime("%H:%M:%S"), "갱신 완료", {k: len(v["feed"]) for k, v in STATE.items()}, flush=True)
        if n % 5 == 0:          # 영상은 10분마다
            threading.Thread(target=fetch_videos, daemon=True).start()
        threading.Thread(target=fill_images, daemon=True).start()
        n += 1
        time.sleep(REFRESH)


def search(cat, q):
    key = (cat, q)
    hit = SEARCH_CACHE.get(key)
    if hit and time.time() - hit[0] < 90:
        return hit[1]
    words = q.lower().split()
    local = [f for f in STATE[cat]["feed"]
             if all(w in (f["title"] + f.get("desc", "")).lower() for w in words)]
    fresh = gnews(f"{q} {CATS[cat]['hint']}", days=7)
    res = cluster(fresh + [dict(f) for f in local])
    res = res[:100]
    with ThreadPoolExecutor(10) as ex:          # 검색 결과 위쪽은 썸네일을 바로 찾아줌
        list(ex.map(og_image, [l for f in res[:20] if not f.get("img")
                               for l in [f["link"]] + [r["link"] for r in f["related"][:2]] if "news.google.com" not in l]))
    threading.Thread(target=lambda: [og_image(f["link"], f["title"]) for f in res[:15]
                                     if not f.get("img") and "news.google.com" in f["link"]], daemon=True).start()
    SEARCH_CACHE[key] = (time.time(), res)
    return res


class H(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)

    extensions_map = {**SimpleHTTPRequestHandler.extensions_map,
                      ".webmanifest": "application/manifest+json", ".js": "text/javascript; charset=utf-8",
                      ".html": "text/html; charset=utf-8"}

    def log_message(self, *a):
        pass

    def end_headers(self):
        # 앱 화면·서비스워커는 항상 새로 받아 수정이 바로 반영되게
        if not self.path.startswith("/api/") and not self.path.startswith("/icons/"):
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def send_json(self, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        cat = qs.get("cat", "game")
        if cat not in CATS:
            cat = "game"
        if u.path == "/api/videos":
            q = qs.get("q", "").strip()
            b = video_search(q) if q else VSTATE[cat]
            return self.send_json({"cat": cat, "updated": VSTATE[cat]["updated"] or time.time(),
                                   "videos": b["videos"], "shorts": b["shorts"],
                                   "counts": {k: len(v["feed"]) for k, v in STATE.items()}})
        if u.path == "/api/preview":
            return self.send_json(preview(qs.get("url", "").strip()))
        if u.path == "/api/phone":
            return self.send_json({"url": f"http://{lan_ip()}:{PORT}/?src=qr"})
        if u.path == "/qr.png":                        # 휴대폰 접속용 QR코드
            try:
                import qrcode, io
                buf = io.BytesIO()
                qrcode.make(f"http://{lan_ip()}:{PORT}/?src=qr", box_size=8, border=2).save(buf, "PNG")
                b = buf.getvalue()
            except Exception:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)
            return
        if u.path == "/api/feed":
            with LOCK:
                s = STATE[cat]
            q = qs.get("q", "").strip()
            feed = with_img(search(cat, q) if q else s["feed"])
            return self.send_json({"cat": cat, "updated": s["updated"], "feed": feed,
                                   "hot": hot_of(feed) if q else s["hot"],
                                   "trends": TRENDS["items"] if cat == "trend" else [],
                                   "counts": {k: len(v["feed"]) for k, v in STATE.items()},
                                   "server_time": time.time(), "refresh": REFRESH})
        return super().do_GET()


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


if __name__ == "__main__":
    threading.Thread(target=loop, daemon=True).start()
    print(f"PC:     http://localhost:{PORT}")
    print(f"모바일: http://{lan_ip()}:{PORT}  (같은 와이파이에서 접속)", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), H).serve_forever()
