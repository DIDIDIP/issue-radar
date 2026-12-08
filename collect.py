"""GitHub Actions용 수집기: server.py의 수집 기능을 한 번 돌려 정적 JSON으로 저장한다.

    python collect.py site/data
결과: feed-{game,trend,review}.json, videos-{...}.json, related.json (이슈별 관련 영상)
"""
import json, sys, time, urllib.request
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

import server as S

OUT = Path(sys.argv[1] if len(sys.argv) > 1 else "site/data")
OUT.mkdir(parents=True, exist_ok=True)
CACHE = Path(".cache"); CACHE.mkdir(exist_ok=True)
PREV = "https://dididip.github.io/issue-radar/data/"     # 직전 배포본 (수집 실패 시 대신 사용)
RELATED_PER_CAT = 10


def prev(name):
    try:
        return json.loads(urllib.request.urlopen(PREV + name, timeout=15).read())
    except Exception:
        return None


def save(name, obj):
    (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


t0 = time.time()
try:
    S.IMGS.update(json.loads((CACHE / "imgs.json").read_text(encoding="utf-8")))
except Exception:
    pass

# 1) 뉴스 + 급상승 검색어
with ThreadPoolExecutor(4) as ex:
    list(ex.map(S.fetch_cat, S.CATS))
    ex.submit(S.fetch_trends)
print("뉴스", {k: len(v["feed"]) for k, v in S.STATE.items()}, flush=True)

# 2) 기사 썸네일
S.fill_images()

# 3) 분야별 영상 (이번 주)
S.fetch_videos()
print("영상", {k: (len(v["videos"]), len(v["shorts"])) for k, v in S.VSTATE.items()}, flush=True)

# 4) 위쪽 이슈들의 '관련 영상' 미리 찾기
kws = []
for k in S.CATS:
    for f in S.STATE[k]["feed"][:RELATED_PER_CAT]:
        if f.get("kw") and f["kw"] not in kws:
            kws.append(f["kw"])
related = {}
with ThreadPoolExecutor(3) as ex:
    for kw, b in zip(kws, ex.map(S.video_search, kws)):
        if b["videos"] or b["shorts"]:
            related[kw] = {"videos": b["videos"][:12], "shorts": b["shorts"][:12]}
old = prev("related.json") or {}
for kw, b in old.items():          # 지난번 것도 조금 남겨둠 (스크롤하다 누르는 이슈 대비)
    if kw not in related and len(related) < 80:
        related[kw] = b
print("관련 영상", len(related), flush=True)

# 5) 저장
now = time.time()
counts = {k: len(v["feed"]) for k, v in S.STATE.items()}
for k in S.CATS:
    s = S.STATE[k]
    if not s["feed"]:
        p = prev(f"feed-{k}.json")
        if p:
            save(f"feed-{k}.json", p); continue
    feed = S.with_img(s["feed"])
    hot = S.with_img(s["hot"])
    save(f"feed-{k}.json", {"cat": k, "updated": s["updated"] or now, "feed": feed, "hot": hot,
                            "trends": S.TRENDS["items"] if k == "trend" else [],
                            "counts": counts, "server_time": now})
    v = S.VSTATE[k]
    if v["videos"] or v["shorts"]:
        save(f"videos-{k}.json", {"cat": k, "updated": v["updated"] or now, "videos": v["videos"], "shorts": v["shorts"]})
    else:
        save(f"videos-{k}.json", prev(f"videos-{k}.json") or {"cat": k, "updated": 0, "videos": [], "shorts": []})
save("related.json", related)
save("meta.json", {"updated": now})

(CACHE / "imgs.json").write_text(json.dumps({k: v for k, v in list(S.IMGS.items())[-4000:]}, ensure_ascii=False), encoding="utf-8")
print(f"완료 {time.time() - t0:.0f}초", flush=True)
